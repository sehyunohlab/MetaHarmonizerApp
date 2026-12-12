"""AUTO_ACCEPT_THRESHOLD has one owner: every place that bands a confidence
score follows the configured value, not a copy of the 0.9 default."""

from __future__ import annotations

import pandas as pd
import pytest

from app.core import auto_accept
from app.core.settings import settings
from app.engine_adapter import _ontology
from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter
from app.engine_adapter.mock_impl import MockEngineAdapter
from app.services import active_learning
from app.services.exporter import build_sssom_tsv


@pytest.fixture
def threshold(monkeypatch):
    def set_threshold(value: float) -> None:
        monkeypatch.setattr(settings, "auto_accept_threshold", value)
        auto_accept.auto_accept_threshold.cache_clear()

    yield set_threshold
    auto_accept.auto_accept_threshold.cache_clear()


def test_adapters_band_scores_with_the_configured_threshold(threshold):
    threshold(0.8)
    schema_row = MetaHarmonizerAdapter._to_dashboard_row(
        {"query": "gender", "match1": "sex", "match1_score": 0.85, "stage": "stage3"}
    )
    ontology_rows = _ontology._normalize_engine_rows(
        "sex", pd.DataFrame([{"query": "M", "match1": "Male", "match1_score": 0.85}])
    )
    assert schema_row["status"] == "accepted"
    assert ontology_rows[0]["status"] == "accepted"

    threshold(0.97)
    mock_row = MockEngineAdapter().harmonize_schema(pd.DataFrame({"sex": ["M"]}), pd.DataFrame())[0]
    assert mock_row["confidence_score"] == 0.95
    assert mock_row["status"] == "pending"


def test_review_risk_and_sssom_predicate_follow_the_configured_threshold(threshold):
    threshold(0.8)
    pending = {"raw_column": "age", "matched_field": "age", "confidence_score": 0.85, "status": "pending"}

    queue = active_learning.build_review_queue([pending])
    tsv = build_sssom_tsv(
        study_id="s1",
        study_name="Demo",
        mappings=[pending],
        ontology_mappings=[],
        include_pending=True,
    )

    assert active_learning.queue_stats(queue)["risky"] == 0
    assert "skos:exactMatch" in tsv and "skos:closeMatch" not in tsv
