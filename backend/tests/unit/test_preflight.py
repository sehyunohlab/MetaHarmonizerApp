from __future__ import annotations

import importlib.util
import ipaddress
import json
import re
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "preflight.py"
SPEC = importlib.util.spec_from_file_location("preflight", SCRIPT)
assert SPEC and SPEC.loader
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)

OWN, OTHER, OTHER_V6 = "1.2.3.4", "8.8.8.8", "2001:4860:4860::8888"
CONTAINERD_STORE = [["driver-type", "io.containerd.snapshotter.v1"]]
REAL_GETADDRINFO = socket.getaddrinfo


class Host:
    """A correctly configured host with exactly the minimum versions. Each test breaks one thing."""

    def __init__(self, root: Path) -> None:
        self.env = {
            "COMPOSE_FILE": "docker-compose.yml:docker-compose.prod.yml",
            "DOMAIN": "harmonize.example.org",
            "ACME_EMAIL": "Operations@lab.example.edu",
            "APP_BASE_URL": "https://harmonize.example.org",
            "CORS_ORIGINS": "https://harmonize.example.org",
            "ALLOWED_EMAIL_DOMAINS": "example.org, @lab.example.edu",
            "JOB_MODE": "queue",
            "JWT_SECRET": secrets.token_hex(16),
            "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
            "KB_BUNDLE_SHA256": secrets.token_hex(32),
            "RESEND_API_KEY": f"re_{secrets.token_hex(12)}",
            "EMAIL_FROM": "MetaHarmonizer <no-reply@harmonize.example.org>",
            "MAX_UPLOAD_ROWS": "2000",
        }
        self.info = {
            "ServerVersion": "28.0.0",
            "DockerRootDir": str(root),
            "DriverStatus": [["Backing Filesystem", "extfs"]],
            "ClientInfo": {
                "Plugins": [{"Name": "compose", "Version": "v2.20.2"}, {"Name": "buildx", "Version": "v0.17.0"}]
            },
        }
        self.services = {
            "caddy": {"ports": [{"target": 80, "published": "80"}, {"target": 443, "published": "443"}]},
            "postgres": {},
            "redis": {},
        }
        self.published: set[str] = set()  # values the repository contains
        self.records: list[str] | socket.gaierror = [OWN]
        self.errors: dict[str, str] = {}  # command -> what it prints before it fails
        self.resend = (200, '{"id": "1"}')
        self.emails: list[tuple[dict[str, str], dict]] = []

    def run(self, *command: str, stdin: str = "") -> CompletedProcess[str]:
        name = "env" if "-f" in command and command[0] == "docker" else command[1]
        if name in self.errors:
            return CompletedProcess(command, 128, "", self.errors[name])
        if name == "grep":
            return CompletedProcess(command, 0 if stdin in self.published else 1, "", "")
        environment = {key: value.replace("$", "$$") for key, value in self.env.items()}  # as Compose prints it
        answers = {
            "info": self.info,
            "env": {"services": {"env": {"environment": environment}}},
            "compose": {"services": self.services},
        }
        return CompletedProcess(command, 0, json.dumps(answers[name]), "")

    def getaddrinfo(self, name: str, *args, **options) -> list[tuple]:
        if name != self.env.get("DOMAIN"):
            return REAL_GETADDRINFO(name, *args, **options)
        if isinstance(self.records, socket.gaierror):
            raise self.records
        return [(None, None, None, "", (address, 443)) for address in self.records]


@pytest.fixture
def host(tmp_path: Path, monkeypatch):
    host = Host(tmp_path)

    class Resend(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            host.emails.append((dict(self.headers), body))
            self.send_response(host.resend[0])
            self.end_headers()
            self.wfile.write(host.resend[1].encode())

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Resend)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

    (tmp_path / ".env").touch()
    (tmp_path / "docker-compose.prod.yml").write_text("DOMAIN: ${DOMAIN:?set DOMAIN in .env}")
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    monkeypatch.setattr(preflight, "run", host.run)
    monkeypatch.setattr(preflight, "RESEND_URL", f"http://127.0.0.1:{server.server_port}/emails")
    monkeypatch.setattr(preflight, "is_own", lambda address: False)
    monkeypatch.setattr(preflight, "public_address", {4: OWN, 6: "unknown"}.get)
    monkeypatch.setattr(preflight, "CONTAINERD_CONFIG", tmp_path / "config.toml")
    monkeypatch.setattr(preflight.socket, "getaddrinfo", host.getaddrinfo)
    monkeypatch.setattr(preflight.shutil, "disk_usage", lambda path: SimpleNamespace(free=preflight.MINIMUM_FREE_GB * 1e9))
    yield host
    server.shutdown()
    server.server_close()


@pytest.fixture
def failures(host: Host, capsys):
    """Run the script; return what it prints under each failed check. No run may print a secret."""

    def run(*options: str) -> dict[str, str]:
        code = preflight.main(list(options))
        output = capsys.readouterr().out
        for name in ("JWT_SECRET", "POSTGRES_PASSWORD", "EXTERNAL_DATABASE_URL", "RESEND_API_KEY"):
            assert not host.env.get(name) or host.env[name] not in output
        parts = re.split(r"^(PASS|FAIL|SKIP)  (.+)\n", output, flags=re.MULTILINE)[1:]
        failed = {title: text for status, title, text in zip(parts[::3], parts[1::3], parts[2::3]) if status == "FAIL"}
        assert code == (1 if failed else 0)
        return failed

    return run


def test_a_correctly_configured_host_passes(host: Host, failures):
    assert failures() == {}
    [(headers, email)] = host.emails
    assert email["from"] == host.env["EMAIL_FROM"]
    assert email["to"] == ["delivered@resend.dev"]
    assert headers["Authorization"] == f"Bearer {host.env['RESEND_API_KEY']}"
    assert "urllib" not in headers["User-Agent"]  # Resend refuses it


# ── Docker ───────────────────────────────────────────────────────────────────
def test_a_command_that_is_not_installed_is_named():
    with pytest.raises(preflight.Problem, match="Cannot run no-such-command: "):
        preflight.run("no-such-command", "info")


@pytest.mark.parametrize(
    ("engine", "compose", "buildx", "message"),
    [
        ("27.5.1", "v5.8.1", "v0.39.1", "Docker Engine is 27.5.1, but the stack needs 28.0.0 or newer."),
        ("29.10.2", "v2.20.1", "v0.39.1", "Docker Compose is v2.20.1, but the stack needs 2.20.2 or newer."),
        ("29.10.2", "dev", "v0.39.1", "Docker Compose is dev, but the stack needs 2.20.2 or newer."),
        ("29.10.2", "v5.8.1", None, "Docker Buildx is not installed, but the stack needs 0.17.0 or newer."),
    ],
)
def test_old_or_missing_docker_parts_are_named(host: Host, failures, engine, compose, buildx, message):
    plugins = [{"Name": "compose", "Version": compose}]
    if buildx:
        plugins.append({"Name": "buildx", "Version": buildx})
    host.info |= {"ServerVersion": engine, "ClientInfo": {"Plugins": plugins}}
    failed = failures()
    assert list(failed) == ["Docker version"]
    assert message in failed["Docker version"]


def test_distribution_version_suffixes_are_understood(host: Host, failures):
    host.info |= {
        "ServerVersion": "28.2.2",
        "ClientInfo": {
            "Plugins": [
                {"Name": "compose", "Version": "2.37.1+ds1-0ubuntu2~24.04.1"},
                {"Name": "buildx", "Version": "0.21.3-0ubuntu1~24.04.1"},
            ]
        },
    }
    assert failures() == {}


def test_a_docker_that_does_not_answer_fails_every_check_that_needs_it(host: Host, failures):
    host.errors["info"] = "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock"
    failed = failures()
    assert list(failed) == ["Docker version", "Disk space"]
    assert "Docker Engine does not answer: permission denied" in failed["Docker version"]
    assert "Not checked" in failed["Disk space"]


# ── Environment variables ────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "name",
    [
        "COMPOSE_FILE", "ACME_EMAIL", "APP_BASE_URL", "CORS_ORIGINS", "JWT_SECRET", "POSTGRES_PASSWORD", "JOB_MODE",
        "KB_BUNDLE_SHA256",
    ],
)
def test_a_missing_variable_is_named(host: Host, failures, name):
    del host.env[name]
    failed = failures()
    assert list(failed) == ["Environment variables"]
    assert f"{name} is not set." in failed["Environment variables"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("COMPOSE_FILE", "docker-compose.prod.yml:docker-compose.yml"),  # the development Caddyfile would win
        ("ACME_EMAIL", "operations@example.org"),  # Let's Encrypt refuses it
        ("APP_BASE_URL", "http://harmonize.example.org"),
        ("APP_BASE_URL", "https://harmonize.example.org/"),  # email links would contain //
        ("CORS_ORIGINS", "https://harmonize.example.org,*"),
        ("CORS_ORIGINS", "https://other.example.org"),
        ("JOB_MODE", "inline"),
        ("KB_BUNDLE_SHA256", "dbdc9a27"),
    ],
)
def test_a_malformed_variable_is_shown(host: Host, failures, name, value):
    host.env[name] = value
    failed = failures()
    assert list(failed) == ["Environment variables"]
    assert f"{name}={value} is not valid." in failed["Environment variables"]


@pytest.mark.parametrize("value", ["https://harmonize.example.org", "1.2.3.4", "harmonize", "Harmonize.example.org"])
def test_a_domain_that_is_not_a_host_name_is_not_looked_up(host: Host, failures, value):
    host.env["DOMAIN"] = value
    failed = failures()
    assert list(failed) == ["Environment variables", "Domain"]
    assert f"DOMAIN={value} is not valid." in failed["Environment variables"]
    assert "APP_BASE_URL" not in failed["Environment variables"]
    assert "were not checked" in failed["Domain"]


@pytest.mark.parametrize("breaking", ["@", "/", "#", "%", " "])
def test_a_password_that_breaks_the_database_url_is_refused(host: Host, failures, breaking):
    host.env["POSTGRES_PASSWORD"] += f"{breaking}x"
    assert "POSTGRES_PASSWORD is not valid." in failures()["Environment variables"]


def test_a_short_signing_key_is_refused(host: Host, failures):
    host.env["JWT_SECRET"] = secrets.token_hex(16)[:31]
    assert "JWT_SECRET is not valid." in failures()["Environment variables"]


def test_an_entry_that_matches_no_email_domain_is_named(host: Host, failures):
    host.env["ALLOWED_EMAIL_DOMAINS"] = "example.org,https://lab.example.edu"
    assert "lists https://lab.example.edu, which is not" in failures()["Environment variables"]


def test_a_managed_database_replaces_the_bundled_one(host: Host, failures):
    host.env["EXTERNAL_DATABASE_URL"] = f"postgresql+asyncpg://mh:{secrets.token_hex(16)}@db.example.org:5432/mh?ssl=require"
    host.published.add(host.env["POSTGRES_PASSWORD"])  # the shipped one, which nothing uses now
    assert "Only one of EXTERNAL_DATABASE_URL" in failures()["Environment variables"]
    host.env["COMPOSE_FILE"] += ":docker-compose.external-db.yml"
    assert failures() == {}
    host.env["EXTERNAL_DATABASE_URL"] = host.env["EXTERNAL_DATABASE_URL"].replace("+asyncpg", "")
    assert "EXTERNAL_DATABASE_URL is not valid." in failures()["Environment variables"]
    del host.env["EXTERNAL_DATABASE_URL"]
    assert "Only one of EXTERNAL_DATABASE_URL" in failures()["Environment variables"]


def test_a_variable_the_shell_overrides_is_named(host: Host, failures, monkeypatch):
    host.env["LOG_LEVEL"] = "info"
    monkeypatch.setenv("LOG_LEVEL", "debug")  # no Compose file reads it, so .env wins
    assert failures() == {}
    monkeypatch.setenv("DOMAIN", "stale.example.org")
    assert "DOMAIN has another value in this shell" in failures()["Environment variables"]


def test_a_missing_env_file_fails_every_check_that_reads_it(host: Host, failures):
    (preflight.ROOT / ".env").unlink()
    failed = failures()
    assert "There is no .env" in failed.pop("Environment variables")
    assert list(failed) == ["Demonstrator values", "Domain", "Email sender", "Database and cache ports"]
    assert all("Not checked" in text for text in failed.values())


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_line_compose_cannot_read_is_reported_without_its_text(host: Host, failures, quote):
    text = secrets.token_hex(16)
    host.errors["env"] = (
        'time="2027-01-01T00:00:00Z" level=warning msg="The \\"x\\" variable is not set."\n'
        f"failed to read /srv/app/.env: line 3: unterminated quoted value {quote}{text}"
    )
    message = failures()["Environment variables"]
    assert "Docker Compose failed to read /srv/app/.env: line 3: unterminated quoted value." in message
    assert text not in message


def test_a_missing_compose_is_not_blamed_on_the_env_file(host: Host, failures):
    host.errors["env"] = "docker: unknown command: docker compose"
    message = failures()["Environment variables"]
    assert "Docker Compose does not run: docker: unknown command: docker compose" in message
    assert "docs.docker.com/engine/install" in message


def test_a_configuration_compose_refuses_fails_the_port_check(host: Host, failures):
    host.errors["compose"] = "stat /srv/app/docker-compose.extra.yml: no such file or directory"
    failed = failures()
    assert list(failed) == ["Database and cache ports"]
    assert "docker-compose.extra.yml: no such file" in failed["Database and cache ports"]


# ── Demonstrator values ──────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("ALLOWED_EMAIL_DOMAINS", "example.org,*", "ALLOWED_EMAIL_DOMAINS contains *"),
        ("ANONYMOUS_ACCESS_ENABLED", "True", "ANONYMOUS_ACCESS_ENABLED lets anyone use"),
        ("MAX_UPLOAD_ROWS", "0", "MAX_UPLOAD_ROWS=0 does not limit"),
    ],
)
def test_demonstrator_values_are_for_the_demo_profile_only(host: Host, failures, name, value, message):
    host.env[name] = value
    failed = failures()
    assert list(failed) == ["Demonstrator values"]
    assert message in failed["Demonstrator values"]
    host.env["DEPLOYMENT_PROFILE"] = "demo"
    assert failures() == {}


@pytest.mark.parametrize("profile", ["production", "demo"])
@pytest.mark.parametrize("name", ["JWT_SECRET", "POSTGRES_PASSWORD"])
def test_a_published_secret_is_refused_in_every_profile(host: Host, failures, name, profile):
    host.env["DEPLOYMENT_PROFILE"] = profile
    host.env[name] = f"{secrets.token_hex(16)}$x"  # Compose prints $ as $$; the search needs the real value
    host.published.add(host.env[name])
    failed = failures()
    assert list(failed) == ["Demonstrator values"]
    assert f"{name} is a value anyone can read" in failed["Demonstrator values"]


def test_an_unknown_profile_is_refused(host: Host, failures):
    host.env["DEPLOYMENT_PROFILE"] = "prod"
    assert "DEPLOYMENT_PROFILE=prod is not valid." in failures()["Demonstrator values"]


def test_a_repository_git_cannot_search_is_a_failure(host: Host, failures):
    host.errors["grep"] = "fatal: detected dubious ownership in repository at '/srv/app'"
    assert "git cannot search this repository" in failures()["Demonstrator values"]


# ── Domain ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("records", "message"),
    [
        (socket.gaierror(socket.EAI_NONAME, "unknown"), "has no A or AAAA record."),
        (socket.gaierror(socket.EAI_AGAIN, "try again"), "DNS did not answer for harmonize.example.org: try again."),
        ([OWN, OTHER], f"has the A record {OTHER}, but this host's public IPv4 address is {OWN}."),
        ([OWN, OTHER_V6], f"has the AAAA record {OTHER_V6}, but this host's public IPv6 address is unknown."),
        (["127.0.1.1"], "has the A record 127.0.1.1, which the internet cannot reach"),
    ],
)
def test_every_record_must_reach_this_host(host: Host, failures, records, message):
    host.records = records
    failed = failures()
    assert list(failed) == ["Domain"]
    assert message in failed["Domain"]


def test_an_address_on_an_interface_needs_no_lookup(host: Host, failures, monkeypatch):
    host.records = [OTHER]
    monkeypatch.setattr(preflight, "is_own", lambda address: str(address) == OTHER)
    monkeypatch.setattr(preflight, "public_address", None)
    assert failures() == {}


def test_a_load_balancer_is_checked_against_its_own_addresses(host: Host, failures):
    host.records = [OTHER, OTHER_V6]
    assert failures("--expect-address", OTHER, "--expect-address", OTHER_V6) == {}
    assert f"{OTHER_V6}, which --expect-address does not name" in failures("--expect-address", OTHER)["Domain"]


@pytest.mark.parametrize(
    ("answer", "address"), [("h=1.1.1.1\nip=2001:DB8:0::1\nloc=US", "2001:db8::1"), ("<html>Sign in</html>", "unknown")]
)
def test_the_public_address_is_read_from_the_answer(monkeypatch, answer, address):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return answer.encode()

    monkeypatch.setattr(preflight.urllib.request, "urlopen", lambda request, timeout: Response())
    preflight.public_address.cache_clear()
    assert preflight.public_address(6).startswith(address)
    preflight.public_address.cache_clear()


def test_own_addresses_are_recognized():
    assert preflight.is_own(ipaddress.ip_address("127.0.0.1"))
    assert not preflight.is_own(ipaddress.ip_address("192.0.2.1"))


# ── Email sender ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("status", "answer", "message", "fix"),
    [
        (401, {"message": "API key is invalid"}, "(HTTP 401): API key is invalid", "resend.com/api-keys"),
        (403, {"message": "The x domain is not verified."}, "(HTTP 403): The x domain is not verified.", "DNS records"),
        (403, "error code: 1010", "(HTTP 403): error code: 1010", "api-reference/errors"),
        (429, {"message": "You have exceeded your daily quota"}, "(HTTP 429): You have exceeded", "api-reference/errors"),
    ],
)
def test_the_reason_resend_refuses_decides_the_fix(host: Host, failures, status, answer, message, fix):
    host.resend = (status, answer if isinstance(answer, str) else json.dumps(answer))
    failed = failures()
    assert list(failed) == ["Email sender"]
    assert message in failed["Email sender"]
    assert fix in failed["Email sender"]


def test_an_unreachable_resend_is_a_failure(host: Host, failures, monkeypatch):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        monkeypatch.setattr(preflight, "RESEND_URL", f"http://127.0.0.1:{unused.getsockname()[1]}/")
        assert "Resend did not answer" in failures()["Email sender"]


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("RESEND_API_KEY", "", "RESEND_API_KEY is not set"),
        ("RESEND_API_KEY", "placeholder", "RESEND_API_KEY is not a Resend key"),
        ("EMAIL_FROM", "MetaHarmonizer <onboarding@resend.dev>", "reaches only the owner of the Resend account"),
        ("EMAIL_FROM", "MetaHarmonizer", "EMAIL_FROM=MetaHarmonizer is not an address."),
    ],
)
def test_email_settings_that_cannot_work_are_named_without_sending(host: Host, failures, name, value, message):
    host.env[name] = value
    failed = failures()
    assert list(failed) == ["Email sender"]
    assert message in failed["Email sender"]
    assert host.emails == []


def test_deploying_without_email_has_to_be_said(host: Host, failures):
    del host.env["RESEND_API_KEY"]
    assert list(failures()) == ["Email sender"]
    assert failures("--no-email") == {}


# ── Disk space ───────────────────────────────────────────────────────────────
def test_too_little_space_is_reported_once_per_filesystem(host: Host, failures, monkeypatch):
    host.info["DriverStatus"] = CONTAINERD_STORE
    moved = preflight.ROOT / "containerd"
    preflight.CONTAINERD_CONFIG.write_text(f'#root = "/var/lib/containerd"\nroot = "{moved.as_posix()}"\n')
    assert list(preflight.docker_directories(host.info)) == [str(preflight.ROOT)]  # Docker runs its own containerd
    moved.mkdir()
    assert list(preflight.docker_directories(host.info)) == [str(preflight.ROOT), moved.as_posix()]
    monkeypatch.setattr(preflight.shutil, "disk_usage", lambda path: SimpleNamespace(free=34.9e9))
    failed = failures()
    assert list(failed) == ["Disk space"]
    assert failed["Disk space"].count("34.9 GB of free disk space. 35 GB are needed.") == 1


def test_a_data_directory_that_is_not_here_is_a_failure(host: Host, failures):
    host.info["DockerRootDir"] = str(preflight.ROOT / "elsewhere")
    assert "Cannot read the free space of" in failures()["Disk space"]


# ── Database and cache ports ─────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("service", "settings", "safe"),
    [
        ("postgres", {"ports": [{"target": 5432, "published": "5432"}]}, False),
        ("redis", {"ports": [{"target": 6379}]}, False),  # a random host port
        ("redis", {"ports": [{"target": 6379, "host_ip": "10.0.0.5"}]}, False),
        ("replica", {"ports": [{"target": 5432, "host_ip": "::"}]}, False),
        ("postgres", {"network_mode": "host"}, False),
        ("postgres", {"ports": [{"target": 5432, "host_ip": "127.0.0.1"}, {"target": 5432, "host_ip": "::1"}]}, True),
        ("api", {"ports": [{"target": 8000}]}, True),
    ],
)
def test_databases_are_published_on_loopback_only(host: Host, failures, service, settings, safe):
    host.services[service] = settings
    failed = failures()
    assert list(failed) == ([] if safe else ["Database and cache ports"])
    assert safe or service in failed["Database and cache ports"]
