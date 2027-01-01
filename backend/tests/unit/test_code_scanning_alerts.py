from __future__ import annotations

import logging
import sys
from types import SimpleNamespace

import httpx
import pytest

from app.core import email as email_service
from app.core import hibp
from app.core.settings import settings
from app.routers import admin
from scripts import seed_account


@pytest.mark.asyncio
async def test_email_fallback_logs_no_recipient_or_token(monkeypatch, caplog):
    monkeypatch.setattr(email_service.settings, "resend_api_key", None)
    token = "sensitive-reset-token"
    recipient = "patient@example.org"

    with caplog.at_level(logging.WARNING, logger="app.email"):
        await email_service._send(
            recipient,
            "Reset your MetaHarmonizer password",
            f'<a href="https://example.org/reset?token={token}">Reset</a>',
        )

    assert "delivery skipped" in caplog.text.lower()
    assert token not in caplog.text
    assert recipient not in caplog.text
    assert "https://" not in caplog.text


async def test_refused_email_logs_the_reason_without_recipient_or_token(monkeypatch, caplog):
    refusal = '{"name":"validation_error","message":"You can only send to <curator@example.org>."}'
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _request: httpx.Response(403, text=refusal))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    monkeypatch.setattr(email_service.settings, "resend_api_key", "test")

    await email_service.send_password_reset_email(
        to="curator@example.org", name="Curator", token="sensitive-reset-token"
    )

    assert "403" in caplog.text
    assert "validation_error" in caplog.text
    assert "You can only send to" in caplog.text
    assert "curator@example.org" not in caplog.text
    assert "sensitive-reset-token" not in caplog.text


@pytest.mark.asyncio
async def test_seed_account_never_prints_password(monkeypatch, capsys):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def commit(self):
            return None

    async def get_by_email(_db, _email):
        return None

    async def count_users(_db):
        return 0

    async def create_user(_db, **values):
        return SimpleNamespace(role=values["role"])

    async def set_email_verified(_db, _user):
        return None

    monkeypatch.setattr(seed_account, "SessionLocal", Session)
    monkeypatch.setattr(seed_account, "hash_password", lambda _password: "hash")
    monkeypatch.setattr(seed_account.users_repo, "get_by_email", get_by_email)
    monkeypatch.setattr(seed_account.users_repo, "count_users", count_users)
    monkeypatch.setattr(seed_account.users_repo, "create_user", create_user)
    monkeypatch.setattr(seed_account.users_repo, "set_email_verified", set_email_verified)

    password = "never-print-this-password"
    await seed_account.seed("admin@example.org", password, None, "admin")

    output = capsys.readouterr().out
    assert "Account created" in output
    assert password not in output


@pytest.mark.parametrize(
    ("base_url", "refused"), [("https://harmonizer.example.org", True), ("http://localhost:5173", False)]
)
def test_seed_account_refuses_a_published_password_on_an_internet_facing_deployment(
    monkeypatch, base_url, refused
):
    seeded: list[tuple] = []

    async def fake_seed(*args):
        seeded.append(args)

    monkeypatch.setattr(settings, "app_base_url", base_url)
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(seed_account, "seed", fake_seed)
    monkeypatch.setattr(
        sys, "argv", ["seed_account", "--email", "admin@example.org", "--password", "ChangeMe!2026"]
    )

    if refused:
        with pytest.raises(SystemExit):
            seed_account.main()
    else:
        seed_account.main()
    assert bool(seeded) is not refused


def test_schema_upload_path_is_generated_inside_store(monkeypatch, tmp_path):
    monkeypatch.setattr(admin, "SCHEMA_STORE", tmp_path)

    first = admin._new_schema_upload_path()
    second = admin._new_schema_upload_path()

    assert first.parent == tmp_path
    assert second.parent == tmp_path
    assert first != second
    assert first.name.startswith("curated_")
    assert first.suffix == ".csv"


@pytest.mark.asyncio
async def test_hibp_sends_only_sha1_prefix(monkeypatch):
    password = "correct horse battery staple"
    digest = "ABF7AAD6438836DBE526AA231ABDE2D0EEF74D42"
    requested: list[tuple[str, dict[str, str]]] = []

    class Response:
        status_code = 200
        text = f"{digest[5:]}:3\n"

    class Client:
        def __init__(self, *, timeout):
            assert timeout == 2.5

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url, *, headers):
            requested.append((url, headers))
            return Response()

    monkeypatch.setattr(hibp.httpx, "AsyncClient", Client)

    assert await hibp.password_breach_count(password) == 3
    assert requested == [(f"{hibp._API}{digest[:5]}", {"Add-Padding": "true"})]
    assert password not in requested[0][0]
    assert digest not in requested[0][0]
