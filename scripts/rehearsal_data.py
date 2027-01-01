#!/usr/bin/env python3
"""Data for an upgrade rehearsal (.github/workflows/upgrade-rehearsal.yml).

    create   work on an installation like curators do, through its API: upload
             studies made from the public sample metadata, review and export them
    submit   upload three studies per curator and leave them to the worker
    finish   wait until the worker is done with the studies of `submit`
    exports  write the SHA-256 of every study's exports to a file
    stored   write every database row and the SHA-256 of every stored file to a file
    sql      run one statement on the installation's database server
    compare  fail if a later snapshot lost or changed anything of an earlier one

Run it in the installation's folder; `exports` and `stored` reach the database
and the files through the API container. Exporting a study touches its database
row, so take `exports` before `stored` ahead of a change, and after it behind one.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[1] / "metadata_samples"
EXPORTS = ("harmonized", "cbioportal", "labeled", "sssom")
# The accounts of scripts.production_audit, which every deployment runs.
AUDIT_DOMAIN = "@deploy-check.example.com"
# What a running installation updates in rows that already exist.
MAY_CHANGE = {
    "engine_proposals": {"use_count", "last_used_at", "updated_at"},
    "ontology_snapshots": {"is_current", "updated_at"},
    "sessions": {"last_seen", "revoked_at"},
}


class Client:
    """One signed-in account."""

    def __init__(self, url: str, account: dict[str, str]) -> None:
        self.url, self.account, self.token = url.rstrip("/"), account, ""

    def sign_in(self) -> None:
        credentials = {key: self.account[key] for key in ("email", "password")}
        self.token = self._send("POST", "/auth/login", json.dumps(credentials).encode(), "application/json")["access_token"]

    def call(self, method: str, path: str, body: object = None, *, form: dict | None = None, file: tuple[str, bytes] | None = None):
        data, content_type = (None if body is None else json.dumps(body).encode()), "application/json"
        if form is not None or file is not None:
            data, content_type = _multipart(form or {}, file)
        try:
            return self._send(method, path, data, content_type)
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise RuntimeError(f"{method} {path}: HTTP {exc.code} {exc.read(500).decode(errors='replace')}") from exc
        self.sign_in()  # first call, or the access token expired
        return self._send(method, path, data, content_type)

    def _send(self, method: str, path: str, data: bytes | None, content_type: str):
        request = urllib.request.Request(f"{self.url}/api/v1{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", content_type)
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310
            payload = response.read()
            if response.headers.get_content_type() == "application/json":
                return json.loads(payload)
            return payload


def _multipart(form: dict, file: tuple[str, bytes] | None) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in form.items()]
    if file is not None:
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file[0]}"\r\nContent-Type: text/csv\r\n\r\n'
        parts += [head.encode(), file[1], b"\r\n"]
    return b"".join([*parts, f"--{boundary}--\r\n".encode()]), f"multipart/form-data; boundary={boundary}"


def sample_studies(count: int, offset: int) -> list[tuple[str, bytes]]:
    """``count`` uploads from the real studies in the public sample metadata.
    They have 17 to 30 columns; every fourth repeats its columns as later
    visits, up to 100, like a longitudinal table."""
    studies: dict[str, list[dict[str, str]]] = defaultdict(list)
    for name in ("curated_meta.csv", "new_meta.csv"):
        with open(SAMPLES / name, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                studies[row["study_name"]].append(row)
    names = sorted(studies)
    uploads = []
    for index in range(offset, offset + count):
        name, pass_ = names[index % len(names)], index // len(names)
        rows = studies[name][pass_ % 3 :: pass_ + 1]
        columns = [c for c in rows[0] if any(r[c] not in ("", "NA") for r in rows)]
        header = list(columns)
        for visit in range(2, 2 + index % 4 // 3 * (index % 3 + 2)):
            header += [f"{c}_visit{visit}" for c in columns]
        header = header[:100]
        text = io.StringIO()
        writer = csv.writer(text)
        writer.writerow(header)
        for row in rows:
            writer.writerow([row[re.sub(r"_visit\d$", "", c)] for c in header])
        uploads.append((f"{name}-{index:04d}.csv", text.getvalue().encode()))
    return uploads


def wait_for_review(client: Client, study: str) -> None:
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        status = client.call("GET", f"/studies/{study}")["status"]
        if status == "review":
            return
        if status not in ("pending", "queued", "processing"):
            raise RuntimeError(f"{study} ended in status {status}")
        time.sleep(2)
    raise RuntimeError(f"{study} was not ready for review in time")


def review(client: Client, study: str, index: int) -> None:
    """Accept, reject and correct some of what the engine proposed."""
    mappings = client.call("GET", f"/mappings/{study}")
    fields = sorted({m["matched_field"] for m in mappings if m["matched_field"]})
    pick = [m["id"] for m in mappings][index % 3 :: 3]
    if len(pick) >= 4 and fields:
        client.call("POST", f"/mappings/{pick[0]}/accept")
        client.call("POST", f"/mappings/{pick[1]}/reject")
        client.call("POST", f"/mappings/{pick[2]}/edit", {"new_field": fields[index % len(fields)], "note": "corrected"})
        client.call("POST", "/mappings/batch", {"mapping_ids": pick[3:], "action": "accepted"})
    terms = [t for t in client.call("GET", f"/ontology/mappings/{study}") if t["ontology_term"] and t["ontology_id"]]
    if len(terms) >= 3:
        client.call("POST", f"/ontology/mappings/{terms[0]['id']}/accept")
        client.call("POST", f"/ontology/mappings/{terms[1]['id']}/reject")
        correct = {"new_term": terms[0]["ontology_term"], "new_id": terms[0]["ontology_id"], "note": "corrected"}
        client.call("PATCH", f"/ontology/mappings/{terms[2]['id']}", correct)
    if index % 3 == 0:
        client.call("POST", f"/studies/{study}/complete")


def create(args: argparse.Namespace) -> None:
    accounts = json.loads(args.accounts.read_text())
    admin = Client(args.url, accounts[0])
    curators = [Client(args.url, account) for account in accounts[1:]]
    uploads = list(enumerate(sample_studies(args.studies, args.offset), args.offset))

    def work(number: int) -> None:
        for index, upload in uploads[number :: len(curators)]:
            study = curators[number].call("POST", "/harmonize", form={"mode": "both"}, file=upload)["study_id"]
            wait_for_review(curators[number], study)
            review(curators[number], study, index)
            print(f"{study}: {upload[1].count(b',', 0, upload[1].index(b'\n')) + 1} columns", flush=True)

    with ThreadPoolExecutor(len(curators)) as pool:
        list(pool.map(work, range(len(curators))))

    # What an administrator adds: an alias, a schema version and shared decisions.
    label = f"rehearsal-{args.offset}"
    admin.call("POST", "/admin/schema-aliases/entry", {"source": f"{label} tissue", "field_name": "body_site"})
    version = f"/admin/schema-versions?label={label}&target_schema=omicsmlprepo_cbio"
    admin.call("POST", version, file=("version.csv", b"field_name\nbody_site\n"))
    for candidate in admin.call("GET", "/admin/learned-decisions/candidates")["candidates"][:5]:
        keys = ("kind", "source_key", "decision", "target_schema", "target_field", "target_term", "target_id")
        admin.call("POST", "/admin/learned-decisions/promote", {k: candidate[k] for k in keys if candidate.get(k) is not None})
    admin.call("POST", "/tokens", {"scope": "read"})


def submit(args: argparse.Namespace) -> None:
    accounts = json.loads(args.accounts.read_text())[1:]
    studies = {}
    for index, upload in enumerate(sample_studies(3 * len(accounts), args.offset)):
        account = accounts[index % len(accounts)]
        answer = Client(args.url, account).call("POST", "/harmonize", form={"mode": "both"}, file=upload)
        studies[answer["study_id"]] = account["email"]
    args.studies.write_text(json.dumps(studies))


def finish(args: argparse.Namespace) -> None:
    accounts = {account["email"]: account for account in json.loads(args.accounts.read_text())}
    studies = json.loads(args.studies.read_text())
    for study, email in studies.items():
        wait_for_review(Client(args.url, accounts[email]), study)
    worker = _run("docker", "compose", "ps", "-q", "worker").strip()
    start = _run("docker", "inspect", "--format", "{{.State.StartedAt}}", worker).strip()
    left, again, seconds = query(
        f"SELECT count(*), count(*) FILTER (WHERE attempt > 1), extract(epoch FROM max(finished_at) - '{start}')::int "
        f"FROM job_runs WHERE finished_at > '{start}' AND study_id IN ({', '.join(repr(study) for study in studies)})"
    )[0]
    if left == "0":
        raise RuntimeError("Every study was done before the services stopped, so this showed nothing")
    print(
        f"Of {len(studies)} studies submitted right before, {left} were waiting or running when the services stopped. "
        f"All of them were done {seconds} seconds after the worker was back, {again} in a second attempt."
    )


def exports(args: argparse.Namespace) -> None:
    admin = Client(args.url, json.loads(args.accounts.read_text())[0])
    found = {}
    for (study,) in query("SELECT id FROM studies WHERE status IN ('review', 'completed') ORDER BY id"):
        for kind in EXPORTS:
            content = admin.call("GET", f"/export/{study}/{kind}")
            # SSSOM names the day of the export.
            content = re.sub(rb"(?m)^#mapping_date: .*$", b"", content)
            found[f"{study} {kind}"] = hashlib.sha256(content).hexdigest()
    args.out.write_text(json.dumps({"exports": found}))
    print(f"{len(found)} exports of {len(found) // len(EXPORTS)} studies")


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def query(sql: str, database: str | None = None) -> list[list[str]]:
    """Run SQL with the API's own connection, whichever server it points to."""
    other = f"s|/[^/]*$|/{database}|" if database else ""
    shell = f"""psql "$(echo "$DATABASE_URL" | sed 's/+asyncpg//;{other}')" -v ON_ERROR_STOP=1 --csv -t"""
    command = ["docker", "compose", "exec", "-T", "api", "sh", "-c", shell]
    csv.field_size_limit(sys.maxsize)
    output = subprocess.run(command, input=sql, capture_output=True, text=True, check=False)
    if output.returncode:
        raise RuntimeError(output.stderr)
    return list(csv.reader(io.StringIO(output.stdout)))


def stored(args: argparse.Namespace) -> None:
    tables = {}
    keys = defaultdict(list)
    for table, column in query(
        "SELECT c.relname, a.attname FROM pg_class c JOIN pg_index i ON i.indrelid = c.oid AND i.indisprimary "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY (i.indkey) "
        "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' ORDER BY 1, a.attnum",
        args.database,
    ):
        keys[table].append(column)
    for table, key in keys.items():
        if table == "alembic_version":  # changes with every migration, by design
            continue
        rows = [json.loads(row) for (row,) in query(f'SELECT row_to_json(t) FROM "{table}" t', args.database)]
        tables[table] = {json.dumps([row[c] for c in key]): row for row in rows}
    found = {"tables": tables}
    if not args.database:
        listing = _run(
            "docker", "compose", "exec", "-T", "api", "sh", "-c",
            "cd /app/data && find uploads schema/versions schema/aliases -type f ! -name .initialized -exec sha256sum {} +",
        )
        found["files"] = {line[66:]: line[:64] for line in listing.splitlines()}
    args.out.write_text(json.dumps(found))
    print(f"{sum(map(len, tables.values()))} rows in {len(tables)} tables, {len(found.get('files', {}))} files")


def _digest(items: dict) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[:16]


def compare(args: argparse.Namespace) -> int:
    before, after = (json.loads(path.read_text()) for path in (args.before, args.after))
    known = {table: set(columns.split(",")) for table, _, columns in (item.partition(":") for item in args.known)}
    notes = []
    lines = ["| What | Before | After | Missing | Changed | Added | SHA-256 before | SHA-256 after |", "|---|--:|--:|--:|--:|--:|---|---|"]
    problems = []
    groups = [(f"table {name}", rows, after.get("tables", {}).get(name, {})) for name, rows in sorted(before.get("tables", {}).items())]
    groups += [(kind, before[kind], after[kind]) for kind in ("files", "exports") if kind in before and kind in after]
    for name, old, new in groups:
        if name == "table users":
            old, new = ({k: r for k, r in rows.items() if not r["email"].endswith(AUDIT_DOMAIN)} for rows in (old, new))
        if name.startswith("table "):
            # A migration may add or drop columns: compare those both versions have.
            common = set.intersection(*(set(r) for r in [*old.values(), *new.values()])) if old and new else set()
            common -= MAY_CHANGE.get(name.removeprefix("table "), set())
            old, new = ({k: {c: r[c] for c in common} for k, r in rows.items()} for rows in (old, new))
        missing = sorted(old.keys() - new.keys())
        changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
        kept = {k: new[k] for k in old.keys() & new.keys()}
        lines.append(
            f"| {name} | {len(old)} | {len(new)} | {len(missing)} | {len(changed)} | {len(new.keys() - old.keys())} "
            f"| `{_digest(old)}` | `{_digest(kept)}` |"
        )
        problems += [f"{name}: {key} is missing" for key in missing[:5]]
        unexpected = []
        for key in changed:
            what = {c for c in old[key] if old[key][c] != new[key][c]} if isinstance(old[key], dict) else {"content"}
            if not what <= known.get(name.removeprefix("table "), set()):
                unexpected.append(f"{name}: {key} changed in {', '.join(sorted(what))}")
        problems += unexpected[:5]
        if len(changed) > len(unexpected):
            expected = ", ".join(sorted(known[name.removeprefix("table ")]))
            notes.append(f"{name}: {len(changed) - len(unexpected)} rows changed only in {expected}, as expected")
        if name == "files":
            notes += [f"added file: {path}" for path in sorted(new.keys() - old.keys())]
    print("\n".join(lines))
    print()
    print("\n".join(f"- {line}" for line in [*problems, *notes]))
    if not problems:
        print("\nNothing is missing and nothing else changed." if notes else "Nothing is missing and nothing changed.")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    for name, run in (("create", create), ("submit", submit), ("finish", finish), ("exports", exports)):
        command = commands.add_parser(name)
        command.add_argument("--url", required=True)
        command.add_argument("--accounts", type=Path, required=True, help="JSON list of email/password, the administrator first")
        command.set_defaults(run=run)
        if name == "create":
            command.add_argument("--studies", type=int, required=True)
        if name in ("create", "submit"):
            command.add_argument("--offset", type=int, default=0, help="number of the first study")
        if name in ("submit", "finish"):
            command.add_argument("studies", type=Path, help="the file with the submitted studies")
        if name == "exports":
            command.add_argument("out", type=Path)
    command = commands.add_parser("stored")
    command.add_argument("--database", help="another database on the same server, without the files")
    command.add_argument("out", type=Path)
    command.set_defaults(run=stored)
    command = commands.add_parser("sql", help="run one statement")
    command.add_argument("--database")
    command.add_argument("statement")
    command.set_defaults(run=lambda args: print("\n".join(map(",".join, query(args.statement, args.database)))))
    command = commands.add_parser("compare")
    command.add_argument("before", type=Path)
    command.add_argument("after", type=Path)
    command.add_argument("--known", action="append", default=[], metavar="TABLE:COLUMN,...", help="columns that may differ")
    command.set_defaults(run=compare)
    args = parser.parse_args()
    return args.run(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
