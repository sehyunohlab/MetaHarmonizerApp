"""Unit tests for anonymous guest multi-tenant hardening.

Verifies:
  1. Anonymous guest decisions never write to the immutable audit_events table.
  2. Anonymous guest ontology reruns never write guest cell strings into the
     permanent global engine_proposals cache.
  3. Global concurrent anonymous job saturation sheds load (503) before
     starving registered curators.
  4. Per-IP hourly anonymous session minting cap returns 429 when exceeded.
  5. Default settings enforce non-zero engine_proposals retention and hourly
     anonymous purge cron scheduling.
  6. An upload whose owner was purged mid-request is refused and its file removed.
"""

from __future__ import annotations

import types
from contextlib import contextmanager

import pandas as pd
import pytest
from fastapi import HTTPException

from app.core import limits
from app.core.errors import AuthError
from app.core.settings import Settings
from app.repositories import audit as audit_repo
from app.repositories import ontology_snapshots
from app.repositories import users as users_repo
from app.routers import auth as auth_router
from app.routers import harmonize as harmonize_router
from app.services import ontology_rerun
from app.workers.arq_worker import WorkerSettings, anonymous_purge_job


class _FakeDb:
    def __init__(self, users: dict[int, object]):
        self._users = users
        self.added: list[object] = []

    async def get(self, model, pk):
        return self._users.get(pk)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


@pytest.mark.asyncio
async def test_audit_skips_ephemeral_anonymous_actors_and_records_registered():
    anon_user = types.SimpleNamespace(id=10, is_anonymous=True)
    reg_user = types.SimpleNamespace(id=11, is_anonymous=False)
    db = _FakeDb({10: anon_user, 11: reg_user})

    await audit_repo.add_audit_entry(
        db, study_id="guest_abc123", action="accept", actor_id=10, new_value="sex"
    )
    assert db.added == []

    await audit_repo.add_audit_entry(
        db, study_id="study_1", action="accept", actor_id=11, new_value="sex"
    )
    assert len(db.added) == 1


@pytest.mark.asyncio
async def test_only_existing_guest_accounts_count_as_anonymous():
    db = _FakeDb(
        {
            1: types.SimpleNamespace(id=1, is_anonymous=True),
            2: types.SimpleNamespace(id=2, is_anonymous=False),
        }
    )

    assert await users_repo.is_anonymous(db, 1) is True
    assert await users_repo.is_anonymous(db, 2) is False
    assert await users_repo.is_anonymous(db, 3) is False  # purged or unknown
    assert await users_repo.is_anonymous(db, None) is False


@pytest.mark.asyncio
async def test_ontology_rerun_skips_global_proposal_cache_writes_for_anonymous(
    monkeypatch, tmp_path
):
    csv_path = tmp_path / "upload.csv"
    pd.DataFrame({"site": ["secret_site_token"]}).to_csv(csv_path, index=False)

    class Storage:
        @contextmanager
        def local(self, key):
            yield csv_path

    class Engine:
        def health(self):
            return types.SimpleNamespace(version="mock", engine_ref="local")

        def map_values(self, raw_df, schema_mappings, target_schema=None):
            return [
                {
                    "field_name": "body_site",
                    "raw_value": "secret_site_token",
                    "ontology_term": None,
                    "ontology_id": None,
                    "confidence_score": 0.0,
                    "status": "pending",
                }
            ]

    upserts: list[dict] = []

    async def _async(val):
        return val

    async def _upsert(*a, **kw):
        upserts.append(kw)

    anon_user = types.SimpleNamespace(id=42, is_anonymous=True)
    db = _FakeDb({42: anon_user})

    monkeypatch.setattr(ontology_rerun, "get_storage", lambda: Storage())
    monkeypatch.setattr(ontology_rerun, "get_engine", lambda: Engine())
    monkeypatch.setattr(
        ontology_rerun.studies_repo,
        "get_study",
        lambda _db, _sid: _async(
            {"id": "guest_1", "owner_id": 42, "schema_version_id": None, "ontology_snapshot_id": 1}
        ),
    )
    monkeypatch.setattr(ontology_rerun.mappings_repo, "get_mappings", lambda _db, _sid: _async([]))
    monkeypatch.setattr(ontology_rerun.proposal_repo, "lookup", lambda *a, **kw: _async({}))
    monkeypatch.setattr(ontology_rerun.proposal_repo, "upsert_many", _upsert)
    monkeypatch.setattr(ontology_rerun.ontology_repo, "delete_unreviewed_ontology", lambda *a: _async(0))
    monkeypatch.setattr(ontology_rerun.ontology_repo, "existing_value_keys", lambda *a: _async(set()))
    monkeypatch.setattr(ontology_rerun.ontology_repo, "insert_ontology_mappings", lambda *a: _async(None))

    res = await ontology_rerun.rerun_column_ontology(
        db,
        study_id="guest_1",
        file_key="upload.csv",
        raw_column="site",
        old_field=None,
        new_field="body_site",
    )
    assert res == {"added": 1, "removed": 0}
    assert upserts == []


@pytest.mark.asyncio
async def test_submit_harmonize_enforces_global_anonymous_job_cap(monkeypatch, tmp_path):
    csv_path = tmp_path / "guest_test.csv"
    csv_path.write_text("sex\nMale\n", encoding="utf-8")

    async def _async(val):
        return val

    monkeypatch.setattr(harmonize_router, "_resolve_schema", lambda *a: _async((None, csv_path)))
    monkeypatch.setattr(
        harmonize_router.studies_repo, "lock_and_count_active_for_owner", lambda *a: _async(0)
    )
    monkeypatch.setattr(harmonize_router.settings, "job_quota_per_user", 0)
    monkeypatch.setattr(
        harmonize_router.studies_repo, "find_active_by_content", lambda *a, **kw: _async(None)
    )
    monkeypatch.setattr(
        harmonize_router.studies_repo,
        "count_active_anonymous_jobs",
        lambda *a: _async(harmonize_router.settings.anonymous_max_global_active_jobs),
    )

    guest = types.SimpleNamespace(id=77, is_anonymous=True)
    with pytest.raises(HTTPException) as exc:
        await harmonize_router._submit_harmonize(
            db_session=object(),
            user=guest,
            filename="guest_test.csv",
            save_path=csv_path,
            study_id="guest_1234567890ab",
            suffix=".csv",
            content_sha256="abc",
            mode="schema",
            schema_version_id=None,
            onto_cols=[],
            target_schema=None,
            no_egress=True,
        )
    assert exc.value.status_code == 503
    assert not csv_path.exists()


@pytest.mark.asyncio
async def test_submit_harmonize_drops_the_upload_when_the_owner_is_gone(monkeypatch, tmp_path):
    csv_path = tmp_path / "upload.csv"
    csv_path.write_text("sex\nMale\n", encoding="utf-8")

    async def _async(val):
        return val

    async def _owner_purged(*_a, **_kw):
        raise AuthError("Account not found or disabled.")

    monkeypatch.setattr(harmonize_router, "_resolve_schema", lambda *a: _async((None, csv_path)))
    monkeypatch.setattr(
        harmonize_router.studies_repo, "lock_and_count_active_for_owner", lambda *a: _async(0)
    )
    monkeypatch.setattr(harmonize_router.settings, "job_quota_per_user", 0)
    monkeypatch.setattr(
        harmonize_router.studies_repo, "find_active_by_content", lambda *a, **kw: _async(None)
    )
    monkeypatch.setattr(ontology_snapshots, "get_current", lambda *a: _async(None))
    monkeypatch.setattr(harmonize_router.studies_repo, "create_study", _owner_purged)

    with pytest.raises(AuthError):
        await harmonize_router._submit_harmonize(
            db_session=object(),
            user=types.SimpleNamespace(id=78, is_anonymous=False),
            filename="upload.csv",
            save_path=csv_path,
            study_id="upload_1234",
            suffix=".csv",
            content_sha256="abc",
            mode="schema",
            schema_version_id=None,
            onto_cols=[],
            target_schema=None,
            no_egress=True,
        )
    assert not csv_path.exists()


@pytest.mark.asyncio
async def test_anonymous_creation_cap_returns_429_when_ip_exceeds_hourly_limit(monkeypatch):
    class FakePipe:
        def __init__(self, count: int):
            self._count = count

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def zremrangebyscore(self, *a):
            pass

        def zadd(self, *a):
            pass

        def zcard(self, *a):
            pass

        def expire(self, *a):
            pass

        async def execute(self):
            return [0, 1, self._count, True]

    class FakeRedis:
        def __init__(self, count: int):
            self._count = count

        def pipeline(self, transaction=True):
            return FakePipe(self._count)

    req = types.SimpleNamespace(
        headers={"X-Forwarded-For": "203.0.113.9"},
        client=types.SimpleNamespace(host="127.0.0.1"),
    )
    monkeypatch.setattr(
        limits, "get_redis", lambda: FakeRedis(auth_router.settings.anonymous_sessions_per_ip_per_hour)
    )
    await auth_router._enforce_anonymous_creation_cap(req)

    monkeypatch.setattr(
        limits, "get_redis", lambda: FakeRedis(auth_router.settings.anonymous_sessions_per_ip_per_hour + 1)
    )
    with pytest.raises(HTTPException) as exc:
        await auth_router._enforce_anonymous_creation_cap(req)
    assert exc.value.status_code == 429


def test_retention_defaults_and_hourly_anonymous_cron():
    cfg = Settings(auth_mode="none")
    assert cfg.retention_engine_proposals_days == 30
    assert cfg.anonymous_max_global_active_jobs == 10
    assert cfg.anonymous_sessions_per_ip_per_hour == 20
    assert (cfg.job_quota_per_user, cfg.job_quota_window_hours) == (20, 24)
    assert any(job.coroutine is anonymous_purge_job for job in WorkerSettings.cron_jobs)
