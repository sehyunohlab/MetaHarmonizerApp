"""Endpoint-level harmonize idempotency test.

Drives ``POST /api/v1/harmonize`` twice with the SAME file and asserts the second
submit is deduped to the first study's in-flight job. This exercises the router's
content-hash fast path end-to-end (hash, lookup, existing-job response) — the
DB-index race guard is covered separately in test_harmonize_dedup.py.

The pipeline is stubbed (no engine/Redis): ``enqueue_harmonize`` is a no-op so the
study stays in the active window between the two requests, and ``has_capacity``
always passes.

Skipped if Postgres is unreachable.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, JobRun, SchemaVersion, Study, User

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

    # Stub the pipeline: no worker advances the study, so it stays in the active
    # (pending/queued) window between the two submits, and no Redis/engine is hit.
    async def _noop_enqueue(**_kwargs):
        return None

    async def _always_capacity():
        return True

    import app.routers.harmonize as harmonize_mod

    monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", _noop_enqueue)
    monkeypatch.setattr(harmonize_mod, "has_capacity", _always_capacity)

    from fastapi import FastAPI

    from app.core.middleware import install_observability
    from app.routers import auth, harmonize

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(harmonize.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    yield make_client, domain

    async with db_session.SessionLocal() as s:
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.commit()
    await engine.dispose()
    redis_mod._client = None


async def test_harmonize_double_submit_is_deduped(env):
    make_client, domain = env
    csv = b"SEX,AGE\nMale,61\nFemale,47\n"
    submit = {
        "files": {"file": ("study.csv", csv, "text/csv")},
        "data": {"mode": "schema"},
    }

    async with make_client() as c:
        user = await register_and_login(c, f"admin@{domain}")  # first -> admin (has curator)
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        r1 = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert r1.status_code == 202, r1.text
        sid1 = r1.json()["study_id"]

        r2 = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert r2.status_code == 202, r2.text
        sid2 = r2.json()["study_id"]

        # Identical content -> deduped to the same in-flight study, not a new one.
        assert sid2 == sid1
        assert "already being harmonized" in r2.json()["message"].lower()

    async with db_session.SessionLocal() as s:
        count = await s.scalar(
            sa.select(sa.func.count()).select_from(Study).where(Study.id == sid1)
        )
        assert count == 1
        await s.execute(sa.delete(Study).where(Study.id == sid1))
        await s.commit()


async def test_harmonize_enforces_per_user_quota_but_allows_dedup(env, monkeypatch):
    make_client, domain = env
    monkeypatch.setattr(
        settings_mod.settings, "job_max_active_per_user", 1, raising=False
    )

    async with make_client() as c:
        user = await register_and_login(c, f"quota@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}
        first = {
            "files": {"file": ("first.csv", b"SEX\nMale\n", "text/csv")},
            "data": {"mode": "schema"},
        }
        distinct = {
            "files": {"file": ("second.csv", b"SEX\nFemale\n", "text/csv")},
            "data": {"mode": "schema"},
        }

        created = await c.post("/api/v1/harmonize", headers=headers, **first)
        assert created.status_code == 202, created.text

        duplicate = await c.post("/api/v1/harmonize", headers=headers, **first)
        assert duplicate.status_code == 202, duplicate.text
        assert duplicate.json()["study_id"] == created.json()["study_id"]

        rejected = await c.post("/api/v1/harmonize", headers=headers, **distinct)
        assert rejected.status_code == 429, rejected.text
        assert rejected.headers["Retry-After"] == "30"


async def test_active_study_cannot_be_filed_or_deleted_to_free_its_job_slot(env, monkeypatch):
    make_client, domain = env
    monkeypatch.setattr(
        settings_mod.settings, "job_max_active_per_user", 1, raising=False
    )

    async with make_client() as c:
        user = await register_and_login(c, f"slot@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}
        queued = await c.post(
            "/api/v1/harmonize",
            headers=headers,
            files={"file": ("first.csv", b"SEX\nMale\n", "text/csv")},
            data={"mode": "schema"},
        )
        assert queued.status_code == 202, queued.text
        study_id = queued.json()["study_id"]

        completed = await c.post(f"/api/v1/studies/{study_id}/complete", headers=headers)
        deleted = await c.delete(f"/api/v1/studies/{study_id}", headers=headers)
        assert (completed.status_code, deleted.status_code) == (409, 409)
        assert "still being harmonized" in completed.json()["error"]["message"]

        second = await c.post(
            "/api/v1/harmonize",
            headers=headers,
            files={"file": ("second.csv", b"SEX\nFemale\n", "text/csv")},
            data={"mode": "schema"},
        )
        assert second.status_code == 429, second.text

        async with db_session.SessionLocal() as s:
            await s.execute(
                sa.update(Study).where(Study.id == study_id).values(status="review")
            )
            await s.commit()
        completed = await c.post(f"/api/v1/studies/{study_id}/complete", headers=headers)
        assert completed.status_code == 200, completed.text
        deleted = await c.delete(f"/api/v1/studies/{study_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text


def _upload(number: int) -> dict:
    """A schema-only upload whose content differs by ``number``."""
    return {
        "files": {"file": (f"study{number}.csv", f"SEX,N\nMale,{number}\n".encode(), "text/csv")},
        "data": {"mode": "schema"},
    }


@pytest.mark.parametrize("role", ["admin", "curator", "guest"])
async def test_job_quota_holds_for_every_role_after_the_study_is_deleted(env, monkeypatch, role):
    make_client, domain = env
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 1)
    monkeypatch.setattr(settings_mod.settings, "anonymous_access_enabled", True)

    async with make_client() as c:
        session = await register_and_login(c, f"first@{domain}")  # bootstrap admin
        if role == "curator":
            session = await register_and_login(c, f"second@{domain}")
        elif role == "guest":
            session = (await c.post("/api/v1/auth/anonymous")).json()
        headers = {"Authorization": f"Bearer {session['access_token']}"}

        accepted = await c.post("/api/v1/harmonize", headers=headers, **_upload(1))
        assert accepted.status_code == 202, accepted.text
        study_id = accepted.json()["study_id"]
        # Sending the same file again returns the run in flight, even at the limit.
        duplicate = await c.post("/api/v1/harmonize", headers=headers, **_upload(1))
        assert (duplicate.status_code, duplicate.json().get("study_id")) == (202, study_id)

        async with db_session.SessionLocal() as s:
            await s.execute(
                sa.update(Study).where(Study.id == study_id).values(status="review")
            )
            await s.commit()
        deleted = await c.delete(f"/api/v1/studies/{study_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text

        refused = await c.post("/api/v1/harmonize", headers=headers, **_upload(2))
    assert refused.status_code == 429, refused.text
    assert int(refused.headers["Retry-After"]) == pytest.approx(24 * 3600, abs=60)
    assert "limit of 1 harmonization run(s) per 24 h" in refused.json()["error"]["message"]


async def test_job_quota_holds_for_submissions_sent_at_once(env, monkeypatch):
    make_client, domain = env
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 2)
    monkeypatch.setattr(settings_mod.settings, "job_quota_window_hours", 48)
    # The quota must not rely on the active-job cap to serialize submissions.
    monkeypatch.setattr(settings_mod.settings, "job_max_active_per_user", 0)

    async with make_client() as c:
        user = await register_and_login(c, f"burst@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}
        responses = await asyncio.gather(
            *(c.post("/api/v1/harmonize", headers=headers, **_upload(n)) for n in range(6))
        )
    assert sorted(r.status_code for r in responses) == [202, 202, 429, 429, 429, 429]
    refused = next(r for r in responses if r.status_code == 429)
    assert int(refused.headers["Retry-After"]) == pytest.approx(48 * 3600, abs=60)


async def test_losing_the_dedup_race_uses_no_quota(env, monkeypatch):
    make_client, domain = env
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 2)
    from app.repositories import studies as studies_repo

    lookup = studies_repo.find_active_by_content

    async def miss_once(*_args, **_kwargs):
        monkeypatch.setattr(studies_repo, "find_active_by_content", lookup)
        return None

    async with make_client() as c:
        user = await register_and_login(c, f"race@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}
        winner = await c.post("/api/v1/harmonize", headers=headers, **_upload(1))
        assert winner.status_code == 202, winner.text

        # The loser doesn't see the winner, so its insert hits the unique index.
        monkeypatch.setattr(studies_repo, "find_active_by_content", miss_once)
        loser = await c.post("/api/v1/harmonize", headers=headers, **_upload(1))
        assert loser.json()["study_id"] == winner.json()["study_id"], loser.text

        second = await c.post("/api/v1/harmonize", headers=headers, **_upload(2))
    assert second.status_code == 202, second.text


async def test_job_quota_of_zero_is_off(env, monkeypatch):
    make_client, domain = env
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 0)

    async with make_client() as c:
        user = await register_and_login(c, f"unlimited@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}
        accepted = await c.post("/api/v1/harmonize", headers=headers, **_upload(1))
    assert accepted.status_code == 202, accepted.text


async def test_queue_failure_cleans_upload_and_releases_dedup(env, monkeypatch):
    make_client, domain = env
    # The failed submission must not use up the account's only run.
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 1)
    stored: set[str] = set()
    failed_study_id: str | None = None

    class FakeStorage:
        scheme = "s3"

        def store(self, key, _src):
            stored.add(key)

        def delete(self, key):
            stored.discard(key)

    async def fail_enqueue(**kwargs):
        nonlocal failed_study_id
        failed_study_id = kwargs["study_id"]
        raise RuntimeError("queue unavailable")

    import app.routers.harmonize as harmonize_mod

    monkeypatch.setattr(harmonize_mod, "get_storage", lambda: FakeStorage())
    monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", fail_enqueue)

    csv = b"SEX,AGE\nMale,61\n"
    submit = {
        "files": {"file": ("queue-failure.csv", csv, "text/csv")},
        "data": {"mode": "schema"},
    }

    async with make_client() as c:
        user = await register_and_login(c, f"queue@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        failed = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert failed.status_code == 503, failed.text
        assert stored == set()
        assert failed_study_id is not None

        async def succeed_enqueue(**_kwargs):
            return None

        monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", succeed_enqueue)
        retried = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert retried.status_code == 202, retried.text
        retried_study_id = retried.json()["study_id"]
        assert retried_study_id != failed_study_id

    async with db_session.SessionLocal() as s:
        studies = list(
            await s.scalars(
                sa.select(Study)
                .where(Study.id.in_([failed_study_id, retried_study_id]))
                .order_by(Study.created_at)
            )
        )
        assert [study.status for study in studies] == ["failed", "queued"]
        failed_job = await s.scalar(
            sa.select(JobRun).where(JobRun.study_id == studies[0].id)
        )
        assert failed_job is not None
        assert failed_job.state == "failed"
        assert failed_job.error_code == "queue_unavailable"


async def test_storage_failure_fails_the_study_and_releases_dedup(env, monkeypatch):
    make_client, domain = env
    # The failed submission must not use up the account's only run.
    monkeypatch.setattr(settings_mod.settings, "job_quota_per_user", 1)
    stored: set[str] = set()

    class FlakyStorage:
        scheme = "s3"
        down = True

        def store(self, key, _src):
            if self.down:
                raise ConnectionError("object store unreachable")
            stored.add(key)

        def delete(self, key):
            stored.discard(key)

    storage = FlakyStorage()
    import app.routers.harmonize as harmonize_mod

    monkeypatch.setattr(harmonize_mod, "get_storage", lambda: storage)
    submit = {
        "files": {"file": ("store-failure.csv", b"SEX,AGE\nMale,61\n", "text/csv")},
        "data": {"mode": "schema"},
    }

    async with make_client() as c:
        user = await register_and_login(c, f"store@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        failed = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert failed.status_code == 503, failed.text

        storage.down = False
        retried = await c.post("/api/v1/harmonize", headers=headers, **submit)
        assert retried.status_code == 202, retried.text
        assert "already being harmonized" not in retried.json()["message"]

    async with db_session.SessionLocal() as s:
        failed_study = await s.scalar(
            sa.select(Study).where(
                Study.owner_id == user["user"]["id"], Study.status == "failed"
            )
        )
        assert failed_study is not None
        failed_job = await s.scalar(
            sa.select(JobRun).where(JobRun.study_id == failed_study.id)
        )
        assert (failed_job.state, failed_job.error_code) == ("failed", "storage_unavailable")
        [failure] = await s.scalars(
            sa.select(AuditEvent).where(AuditEvent.study_id == failed_study.id)
        )
    assert (failure.action, failure.new_value, failure.actor_id) == (
        "job.failed", "storage_unavailable", user["user"]["id"],
    )
    assert not (harmonize_mod.UPLOAD_DIR / failed_study.file_path).exists()
    assert stored == {retried.json()["study_id"] + ".csv"}


async def test_missing_ontology_bundle_is_rejected_before_upload(env, monkeypatch):
    make_client, domain = env
    from app.engine_adapter import _ontology

    monkeypatch.setattr(
        _ontology,
        "runtime_asset_error",
        lambda: "The ontology knowledge-base bundle is not ready.",
    )

    async with make_client() as client:
        user = await register_and_login(client, f"kb-missing@{domain}")
        headers = {"Authorization": "Bearer " + user["access_token"]}
        response = await client.post(
            "/api/v1/harmonize",
            headers=headers,
            files={"file": ("study.csv", b"SEX\nFemale\n", "text/csv")},
            data={"mode": "both"},
        )

    assert response.status_code == 503
    assert "knowledge-base bundle is not ready" in response.json()["error"]["message"]


async def test_schema_only_upload_runs_while_the_ontology_kb_is_missing(env, monkeypatch):
    _make_client, domain = env
    from app.engine_adapter import _ontology
    from app.main import app

    schema_model_missing = False

    def kb_error(*, ontology=True):
        if ontology or schema_model_missing:
            return "The ontology knowledge-base bundle is not ready."
        return None

    monkeypatch.setattr(_ontology, "runtime_asset_error", kb_error)
    upload = {"files": {"file": ("study.csv", b"SEX\nFemale\n", "text/csv")}}

    # The full app, so every middleware in front of the router is exercised.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        user = await register_and_login(client, f"kb-schema-only@{domain}")
        headers = {"Authorization": "Bearer " + user["access_token"]}
        schema_only = await client.post(
            "/api/v1/harmonize", headers=headers, data={"mode": "schema"}, **upload
        )
        with_ontology = await client.post(
            "/api/v1/harmonize", headers=headers, data={"mode": "both"}, **upload
        )
        # Every mode needs the schema model.
        schema_model_missing = True
        without_schema_model = await client.post(
            "/api/v1/harmonize", headers=headers, data={"mode": "schema"}, **upload
        )

    assert schema_only.status_code == 202, schema_only.text
    assert with_ontology.status_code == 503
    assert without_schema_model.status_code == 503


async def test_schema_version_and_target_schema_must_agree(env, monkeypatch):
    make_client, domain = env
    enqueued: list[dict] = []

    async def capture_enqueue(**kwargs):
        enqueued.append(kwargs)

    import app.routers.harmonize as harmonize_mod

    monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", capture_enqueue)
    async with db_session.SessionLocal() as s:
        version = SchemaVersion(
            target_schema="gdc",
            label=f"pin-{uuid.uuid4().hex[:8]}",
            source_path=str(harmonize_mod.CURATED_PATH),
        )
        s.add(version)
        await s.commit()
        version_id = version.id

    async with make_client() as c:
        user = await register_and_login(c, f"target-pin@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        async def submit(csv: bytes, **form):
            return await c.post(
                "/api/v1/harmonize",
                headers=headers,
                files={"file": ("study.csv", csv, "text/csv")},
                data={"mode": "schema", "schema_version_id": str(version_id), **form},
            )

        mismatched = await submit(b"SEX\nMale\n", target_schema="cmd")
        matching = await submit(b"SEX\nMale\n", target_schema="gdc")
        version_only = await submit(b"SEX\nFemale\n")

    assert mismatched.status_code == 400, mismatched.text
    assert "belongs to target schema 'gdc'" in mismatched.json()["error"]["message"]
    assert matching.status_code == 202, matching.text
    assert version_only.status_code == 202, version_only.text
    # The worker gets the version's target, never a raw value it would pair
    # with another schema's alias and value dictionaries.
    assert [job["target_schema"] for job in enqueued] == ["gdc", "gdc"]


async def test_harmonize_reads_ontology_columns_as_a_json_array(env, monkeypatch):
    make_client, domain = env
    enqueued: list[list[str] | None] = []

    async def _capture_enqueue(**kwargs):
        enqueued.append(kwargs["ontology_columns"])

    import app.routers.harmonize as harmonize_mod

    monkeypatch.setattr(harmonize_mod, "enqueue_harmonize", _capture_enqueue)

    async with make_client() as c:
        user = await register_and_login(c, f"admin@{domain}")
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        async def submit(columns: str, age: int) -> httpx.Response:
            csv = f'"Diagnosis, primary",Age\nLung,{age}\n'.encode()
            return await c.post(
                "/api/v1/harmonize",
                headers=headers,
                files={"file": ("study.csv", csv, "text/csv")},
                data={"mode": "both", "ontology_columns": columns},
            )

        assert (await submit('["Diagnosis, primary", " Age "]', 61)).status_code == 202
        # API clients may still send the legacy comma-separated list.
        assert (await submit("Diagnosis, Age", 47)).status_code == 202
        # Nesting too deep for the JSON parser falls back to the legacy list too.
        assert (await submit("[" * 10_000, 39)).status_code == 202
        rejected = await submit('["Age", 3]', 52)
        assert rejected.status_code == 400
        assert "JSON array" in rejected.json()["error"]["message"]

    assert enqueued == [["Diagnosis, primary", "Age"], ["Diagnosis", "Age"], ["[" * 10_000]]
