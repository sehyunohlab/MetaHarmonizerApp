"""Unit tests for labeled-export provenance (Deliverable 4) and SSSOM TSV export (Deliverable 7)."""

from __future__ import annotations

import asyncio
import csv
import io
import types

import pandas as pd

from app.services import exporter


def _patch_export_repos(
    monkeypatch,
    *,
    study: dict,
    mappings: list[dict],
    ontology: list[dict],
    snapshot=None,
    schema_version=None,
):
    async def _get_study(db, study_id):
        return study

    async def _get_mappings(db, study_id):
        return mappings

    async def _get_ontology(db, study_id):
        return ontology

    async def _get_snapshot(db, snap_id):
        return snapshot

    async def _get_schema_ver(db, ver_id):
        return schema_version

    monkeypatch.setattr(exporter.studies_repo, "get_study", _get_study)
    monkeypatch.setattr(exporter.mappings_repo, "get_mappings", _get_mappings)
    monkeypatch.setattr(exporter.ontology_repo, "get_ontology_mappings", _get_ontology)
    monkeypatch.setattr(exporter.ontology_snapshots_repo, "get_by_id", _get_snapshot)
    monkeypatch.setattr(exporter.schema_versions_repo, "get_by_id", _get_schema_ver)


def test_labeled_export_records_decision_source_ontology_version_curator_id_and_human_filter(
    monkeypatch,
):
    raw_df = pd.DataFrame(
        {
            "gender": ["male", "female"],
            "dx": ["glioblastoma", "melanoma"],
            "site": ["stool", "lung"],
        }
    )
    mappings = [
        {
            "raw_column": "gender",
            "matched_field": "sex",
            "curator_field": None,
            "status": "accepted",
            "decision_source": "engine_auto",
            "confidence_score": 0.99,
            "stage": "stage1",
            "method": "std_exact",
        },
        {
            "raw_column": "dx",
            "matched_field": "disease",
            "curator_field": "cancer_type",
            "status": "accepted",
            "decision_source": "human",
            "confidence_score": 0.72,
            "stage": "stage3",
            "method": "semantic",
        },
        {
            "raw_column": "site",
            "matched_field": "body_site",
            "curator_field": "body_site",
            "status": "accepted",
            "decision_source": "personal_rule",
            "confidence_score": 0.65,
            "stage": "stage2",
            "method": "value_dict",
        },
    ]
    ontology = [
        {
            "field_name": "body_site",
            "raw_value": "stool",
            "ontology_term": "Feces",
            "ontology_id": "NCIT:WRONG",
            "curator_term": "feces",
            "curator_id": "UBERON:0001988",
            "status": "accepted",
            "decision_source": "human",
            "confidence_score": 1.0,
        },
        {
            "field_name": "body_site",
            "raw_value": "lung",
            "ontology_term": "Lung",
            "ontology_id": "UBERON:0002048",
            "curator_term": None,
            "curator_id": None,
            "status": "accepted",
            "decision_source": "shared_rule",
            "confidence_score": 0.96,
        },
    ]
    snapshot = types.SimpleNamespace(
        id=7,
        label="0.4.1@def791593fca+ca5a1bb29bb3",
        source="ca5a1bb29bb3515da8565b2d5d34e73e68cc573446d427def709afdd4fb4ded2",
    )
    _patch_export_repos(
        monkeypatch,
        study={"id": "s1", "name": "Demo", "schema_version_id": 3, "ontology_snapshot_id": 7},
        mappings=mappings,
        ontology=ontology,
        snapshot=snapshot,
    )

    # Default export emits all accepted rows with explicit decision_source,
    # populated ontology_version, and curator_id preference.
    all_csv = asyncio.run(exporter.export_labeled_dataset(object(), "s1", raw_df, "csv"))
    rows = list(csv.DictReader(io.StringIO(all_csv)))
    assert len(rows) == 5
    by_key = {(r["record_type"], r["raw_column"], r["raw_sample_values"]): r for r in rows}

    assert by_key[("schema_mapping", "gender", "male;female")]["decision_source"] == "engine_auto"
    assert by_key[("schema_mapping", "dx", "glioblastoma;melanoma")]["decision_source"] == "human"
    assert by_key[("schema_mapping", "site", "stool;lung")]["decision_source"] == "personal_rule"
    stool_row = by_key[("ontology_mapping", "body_site", "stool")]
    assert stool_row["ontology_id"] == "UBERON:0001988"  # curator_id wins over ontology_id
    assert stool_row["decision_source"] == "human"
    assert "0.4.1@def791593fca+ca5a1bb29bb3" in stool_row["ontology_version"]
    assert "ca5a1bb29bb3515d" in stool_row["ontology_version"]
    lung_row = by_key[("ontology_mapping", "body_site", "lung")]
    assert lung_row["decision_source"] == "shared_rule"

    # human_only=True filters strictly to human-confirmed rows.
    human_csv = asyncio.run(
        exporter.export_labeled_dataset(object(), "s1", raw_df, "csv", human_only=True)
    )
    human_rows = list(csv.DictReader(io.StringIO(human_csv)))
    assert len(human_rows) == 2
    assert {r["decision_source"] for r in human_rows} == {"human"}
    assert {r["accepted_target"] for r in human_rows} == {"cancer_type", "feces"}


def test_sssom_tsv_header_metadata_and_semapv_justifications(monkeypatch):
    mappings = [
        {
            "raw_column": "gender",
            "matched_field": "sex",
            "status": "accepted",
            "decision_source": "engine_auto",
            "confidence_score": 0.99,
            "stage": "stage1",
            "method": "std_exact",
        },
        {
            "raw_column": "dx_desc",
            "matched_field": "disease",
            "curator_field": "cancer_type",
            "curator_note": "Confirmed with pathologist",
            "status": "accepted",
            "decision_source": "human",
            "confidence_score": 0.68,
            "stage": "stage3",
            "method": "semantic",
        },
        {
            "raw_column": "tumor_loc",
            "matched_field": "body_site",
            "status": "accepted",
            "decision_source": "engine_auto",
            "confidence_score": 0.92,
            "stage": "stage3",
            "method": "semantic_embedding",
        },
        {
            "raw_column": "ambiguous_col",
            "matched_field": "location",
            "status": "pending",
            "confidence_score": 0.45,
            "stage": "stage3",
            "method": "semantic",
        },
    ]
    ontology = [
        {
            "field_name": "body_site",
            "raw_value": "stool",
            "ontology_term": "Feces",
            "ontology_id": "NCIT:WRONG",
            "curator_term": "feces",
            "curator_id": "UBERON:0001988",
            "status": "accepted",
            "decision_source": "human",
            "confidence_score": 1.0,
        },
        {
            "field_name": "target_condition",
            "raw_value": "lung cancer",
            "ontology_term": "lung carcinoma",
            "ontology_id": "EFO_0001071",
            "status": "accepted",
            "decision_source": "engine_auto",
            "confidence_score": 0.91,
        },
    ]
    snapshot = types.SimpleNamespace(id=4, label="0.4.1+ca5a1bb29bb3", source=None)
    schema_ver = types.SimpleNamespace(id=2, target_schema="omicsmlprepo_cbio", label="v1")
    _patch_export_repos(
        monkeypatch,
        study={"id": "study_demo", "name": "CPTAC Demo", "schema_version_id": 2, "ontology_snapshot_id": 4},
        mappings=mappings,
        ontology=ontology,
        snapshot=snapshot,
        schema_version=schema_ver,
    )

    tsv = asyncio.run(exporter.export_sssom_tsv(object(), "study_demo"))
    lines = tsv.splitlines()
    meta_lines = [line for line in lines if line.startswith("#")]
    data_lines = [line for line in lines if not line.startswith("#")]

    # Validate required YAML front-matter keys.
    meta_text = "\n".join(meta_lines)
    for key in (
        "#curie_map:",
        "#  NCIT:",
        "#  UBERON:",
        "#  semapv:",
        "#mapping_set_id:",
        "#mapping_date:",
        "#mapping_tool: MetaHarmonizerApp",
        "#mapping_tool_version:",
        "#license: https://opensource.org/licenses/MIT",
    ):
        assert key in meta_text

    reader = csv.DictReader(io.StringIO("\n".join(data_lines)), delimiter="\t")
    assert reader.fieldnames == exporter.SSSOM_COLUMNS
    rows = list(reader)
    # Pending row excluded by default: 3 schema + 2 ontology = 5 rows.
    assert len(rows) == 5
    by_subj = {r["subject_label"]: r for r in rows}

    assert by_subj["gender"]["mapping_justification"] == "semapv:LexicalMatching"
    assert by_subj["dx_desc"]["mapping_justification"] == "semapv:ManualMappingCuration"
    assert by_subj["dx_desc"]["object_label"] == "cancer_type"
    assert "Confirmed with pathologist" in by_subj["dx_desc"]["comment"]
    assert by_subj["tumor_loc"]["mapping_justification"] == "semapv:SemanticSimilarityThresholdMatching"

    assert by_subj["stool"]["object_id"] == "UBERON:0001988"
    assert by_subj["stool"]["mapping_justification"] == "semapv:ManualMappingCuration"
    assert by_subj["lung cancer"]["object_id"] == "EFO:0001071"
    assert by_subj["lung cancer"]["mapping_justification"] == "semapv:SemanticSimilarityThresholdMatching"
    assert "ontology_version=0.4.1+ca5a1bb29bb3" in by_subj["lung cancer"]["mapping_provider"]

    # human_only=True emits only the 2 manually curated rows.
    human_tsv = asyncio.run(exporter.export_sssom_tsv(object(), "study_demo", human_only=True))
    human_data = [line for line in human_tsv.splitlines() if not line.startswith("#")]
    human_rows = list(csv.DictReader(io.StringIO("\n".join(human_data)), delimiter="\t"))
    assert {r["subject_label"] for r in human_rows} == {"dx_desc", "stool"}
    assert all(r["mapping_justification"] == "semapv:ManualMappingCuration" for r in human_rows)
