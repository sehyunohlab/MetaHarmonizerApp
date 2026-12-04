"""Synchronize target-schema artifacts from ``shbrief/MetaHarmonizerSchemaRegistry``.

MetaHarmonizerApp ships local snapshots of the lab's curated target schemas
under ``backend/data/schema/registry/<schema>/`` so runtime harmonization works
100% offline. Previously those copies drifted months behind upstream. This
script pulls the authoritative schema tables, target attributes, Haiku alias
dictionaries, LinkML models, and allowed-value vocabularies from
``shbrief/MetaHarmonizerSchemaRegistry`` and pins the exact upstream commit in
``backend/data/schema/registry/REGISTRY_REF.json``.

For ``omicsmlrepo_cbio``, upstream's ``*_allowed_values.json`` lists only static
enum fields; dynamic-enum fields present in ``*_target_attrs.csv`` are
supplemented from the vendored engine's ``cbio_target_attrs_allowed_values.json``
so Stage-2 ``ValueDictMatcher`` preserves value coverage without overriding any
field explicitly defined by upstream.

Usage (from ``backend/``)::

    python -m scripts.sync_schema_registry            # sync to upstream main
    python -m scripts.sync_schema_registry --check    # exit 1 if upstream moved
    python -m scripts.sync_schema_registry --ref <sha>
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
REGISTRY_ROOT = BACKEND / "data" / "schema" / "registry"
REF_FILE = REGISTRY_ROOT / "REGISTRY_REF.json"
DEFAULT_REPO = "shbrief/MetaHarmonizerSchemaRegistry"
ENGINE_CBIO_VALUES = "metaharmonizer/_bundled_data/schema/cbio_target_attrs_allowed_values.json"

# (directory_name, artifact_prefix)
MANAGED_SCHEMAS: tuple[tuple[str, str], ...] = (
    ("omicsmlrepo_cbio", "omicsmlprepo_cbio"),
    ("cbioportal", "cbioportal"),
    ("curatedmetagenomicdata", "cmd"),
    ("gdc", "gdc"),
)

# Files copied verbatim when present in upstream schema/<dir>/
_OPTIONAL_FILES = (
    "meta.yaml",
    "{prefix}_schema.csv",
    "{prefix}_target_attrs_alias_haiku.meta.json",
    "{prefix}.linkml.yaml",
)
_REQUIRED_FILES = (
    "{prefix}_target_attrs.csv",
    "{prefix}_target_attrs_alias_haiku.csv",
    "{prefix}_target_attrs_allowed_values.json",
)


def _github_get(repo: str, path: str, *, raw: bool = False) -> bytes:
    url = f"https://api.github.com/repos/{repo}" + (f"/{path}" if path else "")
    req = urllib.request.Request(url)
    req.add_header(
        "Accept",
        "application/vnd.github.raw" if raw else "application/vnd.github+json",
    )
    req.add_header("User-Agent", "MetaHarmonizerApp-schema-sync/1.0")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def _parse_meta_yaml(text: str) -> dict[str, str]:
    """Extract top-level scalar metadata (schema, version, date) from meta.yaml."""
    out: dict[str, str] = {}
    for key in ("schema", "version", "date"):
        m = re.search(rf'^{key}:\s*"?([^"\r\n#]+?)"?\s*(?:#.*)?$', text, re.MULTILINE)
        if m:
            out[key] = m.group(1).strip()
    return out


def _engine_cbio_allowed_values() -> dict[str, list[str]]:
    wheels = sorted((BACKEND / "vendor").glob("metaharmonizer-*.whl"))
    if not wheels:
        return {}
    with zipfile.ZipFile(wheels[-1]) as zf:
        try:
            return json.loads(zf.read(ENGINE_CBIO_VALUES).decode("utf-8"))
        except KeyError:
            return {}


def merge_omicsmlrepo_allowed_values(
    upstream_values: dict[str, list[str]],
    target_fields: list[str],
    engine_values: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Keep every upstream-defined static enum verbatim, and supplement
    dynamic-enum fields present in ``target_fields`` from ``engine_values`` so
    Stage-2 ValueDictMatcher retains local cell-value coverage."""
    allowed_set = set(target_fields)
    merged: dict[str, list[str]] = {}
    for field in sorted(allowed_set):
        if field in upstream_values:
            merged[field] = list(upstream_values[field])
        elif field in engine_values and engine_values[field]:
            merged[field] = list(engine_values[field])
    # Preserve any upstream field even if casing/ordering differs.
    for field, vals in upstream_values.items():
        if field not in merged:
            merged[field] = list(vals)
    return dict(sorted(merged.items()))


def _target_fields_from_csv(csv_bytes: bytes) -> list[str]:
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    return [
        (row.get("field_name") or "").strip()
        for row in reader
        if (row.get("field_name") or "").strip()
    ]


def _resolve_upstream_commit(repo: str, ref: str | None) -> tuple[str, str]:
    target_ref = ref or json.loads(_github_get(repo, ""))["default_branch"]
    commit = json.loads(_github_get(repo, f"commits/{target_ref}"))
    sha = str(commit["sha"])
    committed_at = str(commit["commit"]["committer"]["date"])
    return sha, committed_at


def _read_current_ref() -> dict[str, Any]:
    if not REF_FILE.is_file():
        return {}
    try:
        return json.loads(REF_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sync_schemas(
    *,
    repo: str = DEFAULT_REPO,
    ref: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    sha, committed_at = _resolve_upstream_commit(repo, ref)
    engine_cbio = _engine_cbio_allowed_values()
    summary: dict[str, Any] = {
        "repo": repo,
        "commit": sha,
        "committed_at": committed_at,
        "schemas": {},
        "changed_files": [],
    }

    for folder, prefix in MANAGED_SCHEMAS:
        dest_dir = REGISTRY_ROOT / folder
        dest_dir.mkdir(parents=True, exist_ok=True)
        listing = json.loads(
            _github_get(repo, f"contents/schema/{folder}?ref={sha}")
        )
        available = {item["name"] for item in listing if item.get("type") == "file"}

        wanted: list[str] = []
        for pattern in _REQUIRED_FILES:
            name = pattern.format(prefix=prefix)
            if name not in available:
                raise RuntimeError(
                    f"Required file schema/{folder}/{name} missing in {repo}@{sha[:8]}"
                )
            wanted.append(name)
        for pattern in _OPTIONAL_FILES:
            name = pattern.format(prefix=prefix)
            if name in available:
                wanted.append(name)

        downloaded: dict[str, bytes] = {}
        for name in wanted:
            downloaded[name] = _github_get(
                repo, f"contents/schema/{folder}/{name}?ref={sha}", raw=True
            )

        target_csv_name = f"{prefix}_target_attrs.csv"
        target_fields = _target_fields_from_csv(downloaded[target_csv_name])

        if folder == "omicsmlrepo_cbio":
            av_name = f"{prefix}_target_attrs_allowed_values.json"
            upstream_av = json.loads(downloaded[av_name].decode("utf-8"))
            merged_av = merge_omicsmlrepo_allowed_values(
                upstream_av, target_fields, engine_cbio
            )
            downloaded[av_name] = (
                json.dumps(merged_av, indent=2, ensure_ascii=False) + "\n"
            ).encode("utf-8")

        meta_info = (
            _parse_meta_yaml(downloaded["meta.yaml"].decode("utf-8"))
            if "meta.yaml" in downloaded
            else {}
        )
        summary["schemas"][folder] = {
            "prefix": prefix,
            "version": meta_info.get("version", ""),
            "date": meta_info.get("date", ""),
            "fields": len(target_fields),
        }

        for name, content in downloaded.items():
            dest = dest_dir / name
            old = dest.read_bytes() if dest.is_file() else None
            if old != content:
                summary["changed_files"].append(str(dest.relative_to(BACKEND)))
                if not dry_run:
                    dest.write_bytes(content)

        # Clean up legacy OmicsMLRepoData-only meta file once superseded by REGISTRY_REF.json
        legacy_meta = dest_dir / f"{prefix}_dictionary.meta.json"
        if folder == "omicsmlrepo_cbio" and legacy_meta.is_file():
            summary["changed_files"].append(str(legacy_meta.relative_to(BACKEND)))
            if not dry_run:
                legacy_meta.unlink()

    ref_payload = {
        "repo": repo,
        "commit": sha,
        "committed_at": committed_at,
        "schemas": summary["schemas"],
    }
    ref_bytes = (json.dumps(ref_payload, indent=2, sort_keys=False) + "\n").encode("utf-8")
    old_ref = REF_FILE.read_bytes() if REF_FILE.is_file() else None
    if old_ref != ref_bytes:
        summary["changed_files"].append(str(REF_FILE.relative_to(BACKEND)))
        if not dry_run:
            REF_FILE.write_bytes(ref_bytes)

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=DEFAULT_REPO, help="Upstream GitHub repo")
    parser.add_argument("--ref", help="Upstream branch, tag, or commit SHA")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether upstream has a newer commit than REGISTRY_REF.json (exit 1 if outdated)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report files that would change without writing to disk",
    )
    args = parser.parse_args(argv)

    if args.check:
        sha, committed_at = _resolve_upstream_commit(args.repo, args.ref)
        current = _read_current_ref().get("commit", "")
        if current == sha:
            print(f"Up to date with {args.repo}@{sha[:12]} ({committed_at})")
            return 0
        print(
            f"Update available: local={current[:12] or 'unpinned'} -> "
            f"upstream={sha[:12]} ({committed_at})"
        )
        return 1

    result = sync_schemas(repo=args.repo, ref=args.ref, dry_run=args.dry_run)
    print(
        f"Synced {len(result['schemas'])} schemas from "
        f"{result['repo']}@{result['commit'][:12]} ({result['committed_at']})"
    )
    for folder, meta in result["schemas"].items():
        ver = f" v{meta['version']}" if meta.get("version") else ""
        print(f"  - {folder}{ver}: {meta['fields']} fields")
    print(f"Changed files: {len(result['changed_files'])}")
    for rel in result["changed_files"]:
        print(f"  * {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
