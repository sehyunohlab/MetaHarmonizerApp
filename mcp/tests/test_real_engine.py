"""Real-engine integration tests for metaharmonizer-mcp.

Skipped in fast CI (requires the vendored metaharmonizer wheel + MiniLM model;
ontology assertions additionally require the seeded offline KB bundle). Runs in
``.github/workflows/real-engine.yml`` with ``ENGINE_IMPL=metaharmonizer``.
"""

from __future__ import annotations

import os

import pytest

RUN_REAL_ENGINE = os.getenv("RUN_REAL_ENGINE") == "1"
RUN_REAL_ONTOLOGY = os.getenv("RUN_REAL_ONTOLOGY") == "1"

pytestmark = pytest.mark.skipif(
    not RUN_REAL_ENGINE,
    reason="Set RUN_REAL_ENGINE=1 with the vendored engine + model caches to run real MCP tests",
)


@pytest.fixture(autouse=True)
def _use_real_engine(monkeypatch):
    monkeypatch.setenv("ENGINE_IMPL", "metaharmonizer")
    from metaharmonizer_mcp import engine

    engine.get_engine.cache_clear()
    engine._curated_df.cache_clear()
    yield
    engine.get_engine.cache_clear()


def test_mcp_real_harmonize_columns_and_table():
    from metaharmonizer_mcp import engine, server

    assert engine.get_engine().name == "metaharmonizer"

    cols = server.harmonize_columns(["gender", "age_at_diagnosis", "body_site"])
    by_raw = {r["raw_column"]: r for r in cols}
    assert set(by_raw) == {"gender", "age_at_diagnosis", "body_site"}
    assert by_raw["gender"]["matched_field"] == "sex"
    assert by_raw["age_at_diagnosis"]["matched_field"] == "age_at_diagnosis"
    assert by_raw["body_site"]["matched_field"] == "body_site"
    assert all(float(r["confidence_score"]) >= 0.8 for r in cols)

    csv_text = "gender,age_at_diagnosis,body_site\nFemale,62,lung\nMale,55,liver\n"
    result = server.harmonize_table(csv_text)
    assert result["row_count"] == 2
    assert result["columns"] == ["gender", "age_at_diagnosis", "body_site"]
    assert len(result["schema_mappings"]) == 3


@pytest.mark.skipif(
    not RUN_REAL_ONTOLOGY,
    reason="Set RUN_REAL_ONTOLOGY=1 with the seeded offline KB bundle to run real ontology MCP tests",
)
def test_mcp_real_harmonize_values_resolves_verified_curies():
    from metaharmonizer_mcp import server

    rows = server.harmonize_values("body_site", ["lung", "liver"])
    assert rows, "real ontology KB should resolve standard anatomy terms"
    by_raw = {r["raw_value"].lower(): r for r in rows}
    assert "lung" in by_raw
    assert by_raw["lung"]["ontology_id"], "resolved term must include a real CURIE"
    assert ":" in by_raw["lung"]["ontology_id"]
    assert not by_raw["lung"]["ontology_id"].lower().endswith(":unknown")
