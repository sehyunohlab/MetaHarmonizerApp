"""Verify that every launch ontology resolves from a complete offline KB."""

from __future__ import annotations

import logging
import os

from app.engine_adapter.kb_assets import (
    REQUIRED_ONTOLOGY_TUPLES,
    installed_kb_issues,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

PROBE_VALUES = {
    ("disease", "ncit"): "glioblastma",
    ("bodysite", "uberon"): "splen",
    ("treatment", "ncit"): "pembrolizumabb",
}


def verify_field_corpora() -> list[str]:
    """When per-field corpora are present (``corpus/fields/units.json``), verify
    that every non-empty unit declared in the manifest has its CSV and FAISS
    indexes intact."""
    from app.engine_adapter import _field_corpora, _schema_registry

    manifest_path = _field_corpora.units_dir() / _field_corpora.MANIFEST
    if not manifest_path.is_file():
        return []

    manifest = _field_corpora.read_manifest()
    units_meta = manifest.get("units")
    if not isinstance(units_meta, dict) or not units_meta:
        return [f"invalid or empty field-corpora manifest: {manifest_path}"]

    keys = sorted(
        key
        for key, schema in _schema_registry._discover().items()
        if schema.get("dictionary_path")
    )
    units_by_key = {
        unit.key: unit
        for unit in _field_corpora.schema_units(keys)
        if unit.official is None
    }
    issues: list[str] = []
    verified = 0
    for key, entry in sorted(units_meta.items()):
        if not isinstance(entry, dict) or not entry.get("rows"):
            continue
        unit = units_by_key.get(key)
        if unit is None:
            continue
        if not _field_corpora.installed(unit):
            issues.append(f"missing or corrupt field corpus unit: {key}")
        else:
            verified += 1
    if not issues:
        print(f"[kb-probe] field corpora: {verified} non-empty unit(s) verified")
    return issues


def main() -> int:
    # Both deploy tools run this in the new release's api container before they
    # switch to it. Load the settings as well, so a value that release refuses
    # fails here rather than in its migration. DATABASE_URL is set only there:
    # kb-import and CI run the probe without the API's settings.
    if os.getenv("DATABASE_URL"):
        import app.core.settings  # noqa: F401

    issues = installed_kb_issues()
    if issues:
        for issue in issues:
            print(f"[kb-probe] ERROR: {issue}")
        return 1

    from metaharmonizer import OntoMapEngine

    for category, source in REQUIRED_ONTOLOGY_TUPLES:
        engine = OntoMapEngine(
            corpus_category=category,
            query_ls=[PROBE_VALUES[(category, source)]],
            ontology_source=source,
            s2_method="sap-bert",
            s2_strategy="st",
        )
        corpus = engine._resolve_corpus_df()
        if corpus is None or corpus.empty:
            print(f"[kb-probe] ERROR: empty corpus for {category}/{source}")
            return 1
        result = engine.run()
        if result is None or result.empty:
            print(f"[kb-probe] ERROR: no mapping result for {category}/{source}")
            return 1
        print(
            f"[kb-probe] {category}/{source}: "
            f"{len(corpus)} corpus rows, index query passed"
        )

    field_issues = verify_field_corpora()
    if field_issues:
        for issue in field_issues:
            print(f"[kb-probe] ERROR: {issue}")
        return 1

    print("[kb-probe] complete offline KB verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
