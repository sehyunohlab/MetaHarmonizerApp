from __future__ import annotations

import asyncio

from app.core.middleware import EngineReadinessMiddleware
from app.engine_adapter import _ontology
from app.services import engine_status


def _real_engine_missing(monkeypatch, *, schema_model: bool, ontology: bool) -> None:
    """A real-engine deployment with ONTOLOGY_ENGINE on, missing the given assets."""
    monkeypatch.setenv("ENGINE_IMPL", "metaharmonizer")
    monkeypatch.setenv("ONTOLOGY_ENGINE", "1")
    monkeypatch.setattr(_ontology, "_asset_checks", {})

    def installed_kb_issues(
        *, require_engine_db, require_ontology_model, require_schema_model, tuples
    ):
        issues = []
        if require_schema_model and schema_model:
            issues.append("missing schema model snapshot")
        if require_ontology_model and ontology:
            issues.append("missing ontology model")
        return issues

    monkeypatch.setattr(_ontology, "installed_kb_issues", installed_kb_issues)


def test_missing_schema_model_rejects_before_receiving_body(monkeypatch) -> None:
    _real_engine_missing(monkeypatch, schema_model=True, ontology=False)
    received = False
    downstream_called = False
    sent: list[dict] = []

    async def downstream(_scope, _receive, _send):
        nonlocal downstream_called
        downstream_called = True

    async def receive():
        nonlocal received
        received = True
        return {"type": "http.request", "body": b"upload", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/harmonize",
        "headers": [],
    }
    asyncio.run(
        EngineReadinessMiddleware(
            downstream, readiness_error=engine_status.schema_runtime_error
        )(scope, receive, send)
    )

    assert not received
    assert not downstream_called
    assert sent[0]["status"] == 503
    headers = dict(sent[0]["headers"])
    assert headers[b"retry-after"] == b"30"
    assert headers[b"x-request-id"].startswith(b"req_")
    assert headers[b"x-content-type-options"] == b"nosniff"


def test_missing_ontology_assets_alone_pass_the_pre_body_gate(monkeypatch) -> None:
    _real_engine_missing(monkeypatch, schema_model=False, ontology=True)
    downstream_called = False

    async def downstream(_scope, _receive, _send):
        nonlocal downstream_called
        downstream_called = True

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/harmonize",
        "headers": [],
    }
    asyncio.run(
        EngineReadinessMiddleware(
            downstream, readiness_error=engine_status.schema_runtime_error
        )(
            scope,
            lambda: None,
            lambda _message: None,
        )
    )

    assert downstream_called
    # The route still refuses `both`/`ontology` runs on this check.
    assert engine_status.runtime_asset_error() is not None
