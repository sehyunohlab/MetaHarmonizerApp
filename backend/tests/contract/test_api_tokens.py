"""Slice-4 tests: personal API tokens (create once, authenticate, scope, revoke)."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, User

from _authflow import register_and_login

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def env(database_url, monkeypatch):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    import app.core.redis as redis_mod

    redis_mod._client = None

    domain = f"t{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)

    from fastapi import FastAPI
    from app.core.middleware import install_observability
    from app.routers import admin, auth, tokens

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(tokens.router)
    app.include_router(admin.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    yield make_client, domain

    async with db_session.SessionLocal() as s:
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.commit()
    await engine.dispose()
    redis_mod._client = None


async def _register(c, email, pw="pw-123456"):
    return await register_and_login(c, email, pw)


async def _working_token_headers(c, access_token: str) -> dict[str, str]:
    """Mint a read token and return Bearer headers proven to authenticate."""
    created = await c.post(
        "/api/v1/tokens",
        json={"scope": "read"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    headers = {"Authorization": f"Bearer {created.json()['token']}"}
    assert (await c.get("/api/v1/auth/me", headers=headers)).status_code == 200
    return headers


async def test_create_list_and_use_token(env):
    make_client, domain = env
    async with make_client() as c:
        reg = await _register(c, f"tok@{domain}")
        jwt_headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Create a write token (plaintext returned once).
        r = await c.post("/api/v1/tokens", json={"scope": "write"}, headers=jwt_headers)
        assert r.status_code == 201
        created = r.json()
        assert created["token"].startswith("mh_")
        assert created["scope"] == "write"
        plaintext = created["token"]

        # It authenticates /me just like a JWT.
        r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {plaintext}"})
        # /me lives in the auth router which this app also mounts.
        assert r.status_code == 200
        assert r.json()["email"] == f"tok@{domain}"

        # Listing shows the token but never the plaintext.
        r = await c.get("/api/v1/tokens", headers=jwt_headers)
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 1
        assert "token" not in rows[0]


async def test_revoked_token_rejected(env):
    make_client, domain = env
    async with make_client() as c:
        reg = await _register(c, f"rev@{domain}")
        jwt_headers = {"Authorization": f"Bearer {reg['access_token']}"}
        created = (await c.post("/api/v1/tokens", json={"scope": "read"}, headers=jwt_headers)).json()
        tid, plaintext = created["id"], created["token"]

        # Works before revocation.
        r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {plaintext}"})
        assert r.status_code == 200

        # Revoke, then it must fail.
        r = await c.delete(f"/api/v1/tokens/{tid}", headers=jwt_headers)
        assert r.status_code == 204
        r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {plaintext}"})
        assert r.status_code == 401


async def test_bad_token_rejected(env):
    make_client, domain = env
    async with make_client() as c:
        r = await c.get("/api/v1/auth/me", headers={"Authorization": "Bearer mh_not-a-real-token"})
    assert r.status_code == 401


async def test_token_creation_and_revocation_are_audited_without_the_token(env):
    from app.core.security import hash_api_token

    make_client, domain = env
    async with make_client() as c:
        reg = await _register(c, f"audit@{domain}")
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        created = (await c.post("/api/v1/tokens", json={"scope": "write"}, headers=headers)).json()
        for _ in range(2):  # revoking an already revoked token records nothing new
            r = await c.delete(f"/api/v1/tokens/{created['id']}", headers=headers)
            assert r.status_code == 204

    async with db_session.SessionLocal() as s:
        rows = list(
            await s.scalars(
                sa.select(AuditEvent)
                .where(AuditEvent.action.like("token.%"))
                .order_by(AuditEvent.id)
            )
        )
    assert [row.action for row in rows] == ["token.created", "token.revoked"]
    assert rows[0].new_value == "write"
    for row in rows:
        assert row.actor_id == reg["user"]["id"]
        assert row.details["target"] == {"type": "api_token", "id": created["id"]}
        assert row.details["ip"]
    stored = json.dumps([row.details for row in rows])
    assert created["token"] not in stored
    assert hash_api_token(created["token"]) not in stored
    assert f"audit@{domain}" not in stored


async def test_password_reset_revokes_api_tokens(env, monkeypatch):
    make_client, domain = env
    links: list[str] = []

    async def _capture(*, to, name, token):
        links.append(token)

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    async with make_client() as c:
        reg = await _register(c, f"reset@{domain}")
        token_headers = await _working_token_headers(c, reg["access_token"])
        await c.post("/api/v1/auth/forgot-password", json={"email": f"reset@{domain}"})
        r = await c.post(
            "/api/v1/auth/reset-password",
            json={"token": links[-1], "password": "new-pass-456"},
        )
        assert r.status_code == 200, r.text
        r = await c.get("/api/v1/auth/me", headers=token_headers)
    assert r.status_code == 401


async def test_admin_force_logout_revokes_api_tokens(env):
    make_client, domain = env
    async with make_client() as c:
        admin = await _register(c, f"admin@{domain}")
        curator = await _register(c, f"cur@{domain}")
        token_headers = await _working_token_headers(c, curator["access_token"])
        r = await c.post(
            f"/api/v1/admin/users/{curator['user']['id']}/logout",
            headers={"Authorization": f"Bearer {admin['access_token']}"},
        )
        assert r.status_code == 204
        r = await c.get("/api/v1/auth/me", headers=token_headers)
    assert r.status_code == 401


async def test_only_a_live_sign_in_session_can_mint_api_tokens(env):
    from app.core.security import create_access_token

    make_client, domain = env
    async with make_client() as c:
        admin = await _register(c, f"admin@{domain}")
        curator = await _register(c, f"cur@{domain}")
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        cur_headers = {"Authorization": f"Bearer {curator['access_token']}"}
        r = await c.post(
            f"/api/v1/admin/users/{curator['user']['id']}/logout", headers=admin_headers
        )
        assert r.status_code == 204
        # The short-lived access token still reads, but can't mint a lasting credential.
        assert (await c.get("/api/v1/auth/me", headers=cur_headers)).status_code == 200
        r = await c.post("/api/v1/tokens", json={"scope": "write"}, headers=cur_headers)
        assert r.status_code == 401
        # Neither can an access token not bound to a session, nor an API token.
        unbound = create_access_token(
            user_id=admin["user"]["id"], role="admin", email=f"admin@{domain}"
        )
        r = await c.post(
            "/api/v1/tokens",
            json={"scope": "read"},
            headers={"Authorization": f"Bearer {unbound}"},
        )
        assert r.status_code == 401
        api_token = await c.post("/api/v1/tokens", json={"scope": "write"}, headers=admin_headers)
        assert api_token.status_code == 201
        r = await c.post(
            "/api/v1/tokens",
            json={"scope": "read"},
            headers={"Authorization": f"Bearer {api_token.json()['token']}"},
        )
        assert r.status_code == 401
