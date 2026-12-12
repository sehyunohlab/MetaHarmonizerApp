"""Contract tests against real Postgres for Application Note deliverables:
- Target-schema scoping of learned_decisions (no cross-schema collisions)
- Scoped in-flight study deduplication (different target_schema/mode/options)
- Real anonymous no-login sessions, isolation, caps, TTL purge, and public samples
- SSSOM TSV + provenance-rich labeled export endpoints

Skipped automatically when dev Postgres is unreachable.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import Mapping, OntologyMapping, OntologySnapshot, SchemaVersion, Study, User
from app.repositories import learned_decisions as ld_repo
from app.repositories import studies as studies_repo
from app.services.learned_apply import apply_learned_decisions

from _authflow import register_and_login

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def app_env(database_url, monkeypatch):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.engine = engine
    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    import app.core.redis as redis_mod

    redis_mod._client = None

    domain = f"an{uuid.uuid4().hex[:6]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)
    monkeypatch.setattr(settings_mod.settings, "auth_mode", "jwt", raising=False)
    monkeypatch.setattr(settings_mod.settings, "anonymous_access_enabled", True, raising=False)

    import app.routers.harmonize as harmonize_mod

    async def _noop_enqueue(**_kwargs):
        return None

    async def _always_capacity():
        return True

    monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", _noop_enqueue)
    monkeypatch.setattr(harmonize_mod, "has_capacity", _always_capacity)

    from fastapi import FastAPI

    from app.core.middleware import install_observability
    from app.routers import admin, auth, export, harmonize, mappings, ontology, tokens, ws

    app = FastAPI()
    install_observability(app)
    for router in (
        auth.router,
        admin.router,
        tokens.router,
        harmonize.router,
        mappings.router,
        ontology.router,
        export.router,
        ws.router,
    ):
        app.include_router(router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    yield make_client, domain

    await engine.dispose()
    redis_mod._client = None


async def test_learned_decisions_are_scoped_by_target_schema(app_env):
    """A rule learned on `cbioportal` must NOT collide when harmonizing against
    `gdc` or `omicsmlprepo_cbio`."""
    async with db_session.SessionLocal() as s:
        u = User(
            email=f"scope_{uuid.uuid4().hex[:8]}@example.com",
            role="curator",
            is_active=True,
            email_verified=True,
            approved=True,
        )
        s.add(u)
        await s.flush()

        sv_cbio = SchemaVersion(
            target_schema="cbioportal", label="v1", is_current=True, source_path="/tmp/cbio.csv"
        )
        sv_gdc = SchemaVersion(
            target_schema="gdc", label="v1", is_current=True, source_path="/tmp/gdc.csv"
        )
        s.add_all([sv_cbio, sv_gdc])
        await s.flush()

        key = ld_repo.schema_key("Patient Gender")
        await ld_repo.record_personal(
            s,
            owner_id=u.id,
            kind="schema",
            target_schema="cbioportal",
            source_key=key,
            decision="accept",
            target_field="SEX",
        )

        # Study 1 on cbioportal -> rule applies with decision_source='personal_rule'.
        sid_cbio = f"cbio_{uuid.uuid4().hex[:8]}"
        s.add(
            Study(
                id=sid_cbio,
                name="cBio",
                status="review",
                owner_id=u.id,
                schema_version_id=sv_cbio.id,
            )
        )
        await s.flush()
        s.add(
            Mapping(
                study_id=sid_cbio,
                raw_column="Patient Gender",
                matched_field="gender",
                confidence_score=0.5,
                status="pending",
            )
        )

        # Study 2 on gdc -> cbioportal rule must NOT apply.
        sid_gdc = f"gdc_{uuid.uuid4().hex[:8]}"
        s.add(
            Study(
                id=sid_gdc,
                name="GDC",
                status="review",
                owner_id=u.id,
                schema_version_id=sv_gdc.id,
            )
        )
        await s.flush()
        s.add(
            Mapping(
                study_id=sid_gdc,
                raw_column="Patient Gender",
                matched_field="gender",
                confidence_score=0.5,
                status="pending",
            )
        )
        await s.commit()

        assert await apply_learned_decisions(s, sid_cbio, u.id) == 1
        assert await apply_learned_decisions(s, sid_gdc, u.id) == 0
        await s.commit()

        m_cbio = (
            await s.execute(sa.select(Mapping).where(Mapping.study_id == sid_cbio))
        ).scalar_one()
        m_gdc = (
            await s.execute(sa.select(Mapping).where(Mapping.study_id == sid_gdc))
        ).scalar_one()

        assert m_cbio.status == "accepted"
        assert m_cbio.curator_field == "SEX"
        assert m_cbio.decision_source == "personal_rule"
        assert m_gdc.status == "pending"
        assert m_gdc.curator_field is None


async def test_inflight_dedup_is_scoped_by_schema_mode_and_options(app_env):
    """Submitting the exact same CSV against two target schemas or modes must
    create separate studies rather than returning the wrong in-flight study."""
    make_client, domain = app_env
    csv_bytes = b"SEX,AGE\nMale,61\nFemale,47\n"

    async with make_client() as c:
        user = await register_and_login(c, f"dedup_scope@{domain}")
        h = {"Authorization": f"Bearer {user['access_token']}"}

        r_cbio = await c.post(
            "/api/v1/harmonize",
            headers=h,
            files={"file": ("cohort.csv", csv_bytes, "text/csv")},
            data={"mode": "schema", "target_schema": "cbioportal"},
        )
        assert r_cbio.status_code == 202, r_cbio.text

        # Same file, DIFFERENT target_schema -> distinct study.
        r_gdc = await c.post(
            "/api/v1/harmonize",
            headers=h,
            files={"file": ("cohort.csv", csv_bytes, "text/csv")},
            data={"mode": "schema", "target_schema": "gdc"},
        )
        assert r_gdc.status_code == 202, r_gdc.text
        assert r_gdc.json()["study_id"] != r_cbio.json()["study_id"]

        # Same file, same target_schema, DIFFERENT mode -> distinct study.
        r_both = await c.post(
            "/api/v1/harmonize",
            headers=h,
            files={"file": ("cohort.csv", csv_bytes, "text/csv")},
            data={"mode": "both", "target_schema": "cbioportal"},
        )
        assert r_both.status_code == 202, r_both.text
        assert r_both.json()["study_id"] not in {
            r_cbio.json()["study_id"],
            r_gdc.json()["study_id"],
        }

        # Exact same file + target_schema + mode -> deduplicated!
        r_dup = await c.post(
            "/api/v1/harmonize",
            headers=h,
            files={"file": ("cohort.csv", csv_bytes, "text/csv")},
            data={"mode": "schema", "target_schema": "cbioportal"},
        )
        assert r_dup.status_code == 202, r_dup.text
        assert r_dup.json()["study_id"] == r_cbio.json()["study_id"]


async def test_llm_rematch_suggests_from_the_study_schema_version(app_env, monkeypatch):
    """LLM re-match searches the schema version the study was mapped against,
    not just the built-in fields of its target schema."""
    make_client, domain = app_env
    import app.routers.mappings as mappings_mod

    monkeypatch.setattr(settings_mod.settings, "gemini_api_key", "test-key", raising=False)
    calls: list[tuple[str | None, str | None]] = []

    def fake_suggestions(file_path, raw_column, target_schema=None, schema_version_path=None):
        calls.append((target_schema, schema_version_path))
        return [{"field": "custom_sex", "confidence": 0.9, "reasoning": "stub"}]

    monkeypatch.setattr(mappings_mod, "llm_suggestions", fake_suggestions)

    async with make_client() as c:
        curator = await register_and_login(c, f"llm_version@{domain}")
        async with db_session.SessionLocal() as s:
            version = SchemaVersion(
                target_schema="cbioportal", label="custom-v2", source_path="/data/custom_v2.csv"
            )
            s.add(version)
            await s.flush()
            sid = f"llm_{uuid.uuid4().hex[:8]}"
            s.add(
                Study(
                    id=sid,
                    name="LLM",
                    status="review",
                    file_path="llm.csv",
                    owner_id=curator["user"]["id"],
                    schema_version_id=version.id,
                )
            )
            await s.flush()
            mapping = Mapping(
                study_id=sid,
                raw_column="Gender",
                matched_field="sex",
                confidence_score=0.5,
                status="pending",
            )
            s.add(mapping)
            await s.commit()

        response = await c.post(
            f"/api/v1/mappings/{mapping.id}/llm",
            headers={"Authorization": f"Bearer {curator['access_token']}"},
        )

    assert response.status_code == 200, response.text
    assert calls == [("cbioportal", "/data/custom_v2.csv")]


async def test_anonymous_session_isolation_caps_samples_and_ttl_purge(app_env, monkeypatch):
    make_client, domain = app_env
    monkeypatch.setattr(settings_mod.settings, "anonymous_max_upload_rows", 3, raising=False)
    monkeypatch.setattr(settings_mod.settings, "anonymous_max_active_jobs", 5, raising=False)
    monkeypatch.setattr(settings_mod.settings, "anonymous_max_studies", 2, raising=False)

    async with make_client() as c:
        # Public sample catalog & download require no auth.
        samples_resp = await c.get("/api/v1/samples")
        assert samples_resp.status_code == 200
        samples = samples_resp.json()
        assert any(s["id"] == "cptac_clinical_demo" for s in samples)

        dl_resp = await c.get("/api/v1/samples/cptac_clinical_demo/download")
        assert dl_resp.status_code == 200
        assert "CASE_ID" in dl_resp.text

        # Start two isolated anonymous sessions BEFORE any registered user exists.
        g1 = (await c.post("/api/v1/auth/anonymous")).json()
        g2 = (await c.post("/api/v1/auth/anonymous")).json()
        assert g1["user"]["is_anonymous"] is True
        assert g2["user"]["id"] != g1["user"]["id"]
        h1 = {"Authorization": f"Bearer {g1['access_token']}"}
        h2 = {"Authorization": f"Bearer {g2['access_token']}"}

        # Anonymous sessions must NOT prevent the first registered user from
        # becoming bootstrap admin.
        first_real = await register_and_login(c, f"boss@{domain}")
        assert first_real["user"]["role"] == "admin"

        # Guests are forbidden from admin, tokens, global labeled export, request-admin.
        assert (await c.get("/api/v1/admin/users", headers=h1)).status_code == 403
        assert (await c.get("/api/v1/tokens", headers=h1)).status_code == 403
        assert (await c.get("/api/v1/export/labeled", headers=h1)).status_code == 403
        assert (await c.post("/api/v1/auth/request-admin", headers=h1)).status_code == 403

        # Row cap enforced for anonymous uploads (>3 rows -> 413).
        big_csv = b"SEX\nMale\nFemale\nMale\nFemale\n"
        too_big = await c.post(
            "/api/v1/harmonize",
            headers=h1,
            files={"file": ("big.csv", big_csv, "text/csv")},
            data={"mode": "schema"},
        )
        assert too_big.status_code == 413

        # Small upload succeeds for Guest 1; Guest 2 cannot see it (404).
        ok_csv = b"SEX,AGE\nMale,55\nFemale,60\n"
        r1 = await c.post(
            "/api/v1/harmonize",
            headers=h1,
            files={"file": ("small.csv", ok_csv, "text/csv")},
            data={"mode": "schema", "no_egress": "true"},
        )
        assert r1.status_code == 202, r1.text
        sid = r1.json()["study_id"]
        assert (await c.get(f"/api/v1/studies/{sid}", headers=h1)).status_code == 200
        assert (await c.get(f"/api/v1/studies/{sid}", headers=h2)).status_code == 404

        # Seed an unowned study (owner_id=None) — anonymous users must NOT see it!
        unowned_id = f"unowned_{uuid.uuid4().hex[:8]}"
        async with db_session.SessionLocal() as s:
            s.add(Study(id=unowned_id, name="Dev", status="review", owner_id=None))
            snap = OntologySnapshot(
                label=f"0.4.1+{uuid.uuid4().hex[:8]}",
                engine_version="0.4.1",
                source="deadbeef" * 8,
                is_current=True,
            )
            s.add(snap)
            await s.flush()
            st = await s.get(Study, sid)
            st.ontology_snapshot_id = snap.id
            s.add(
                Mapping(
                    study_id=sid,
                    raw_column="SEX",
                    matched_field="sex",
                    confidence_score=0.98,
                    stage="stage1",
                    method="std_exact",
                    status="accepted",
                    decision_source="engine_auto",
                )
            )
            s.add(
                OntologyMapping(
                    study_id=sid,
                    field_name="sex",
                    raw_value="Male",
                    ontology_term="Male",
                    ontology_id="NCIT:C20197",
                    confidence_score=1.0,
                    status="accepted",
                    decision_source="human",
                )
            )
            await s.commit()
        assert (await c.get(f"/api/v1/studies/{unowned_id}", headers=h1)).status_code == 404

        # Guest 1 can export its own study as SSSOM TSV!
        sssom_res = await c.get(f"/api/v1/export/{sid}/sssom", headers=h1)
        assert sssom_res.status_code == 200
        assert "#curie_map:" in sssom_res.text
        assert "NCIT:C20197" in sssom_res.text
        assert "semapv:ManualMappingCuration" in sssom_res.text

        # Backdate Guest 1 beyond 24h and verify retention purges Guest 1 + its study
        # while leaving Guest 2 and the registered admin untouched.
        async with db_session.SessionLocal() as s:
            old_ts = datetime.now(timezone.utc) - timedelta(hours=30)
            await s.execute(
                sa.update(User).where(User.id == g1["user"]["id"]).values(created_at=old_ts)
            )
            await s.commit()

        async with db_session.SessionLocal() as s:
            purged, _ = await studies_repo.purge_expired_anonymous_users(s, ttl_hours=24)
            await s.commit()
            assert purged["users"] >= 1
            assert purged["studies"] >= 1
            assert await s.get(User, g1["user"]["id"]) is None
            assert await s.get(Study, sid) is None
            assert await s.get(User, g2["user"]["id"]) is not None
            assert await s.get(User, first_real["user"]["id"]) is not None


async def test_security_rbac_idor_token_scope_and_legacy_data_preservation(
    app_env, monkeypatch
):
    """Regression suite for round-2 security, access-control, and data-preservation audit:
    - GET /export/labeled is admin-only (blocks regular curators as well as guests)
    - POST /mappings/{id}/llm rejects anonymous guests (prevents API-key billing abuse)
    - POST /jobs/{study_id}/cancel is owner-scoped (404 for foreign curator/guest)
    - Read-only personal API tokens (scope='read') cannot call mutating routes
    - Expired anonymous sessions are rejected immediately by current_user()
    - Legacy unscoped learned_decisions (target_schema='') remain active after upgrade,
      while exact-schema rules take precedence over legacy rules and never leak across schemas.
    """
    make_client, domain = app_env
    monkeypatch.setattr(settings_mod.settings, "gemini_api_key", "test-key", raising=False)

    async with make_client() as c:
        admin_user = await register_and_login(c, f"sec_admin@{domain}")
        curator_a = await register_and_login(c, f"sec_cura@{domain}")
        curator_b = await register_and_login(c, f"sec_curb@{domain}")
        guest = (await c.post("/api/v1/auth/anonymous")).json()

        admin_h = {"Authorization": f"Bearer {admin_user['access_token']}"}
        ha = {"Authorization": f"Bearer {curator_a['access_token']}"}
        hb = {"Authorization": f"Bearer {curator_b['access_token']}"}
        hg = {"Authorization": f"Bearer {guest['access_token']}"}

        # 1. Global labeled export is admin-only (cross-tenant raw sample data).
        assert (await c.get("/api/v1/export/labeled", headers=ha)).status_code == 403
        assert (await c.get("/api/v1/export/labeled", headers=hg)).status_code == 403
        assert (await c.get("/api/v1/export/labeled", headers=admin_h)).status_code == 200

        # 2. Seed a study + mapping for Curator A and verify cancel IDOR,
        #    suggestions auth/IDOR, Content-Disposition sanitization, and LLM guest guard.
        up = await c.post(
            "/api/v1/harmonize",
            headers=ha,
            files={"file": ('evil;filename="pwn.exe".csv', b"SEX\nMale\n", "text/csv")},
            data={"mode": "schema"},
        )
        assert up.status_code == 202
        sid = up.json()["study_id"]
        assert ";" not in sid and '"' not in sid

        # Suggestions endpoint must require auth and enforce owner isolation.
        assert (await c.get(f"/api/v1/mappings/{sid}/suggestions")).status_code == 401
        assert (await c.get(f"/api/v1/mappings/{sid}/suggestions", headers=hb)).status_code == 404
        assert (await c.get(f"/api/v1/mappings/{sid}/suggestions", headers=hg)).status_code == 404
        assert (await c.get(f"/api/v1/mappings/{sid}/suggestions", headers=ha)).status_code == 200
        assert (
            await c.get(f"/api/v1/mappings/{sid}/suggestions?confidence_threshold=2.0", headers=ha)
        ).status_code == 422

        # Export Content-Disposition header is strictly quoted and sanitized.
        report_res = await c.get(f"/api/v1/export/{sid}/report", headers=ha)
        assert report_res.status_code == 200
        cd = report_res.headers["content-disposition"]
        assert cd.startswith('attachment; filename="') and cd.endswith('"')
        assert "pwn.exe" not in cd or ";" not in cd.split('filename="', 1)[1]

        # Foreign curator & guest cannot cancel Curator A's job (404 anti-enumeration).
        assert (await c.post(f"/api/v1/jobs/{sid}/cancel", headers=hb)).status_code == 404
        assert (await c.post(f"/api/v1/jobs/{sid}/cancel", headers=hg)).status_code == 404
        # Owner can cancel their own job.
        assert (await c.post(f"/api/v1/jobs/{sid}/cancel", headers=ha)).status_code == 202

        # Guest cannot invoke paid Gemini LLM rematch even with a guest-owned mapping.
        assert (await c.post("/api/v1/mappings/999999/llm", headers=hg)).status_code == 403

        # Malformed/injected ontology ID is rejected at schema validation.
        bad_onto = await c.patch(
            "/api/v1/ontology/mappings/999999",
            headers=ha,
            json={"new_term": "Male", "new_id": "BAD\n#evil: true"},
        )
        assert bad_onto.status_code == 422

        # 3. Read-only personal API token allows GET reads + WS ticket (carrying
        #    scope='read'), blocks mutating POST/DELETE.
        tok = (
            await c.post("/api/v1/tokens", json={"scope": "read"}, headers=ha)
        ).json()["token"]
        read_h = {"Authorization": f"Bearer {tok}"}
        assert (await c.get("/api/v1/studies", headers=read_h)).status_code == 200
        assert (await c.delete(f"/api/v1/studies/{sid}", headers=read_h)).status_code == 403
        assert (await c.post(f"/api/v1/studies/{sid}/complete", headers=read_h)).status_code == 403
        ws_ticket_res = await c.post("/api/v1/ws/ticket", headers=read_h)
        assert ws_ticket_res.status_code == 200
        from app.core.jobs import redeem_ws_ticket_info

        ticket = ws_ticket_res.json()["ticket"]
        assert await redeem_ws_ticket_info(ticket) == (curator_a["user"]["id"], "read")
        assert await redeem_ws_ticket_info(ticket) is None  # one-time atomic GETDEL

        # Guest study with formula payload must NOT appear in admin global labeled export.
        guest_up = await c.post(
            "/api/v1/harmonize",
            headers=hg,
            files={"file": ("guest.csv", b"SEX\nMale\n", "text/csv")},
            data={"mode": "schema"},
        )
        assert guest_up.status_code == 202
        guest_sid = guest_up.json()["study_id"]
        async with db_session.SessionLocal() as s:
            s.add(
                Mapping(
                    study_id=guest_sid,
                    raw_column="=HYPERLINK(\"http://evil\")",
                    matched_field="sex",
                    status="accepted",
                    decision_source="human",
                    confidence_score=1.0,
                )
            )
            await s.commit()
        global_csv = (await c.get("/api/v1/export/labeled", headers=admin_h)).text
        assert guest_sid not in global_csv
        assert "HYPERLINK" not in global_csv

        # 4. Expired anonymous session is rejected immediately by current_user().
        async with db_session.SessionLocal() as s:
            expired_ts = datetime.now(timezone.utc) - timedelta(hours=48)
            await s.execute(
                sa.update(User)
                .where(User.id == guest["user"]["id"])
                .values(created_at=expired_ts)
            )
            await s.commit()
        assert (await c.get("/api/v1/studies", headers=hg)).status_code == 401

    # 5. Legacy unscoped learned_decisions (target_schema='') still apply post-migration,
    #    and exact-schema rules override legacy rules without leaking to other schemas.
    async with db_session.SessionLocal() as s:
        uid = curator_a["user"]["id"]
        legacy_key = ld_repo.schema_key("legacy_patient_sex")
        override_key = ld_repo.schema_key("shared_col")
        await ld_repo.record_personal(
            s, owner_id=uid, kind="schema", target_schema="",
            source_key=legacy_key, decision="accept", target_field="sex",
        )
        await ld_repo.record_personal(
            s, owner_id=uid, kind="schema", target_schema="",
            source_key=override_key, decision="accept", target_field="legacy_field",
        )
        await ld_repo.record_personal(
            s, owner_id=uid, kind="schema", target_schema="gdc",
            source_key=override_key, decision="accept", target_field="gdc_field",
        )
        await s.commit()

        hits_gdc = await ld_repo.lookup_batch(
            s, kind="schema", keys=[legacy_key, override_key], owner_id=uid, target_schema="gdc"
        )
        assert hits_gdc[legacy_key]["target_field"] == "sex"
        assert hits_gdc[override_key]["target_field"] == "gdc_field"

        hits_cbio = await ld_repo.lookup_batch(
            s, kind="schema", keys=[legacy_key, override_key], owner_id=uid, target_schema="cbioportal"
        )
        assert hits_cbio[legacy_key]["target_field"] == "sex"
        assert hits_cbio[override_key]["target_field"] == "legacy_field"

