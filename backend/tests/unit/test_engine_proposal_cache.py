from __future__ import annotations

import pandas as pd
import pytest

from app.core import auto_accept
from app.engine_adapter import _ontology, _schema_registry
from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter
from app.services import engine_proposal_cache as cache
from app.services import harmonizer
from app.workers import tasks


def _scopes() -> tuple[str, str]:
    return cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="aaa111111111",
        alias_hash="none",
        nci_offline=False,
    )


def test_cache_scopes_follow_engine_inputs_that_ids_do_not_name(monkeypatch):
    monkeypatch.setattr(cache, "content_fingerprint", lambda: "registry-v1")
    before = _scopes()
    monkeypatch.setattr(cache, "content_fingerprint", lambda: "registry-v2")
    after = _scopes()

    assert before[0] != after[0] and before[1] != after[1]


def test_registry_rewritten_in_place_changes_the_fingerprint(tmp_path, monkeypatch):
    attrs = tmp_path / "demo_target_attrs.csv"
    attrs.write_text("field_name\nsex\n", encoding="utf-8")
    schema = {"target_schema_path": str(attrs), "alias_dict_path": None,
              "value_dict_path": None, "dictionary_path": None}
    monkeypatch.setattr(_schema_registry, "_discover", lambda: {"demo": schema})

    before = _schema_registry.content_fingerprint()
    attrs.write_text("field_name\nsex\nage\n", encoding="utf-8")

    assert _schema_registry.content_fingerprint() != before


def test_content_fingerprint_follows_dictionaries_and_ontology_engine(monkeypatch):
    def fingerprint() -> str:
        cache.content_fingerprint.cache_clear()
        return cache.content_fingerprint()

    try:
        monkeypatch.setenv("ONTOLOGY_ENGINE", "0")
        base = fingerprint()
        monkeypatch.setenv("ONTOLOGY_ENGINE", "1")
        engine_on = fingerprint()
        monkeypatch.setattr(harmonizer, "_cached_field_value_dict", {"sex": ["Male"]})
        new_dictionary = fingerprint()
    finally:
        cache.content_fingerprint.cache_clear()

    assert len({base, engine_on, new_dictionary}) == 3


def test_hydration_rebands_cached_statuses_with_the_current_threshold(monkeypatch):
    monkeypatch.setattr(auto_accept, "auto_accept_threshold", lambda: 0.97)

    schema = cache.hydrate_schema(
        ["Sex", "Notes"],
        {
            "sex": {"matched_field": "sex", "confidence_score": 0.95, "status": "accepted"},
            "notes": {"matched_field": None, "confidence_score": 0.99, "status": "rejected"},
        },
    )
    ontology = cache.hydrate_ontology(
        {"k": [("sex", "Male")]},
        {"k": {"ontology_term": "Male", "confidence_score": 0.98, "status": "pending"}},
    )

    assert [row["status"] for row in schema] == ["pending", "rejected"]
    assert ontology[0]["status"] == "accepted"


@pytest.mark.parametrize("score", [0.89996, 0.90004])
def test_fresh_and_cached_statuses_agree_around_the_threshold(monkeypatch, score):
    # Adapters store scores rounded to 4 decimals (0.89996 -> 0.9); the copy
    # re-banded from the cache must keep the status the fresh result got.
    monkeypatch.setattr(auto_accept, "auto_accept_threshold", lambda: 0.9)
    fresh_schema = MetaHarmonizerAdapter._to_dashboard_row(
        {"query": "gender", "match1": "sex", "match1_score": score, "stage": "stage3"}
    )
    fresh_ontology = _ontology._normalize_engine_rows(
        "sex", pd.DataFrame([{"query": "M", "match1": "Male", "match1_score": score}])
    )
    cached_ontology = cache.ontology_proposals(fresh_ontology)

    schema = cache.hydrate_schema(["gender"], cache.schema_proposals([fresh_schema]))
    ontology = cache.hydrate_ontology(
        {key: [("sex", "M")] for key in cached_ontology}, cached_ontology
    )

    assert schema[0]["status"] == fresh_schema["status"]
    assert ontology[0]["status"] == fresh_ontology[0]["status"]


def test_cache_scopes_are_version_isolated():
    a = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="aaa111111111",
        alias_hash="none",
        nci_offline=False,
    )
    b = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=3,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="aaa111111111",
        alias_hash="none",
        nci_offline=False,
    )
    c = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.5.0",
        engine_ref="aaa111111111",
        alias_hash="none",
        nci_offline=False,
    )
    diff_ref = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="bbb222222222",
        alias_hash="none",
        nci_offline=False,
    )
    diff_alias = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="aaa111111111",
        alias_hash="abc123456789",
        nci_offline=False,
    )
    diff_offline = cache.scopes(
        schema_version_id=1,
        ontology_snapshot_id=2,
        target_schema="cbioportal",
        engine_version="0.4.1",
        engine_ref="aaa111111111",
        alias_hash="none",
        nci_offline=True,
    )
    assert a[0] == b[0]
    assert a[1] != b[1]
    assert a != c
    assert a[0] != diff_ref[0] and a[1] != diff_ref[1]
    assert a[0] != diff_alias[0]
    # Stage-2 NCI EVS offline flag affects schema mapping, not offline OntoMapEngine.
    assert a[0] != diff_offline[0] and a[1] == diff_offline[1]


def test_ontology_cache_preserves_case_variant_raw_values_and_skips_rejected():
    df = pd.DataFrame({"gender": ["Male", "MALE", "Female"], "bad": ["x", "y", "z"]})
    schema_rows = [
        {"raw_column": "gender", "matched_field": "sex", "status": "accepted"},
        {"raw_column": "bad", "matched_field": "body_site", "status": "rejected"},
    ]
    inputs = cache.ontology_inputs_from_df(df, schema_rows, None)
    # Rejected column is never included in ontology inputs.
    assert all(
        field == "sex" for pairs in inputs.values() for field, _raw in pairs
    )
    # Both "Male" and "MALE" share one normalized key and both hydrate back!
    cached = {
        key: {
            "ontology_term": "Male" if "male" in key and "female" not in key else "Female",
            "ontology_id": "NCIT:C20197" if "male" in key and "female" not in key else "NCIT:C16576",
            "confidence_score": 1.0,
            "status": "accepted",
        }
        for key in inputs
    }
    hydrated = cache.hydrate_ontology(inputs, cached)
    assert hydrated is not None
    assert {r["raw_value"] for r in hydrated} == {"Male", "MALE", "Female"}


def test_schema_cache_keys_distinguish_different_column_values():
    """Stage 2 inspects cell values: two columns with the same header name but
    different value distributions must produce different schema cache keys."""
    cols1, fp1 = cache.column_signatures_from_df(pd.DataFrame({"code": ["USA", "CAN", "ITA"]}))
    cols2, fp2 = cache.column_signatures_from_df(
        pd.DataFrame({"code": ["C34.9", "C50.9", "C64.9"]})
    )
    assert cols1 == cols2 == ["code"]
    assert fp1["code"] != fp2["code"]

    keys1 = cache.schema_keys(cols1, fp1)
    keys2 = cache.schema_keys(cols2, fp2)
    assert set(keys1) != set(keys2)

    # Proposal cached for study1 must NOT hydrate for study2.
    cached = cache.schema_proposals(
        [{"raw_column": "code", "matched_field": "country"}], fp1
    )
    assert cache.hydrate_schema(cols1, cached, fp1) is not None
    assert cache.hydrate_schema(cols2, cached, fp2) is None


def test_hydration_requires_complete_schema_hit():
    columns = ["Patient ID", "Biopsy Site"]
    cached = {
        "patient id": {"matched_field": "patient_id", "status": "accepted"},
        "biopsy site": {"matched_field": "body_site", "status": "pending"},
    }
    rows = cache.hydrate_schema(columns, cached)
    assert [row["raw_column"] for row in rows] == columns
    assert cache.hydrate_schema(columns, {"patient id": cached["patient id"]}) is None


def test_complete_cache_hit_skips_engine(monkeypatch):
    monkeypatch.setattr(
        tasks,
        "get_engine",
        lambda: (_ for _ in ()).throw(AssertionError("engine must not run on a complete hit")),
    )

    schema = [
        {
            "raw_column": "site",
            "matched_field": "body_site",
            "confidence_score": 0.95,
            "stage": "stage1",
            "method": "cached",
            "alternatives": [],
            "status": "accepted",
        }
    ]
    ontology = [
        {
            "field_name": "body_site",
            "raw_value": "lung",
            "ontology_term": "Lung",
            "ontology_id": "UBERON:0002048",
            "confidence_score": 1.0,
            "status": "accepted",
        },
        {
            "field_name": "body_site",
            "raw_value": "liver",
            "ontology_term": "Liver",
            "ontology_id": "UBERON:0002107",
            "confidence_score": 1.0,
            "status": "accepted",
        },
    ]

    result = tasks._run_pipeline(
        "study",
        "study.csv",
        ".csv",
        "curated.csv",
        mode="both",
        cached_schema=schema,
        cached_ontology=ontology,
        raw_df=pd.DataFrame({"site": ["lung", "liver"]}),
        progress=lambda *step: pytest.fail(f"nothing ran, yet progress reported {step}"),
    )
    assert result["schema_cache_hit"] is True
    assert result["ontology_cache_hit"] is True
    assert result["schema_results"] == schema
    assert result["onto_results"] == ontology


def test_pipeline_reports_each_step_and_each_ontology_field(tmp_path, monkeypatch):
    from app.engine_adapter.mock_impl import MockEngineAdapter

    upload = tmp_path / "study.csv"
    upload.write_text("sex,site\nMale,lung\n", encoding="utf-8")
    monkeypatch.setattr(tasks, "get_engine", MockEngineAdapter)
    steps: list[tuple[str, str, int]] = []

    tasks._run_pipeline(
        "study",
        str(upload),
        ".csv",
        str(upload),
        mode="both",
        raw_df=pd.read_csv(upload),
        progress=lambda *step: steps.append(step),
    )

    assert steps == [
        ("schema", "Mapping columns to schema", 20),
        ("ontology", "Resolving ontology terms", 35),
        ("ontology", "Resolving ontology terms (1 of 2 fields)", 62),
        ("ontology", "Resolving ontology terms (2 of 2 fields)", 90),
    ]
