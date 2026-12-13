"""Unit tests for labeled-export provenance (Deliverable 4) and SSSOM TSV export (Deliverable 7)."""

from __future__ import annotations

import asyncio
import csv
import io
import types
from datetime import datetime, timezone

import pandas as pd

from app.db.models import Mapping, OntologyMapping
from app.repositories import mappings as mappings_repo
from app.repositories import ontology as ontology_repo
from app.services import exporter

REVIEWED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _schema_row(**columns) -> dict:
    """A schema mapping in the dict shape ``mappings_repo.get_mappings`` returns."""
    return mappings_repo._to_dict(Mapping(**columns))


def _onto_row(**columns) -> dict:
    """An ontology mapping in the dict shape ``ontology_repo.get_ontology_mappings`` returns."""
    return ontology_repo._to_dict(OntologyMapping(**columns))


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
        _schema_row(
            raw_column="gender",
            matched_field="sex",
            status="accepted",
            decision_source="engine_auto",
            confidence_score=0.99,
            stage="stage1",
            method="std_exact",
        ),
        _schema_row(
            raw_column="dx_desc",
            matched_field="disease",
            curator_field="cancer_type",
            curator_note="Confirmed with pathologist",
            status="accepted",
            decision_source="human",
            reviewed_at=REVIEWED_AT,
            reviewed_by=42,
            confidence_score=0.68,
            stage="stage3",
            method="semantic",
        ),
        _schema_row(
            raw_column="tumor_loc",
            matched_field="body_site",
            status="accepted",
            decision_source="engine_auto",
            confidence_score=0.92,
            stage="stage3",
            method="semantic_embedding",
        ),
        # Older rule-applied rows stored the study owner as reviewer.
        _schema_row(
            raw_column="site_rule",
            matched_field="body_site",
            status="accepted",
            decision_source="personal_rule",
            reviewed_at=REVIEWED_AT,
            reviewed_by=7,
            confidence_score=0.65,
            stage="stage2",
            method="value_dict",
        ),
        _schema_row(
            raw_column="ambiguous_col",
            matched_field="location",
            status="pending",
            confidence_score=0.45,
            stage="stage3",
            method="semantic",
        ),
    ]
    ontology = [
        # A human decision whose reviewer was never recorded.
        _onto_row(
            field_name="body_site",
            raw_value="stool",
            ontology_term="Feces",
            ontology_id="NCIT:WRONG",
            curator_term="feces",
            curator_id="UBERON:0001988",
            status="accepted",
            decision_source="human",
            reviewed_at=REVIEWED_AT,
            confidence_score=1.0,
        ),
        _onto_row(
            field_name="target_condition",
            raw_value="lung cancer",
            ontology_term="lung carcinoma",
            ontology_id="EFO_0001071",
            status="accepted",
            decision_source="engine_auto",
            confidence_score=0.91,
        ),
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

    # Validate required SSSOM 1.0 YAML front-matter slots (parsed as real YAML).
    import yaml

    meta_parsed = yaml.safe_load("\n".join(line[1:] for line in meta_lines))
    assert "NCIT" in meta_parsed["curie_map"]
    assert "UBERON" in meta_parsed["curie_map"]
    assert "semapv" in meta_parsed["curie_map"]
    assert meta_parsed["mapping_set_id"] == "https://w3id.org/metaharmonizer/mappings/study_demo"
    assert meta_parsed["mapping_set_version"] == "omicsmlprepo_cbio:v1+0.4.1+ca5a1bb29bb3"
    assert meta_parsed["mapping_tool"] == "MetaHarmonizerApp"
    assert meta_parsed["mapping_provider"] == "https://w3id.org/metaharmonizer/app"
    assert meta_parsed["subject_source"] == "mh_source:study_demo"
    assert meta_parsed["object_source"] == "mh_schema:omicsmlprepo_cbio"
    assert meta_parsed["object_source_version"] == "omicsmlprepo_cbio:v1"
    assert meta_parsed["license"] == "https://opensource.org/licenses/MIT"

    reader = csv.DictReader(io.StringIO("\n".join(data_lines)), delimiter="\t")
    assert reader.fieldnames == exporter.SSSOM_COLUMNS
    rows = list(reader)
    # Pending row excluded by default: 4 schema + 2 ontology = 6 rows.
    assert len(rows) == 6
    by_subj = {r["subject_label"]: r for r in rows}

    assert by_subj["gender"]["mapping_justification"] == "semapv:LexicalMatching"
    assert by_subj["gender"]["author_id"] == "mh_actor:metaharmonizer_engine"
    assert by_subj["gender"]["reviewer_id"] == ""
    assert by_subj["gender"]["object_source_version"] == "omicsmlprepo_cbio:v1"
    assert by_subj["gender"]["mapping_provider"] == "https://w3id.org/metaharmonizer/app"

    assert by_subj["dx_desc"]["mapping_justification"] == "semapv:ManualMappingCuration"
    assert by_subj["dx_desc"]["author_id"] == "mh_actor:user_42"
    assert by_subj["dx_desc"]["reviewer_id"] == "mh_actor:user_42"
    assert by_subj["dx_desc"]["object_label"] == "cancer_type"
    assert "Confirmed with pathologist" in by_subj["dx_desc"]["comment"]
    assert by_subj["tumor_loc"]["mapping_justification"] == "semapv:SemanticSimilarityThresholdMatching"
    assert by_subj["site_rule"]["author_id"] == "mh_actor:personal_rule"
    assert by_subj["site_rule"]["reviewer_id"] == ""

    assert by_subj["stool"]["object_id"] == "UBERON:0001988"
    assert by_subj["stool"]["mapping_justification"] == "semapv:ManualMappingCuration"
    assert by_subj["stool"]["author_id"] == "mh_actor:curator"
    assert by_subj["stool"]["reviewer_id"] == "mh_actor:curator"
    assert by_subj["lung cancer"]["object_id"] == "EFO:0001071"
    assert by_subj["lung cancer"]["mapping_justification"] == "semapv:SemanticSimilarityThresholdMatching"
    assert by_subj["lung cancer"]["object_source_version"] == "0.4.1+ca5a1bb29bb3"
    assert by_subj["lung cancer"]["mapping_provider"] == "https://w3id.org/metaharmonizer/app"

    # human_only=True emits only the 2 manually curated rows.
    human_tsv = asyncio.run(exporter.export_sssom_tsv(object(), "study_demo", human_only=True))
    human_data = [line for line in human_tsv.splitlines() if not line.startswith("#")]
    human_rows = list(csv.DictReader(io.StringIO("\n".join(human_data)), delimiter="\t"))
    assert {r["subject_label"] for r in human_rows} == {"dx_desc", "stool"}
    assert all(r["mapping_justification"] == "semapv:ManualMappingCuration" for r in human_rows)


def test_sssom_yaml_front_matter_is_valid_yaml_for_special_study_names():
    """Study names containing YAML syntax characters must still produce valid
    YAML front matter parseable by yaml.safe_load."""
    import yaml

    tsv = exporter.build_sssom_tsv(
        study_id="study_1",
        study_name="CPTAC: Cohort #1 [v2]",
        mappings=[
            {
                "raw_column": "SEX",
                "matched_field": "sex",
                "status": "accepted",
                "decision_source": "human",
                "confidence_score": 1.0,
            }
        ],
        ontology_mappings=[],
        tool_version="0.4.1:beta",
    )
    yaml_block = "\n".join(line[1:] for line in tsv.splitlines() if line.startswith("#"))
    parsed = yaml.safe_load(yaml_block)
    assert parsed["mapping_set_title"] == "MetaHarmonizer mappings for CPTAC: Cohort #1 [v2]"
    assert parsed["mapping_tool_version"] == "0.4.1:beta"
    assert "NCIT" in parsed["curie_map"]


def test_sssom_rejects_injected_curie_and_csv_neutralizes_formulas_and_email_escapes_html(
    monkeypatch,
):
    import yaml
    from app.core import email as email_mod

    # 1. Malicious curator_id with newlines/YAML must NOT inject front-matter keys.
    tsv = exporter.build_sssom_tsv(
        study_id="s_inject",
        study_name="Demo",
        mappings=[],
        ontology_mappings=[
            {
                "field_name": "disease",
                "raw_value": "cancer",
                "ontology_term": "Carcinoma",
                "curator_id": "EVIL\n#injected_key: pwned:123",
                "status": "accepted",
                "decision_source": "human",
                "confidence_score": 1.0,
            }
        ],
    )
    yaml_block = "\n".join(line[1:] for line in tsv.splitlines() if line.startswith("#"))
    parsed = yaml.safe_load(yaml_block)
    assert "injected_key" not in parsed
    assert "EVIL" not in parsed["curie_map"]

    # 2. Formula-triggering headers and labeled-export cells are neutralized in CSV.
    raw_df = pd.DataFrame({"=CMD|' /C calc'!A0": ["=1+1"]})
    table = exporter.harmonize_table(
        raw_df,
        raw_df,
        [{"raw_column": "=CMD|' /C calc'!A0", "matched_field": "=SUM(A1)", "status": "accepted", "confidence_score": 0.9}],
        {},
    )
    csv_out = table.to_csv()
    assert csv_out.splitlines()[0].startswith("'=SUM(A1)")
    assert "'=1+1" in csv_out

    _patch_export_repos(
        monkeypatch,
        study={"id": "s_f", "name": "Formula", "schema_version_id": None, "ontology_snapshot_id": None},
        mappings=[
            {
                "raw_column": "=1+1",
                "matched_field": "@target",
                "status": "accepted",
                "decision_source": "human",
                "confidence_score": 1.0,
            }
        ],
        ontology=[],
    )
    labeled_csv = asyncio.run(exporter.export_labeled_dataset(object(), "s_f", raw_df, "csv"))
    labeled_rows = list(csv.DictReader(io.StringIO(labeled_csv)))
    assert labeled_rows[0]["raw_column"].startswith("'=")
    assert labeled_rows[0]["accepted_target"].startswith("'@")

    # 3. HTML emails escape user-controlled applicant names and emails.
    captured_html: list[str] = []

    async def _capture(_to: str, _subject: str, html_body: str) -> None:
        captured_html.append(html_body)

    monkeypatch.setattr(email_mod, "_send", _capture)
    asyncio.run(
        email_mod.send_admin_new_signup_email(
            to="admin@example.com",
            applicant_email="evil@example.com",
            applicant_name='<a href="https://evil.test">Click</a>',
        )
    )
    assert len(captured_html) == 1
    assert '<a href="https://evil.test">' not in captured_html[0]
    assert "&lt;a href=&quot;https://evil.test&quot;&gt;Click&lt;/a&gt;" in captured_html[0]
