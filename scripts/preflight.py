#!/usr/bin/env python3
"""Check this host and its .env before the first deployment (DEPLOY.md section 2).

Runs every check, says what is wrong and how to fix it, and exits 1 if any of
them failed. A check that could not run has failed too. Changes nothing on the
host, never prints a secret, and uses only the standard library, because it runs
before the application image exists.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.utils import parseaddr
from functools import lru_cache, partial
from itertools import groupby
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# DEPLOY.md section 1 states these minimums and the reason for each.
MINIMUM_VERSIONS = {
    "Docker Engine": (28, 0, 0),
    "Docker Compose": (2, 20, 2),
    "Docker Buildx": (0, 17, 0),
}
MINIMUM_FREE_GB = 35
INSTALL_DOCKER = "Install the current release from Docker's own packages: https://docs.docker.com/engine/install/"
CONTAINERD_CONFIG = Path("/etc/containerd/config.toml")

DATABASE_PORTS = {"postgres": 5432, "redis": 6379}
NEVER_PRINTED = {"JWT_SECRET", "POSTGRES_PASSWORD", "EXTERNAL_DATABASE_URL"}
HOST_NAME = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])"

# A project that is only .env, so Compose can read it while the real project is still incomplete.
ENV_PROJECT = "name: preflight\nservices:\n  env:\n    image: none\n    env_file: .env\n"

RESEND_URL = "https://api.resend.com/emails"
# Cloudflare answers with the address a request came from. One URL per IP version.
PUBLIC_ADDRESS_URLS = {4: "https://1.1.1.1/cdn-cgi/trace", 6: "https://[2606:4700:4700::1111]/cdn-cgi/trace"}
# Resend refuses urllib's own User-Agent, with the status it also uses for an unverified domain.
USER_AGENT = {"User-Agent": "metaharmonizer-preflight"}
NO_ANSWER = (OSError, http.client.HTTPException)


class Problem(Exception):
    """What is wrong, and how to fix it."""

    def __init__(self, what: str, fix: str) -> None:
        super().__init__(what)
        self.what = what
        self.fix = fix


def run(*command: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, cwd=ROOT, input=stdin, capture_output=True, encoding="utf-8", errors="replace", timeout=120
        )
    except OSError as exc:
        raise Problem(f"Cannot run {command[0]}: {exc.strerror}.", "Install what DEPLOY.md section 1 lists.") from exc
    except subprocess.TimeoutExpired as exc:
        raise Problem(
            f"`{command[0]} {command[1]}` did not finish in two minutes.", "Restart Docker and run this script again."
        ) from exc


def error_line(stderr: str) -> str:
    """The first line that is not one of Compose's warnings."""
    return next((line.strip() for line in stderr.splitlines() if not line.startswith("time=")), "no reason given")


def docker_info() -> dict[str, Any]:
    result = run("docker", "info", "--format", "{{json .}}")
    info = json.loads(result.stdout or "{}")
    if not info.get("ServerVersion"):
        raise Problem(
            f"Docker Engine does not answer: {error_line(result.stderr)}",
            "Start it with `sudo systemctl start docker`, and run this script as a user who may use Docker: "
            "https://docs.docker.com/engine/install/linux-postinstall/",
        )
    return info


def environment() -> dict[str, str]:
    """.env as Compose reads it, with quotes, comments and ${...} resolved."""
    if not (ROOT / ".env").is_file():
        raise Problem(
            f"There is no .env in {ROOT}.", "Run `cp .env.example .env` and set the values in DEPLOY.md section 2."
        )
    result = run("docker", "compose", "-f", "-", "config", "--format", "json", stdin=ENV_PROJECT)
    if result.returncode:
        reason = error_line(result.stderr)
        if ".env" not in reason:
            raise Problem(f"Docker Compose does not run: {reason}", INSTALL_DOCKER)
        # Compose quotes the text it cannot parse, and that can be a secret.
        reason = re.split("[\"']", reason)[0].strip()
        raise Problem(f"Docker Compose {reason}.", "Correct that line of .env. Each line is NAME=value.")
    values = json.loads(result.stdout)["services"]["env"].get("environment") or {}
    return {name: (value or "").replace("$$", "$") for name, value in values.items()}  # Compose prints $ as $$


def configuration() -> dict[str, Any]:
    """What `docker compose up` would start."""
    result = run("docker", "compose", "config", "--format", "json")
    if result.returncode:
        raise Problem(
            f"Docker Compose refuses the configuration: {error_line(result.stderr)}",
            "Correct the setting or file it names.",
        )
    return json.loads(result.stdout)


def check_docker(info: dict[str, Any]) -> Iterator[Problem]:
    plugins = {plugin["Name"]: plugin.get("Version", "") for plugin in info.get("ClientInfo", {}).get("Plugins") or []}
    installed = {
        "Docker Engine": info["ServerVersion"],
        "Docker Compose": plugins.get("compose", ""),
        "Docker Buildx": plugins.get("buildx", ""),
    }
    for name, minimum in MINIMUM_VERSIONS.items():
        version = re.match(r"v?(\d+)\.(\d+)\.(\d+)", installed[name])
        if not version or tuple(map(int, version.groups())) < minimum:
            needed = ".".join(map(str, minimum))
            yield Problem(
                f"{name} is {installed[name] or 'not installed'}, but the stack needs {needed} or newer.", INSTALL_DOCKER
            )


def required_variables(env: dict[str, str]) -> dict[str, tuple[str, str]]:
    """The pattern each variable must match, and how to set it."""
    domain = env.get("DOMAIN", "")
    own_origin = "https://" + (re.escape(domain) if re.fullmatch(HOST_NAME, domain) else HOST_NAME)
    other_origin = rf"https://{HOST_NAME}(?::\d+)?"
    rules = {
        "COMPOSE_FILE": (
            r"docker-compose\.yml:docker-compose\.prod\.yml(?::.+)?",
            "Set COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml. Otherwise Compose loads "
            "docker-compose.override.yml, which is for development.",
        ),
        "DOMAIN": (
            HOST_NAME,
            "Set it to the host name people will open, in lower case and without https://, "
            "for example harmonize.example.org.",
        ),
        "ACME_EMAIL": (
            rf"(?i:[^@\s]+@(?!example\.(?:com|net|org)$){HOST_NAME})",
            "Set it to a mailbox you read. Let's Encrypt needs one to issue the certificate, and refuses "
            "addresses at example.com, example.net and example.org.",
        ),
        "APP_BASE_URL": (
            own_origin,
            "Set it to https:// followed by DOMAIN and nothing else. Links in emails start with it.",
        ),
        "CORS_ORIGINS": (
            rf"(?:{other_origin}\s*,\s*)*{own_origin}(?:\s*,\s*{other_origin})*",
            "Set it to https:// followed by DOMAIN. Separate other https origins with commas; * is not allowed.",
        ),
        "JWT_SECRET": (r".{32,}", "Generate one of at least 32 characters: openssl rand -hex 32"),
        "JOB_MODE": ("queue", "Set JOB_MODE=queue, so that the worker runs the harmonizations instead of the API."),
        "KB_BUNDLE_SHA256": (
            r"[0-9a-fA-F]{64}",
            "Copy the line from .env.example. The knowledge-base import verifies its download against it.",
        ),
    }
    if env.get("EXTERNAL_DATABASE_URL"):
        rules["EXTERNAL_DATABASE_URL"] = (
            r"postgresql\+asyncpg://[^:/@\s]+:[^/@\s]+@[^/@\s]+/[^/\s]+",
            "Write it as postgresql+asyncpg://user:password@host:5432/database, "
            "with special characters in the password percent-encoded.",
        )
    else:
        rules["POSTGRES_PASSWORD"] = (
            r"[\w.~!$&'()*+,;=:-]+",
            "Generate one: openssl rand -hex 32. It becomes part of a URL, where characters such as @ / # and % "
            "have a meaning of their own.",
        )
    return rules


def check_environment(env: dict[str, str]) -> Iterator[Problem]:
    for name, (pattern, fix) in required_variables(env).items():
        value = env.get(name, "")
        if not value:
            yield Problem(f"{name} is not set.", fix)
        elif not re.fullmatch(pattern, value, re.ASCII):
            yield Problem(f"{name if name in NEVER_PRINTED else f'{name}={value}'} is not valid.", fix)

    for domain in filter(None, map(str.strip, env.get("ALLOWED_EMAIL_DOMAINS", "").split(","))):
        if "*" not in domain and not re.fullmatch(f"@?{HOST_NAME}", domain.lower()):
            yield Problem(
                f"ALLOWED_EMAIL_DOMAINS lists {domain}, which is not an email domain.",
                "List domains separated by commas, for example example.org,example.com, or leave it empty.",
            )
    if bool(env.get("EXTERNAL_DATABASE_URL")) != ("docker-compose.external-db.yml" in env.get("COMPOSE_FILE", "")):
        yield Problem(
            "Only one of EXTERNAL_DATABASE_URL and docker-compose.external-db.yml is in use.",
            "For a managed database, set EXTERNAL_DATABASE_URL and add :docker-compose.external-db.yml to "
            "COMPOSE_FILE. For the bundled database, remove both.",
        )
    compose_files = "".join(path.read_text(encoding="utf-8") for path in ROOT.glob("docker-compose*.yml"))
    for name in sorted({"COMPOSE_FILE", *re.findall(r"\$\{(\w+)", compose_files)} & env.keys() & os.environ.keys()):
        if os.environ[name] != env[name]:
            yield Problem(
                f"{name} has another value in this shell than in .env, and Compose uses the shell's.",
                f"Run `unset {name}`.",
            )


def is_published(secret: str) -> bool:
    """Whether this repository contains the value. It goes to stdin to stay out of the process list."""
    result = run("git", "grep", "--quiet", "--fixed-strings", "-f", "-", stdin=secret)
    if result.returncode > 1:
        raise Problem(
            f"git cannot search this repository for published secrets: {error_line(result.stderr)}",
            "Deploy from a clone made with `git clone`, and run this script as the user who made it.",
        )
    return result.returncode == 0


def check_demonstrator_values(env: dict[str, str]) -> Iterator[Problem]:
    profile = env.get("DEPLOYMENT_PROFILE") or "production"
    if profile not in ("production", "demo"):
        yield Problem(
            f"DEPLOYMENT_PROFILE={profile} is not valid.", "Set it to production. Only a public demonstrator uses demo."
        )
    if profile != "demo":
        if "*" in env.get("ALLOWED_EMAIL_DOMAINS", ""):
            yield Problem(
                "ALLOWED_EMAIL_DOMAINS contains *, so anyone with an email address gets an account without approval.",
                "List your own domains, or leave it empty so that an administrator approves every account.",
            )
        if env.get("ANONYMOUS_ACCESS_ENABLED", "").lower() in {"1", "on", "t", "true", "y", "yes"}:
            yield Problem(
                "ANONYMOUS_ACCESS_ENABLED lets anyone use the instance without an account.",
                "Set ANONYMOUS_ACCESS_ENABLED=false.",
            )
        if not re.fullmatch(r"0*[1-9]\d*", env.get("MAX_UPLOAD_ROWS", "1")):
            yield Problem(
                f"MAX_UPLOAD_ROWS={env['MAX_UPLOAD_ROWS']} does not limit the rows of an upload.",
                "Set it to the most rows one table may have, for example MAX_UPLOAD_ROWS=2000.",
            )
    for name in ("JWT_SECRET", "POSTGRES_PASSWORD"):
        unused = name == "POSTGRES_PASSWORD" and env.get("EXTERNAL_DATABASE_URL")
        if env.get(name) and not unused and is_published(env[name]):
            yield Problem(
                f"{name} is a value anyone can read in this repository.", "Generate your own: openssl rand -hex 32"
            )


def is_own(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether an interface of this host has the address. Connecting UDP sends nothing."""
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((str(address), 9))
            return probe.getsockname()[0] == str(address)
    except OSError:
        return False


@lru_cache
def public_address(version: int) -> str:
    """The address the internet sees, which a host behind NAT has on no interface."""
    request = urllib.request.Request(PUBLIC_ADDRESS_URLS[version], headers=USER_AGENT)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            fields = dict(line.split("=", 1) for line in response.read().decode().splitlines())
        return str(ipaddress.ip_address(fields["ip"]))
    except (*NO_ANSWER, KeyError, ValueError) as exc:
        return f"unknown ({getattr(exc, 'reason', exc)})"


def check_domain(
    env: dict[str, str], expected: list[ipaddress.IPv4Address | ipaddress.IPv6Address]
) -> Iterator[Problem]:
    domain = env.get("DOMAIN", "")
    if not re.fullmatch(HOST_NAME, domain):
        yield Problem(
            "DOMAIN is not a host name, so its DNS records were not checked.",
            "Correct DOMAIN as described under Environment variables.",
        )
        return
    try:
        answers = socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if exc.errno in (socket.EAI_AGAIN, socket.EAI_FAIL):
            yield Problem(f"DNS did not answer for {domain}: {exc.strerror}.", "Check the DNS servers this host uses.")
        else:
            yield Problem(f"{domain} has no A or AAAA record.", "Create an A record with this host's public address.")
        return
    for address in sorted({ipaddress.ip_address(answer[4][0]) for answer in answers}, key=str):
        record = f"{domain} has the {'A' if address.version == 4 else 'AAAA'} record {address}"
        if expected:
            if address not in expected:
                yield Problem(
                    f"{record}, which --expect-address does not name.", "Correct the DNS record or the option."
                )
        elif not address.is_global:
            yield Problem(
                f"{record}, which the internet cannot reach, so Let's Encrypt cannot issue a certificate.",
                "Point the record at this host's public address. If it already does, remove the name from /etc/hosts.",
            )
        elif not is_own(address) and str(address) != public_address(address.version):
            yield Problem(
                f"{record}, but this host's public IPv{address.version} address is {public_address(address.version)}.",
                "Point the record at this host. Delete an AAAA record this host does not answer on: Let's Encrypt "
                "tries it first. If a load balancer or reverse proxy receives the traffic, pass each of its "
                "addresses with --expect-address.",
            )


def check_email(env: dict[str, str]) -> Iterator[Problem]:
    key = env.get("RESEND_API_KEY", "")
    sender = env.get("EMAIL_FROM", "")
    sender_domain = parseaddr(sender)[1].rpartition("@")[2].lower()
    key_is_valid = re.fullmatch(r"re_[!-~]+", key)
    if not key_is_valid:
        yield Problem(
            f"RESEND_API_KEY is {'not a Resend key' if key else 'not set'}, so nobody who registers gets the email "
            "they must confirm before they can sign in.",
            "Create a key with sending access at https://resend.com/api-keys; it starts with re_. To deploy without "
            "email on purpose, run this script with --no-email.",
        )
    if sender_domain == "resend.dev" or not re.fullmatch(HOST_NAME, sender_domain):
        reason = "reaches only the owner of the Resend account" if sender_domain == "resend.dev" else "is not an address"
        yield Problem(
            f"EMAIL_FROM={sender} {reason}.",
            "Verify a domain at https://resend.com/domains and use a sender there, "
            "for example MetaHarmonizer <no-reply@harmonize.example.org>.",
        )
    elif key_is_valid:
        yield from send_test_email(key, sender)


def send_test_email(key: str, sender: str) -> Iterator[Problem]:
    """A key with sending access can only send, so this is how to ask whether the sender is verified."""
    message = {
        "from": sender,
        "to": ["delivered@resend.dev"],  # Resend's own test recipient
        "subject": "MetaHarmonizer configuration check",
        "text": "Sent by scripts/preflight.py to check RESEND_API_KEY and EMAIL_FROM.",
    }
    request = urllib.request.Request(
        RESEND_URL, data=json.dumps(message).encode(), headers={**USER_AGENT, "Content-Type": "application/json"}
    )
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    try:
        urllib.request.urlopen(request, timeout=30).close()
    except urllib.error.HTTPError as exc:
        answer = exc.read().decode(errors="replace")
        try:
            answer = json.loads(answer)["message"]
        except (ValueError, KeyError, TypeError):
            pass
        if "not verified" in answer:
            fix = "Create the DNS records https://resend.com/domains lists for that domain, and wait until it is verified."
        elif "API key" in answer:
            fix = "Create a key with sending access at https://resend.com/api-keys and set RESEND_API_KEY to it."
        else:
            fix = "Look the answer up at https://resend.com/docs/api-reference/errors, then run this script again."
        yield Problem(f"Resend refused a test email from {sender} (HTTP {exc.code}): {answer}", fix)
    except NO_ANSWER as exc:
        yield Problem(
            f"Resend did not answer, so no email can be sent: {getattr(exc, 'reason', exc)}",
            "Allow outbound HTTPS to api.resend.com.",
        )


def docker_directories(info: dict[str, Any]) -> Iterator[str]:
    """Where Docker keeps its data. The containerd image store, the default since Engine 29, has its own place."""
    yield info["DockerRootDir"]
    if ["driver-type", "io.containerd.snapshotter.v1"] in (info.get("DriverStatus") or []):
        try:
            config = CONTAINERD_CONFIG.read_text(encoding="utf-8")
        except OSError:
            config = ""
        moved = re.search(r"""^root\s*=\s*["'](.+?)["']""", config, re.MULTILINE)
        directory = moved[1] if moved else "/var/lib/containerd"
        if os.path.isdir(directory):  # a containerd that Docker starts itself keeps its data in DockerRootDir
            yield directory


def check_disk(info: dict[str, Any]) -> Iterator[Problem]:
    filesystems = set()
    for directory in docker_directories(info):
        try:
            filesystem, free = os.stat(directory).st_dev, shutil.disk_usage(directory).free / 1e9
        except OSError as exc:
            yield Problem(
                f"Cannot read the free space of {directory}, where Docker keeps its data: {exc.strerror}.",
                "Run this script on the host that runs Docker, with sudo if permission is denied.",
            )
            continue
        if free < MINIMUM_FREE_GB and filesystem not in filesystems:
            yield Problem(
                f"{directory}, where Docker keeps its data, has {free:.1f} GB of free disk space. "
                f"{MINIMUM_FREE_GB} GB are needed.",
                "Free some space or use a larger disk. `docker system df` shows what Docker already uses.",
            )
        filesystems.add(filesystem)


def check_ports(config: dict[str, Any]) -> Iterator[Problem]:
    fix = (
        "Remove the published port. If docker-compose.override.yml publishes it, set COMPOSE_FILE as described under "
        "Environment variables. To reach the database from this host itself, publish the port on 127.0.0.1."
    )
    for name, service in config["services"].items():
        if name in DATABASE_PORTS and service.get("network_mode") == "host":
            yield Problem(f"{name} uses the host's network, so its port is open on every address of this host.", fix)
        for port in service.get("ports") or []:
            # Only loopback is safe: a cloud host receives its public traffic on a private address.
            address = port.get("host_ip") or "0.0.0.0"
            is_database = name in DATABASE_PORTS or port["target"] in DATABASE_PORTS.values()
            if is_database and not ipaddress.ip_address(address).is_loopback:
                yield Problem(f"{name} publishes port {port['target']} on {address}, where other hosts can reach it.", fix)


def load(read: Callable[[], Any]) -> Any:
    """What a check needs, or the problem that keeps it from running."""
    try:
        return read()
    except Problem as problem:
        return problem


def problems(check: Callable[[Any], Iterator[Problem]], source: Any) -> list[Problem]:
    if isinstance(source, Problem):
        return [source]
    found = []
    try:
        for problem in check(source):
            found.append(problem)
    except Problem as problem:
        found.append(problem)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check this host and its .env before the first deployment.")
    parser.add_argument(
        "--expect-address",
        type=ipaddress.ip_address,
        action="append",
        default=[],
        metavar="ADDRESS",
        help="DOMAIN resolves to this address instead of this host's own, because a load balancer or reverse proxy "
        "receives the traffic; repeat it for each address",
    )
    parser.add_argument(
        "--no-email", action="store_true", help="deploy without email; only accounts you create yourself can sign in"
    )
    args = parser.parse_args(argv)

    info = load(docker_info)
    env = load(environment)
    config = env if isinstance(env, Problem) else load(configuration)
    checks: list[tuple[str, Any, Callable[[Any], Iterator[Problem]]]] = [
        ("Docker version", info, check_docker),
        ("Environment variables", env, check_environment),
        ("Demonstrator values", env, check_demonstrator_values),
        ("Domain", env, partial(check_domain, expected=args.expect_address)),
        ("Email sender", env, check_email),
        ("Disk space", info, check_disk),
        ("Database and cache ports", config, check_ports),
    ]
    failed, reported = 0, []
    for title, source, check in checks:
        if check is check_email and args.no_email:
            print(f"SKIP  {title}: --no-email")
            continue
        found = problems(check, source)
        failed += bool(found)
        print(f"{'FAIL' if found else 'PASS'}  {title}")
        if source in reported:
            print("      Not checked, for the reason given above.")
            continue
        for fix, group in groupby(found, key=lambda problem: problem.fix):
            for problem in group:
                print(f"      {problem.what}")
            print(f"        Fix: {fix}")
        reported += found
    if failed:
        print(f"\n{failed} of {len(checks)} checks failed. Do not start the stack: fix this, then run the script again.")
        return 1
    print("\nThis host is ready. Continue with DEPLOY.md section 3.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
