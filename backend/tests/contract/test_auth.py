"""Auth slice-1 tests: register (domain gate, bootstrap admin), login, /me.

Runs against the isolated ``*_test`` database (truncated between tests), so the
bootstrap-admin path (first user = auto-verified admin) is deterministic.
Skips if Postgres is unreachable.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, User
from app.repositories import users as users_repo
from scripts import seed_account

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def client(database_url, monkeypatch):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    # Reset the Redis singleton so the lockout code binds to this test's loop.
    import app.core.redis as redis_mod

    redis_mod._client = None

    # Allow a unique throwaway domain for this test run.
    domain = f"t{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)

    from fastapi import FastAPI
    from app.core.middleware import install_observability
    from app.routers import auth

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)

    async def _make_client():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test")

    yield _make_client, domain, db_session.SessionLocal

    # cleanup created users
    async with db_session.SessionLocal() as s:
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.commit()
    await engine.dispose()
    redis_mod._client = None


async def _register(c, email, password="pw-123456", **extra):
    return await c.post(
        "/api/v1/auth/register", json={"email": email, "password": password, **extra}
    )


async def _login(c, email, password="pw-123456"):
    return await c.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


async def test_register_login_me_flow(client):
    make_client, domain, _ = client
    email = f"alice@{domain}"
    async with await make_client() as c:
        # First user in a fresh domain bootstraps admin and is auto-verified, so
        # it can sign in immediately (register itself no longer returns a token).
        r = await _register(c, email, "s3cret-pass")
        assert r.status_code == 201, r.text

        r = await _login(c, email, "s3cret-pass")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["user"]["email"] == email
        assert body["user"]["role"] == "admin"
        token = body["access_token"]

        # me with the token
        r = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert r.json()["email"] == email


async def test_second_user_is_curator(client):
    make_client, domain, SessionLocal = client
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")  # bootstrap admin
        await _register(c, f"bob@{domain}")  # curator, needs verification
    async with SessionLocal() as s:
        bob = await s.scalar(sa.select(User).where(User.email == f"bob@{domain}"))
        assert bob.role == "curator"
        assert bob.email_verified is False


async def test_the_deploy_check_account_does_not_take_the_first_admin_role(client):
    make_client, domain, SessionLocal = client
    async with SessionLocal() as s:
        check = f"admin-1@{users_repo.DEPLOY_CHECK_DOMAIN}"
        s.add(User(email=check, role="admin", is_active=False))
        await s.commit()
    async with await make_client() as c:
        assert (await _register(c, f"first@{domain}")).status_code == 201
    async with SessionLocal() as s:
        first = await users_repo.get_by_email(s, f"first@{domain}")
    assert (first.role, first.email_verified) == ("admin", True)


@pytest.mark.parametrize("profile", ["production", "demo"])
@pytest.mark.parametrize(
    "address", ["https://harmonize.example.org", "http://harmonizer.internal:8080"]
)
async def test_sign_up_waits_for_an_administrator_where_others_can_reach_it(
    client, monkeypatch, address, profile
):
    make_client, domain, SessionLocal = client
    monkeypatch.setattr(settings_mod.settings, "app_base_url", address)
    monkeypatch.setattr(settings_mod.settings, "deployment_profile", profile)
    async with SessionLocal() as s:
        # Left by an earlier deployment's check; it must not count.
        check = f"admin-1@{users_repo.DEPLOY_CHECK_DOMAIN}"
        s.add(User(email=check, role="admin", is_active=False))
        await s.commit()

    async with await make_client() as c:
        refused = await _register(c, f"stranger@{domain}")
        assert refused.status_code == 403, refused.text
        assert "--profile seed run --rm seed" in refused.json()["error"]["message"]

        async with SessionLocal() as s:
            assert await users_repo.get_by_email(s, f"stranger@{domain}") is None
            s.add(User(email=f"operator@{domain}", role="admin"))
            await s.commit()
        accepted = await _register(c, f"stranger@{domain}")
        assert accepted.status_code == 201, accepted.text
    async with SessionLocal() as s:
        stranger = await users_repo.get_by_email(s, f"stranger@{domain}")
    assert (stranger.role, stranger.email_verified) == ("curator", False)


async def test_nobody_can_register_at_the_deploy_check_domain(client):
    make_client, _, SessionLocal = client
    email = f"Admin-1@{users_repo.DEPLOY_CHECK_DOMAIN.upper()}"
    async with await make_client() as c:
        r = await _register(c, email)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "EMAIL_TAKEN")
    async with SessionLocal() as s:
        assert await users_repo.get_by_email(s, email) is None


async def test_untrusted_domain_registers_pending(client):
    make_client, domain, SessionLocal = client
    async with await make_client() as c:
        # A trusted-domain user bootstraps the admin so the next isn't bootstrap.
        await _register(c, f"admin@{domain}")
        # Registration is open: an untrusted domain still succeeds, but the
        # account lands unapproved (an admin must approve before first sign-in).
        r = await _register(c, "x@gmail.com")
        assert r.status_code == 201, r.text
    async with SessionLocal() as s:
        u = await s.scalar(sa.select(User).where(User.email == "x@gmail.com"))
        assert u is not None
        assert u.role == "curator"
        assert u.approved is False


async def test_wildcard_domain_auto_approves_but_still_requires_verification(
    client, monkeypatch
):
    make_client, domain, SessionLocal = client
    monkeypatch.setattr(
        settings_mod.settings, "allowed_email_domains", "*", raising=False
    )
    email = "open-registration@gmail.com"
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        registered = await _register(c, email)
        assert registered.status_code == 201
        assert "verify" in registered.json()["message"].lower()

        blocked = await c.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "pw-123456"},
        )
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

    async with SessionLocal() as s:
        user = await s.scalar(sa.select(User).where(User.email == email))
        assert user is not None
        assert user.approved is True
        assert user.email_verified is False


async def test_duplicate_email_conflict(client):
    make_client, domain, _ = client
    email = f"dup@{domain}"
    async with await make_client() as c:
        await c.post("/api/v1/auth/register", json={"email": email, "password": "pw-123456"})
        r = await c.post("/api/v1/auth/register", json={"email": email, "password": "pw-123456"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "EMAIL_TAKEN"


async def test_bad_password_rejected(client):
    make_client, domain, _ = client
    email = f"carol@{domain}"
    async with await make_client() as c:
        await c.post("/api/v1/auth/register", json={"email": email, "password": "right-pass"})
        r = await c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-pass"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "AUTH_FAILED"


async def test_login_fails_closed_when_lockout_store_is_unavailable(client, monkeypatch):
    make_client, domain, _ = client
    email = f"redis-down@{domain}"

    def unavailable_redis():
        raise RuntimeError("redis unavailable")

    import app.routers.auth as auth_mod

    async with await make_client() as c:
        await c.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "right-pass"},
        )
        monkeypatch.setattr(auth_mod, "get_redis", unavailable_redis)
        responses = [await _login(c, email, pw) for pw in ("right-pass", "wrong-pass")]

    # The same answer for both, so an outage can't be used to test passwords.
    for response in responses:
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "set-cookie" not in response.headers


async def _seed(monkeypatch, maker, *args: str) -> None:
    """Run the seed command as the operator does, against the test database."""
    monkeypatch.setattr(seed_account, "SessionLocal", maker)
    monkeypatch.setattr(sys, "argv", ["seed_account", *args])
    for name in ("SEED_EMAIL", "SEED_PASSWORD", "SEED_ROLE"):
        monkeypatch.delenv(name, raising=False)
    await asyncio.to_thread(seed_account.main)


async def test_seeding_an_unverified_account_lets_its_owner_in(client, monkeypatch, capsys):
    make_client, domain, maker = client
    email = "never-got-the-email@gmail.com"  # untrusted domain: also unapproved
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        await _register(c, email, "right-pass")
        blocked = await _login(c, email, "right-pass")
        assert blocked.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

        await _seed(
            monkeypatch, maker, "--email", email, "--password", "other-pass", "--role", "admin"
        )
        assert "marked as verified and approved" in capsys.readouterr().out

        assert (await _login(c, email, "other-pass")).status_code == 401
        allowed = await _login(c, email, "right-pass")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["user"]["role"] == "curator"


async def test_seeding_needs_a_password_only_to_create_an_account(client, monkeypatch):
    make_client, domain, maker = client
    email = f"unverified@{domain}"
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        await _register(c, email, "right-pass")
        await _seed(monkeypatch, maker, "--email", email)
        assert (await _login(c, email, "right-pass")).status_code == 200

        # A mistyped address creates nothing.
        with pytest.raises(SystemExit, match="No account"):
            await _seed(monkeypatch, maker, "--email", f"mistyped@{domain}")
    async with maker() as s:
        assert await users_repo.get_by_email(s, f"mistyped@{domain}") is None


async def test_concurrent_wrong_passwords_stop_at_lockout_limit(client):
    make_client, domain, _ = client
    email = f"race@{domain}"
    limit = settings_mod.settings.login_max_failures
    async with await make_client() as c:
        await _register(c, email, "right-pass")
        responses = await asyncio.gather(
            *(_login(c, email, "wrong-pass") for _ in range(limit * 3))
        )
        statuses = [r.status_code for r in responses]
        assert statuses.count(401) == limit
        assert statuses.count(429) == limit * 2
        assert (await _login(c, email, "right-pass")).status_code == 429


async def test_correct_password_resets_lockout_count_even_if_unverified(client):
    make_client, domain, _ = client
    email = f"pending@{domain}"
    limit = settings_mod.settings.login_max_failures
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        await _register(c, email, "right-pass")  # curator, not verified yet
        for _ in range(2):
            for _ in range(limit - 1):
                assert (await _login(c, email, "wrong-pass")).status_code == 401
            r = await _login(c, email, "right-pass")
            assert r.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


async def test_zero_lockout_limit_still_evaluates_one_attempt(client, monkeypatch):
    make_client, domain, _ = client
    monkeypatch.setattr(settings_mod.settings, "login_max_failures", 0)
    email = f"zero@{domain}"
    async with await make_client() as c:
        await _register(c, email, "right-pass")
        assert (await _login(c, email, "right-pass")).status_code == 200
        assert (await _login(c, email, "wrong-pass")).status_code == 401
        assert (await _login(c, email, "right-pass")).status_code == 429


async def test_lockout_counter_without_expiry_gets_one(client):
    import app.core.redis as redis_mod

    make_client, domain, _ = client
    email = f"stuck@{domain}"
    key = f"login:fail:{email}"
    async with await make_client() as c:
        await _register(c, email, "right-pass")
        r = redis_mod.get_redis()
        await r.set(key, 1)  # a counter whose EXPIRE never landed
        await _login(c, email, "wrong-pass")
        assert await r.ttl(key) > 0


async def _audit_rows(maker, action: str) -> list[AuditEvent]:
    async with maker() as s:
        return list(
            await s.scalars(
                sa.select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
            )
        )


async def test_sign_ins_are_audited_without_secrets(client):
    make_client, domain, maker = client
    email = f"audited@{domain}"
    limit = settings_mod.settings.login_max_failures
    async with await make_client() as c:
        await _register(c, email, "right-pass")  # bootstrap admin, verified
        await _register(c, f"unverified@{domain}", "right-pass")
        await _register(c, f"disabled@{domain}", "right-pass")
        await _register(c, "pending@gmail.com", "right-pass")  # untrusted domain
        async with maker() as s:
            await s.execute(
                sa.update(User)
                .where(User.email.in_([f"disabled@{domain}", "pending@gmail.com"]))
                .values(email_verified=True)
            )
            await s.execute(
                sa.update(User).where(User.email == f"disabled@{domain}").values(is_active=False)
            )
            await s.commit()
        assert (await _login(c, email, "right-pass")).status_code == 200
        assert (await _login(c, f"ghost@{domain}", "ghost-pass")).status_code == 401
        for blocked in (f"unverified@{domain}", f"disabled@{domain}", "pending@gmail.com"):
            assert (await _login(c, blocked, "wrong-pass")).status_code == 401
        statuses = [(await _login(c, email, "wrong-pass")).status_code for _ in range(limit + 2)]
    assert statuses == [401] * limit + [429, 429]

    async with maker() as s:
        user_id = await s.scalar(sa.select(User.id).where(User.email == email))
    [signed_in] = await _audit_rows(maker, "auth.sign_in")
    failed = await _audit_rows(maker, "auth.sign_in_failed")
    assert signed_in.actor_id == user_id
    assert signed_in.details["ip"]
    # One row per attempt the lockout counted; locked attempts, the address
    # with no account and accounts that can't sign in yet leave nothing.
    assert [row.actor_id for row in failed] == [user_id] * limit
    stored = json.dumps([row.details for row in (signed_in, *failed)])
    for secret in ("right-pass", "wrong-pass", "ghost", email):
        assert secret not in stored


async def test_me_requires_token(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        r = await c.get("/api/v1/auth/me")
    assert r.status_code == 401


# ── Slice 2: refresh / logout / sessions ─────────────────────────────────────
async def test_login_sets_refresh_cookie(client):
    from app.core.security import REFRESH_COOKIE

    make_client, domain, _ = client
    async with await make_client() as c:
        await _register(c, f"cook@{domain}")  # bootstrap admin, auto-verified
        r = await _login(c, f"cook@{domain}")
        assert r.status_code == 200
        assert REFRESH_COOKIE in c.cookies


async def test_refresh_rotates_and_returns_access(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        await _register(c, f"refr@{domain}")
        await _login(c, f"refr@{domain}")
        r = await c.post("/api/v1/auth/refresh")
        assert r.status_code == 200, r.text
        assert r.json()["access_token"]


async def test_logout_revokes_refresh(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        await _register(c, f"out@{domain}")
        await _login(c, f"out@{domain}")
        r = await c.post("/api/v1/auth/logout")
        assert r.status_code == 204
        # Cookie is cleared, and even a stale refresh token is now rejected.
        r = await c.post("/api/v1/auth/refresh")
        assert r.status_code == 401


async def test_sessions_list_and_revoke(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        reg = await _register(c, f"sess@{domain}")
        assert reg.status_code == 201
        login = await _login(c, f"sess@{domain}")
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # A second login creates a second session for the same user.
        async with await make_client() as c2:
            await c2.post(
                "/api/v1/auth/login",
                json={"email": f"sess@{domain}", "password": "pw-123456"},
            )

        r = await c.get("/api/v1/auth/sessions", headers=headers)
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) >= 2
        assert any(s["current"] for s in rows)

        # Revoke a non-current session.
        other = next(s for s in rows if not s["current"])
        r = await c.delete(f"/api/v1/auth/sessions/{other['id']}", headers=headers)
        assert r.status_code == 204

        r = await c.get("/api/v1/auth/sessions", headers=headers)
        assert all(s["id"] != other["id"] for s in r.json())


async def test_refresh_without_cookie_rejected(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        r = await c.post("/api/v1/auth/refresh")
    assert r.status_code == 401


# ── Slice 3: email verification + password reset ─────────────────────────────
async def test_login_blocked_until_verified(client, monkeypatch):
    make_client, domain, _ = client
    sent: list[dict] = []

    async def _capture(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr("app.routers.auth.send_verification_email", _capture)
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")  # bootstrap admin (no email sent)
        await _register(c, f"newbie@{domain}")  # curator -> needs verification
        r = await _login(c, f"newbie@{domain}")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"
    assert sent  # a verification email was attempted for the curator


async def test_verify_email_then_login(client, monkeypatch):
    make_client, domain, _ = client
    tokens: list[str] = []

    async def _capture(*, to, name, token):
        tokens.append(token)

    monkeypatch.setattr("app.routers.auth.send_verification_email", _capture)
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        await _register(c, f"vfy@{domain}")
        r = await c.post("/api/v1/auth/verify-email", json={"token": tokens[-1]})
        assert r.status_code == 200, r.text
        r = await _login(c, f"vfy@{domain}")
        assert r.status_code == 200, r.text
        assert r.json()["access_token"]


async def test_verify_email_bad_token(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        r = await c.post("/api/v1/auth/verify-email", json={"token": "not-a-jwt"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_TOKEN"


async def test_forgot_and_reset_password(client, monkeypatch):
    make_client, domain, _ = client
    reset_tokens: list[str] = []

    async def _capture(*, to, name, token):
        reset_tokens.append(token)

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    async with await make_client() as c:
        await _register(c, f"admin@{domain}", "old-pass-123")  # admin, auto-verified

        r = await c.post("/api/v1/auth/forgot-password", json={"email": f"admin@{domain}"})
        assert r.status_code == 200
        assert reset_tokens

        r = await c.post(
            "/api/v1/auth/reset-password",
            json={"token": reset_tokens[-1], "password": "new-pass-456"},
        )
        assert r.status_code == 200, r.text

        # Old password no longer works; the new one does.
        assert (await _login(c, f"admin@{domain}", "old-pass-123")).status_code == 401
        assert (await _login(c, f"admin@{domain}", "new-pass-456")).status_code == 200


async def test_reset_token_single_use(client, monkeypatch):
    make_client, domain, _ = client
    reset_tokens: list[str] = []

    async def _capture(*, to, name, token):
        reset_tokens.append(token)

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    async with await make_client() as c:
        await _register(c, f"admin@{domain}", "old-pass-123")
        await c.post("/api/v1/auth/forgot-password", json={"email": f"admin@{domain}"})
        token = reset_tokens[-1]
        # First use succeeds.
        r = await c.post("/api/v1/auth/reset-password", json={"token": token, "password": "new-pass-456"})
        assert r.status_code == 200
        # Re-using the same link fails (it's bound to the old password's fingerprint).
        r = await c.post("/api/v1/auth/reset-password", json={"token": token, "password": "another-789"})
        assert r.status_code == 400
        assert r.json()["error"]["code"] == "INVALID_TOKEN"


async def test_forgot_password_unknown_email_is_silent(client):
    make_client, domain, _ = client
    async with await make_client() as c:
        r = await c.post(
            "/api/v1/auth/forgot-password", json={"email": f"ghost@{domain}"}
        )
    # No account enumeration: same 200 + message whether or not the user exists.
    assert r.status_code == 200


async def test_session_revocation_and_password_reset_are_audited(client, monkeypatch):
    make_client, domain, maker = client
    reset_tokens: list[str] = []

    async def _capture(*, to, name, token):
        reset_tokens.append(token)

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    email = f"rotate@{domain}"
    async with await make_client() as c:
        await _register(c, email, "old-pass-123")
        login = await _login(c, email, "old-pass-123")
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        async with await make_client() as other_device:
            await _login(other_device, email, "old-pass-123")
        sessions = (await c.get("/api/v1/auth/sessions", headers=headers)).json()
        other = next(s for s in sessions if not s["current"])
        for _ in range(2):  # revoking an already revoked session records nothing new
            r = await c.delete(f"/api/v1/auth/sessions/{other['id']}", headers=headers)
            assert r.status_code == 204
        await c.post("/api/v1/auth/forgot-password", json={"email": email})
        r = await c.post(
            "/api/v1/auth/reset-password",
            json={"token": reset_tokens[-1], "password": "new-pass-456"},
        )
        assert r.status_code == 200

    [revoked] = await _audit_rows(maker, "auth.session_revoked")
    [reset] = await _audit_rows(maker, "auth.password_reset")
    assert revoked.details["target"] == {"type": "session", "id": other["id"]}
    assert reset.actor_id == revoked.actor_id is not None
    assert reset.details["ip"]
    assert "new-pass-456" not in json.dumps(reset.details)


async def test_reset_and_verification_mail_is_capped_per_recipient(client, monkeypatch):
    make_client, domain, _ = client
    sent: list[str] = []

    async def _capture(*, to, name, token):
        sent.append(to)

    monkeypatch.setattr("app.routers.auth.send_verification_email", _capture)
    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    monkeypatch.setattr(settings_mod.settings, "emails_per_recipient_per_hour", 1)
    email, ghost = f"flood@{domain}", f"ghost@{domain}"
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        await _register(c, email)  # curator, not verified yet
        sent.clear()
        forgot = [
            await c.post("/api/v1/auth/forgot-password", json={"email": email})
            for _ in range(2)
        ]
        resend = await c.post("/api/v1/auth/resend-verification", json={"email": email})
        ghost_forgot = await c.post("/api/v1/auth/forgot-password", json={"email": ghost})
        ghost_resend = await c.post(
            "/api/v1/auth/resend-verification", json={"email": ghost}
        )
        # Both endpoints share one cooldown per address.
        assert sent == [email]
        # Sent, refused and unknown-address requests look the same.
        assert {r.status_code for r in [*forgot, resend, ghost_forgot, ghost_resend]} == {200}
        assert forgot[0].json() == forgot[1].json() == ghost_forgot.json()
        assert resend.json() == ghost_resend.json()

        def redis_down():
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr("app.routers.auth.get_redis", redis_down)
        await c.post("/api/v1/auth/forgot-password", json={"email": email})
    assert sent == [email, email]  # fails open, like the rate limiter


async def test_refused_requests_do_not_extend_the_email_cooldown(client, monkeypatch):
    make_client, domain, _ = client
    sent: list[str] = []

    async def _capture(*, to, name, token):
        sent.append(to)

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture)
    # 1800 an hour = one email every 2 seconds.
    monkeypatch.setattr(settings_mod.settings, "emails_per_recipient_per_hour", 1800)
    email = f"victim@{domain}"
    async with await make_client() as c:
        await _register(c, email)

        async def forgot():
            r = await c.post("/api/v1/auth/forgot-password", json={"email": email})
            assert r.status_code == 200

        await forgot()
        start = time.monotonic()
        while time.monotonic() - start < 1.2:  # someone keeps asking meanwhile
            await forgot()
            await asyncio.sleep(0.2)
        assert sent == [email]
        await asyncio.sleep(max(0.0, 2.5 - (time.monotonic() - start)))
        await forgot()
    assert sent == [email, email]


async def test_admins_hear_of_a_pending_signup_only_once_it_is_verified(
    client, monkeypatch
):
    make_client, domain, SessionLocal = client
    links: dict[str, str] = {}
    notified: list[str] = []

    async def _capture_link(*, to, name, token):
        links[to] = token  # latest verification or reset link per address

    async def _capture_notice(*, to, applicant_email, applicant_name):
        notified.append(applicant_email)

    monkeypatch.setattr("app.routers.auth.send_verification_email", _capture_link)
    monkeypatch.setattr("app.routers.auth.send_password_reset_email", _capture_link)
    monkeypatch.setattr("app.routers.auth.send_admin_new_signup_email", _capture_notice)
    trusted = f"trusted@{domain}"
    by_link, by_reset, rejected = (
        f"{name}@untrusted-{domain}" for name in ("link", "reset", "rejected")
    )
    async with await make_client() as c:
        await _register(c, f"admin@{domain}")
        for email in (trusted, by_link, by_reset, rejected):
            assert (await _register(c, email)).status_code == 201
        assert notified == []
        async with SessionLocal() as s:
            await s.execute(
                sa.update(User).where(User.email == rejected).values(is_active=False)
            )
            await s.commit()

        # Approved and deactivated accounts aren't announced.
        for email in (trusted, rejected):
            r = await c.post("/api/v1/auth/verify-email", json={"token": links[email]})
            assert r.status_code == 200, r.text
        # Parallel clicks on one link announce the account once, even when every
        # click reads the account before any of them commits.
        real_get_by_id = users_repo.get_by_id

        async def slow_get_by_id(db, user_id):
            user = await real_get_by_id(db, user_id)
            await asyncio.sleep(0.5)
            return user

        with monkeypatch.context() as m:
            m.setattr(users_repo, "get_by_id", slow_get_by_id)
            clicks = await asyncio.gather(
                *(
                    c.post("/api/v1/auth/verify-email", json={"token": links[by_link]})
                    for _ in range(5)
                )
            )
        assert {r.status_code for r in clicks} == {200}
        # Confirming the inbox through a password reset counts as verifying.
        await c.post("/api/v1/auth/forgot-password", json={"email": by_reset})
        r = await c.post(
            "/api/v1/auth/reset-password",
            json={"token": links[by_reset], "password": "new-pass-456"},
        )
        assert r.status_code == 200, r.text
    assert notified == [by_link, by_reset]
