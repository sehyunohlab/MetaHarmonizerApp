"""Real-engine integration test — runs the actual metaharmonizer engine.

Unlike the unit/contract suite (which uses the deterministic MockEngineAdapter),
this exercises the *real* upstream engine end-to-end on a tiny CSV: schema
mapping over the bundled cBioPortal target preset. It needs the engine wheel
installed (and, on a cold machine, a one-time embedding-model download), so it
is opt-in — set ``RUN_REAL_ENGINE=1`` to run it (staging / nightly), and it is
skipped everywhere else so the fast suite stays hermetic.
"""

from __future__ import annotations

import os

import pandas as pd
import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_REAL_ENGINE") != "1",
    reason="real engine test is opt-in (set RUN_REAL_ENGINE=1)",
)


@pytest.fixture
def real_engine():
    try:
        from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter
    except Exception as exc:  # pragma: no cover - environment-dependent
        pytest.skip(f"metaharmonizer engine unavailable: {exc}")
    return MetaHarmonizerAdapter(mode="manual")


def test_real_schema_mapping(real_engine, tmp_path):
    raw = pd.DataFrame(
        {
            "AGE": [61, 47, 55],
            "Person Gender": ["Male", "Female", "Male"],
            "OS_STATUS": ["1:DECEASED", "0:LIVING", "1:DECEASED"],
        }
    )
    csv_path = tmp_path / "study.csv"
    raw.to_csv(csv_path, index=False)

    rows = real_engine.harmonize_schema(
        raw, curated_df=None, csv_path=str(csv_path), no_egress=True
    )

    # Every raw column comes back, each with a mapping decision from a real stage.
    assert {r["raw_column"] for r in rows} == set(raw.columns)
    for r in rows:
        assert 0.0 <= float(r["confidence_score"]) <= 1.0
        assert r["stage"] in {"stage1", "stage2", "stage3", "stage4", "unmapped", "invalid"}


def test_real_schema_mapping_handles_tab_separated_txt_and_multiple_schemas(
    real_engine, tmp_path
):
    """Real engine must map tab-separated .txt uploads (cBioPortal clinical
    files) cleanly via _engine_input_path and support alternate target schemas."""
    raw = pd.DataFrame(
        {
            "PATIENT_ID": ["P1", "P2"],
            "SEX": ["Male", "Female"],
            "BODY_SITE": ["stool", "stool"],
        }
    )
    txt_path = tmp_path / "data_clinical_patient.txt"
    raw.to_csv(txt_path, sep="\t", index=False)

    for target_schema in ("omicsmlprepo_cbio", "cmd"):
        rows = real_engine.harmonize_schema(
            raw,
            curated_df=None,
            csv_path=str(txt_path),
            target_schema=target_schema,
            no_egress=True,
        )
        assert {r["raw_column"] for r in rows} == set(raw.columns)


@pytest.mark.skipif(
    os.getenv("RUN_REAL_ONTOLOGY") != "1",
    reason="real ontology test requires the published KB bundle",
)
def test_real_ontology_mapping_uses_prebuilt_bundle(real_engine, monkeypatch):
    from app.engine_adapter import _ontology
    import metaharmonizer

    raw = pd.DataFrame(
        {
            "diagnosis": ["glioblastma"],
            "anatomic_site": ["splen"],
            "therapy": ["pembrolizumabb"],
        }
    )
    schema = [
        {"raw_column": "diagnosis", "matched_field": "disease"},
        {"raw_column": "anatomic_site", "matched_field": "body_site"},
        {"raw_column": "therapy", "matched_field": "treatment_name"},
    ]

    rows, handled = _ontology.map_values_via_engine(metaharmonizer, raw, schema)

    assert handled == {"disease", "body_site", "treatment_name"}
    assert {row["raw_value"] for row in rows} == {
        "glioblastma",
        "splen",
        "pembrolizumabb",
    }
    assert all(row["ontology_term"] for row in rows)
    assert all(row["ontology_id"] for row in rows)

    # Also verify the production adapter entrypoint end-to-end with ONTOLOGY_ENGINE=1.
    monkeypatch.setenv("ONTOLOGY_ENGINE", "1")
    adapter_rows = real_engine.map_values(raw, schema, target_schema="omicsmlprepo_cbio")
    by_val = {r["raw_value"]: r for r in adapter_rows}
    assert set(by_val) == {"glioblastma", "splen", "pembrolizumabb"}
    assert str(by_val["glioblastma"]["ontology_id"]).startswith("NCIT:")
    # omicsmlrepo_cbio v0.5.0 maps body_site via NCIT:C12219 (excluding non-anatomy);
    # older KB bundles without that unit fall back to FIELD_ONTOLOGY UBERON.
    assert str(by_val["splen"]["ontology_id"]).startswith(("NCIT:", "UBERON:"))
    assert str(by_val["pembrolizumabb"]["ontology_id"]).startswith("NCIT:")
