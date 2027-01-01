"""Settings fail-fast contract (spec §6.5)."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.settings import JOB_FAILURE_MARGIN_SEC, Settings

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def no_settings_in_env(monkeypatch):
    """Nothing but the env file under test and the code defaults decides a value."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def _jwt_secrets_published_in_repo() -> set[str]:
    """Every literal JWT_SECRET in the example env files, the dev override, scripts and CI."""
    files = [
        REPO_ROOT / ".env.example",
        REPO_ROOT / ".env.public.example",
        REPO_ROOT / "docker-compose.override.yml",
        REPO_ROOT / "scripts" / "run_dashboard.ps1",
        *(REPO_ROOT / ".github" / "workflows").glob("*.yml"),
    ]
    value = re.compile(r"JWT_SECRET\s*[:=]\s*[\"']?([^\s\"'#$]{32,})")
    return {found for path in files for found in value.findall(path.read_text(encoding="utf-8"))}


def test_short_jwt_secret_rejected_in_jwt_mode():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, auth_mode="jwt", jwt_secret="too-short")


def test_short_jwt_secret_allowed_when_auth_disabled():
    s = Settings(
        _env_file=None,
        auth_mode="none",
        jwt_secret="short",
        app_base_url="http://localhost:5173",
        cookie_secure=False,
    )
    assert s.auth_mode == "none"


def test_default_jwt_secret_rejected_in_jwt_mode():
    # The value shipped in .env.example must never boot a real deployment.
    with pytest.raises(ValidationError):
        Settings(_env_file=None, auth_mode="jwt",
                 jwt_secret="change-me-in-prod-min-32-bytes-long-string")


@pytest.mark.parametrize(
    "deployment", [{"app_base_url": "https://harmonizer.example.org"}, {"cookie_secure": True}]
)
def test_jwt_secrets_published_in_the_repo_are_rejected_when_production_like(deployment):
    published = _jwt_secrets_published_in_repo()
    assert len(published) >= 4  # the scan still finds the example, override and CI values
    for secret in published:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, jwt_secret=secret, **deployment)


def test_published_jwt_secrets_still_boot_local_http_instances():
    for secret in _jwt_secrets_published_in_repo() - {"change-me-in-prod-min-32-bytes-long-string"}:
        s = Settings(_env_file=None, jwt_secret=secret, app_base_url="http://localhost:5173")
        assert s.jwt_secret == secret


def test_cookie_secure_auto_enabled_on_https():
    s = Settings(_env_file=None, jwt_secret="x" * 32,
                 app_base_url="https://harmonizer.example.org", cookie_secure=False)
    assert s.cookie_secure is True


def test_cookie_secure_stays_off_on_http():
    s = Settings(_env_file=None, jwt_secret="x" * 32,
                 app_base_url="http://localhost:5173", cookie_secure=False)
    assert s.cookie_secure is False


def test_hard_job_timeout_must_leave_room_for_a_clean_failure():
    with pytest.raises(ValidationError, match="JOB_HARD_TIMEOUT_SEC"):
        Settings(
            _env_file=None,
            jwt_secret="x" * 32,
            job_hard_timeout_sec=JOB_FAILURE_MARGIN_SEC,
        )


def test_cors_and_domain_helpers_parse_csv():
    s = Settings(
        _env_file=None,
        jwt_secret="x" * 32,
        cors_origins="http://a.com, http://b.com",
        allowed_email_domains="@cbioportal.org, Example.COM",
    )
    assert s.cors_origin_list == ["http://a.com", "http://b.com"]
    assert s.allowed_email_domain_list == ["cbioportal.org", "example.com"]


def test_env_example_ships_the_code_defaults(no_settings_in_env):
    # Operators copy the file, so a value that differs from the code is a default
    # nobody chose. The JWT secret it ships is refused, hence the override.
    shipped = Settings(_env_file=REPO_ROOT / ".env.example", jwt_secret="x" * 32)
    assert shipped.model_dump() == Settings(_env_file=None, jwt_secret="x" * 32).model_dump()


def test_env_example_with_the_documented_minimum_is_a_closed_deployment(no_settings_in_env):
    # DEPLOY.md section 2, "at minimum set these for production".
    s = Settings(
        _env_file=REPO_ROOT / ".env.example",
        jwt_secret="x" * 48,
        job_mode="queue",
        allowed_email_domains="example.org",
        app_base_url="https://harmonize.example.org",
        cors_origins="https://harmonize.example.org",
    )
    assert s.deployment_profile == "production"
    assert s.anonymous_access_enabled is False
    assert s.max_upload_rows > 0
    assert s.sentry_dsn is None
    assert s.llm_enabled is False


@pytest.mark.parametrize("domains", ["*", "@*", "example.org, *", "*.example.org"])
def test_production_refuses_a_wildcard_email_domain(no_settings_in_env, domains):
    with pytest.raises(ValidationError, match="ALLOWED_EMAIL_DOMAINS contains a wildcard"):
        Settings(_env_file=None, jwt_secret="x" * 32, allowed_email_domains=domains)


def test_production_refuses_guest_access(no_settings_in_env):
    with pytest.raises(ValidationError, match="ANONYMOUS_ACCESS_ENABLED"):
        Settings(_env_file=None, jwt_secret="x" * 32, anonymous_access_enabled=True)


def test_demo_profile_file_opens_the_instance(no_settings_in_env):
    s = Settings(
        _env_file=(REPO_ROOT / ".env.example", REPO_ROOT / ".env.public.example"),
        jwt_secret="x" * 32,
    )
    assert s.allowed_email_domain_list == ["*"]
    assert s.anonymous_access_enabled is True
    assert s.max_upload_rows == 0


def test_a_refused_setting_stops_the_kb_probe_without_printing_secrets():
    """A deployment runs the probe in the new image before its migration."""
    secret = secrets.token_urlsafe(32)
    probe = subprocess.run(
        [sys.executable, "-m", "scripts.kb_probe"],
        cwd=REPO_ROOT / "backend",
        env={**os.environ, "JWT_SECRET": secret, "ALLOWED_EMAIL_DOMAINS": "*"},
        capture_output=True,
        text=True,
    )
    assert probe.returncode != 0
    assert "ALLOWED_EMAIL_DOMAINS contains a wildcard" in probe.stderr
    assert secret[:12] not in probe.stdout + probe.stderr
    assert secret[-12:] not in probe.stdout + probe.stderr
