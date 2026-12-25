"""Complete HTTP contract coverage for all remaining Admin router endpoints.

Covers every endpoint in ``app.routers.admin`` that was previously exercised
only via repository tests or not yet covered by direct HTTP contracts:
  - POST /api/v1/admin/users/{id}/approve & /reject (incl. self-reject guard)
  - POST /api/v1/admin/users/{id}/approve-admin & /reject-admin
  - POST /api/v1/admin/users/{id}/logout (force-revoke all active sessions)
  - POST & DELETE /api/v1/admin/schema-aliases/entry (+ duplicate 409, export)
  - POST & GET /api/v1/admin/schema-aliases (dictionary upload + status)
  - POST /api/v1/admin/schema-versions/{id}/promote
  - GET  /api/v1/admin/learned-decisions/candidates & /shared
  - POST /api/v1/admin/learned-decisions/promote, /review (dismiss/promote), /unpromote
"""

from __future__ import annotations

import threading
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import (
    AuditEvent,
    LearnedDecision,
    LearnedDecisionDismissal,
    SchemaVersion,
    User,
)
from app.repositories import learned_decisions as ld_repo
from app.routers import admin as admin_router

from _authflow import register_and_login

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def admin_env(database_url, tmp_path, monkeypatch):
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

    domain = f"adm{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)

    # Isolate filesystem-backed schema/alias stores so tests never mutate repo data/.
    monkeypatch.setattr(admin_router, "SCHEMA_STORE", tmp_path / "versions")
    monkeypatch.setattr(admin_router, "ALIAS_STORE", tmp_path / "aliases")
    monkeypatch.setattr(admin_router, "ALIAS_FILE", tmp_path / "aliases" / "current.alias.csv")
    from app.engine_adapter import schema_dicts

    monkeypatch.setattr(schema_dicts, "_ADMIN_ALIAS", tmp_path / "aliases" / "current.alias.csv")
    schema_dicts._invalidate()

    from fastapi import FastAPI
    from app.core.middleware import install_observability
    from app.routers import auth

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(admin_router.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    created_schema_labels: list[str] = []
    created_source_keys: list[str] = []

    yield make_client, domain, created_schema_labels, created_source_keys

    async with db_session.SessionLocal() as s:
        if created_source_keys:
            await s.execute(
                sa.delete(LearnedDecision).where(
                    LearnedDecision.source_key.in_(created_source_keys)
                )
            )
            await s.execute(
                sa.delete(LearnedDecisionDismissal).where(
                    LearnedDecisionDismissal.source_key.in_(created_source_keys)
                )
            )
        if created_schema_labels:
            await s.execute(
                sa.delete(SchemaVersion).where(
                    SchemaVersion.label.in_(created_schema_labels)
                )
            )
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.execute(sa.delete(User).where(User.email.like(f"%@untrusted-{domain}")))
        await s.commit()
    schema_dicts._invalidate()
    await engine.dispose()
    redis_mod._client = None


async def test_admin_user_approval_rejection_admin_requests_and_force_logout(admin_env):
    make_client, domain, _, _ = admin_env
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        assert admin["user"]["role"] == "admin"
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}

        # 1. Pending untrusted-domain accounts: approve one, reject another.
        untrusted = f"untrusted-{domain}"
        r = await c.post(
            "/api/v1/auth/register",
            json={"email": f"pending1@{untrusted}", "password": "pw-123456"},
        )
        assert r.status_code == 201
        r = await c.post(
            "/api/v1/auth/register",
            json={"email": f"pending2@{untrusted}", "password": "pw-123456"},
        )
        assert r.status_code == 201

        users = (await c.get("/api/v1/admin/users", headers=hdr)).json()
        p1 = next(u for u in users if u["email"] == f"pending1@{untrusted}")
        p2 = next(u for u in users if u["email"] == f"pending2@{untrusted}")
        assert p1["approved"] is False

        r = await c.post(f"/api/v1/admin/users/{p1['id']}/approve", headers=hdr)
        assert r.status_code == 200
        assert r.json()["approved"] is True

        r = await c.post(f"/api/v1/admin/users/{p2['id']}/reject", headers=hdr)
        assert r.status_code == 200
        assert r.json()["is_active"] is False

        # Self-reject is forbidden.
        r = await c.post(f"/api/v1/admin/users/{admin['user']['id']}/reject", headers=hdr)
        assert r.status_code == 403

        # 2. Curator admin-access requests: approve-admin & reject-admin.
        async with make_client() as c_cur1, make_client() as c_cur2:
            cur1 = await register_and_login(c_cur1, f"cur1@{domain}")
            cur2 = await register_and_login(c_cur2, f"cur2@{domain}")
            h1 = {"Authorization": f"Bearer {cur1['access_token']}"}
            h2 = {"Authorization": f"Bearer {cur2['access_token']}"}

            assert (await c_cur1.post("/api/v1/auth/request-admin", headers=h1)).status_code == 200
            assert (await c_cur2.post("/api/v1/auth/request-admin", headers=h2)).status_code == 200

            # Curator cannot approve their own admin request.
            r = await c_cur1.post(f"/api/v1/admin/users/{cur1['user']['id']}/approve-admin", headers=h1)
            assert r.status_code == 403

            # Admin approves cur1 -> becomes admin; rejects cur2 -> stays curator.
            r = await c.post(f"/api/v1/admin/users/{cur1['user']['id']}/approve-admin", headers=hdr)
            assert r.status_code == 200
            assert r.json()["role"] == "admin"
            assert r.json()["admin_requested"] is False

            r = await c.post(f"/api/v1/admin/users/{cur2['user']['id']}/reject-admin", headers=hdr)
            assert r.status_code == 200
            assert r.json()["role"] == "curator"
            assert r.json()["admin_requested"] is False

            # 3. Force-logout revokes cur2's active refresh session immediately.
            r = await c.post(f"/api/v1/admin/users/{cur2['user']['id']}/logout", headers=hdr)
            assert r.status_code == 204
            assert (await c_cur2.post("/api/v1/auth/refresh")).status_code == 401


async def test_admin_alias_entry_lifecycle_and_schema_version_promote(admin_env):
    make_client, domain, created_labels, _ = admin_env
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        curator = await register_and_login(c, f"cur@{domain}")
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}
        cur_hdr = {"Authorization": f"Bearer {curator['access_token']}"}

        # Pick a valid target field from /schema-fields.
        fields_resp = await c.get("/api/v1/admin/schema-fields", headers=hdr)
        assert fields_resp.status_code == 200
        valid_field = fields_resp.json()["fields"][0]

        nick = f"custom_col_{uuid.uuid4().hex[:8]}"

        # Curator forbidden on alias entry add.
        r = await c.post(
            "/api/v1/admin/schema-aliases/entry",
            json={"source": nick, "field_name": valid_field},
            headers=cur_hdr,
        )
        assert r.status_code == 403

        # Admin adds custom alias -> 201; duplicate -> 409.
        r = await c.post(
            "/api/v1/admin/schema-aliases/entry",
            json={"source": nick, "field_name": valid_field},
            headers=hdr,
        )
        assert r.status_code == 201
        r = await c.post(
            "/api/v1/admin/schema-aliases/entry",
            json={"source": nick, "field_name": valid_field},
            headers=hdr,
        )
        assert r.status_code == 409

        # Appears in entries & custom CSV export.
        entries = (await c.get(f"/api/v1/admin/schema-aliases/entries?q={nick}", headers=hdr)).json()
        assert any(e["source"] == nick and e["field_name"] == valid_field for e in entries["entries"])
        exported = await c.get("/api/v1/admin/schema-aliases/export?scope=custom", headers=hdr)
        assert exported.status_code == 200
        assert nick in exported.text

        # Admin deletes custom alias -> 200; deleting again -> 404.
        r = await c.delete(
            "/api/v1/admin/schema-aliases/entry",
            params={"source": nick, "field_name": valid_field},
            headers=hdr,
        )
        assert r.status_code == 200
        r = await c.delete(
            "/api/v1/admin/schema-aliases/entry",
            params={"source": nick, "field_name": valid_field},
            headers=hdr,
        )
        assert r.status_code == 404

        # Upload a non-current schema version, then explicitly promote it.
        v_label = f"vtest-{uuid.uuid4().hex[:6]}"
        created_labels.append(v_label)
        upload = await c.post(
            "/api/v1/admin/schema-versions",
            params={"label": v_label, "target_schema": "cbioportal", "promote": "false"},
            files={"file": ("schema.csv", b"col.name,col.class\nAGE,numeric\n", "text/csv")},
            headers=hdr,
        )
        assert upload.status_code == 201
        ver = upload.json()
        assert ver["is_current"] is False

        promoted = await c.post(
            f"/api/v1/admin/schema-versions/{ver['id']}/promote",
            headers=hdr,
        )
        assert promoted.status_code == 200
        assert promoted.json() == {"id": ver["id"], "label": v_label, "is_current": True}

        # Restore original v1 if present so shared test DB keeps baseline current version.
        versions = (
            await c.get("/api/v1/admin/schema-versions", params={"target_schema": "cbioportal"}, headers=hdr)
        ).json()
        v1 = next((v for v in versions if v["label"] == "v1"), None)
        if v1:
            await c.post(f"/api/v1/admin/schema-versions/{v1['id']}/promote", headers=hdr)


async def test_audit_names_the_version_a_promote_replaced_and_the_removed_alias(admin_env):
    make_client, domain, created_labels, _ = admin_env
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}
        labels = [f"vtest-{uuid.uuid4().hex[:6]}" for _ in range(3)]
        created_labels.extend(labels)
        ids = []
        for label, promote in zip(labels, ("true", "true", "false")):
            r = await c.post(
                "/api/v1/admin/schema-versions",
                params={"label": label, "target_schema": "cbioportal", "promote": promote},
                files={"file": ("schema.csv", b"col.name,col.class\nAGE,numeric\n", "text/csv")},
                headers=hdr,
            )
            assert r.status_code == 201
            ids.append(r.json()["id"])
        r = await c.post(f"/api/v1/admin/schema-versions/{ids[2]}/promote", headers=hdr)
        assert r.status_code == 200

        field = (await c.get("/api/v1/admin/schema-fields", headers=hdr)).json()["fields"][0]
        alias = {"source": f"custom_col_{uuid.uuid4().hex[:8]}", "field_name": field}
        r = await c.post("/api/v1/admin/schema-aliases/entry", json=alias, headers=hdr)
        assert r.status_code == 201
        r = await c.delete("/api/v1/admin/schema-aliases/entry", params=alias, headers=hdr)
        assert r.status_code == 200

    async with db_session.SessionLocal() as s:
        uploaded = await s.scalar(
            sa.select(AuditEvent).where(
                AuditEvent.action == "schema_version_upload",
                AuditEvent.new_value == f"cbioportal/{labels[1]} (promoted)",
            )
        )
        promoted = await s.scalar(
            sa.select(AuditEvent).where(AuditEvent.action == "schema_version_promote")
        )
        removed = await s.scalar(
            sa.select(AuditEvent).where(AuditEvent.action == "schema_alias_remove")
        )
    # Uploading with promote and promoting later both name the version replaced.
    for row, before, after in ((uploaded, 0, 1), (promoted, 1, 2)):
        assert (row.old_value, row.details["target_schema"]) == (labels[before], "cbioportal")
        assert row.details["before"] == {"id": ids[before], "label": labels[before]}
        assert row.details["after"] == {"id": ids[after], "label": labels[after]}
    assert promoted.new_value == labels[2]
    assert (removed.old_value, removed.new_value) == (f"{alias['source']} -> {field}", None)


async def test_admin_alias_dictionary_upload_is_parsed_off_the_event_loop(admin_env, monkeypatch):
    make_client, domain, _, _ = admin_env
    parsed_on_loop: list[bool] = []
    alias_rows = admin_router._alias_rows

    def spy(raw: bytes):
        parsed_on_loop.append(threading.current_thread() is threading.main_thread())
        return alias_rows(raw)

    monkeypatch.setattr(admin_router, "_alias_rows", spy)
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}

        uploaded = await c.post(
            "/api/v1/admin/schema-aliases",
            files={"file": ("aliases.csv", b"field,aliases\nsex,gender|sex at birth\n", "text/csv")},
            headers=hdr,
        )
        status = await c.get("/api/v1/admin/schema-aliases", headers=hdr)

    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json() == {"present": True, "alias_count": 2, "field_count": 1}
    assert status.json() == {"present": True, "alias_count": 2, "field_count": 1}
    assert parsed_on_loop == [False]


async def test_admin_learned_decisions_candidates_promote_review_and_unpromote(admin_env):
    make_client, domain, _, created_keys = admin_env
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        curator = await register_and_login(c, f"cur@{domain}")
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}
        cur_hdr = {"Authorization": f"Bearer {curator['access_token']}"}

        key_promote = f"col_promote_{uuid.uuid4().hex[:8]}"
        key_dismiss = f"col_dismiss_{uuid.uuid4().hex[:8]}"
        created_keys.extend([key_promote, key_dismiss])

        async with db_session.SessionLocal() as s:
            await ld_repo.record_personal(
                s,
                owner_id=curator["user"]["id"],
                kind="schema",
                target_schema="omicsmlprepo_cbio",
                source_key=key_promote,
                decision="accept",
                target_field="sex",
            )
            await ld_repo.record_personal(
                s,
                owner_id=curator["user"]["id"],
                kind="schema",
                target_schema="omicsmlprepo_cbio",
                source_key=key_dismiss,
                decision="accept",
                target_field="age_at_diagnosis",
            )
            await s.commit()

        # Curator forbidden on candidates endpoint.
        assert (await c.get("/api/v1/admin/learned-decisions/candidates", headers=cur_hdr)).status_code == 403

        # Admin lists candidates -> sees both.
        cand_resp = await c.get(
            "/api/v1/admin/learned-decisions/candidates",
            params={"target_schema": "omicsmlprepo_cbio"},
            headers=hdr,
        )
        assert cand_resp.status_code == 200
        cand_keys = {row["source_key"] for row in cand_resp.json()["candidates"]}
        assert {key_promote, key_dismiss} <= cand_keys

        # Promote first candidate via /promote.
        prom = await c.post(
            "/api/v1/admin/learned-decisions/promote",
            json={
                "kind": "schema",
                "target_schema": "omicsmlprepo_cbio",
                "source_key": key_promote,
                "decision": "accept",
                "target_field": "sex",
            },
            headers=hdr,
        )
        assert prom.status_code == 200
        shared_id = prom.json()["promoted"]["id"]

        # Verify /shared lists it.
        shared = (await c.get("/api/v1/admin/learned-decisions/shared", headers=hdr)).json()
        assert any(row["id"] == shared_id and row["source_key"] == key_promote for row in shared["shared"])

        # Dismiss second candidate via /review -> disappears from candidates.
        rev = await c.post(
            "/api/v1/admin/learned-decisions/review",
            json={
                "action": "dismiss",
                "candidates": [
                    {
                        "kind": "schema",
                        "target_schema": "omicsmlprepo_cbio",
                        "source_key": key_dismiss,
                        "decision": "accept",
                        "target_field": "age_at_diagnosis",
                    }
                ],
            },
            headers=hdr,
        )
        assert rev.status_code == 200
        assert rev.json()["action"] == "dismiss"
        assert rev.json()["count"] == 1

        after_dismiss = (
            await c.get(
                "/api/v1/admin/learned-decisions/candidates",
                params={"target_schema": "omicsmlprepo_cbio"},
                headers=hdr,
            )
        ).json()
        after_keys = {row["source_key"] for row in after_dismiss["candidates"]}
        assert key_dismiss not in after_keys
        assert key_promote not in after_keys

        # Unpromote via /unpromote -> removed from /shared.
        unprom = await c.post(
            "/api/v1/admin/learned-decisions/unpromote",
            json={"ids": [shared_id]},
            headers=hdr,
        )
        assert unprom.status_code == 200
        shared_after = (await c.get("/api/v1/admin/learned-decisions/shared", headers=hdr)).json()
        assert not any(row["id"] == shared_id for row in shared_after["shared"])


async def test_admin_review_rejects_a_promotion_batch_with_conflicting_candidates(admin_env):
    make_client, domain, _, created_keys = admin_env
    async with make_client() as c:
        admin = await register_and_login(c, f"root@{domain}")
        hdr = {"Authorization": f"Bearer {admin['access_token']}"}
        key = f"col_conflict_{uuid.uuid4().hex[:8]}"
        other = f"col_single_{uuid.uuid4().hex[:8]}"
        created_keys.extend([key, other])

        def candidate(source_key: str, field: str, target_schema: str = "omicsmlprepo_cbio") -> dict:
            return {
                "kind": "schema",
                "target_schema": target_schema,
                "source_key": source_key,
                "decision": "accept",
                "target_field": field,
            }

        async def review(action: str, candidates: list[dict]) -> httpx.Response:
            return await c.post(
                "/api/v1/admin/learned-decisions/review",
                json={"action": action, "candidates": candidates},
                headers=hdr,
            )

        async def shared_targets() -> set[tuple[str, str]]:
            shared = (await c.get("/api/v1/admin/learned-decisions/shared", headers=hdr)).json()
            return {
                (row["source_key"], row["target_field"])
                for row in shared["shared"]
                if row["source_key"] in (key, other)
            }

        conflicting = [
            candidate(key, "sex"),
            candidate(key, "gender_identity", " OMICSMLPREPO_CBIO"),
            candidate(other, "age"),
        ]
        r = await review("promote", conflicting)
        assert r.status_code == 422
        error = r.json()["error"]
        assert key in error["message"]
        assert error["details"]["conflicts"] == [
            {"kind": "schema", "target_schema": "omicsmlprepo_cbio", "source_key": key}
        ]
        assert await shared_targets() == set()

        # Dismissing both candidates of one source is fine, and so is a promotion
        # batch that repeats one candidate.
        assert (await review("dismiss", conflicting[:2])).status_code == 200
        r = await review("promote", [candidate(key, "sex"), candidate(key, "sex"), candidate(other, "age")])
        assert r.status_code == 200
        assert await shared_targets() == {(key, "sex"), (other, "age")}
