from fastapi.testclient import TestClient

from app.core import auto_accept
from app.core.settings import settings
from app.main import app


def test_frontend_config_path_returns_feature_flags():
    response = TestClient(app).get("/api/v1/config")

    assert response.status_code == 200
    assert isinstance(response.json()["llm_enabled"], bool)


def test_frontend_config_reports_the_auto_accept_threshold(monkeypatch):
    monkeypatch.setattr(settings, "auto_accept_threshold", 0.85)
    auto_accept.auto_accept_threshold.cache_clear()
    try:
        response = TestClient(app).get("/api/v1/config")
    finally:
        auto_accept.auto_accept_threshold.cache_clear()

    assert response.json()["auto_accept_threshold"] == 0.85


def test_frontend_config_reports_how_long_the_activity_log_is_kept(monkeypatch):
    monkeypatch.setattr(settings, "retention_audit_days", 30)

    response = TestClient(app).get("/api/v1/config")

    assert response.json()["retention_audit_days"] == 30


def test_redoc_is_not_exposed():
    response = TestClient(app).get("/redoc")

    assert response.status_code == 404