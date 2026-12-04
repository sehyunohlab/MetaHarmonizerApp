"""Unit tests for scripts.sync_schema_registry and ontology term/ID export consistency."""

from __future__ import annotations

from app.services import exporter
from scripts import sync_schema_registry as sync_mod


def test_merge_omicsmlrepo_allowed_values_preserves_upstream_enums_and_supplements_dynamic():
    upstream = {
        "age_group": ["Newborn", "Infant", "Child", "Adolescent", "Adult", "Elderly"],
        "sex": ["Female", "Male"],
    }
    engine_cbio = {
        "age_group": ["Newborn", "Children 2-11 Years Old"],
        "ancestry": ["Asian Ancestry", "European Ancestry"],
        "obsolete_field": ["foo"],
    }
    merged = sync_mod.merge_omicsmlrepo_allowed_values(
        upstream,
        ["age_group", "sex", "ancestry"],
        engine_cbio,
    )
    # Upstream static enum wins verbatim (stale engine value not re-injected).
    assert merged["age_group"] == upstream["age_group"]
    assert merged["sex"] == ["Female", "Male"]
    # Dynamic-enum field present in target_attrs is supplemented from engine values.
    assert merged["ancestry"] == ["Asian Ancestry", "European Ancestry"]
    # Fields not in target_attrs are excluded.
    assert "obsolete_field" not in merged


def test_parse_meta_yaml_extracts_version_and_date():
    yaml_text = """
# comment
schema: omicsmlrepo_cbio
version: "0.5.0"
date: "2026-12-01"
"""
    assert sync_mod._parse_meta_yaml(yaml_text) == {
        "schema": "omicsmlrepo_cbio",
        "version": "0.5.0",
        "date": "2026-12-01",
    }


def test_resolved_ontology_term_and_id_handles_curator_overrides_and_blocks_unknown():
    # Curator overrides term to a new label without supplying an ID:
    # must NOT silently attach the old engine ID.
    term, oid = exporter.resolved_ontology_term_and_id(
        {
            "ontology_term": "Lung",
            "ontology_id": "UBERON:0002048",
            "curator_term": "Custom Organoid",
            "curator_id": None,
        }
    )
    assert term == "Custom Organoid"
    assert oid == ""

    # Curator supplies curator_id even if curator_term was omitted: must honor it.
    term2, oid2 = exporter.resolved_ontology_term_and_id(
        {
            "ontology_term": "Lung",
            "ontology_id": "NCIT:C12468",
            "curator_term": None,
            "curator_id": "UBERON:0002048",
        }
    )
    assert term2 == "Lung"
    assert oid2 == "UBERON:0002048"

    # Fake placeholder NCIT:unknown is stripped consistently.
    term3, oid3 = exporter.resolved_ontology_term_and_id(
        {
            "ontology_term": "Brazil",
            "ontology_id": "NCIT:unknown",
        }
    )
    assert term3 == "Brazil"
    assert oid3 == ""
    assert exporter._normalize_curie("NCIT:unknown") is None
