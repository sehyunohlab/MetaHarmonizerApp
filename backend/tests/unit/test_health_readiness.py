from __future__ import annotations

import asyncio

from fastapi import Response

from app.engine_adapter import _ontology, kb_assets
from app.routers import health
from app.services import engine_status


def test_ontology_readiness_is_disabled_for_mock_engine(monkeypatch) -> None:
    monkeypatch.setenv("ENGINE_IMPL", "mock")
    monkeypatch.setenv("ONTOLOGY_ENGINE", "1")

    assert health._check_ontology_kb() == (True, "disabled")


def test_ontology_readiness_reports_missing_assets(monkeypatch) -> None:
    monkeypatch.setattr(kb_assets, "runtime_engine_required", lambda: True)
    monkeypatch.setattr(_ontology, "runtime_asset_issues", lambda: ["missing FAISS index"])

    ok, message = health._check_ontology_kb()

    assert not ok
    assert message == "error: incomplete (1 required asset(s) missing)"


def test_kb_inspection_is_reused_for_a_minute(monkeypatch) -> None:
    monkeypatch.setenv("ENGINE_IMPL", "metaharmonizer")
    monkeypatch.setenv("ONTOLOGY_ENGINE", "1")
    monkeypatch.setattr(_ontology, "_asset_checks", {})
    clock = [100.0]
    inspected_at: list[float] = []

    def inspect(**_kwargs) -> list[str]:
        inspected_at.append(clock[0])
        return ["missing FAISS index"]

    monkeypatch.setattr(_ontology, "installed_kb_issues", inspect)
    monkeypatch.setattr(_ontology, "monotonic", lambda: clock[0])

    assert health._check_ontology_kb() == (False, "error: incomplete (1 required asset(s) missing)")
    clock[0] += 59
    assert engine_status.schema_runtime_error() is not None  # an upload's pre-body check
    assert engine_status.runtime_asset_error() is not None  # an upload's check
    assert inspected_at == [100.0, 159.0]

    clock[0] += 1
    assert _ontology.runtime_asset_issues() == ["missing FAISS index"]
    assert inspected_at == [100.0, 159.0, 160.0]


class _Connection:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements

    async def __aenter__(self) -> _Connection:
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    async def execute(self, statement) -> None:
        self.statements.append(str(statement))


def test_readyz_pings_through_the_app_pool_and_redis_client(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://mh@db.invalid/mh")
    monkeypatch.setenv("REDIS_URL", "redis://redis.invalid:6379/0")
    monkeypatch.setenv("ENGINE_IMPL", "mock")
    statements: list[str] = []
    pings: list[bool] = []

    class Engine:
        def connect(self) -> _Connection:
            return _Connection(statements)

    class Redis:
        async def ping(self) -> bool:
            pings.append(True)
            return True

    monkeypatch.setattr(health.db_session, "engine", Engine())
    monkeypatch.setattr(health, "get_redis", Redis)

    response = Response()
    body = asyncio.run(health.readyz(response))

    assert response.status_code == 200
    assert body == {
        "ready": True,
        "checks": {"postgres": "ok", "redis": "ok", "ontology_kb": "disabled"},
    }
    assert statements == ["SELECT 1"]
    assert pings == [True]


def test_readyz_reports_unreachable_dependencies(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://mh@db.invalid/mh")
    monkeypatch.setenv("REDIS_URL", "redis://redis.invalid:6379/0")
    monkeypatch.setenv("ENGINE_IMPL", "mock")

    class Engine:
        def connect(self) -> _Connection:
            raise OSError("connection refused")

    class Redis:
        async def ping(self) -> bool:
            raise ConnectionError("redis is down")

    monkeypatch.setattr(health.db_session, "engine", Engine())
    monkeypatch.setattr(health, "get_redis", Redis)

    response = Response()
    body = asyncio.run(health.readyz(response))

    assert response.status_code == 503
    assert body["ready"] is False
    assert body["checks"]["postgres"] == "error: OSError"
    assert body["checks"]["redis"] == "error: ConnectionError"
