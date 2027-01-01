"""Retention job tests (spec §6.8).

The directory-purge logic is tested in isolation with a temp dir (no DB needed);
the DB purges run against the isolated test Postgres.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as db_session
import app.workers.retention as retention
from app.core.errors import AuthError
from app.core.settings import settings
from app.core.storage import get_storage
from app.db.models import AuditEvent, EngineProposal, Study, User
from app.db.models import Session as SessionModel
from app.repositories import studies as studies_repo
from app.workers.retention import _purge_dir, _purge_revoked_sessions


def test_purge_dir_removes_only_aged_files(tmp_path):
    old = tmp_path / "old.csv"
    new = tmp_path / "new.csv"
    old.write_text("x")
    new.write_text("y")
    # Backdate "old" by 100 days.
    century = time.time() - 100 * 86400
    os.utime(old, (century, century))

    purged = _purge_dir(tmp_path, older_than_days=90, dry_run=False)
    assert purged == 1
    assert not old.exists()
    assert new.exists()


def test_purge_dir_noop_when_missing(tmp_path):
    assert _purge_dir(tmp_path / "nope", older_than_days=90, dry_run=False) == 0


def test_purge_dir_dry_run_keeps_files(tmp_path):
    f = tmp_path / "old.csv"
    f.write_text("x")
    century = time.time() - 100 * 86400
    os.utime(f, (century, century))
    assert _purge_dir(tmp_path, older_than_days=90, dry_run=True) == 1
    assert f.exists()  # dry-run didn't delete


@pytest.mark.asyncio
async def test_purge_revoked_sessions(database_url):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    email = f"ret_{uuid.uuid4().hex[:8]}@example.com"
    async with db_session.SessionLocal() as s:
        user = User(email=email, role="curator")
        s.add(user)
        await s.flush()
        # One old revoked session, one recent revoked session.
        s.add(SessionModel(
            user_id=user.id, refresh_jti=uuid.uuid4().hex,
            revoked_at=sa.func.now() - sa.text("interval '100 days'"),
        ))
        s.add(SessionModel(
            user_id=user.id, refresh_jti=uuid.uuid4().hex,
            revoked_at=sa.func.now(),
        ))
        # Nobody signed out of these; they expired 100 and 80 days ago.
        for days in (100, 80):
            s.add(SessionModel(
                user_id=user.id, refresh_jti=uuid.uuid4().hex,
                created_at=datetime.now(timezone.utc) - timedelta(days=settings.refresh_ttl_days + days),
            ))
        await s.commit()
        uid = user.id

    purged = await _purge_revoked_sessions(90, dry_run=False)
    assert purged >= 2  # both that ended 100 days ago are gone

    async with db_session.SessionLocal() as s:
        remaining = await s.scalar(
            sa.select(sa.func.count()).select_from(SessionModel).where(SessionModel.user_id == uid)
        )
        assert remaining == 2  # both that ended within 90 days survive
        # cleanup
        await s.execute(sa.delete(SessionModel).where(SessionModel.user_id == uid))
        await s.execute(sa.delete(User).where(User.id == uid))
        await s.commit()

    await engine.dispose()


@pytest.fixture
async def retention_db(database_url, monkeypatch):
    """Session factory for the test DB, also used by the retention module."""
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(retention, "SessionLocal", maker)
    yield maker
    await engine.dispose()


async def _make_user(maker, *, anonymous: bool = False, age_hours: int = 0) -> int:
    async with maker() as s:
        user = User(
            email=f"ret_{uuid.uuid4().hex[:8]}@example.com",
            role="curator",
            is_anonymous=anonymous,
            created_at=datetime.now(timezone.utc) - timedelta(hours=age_hours),
        )
        s.add(user)
        await s.commit()
        return user.id


async def _seed_study(maker, tmp_path, *, owner_id=None, status="review", age_days=10):
    """A study whose upload is a real file (absolute keys resolve as-is)."""
    sid = f"ret_{uuid.uuid4().hex[:8]}"
    upload = tmp_path / f"{sid}.csv"
    upload.write_text("a\n1\n")
    async with maker() as s:
        s.add(
            Study(
                id=sid,
                name="retention",
                status=status,
                file_path=str(upload),
                owner_id=owner_id,
                created_at=datetime.now(timezone.utc) - timedelta(days=age_days),
            )
        )
        await s.commit()
    return sid, upload


async def test_listing_studies_keeps_idle_studies_and_uploads(retention_db, tmp_path):
    owner = await _make_user(retention_db)
    sid, upload = await _seed_study(retention_db, tmp_path, owner_id=owner)

    async with retention_db() as s:
        listed = await studies_repo.list_studies(s, owner_id=owner, include_completed=False)

    assert [study["id"] for study in listed] == [sid]
    assert upload.exists()


async def test_idle_purge_deletes_rows_before_their_uploads(retention_db, tmp_path):
    idle, idle_upload = await _seed_study(retention_db, tmp_path)
    done, done_upload = await _seed_study(retention_db, tmp_path, status="completed")

    async with retention_db() as s:
        await studies_repo.purge_idle_studies_global(s)
        await s.rollback()
    assert idle_upload.exists()  # a rolled-back purge keeps the study's file

    assert await retention._purge_idle_studies(dry_run=False) == 1
    assert not idle_upload.exists()
    assert done_upload.exists()
    async with retention_db() as s:
        assert await s.get(Study, idle) is None
        assert await s.get(Study, done) is not None


async def test_guest_purges_delete_uploads_only_after_commit(retention_db, tmp_path):
    guest = await _make_user(retention_db, anonymous=True, age_hours=30)
    _, upload = await _seed_study(retention_db, tmp_path, owner_id=guest)

    for purge in (
        lambda s: studies_repo.purge_anonymous_user(s, guest),
        lambda s: studies_repo.purge_expired_anonymous_users(s, ttl_hours=24),
    ):
        async with retention_db() as s:
            await purge(s)
            await s.rollback()
        assert upload.exists()

    assert await retention.purge_expired_anonymous_sessions() == {"users": 1, "studies": 1}
    assert not upload.exists()


async def test_upload_sweep_spares_files_of_live_studies(retention_db, tmp_path, monkeypatch):
    # With s3:// the local folder only stages uploads, so a copy a failed store
    # left there must be swept too: the storage mode must not matter.
    monkeypatch.setattr(retention, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(settings, "object_store_url", "s3://bucket")
    get_storage.cache_clear()
    try:
        async with retention_db() as s:
            s.add(Study(id="kept", name="kept", status="completed", file_path="kept.csv"))
            await s.commit()
        hundred_days_ago = time.time() - 100 * 86400
        for name in ("kept.csv", "orphan.csv", ".initialized"):
            (tmp_path / name).write_text("x")
            os.utime(tmp_path / name, (hundred_days_ago, hundred_days_ago))
        (tmp_path / "fresh.csv").write_text("x")  # upload whose study isn't committed yet

        assert await retention._purge_orphan_uploads(0, dry_run=False) == 0  # 0 disables
        assert await retention._purge_orphan_uploads(90, dry_run=True) == 1
        assert await retention._purge_orphan_uploads(90, dry_run=False) == 1
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            ".initialized",
            "fresh.csv",
            "kept.csv",
        ]
    finally:
        get_storage.cache_clear()


async def test_audit_purge_deletes_only_aged_rows(retention_db):
    async with retention_db() as s:
        s.add_all([
            AuditEvent(action="old", created_at=datetime.now(timezone.utc) - timedelta(days=400)),
            AuditEvent(action="recent"),
        ])
        await s.commit()

    assert await retention._purge_audit(365, dry_run=True) == 1
    assert await retention._purge_audit(365, dry_run=False) == 1
    async with retention_db() as s:
        assert list(await s.scalars(sa.select(AuditEvent.action))) == ["recent"]


async def test_run_retention_runs_every_step_then_fails(retention_db, tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "UPLOADS_DIR", tmp_path)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(retention, "_purge_audit", broken)
    async with retention_db() as s:
        s.add(
            EngineProposal(
                scope_key="scope",
                kind="schema",
                source_key="col",
                payload={},
                last_used_at=datetime.now(timezone.utc) - timedelta(days=400),
            )
        )
        await s.commit()

    with pytest.raises(RuntimeError, match="Retention failed in: audit"):
        await retention.run_retention()
    async with retention_db() as s:  # the step after the failing one still ran
        assert await s.scalar(sa.select(sa.func.count()).select_from(EngineProposal)) == 0
        [summary] = await s.scalars(
            sa.select(AuditEvent.details).where(AuditEvent.action == "retention.purged")
        )
    assert (summary["failed"], summary["counts"]["engine_proposals"]) == (["audit"], 1)


async def test_run_retention_records_what_it_purged(retention_db, tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "UPLOADS_DIR", tmp_path)

    async def summaries() -> list[AuditEvent]:
        async with retention_db() as s:
            return list(
                await s.scalars(
                    sa.select(AuditEvent).where(AuditEvent.action == "retention.purged")
                )
            )

    await retention.run_retention()  # nothing to purge, nothing to record
    async with retention_db() as s:
        s.add(AuditEvent(action="old", created_at=datetime.now(timezone.utc) - timedelta(days=400)))
        await s.commit()
    await retention.run_retention(dry_run=True)
    assert await summaries() == []

    counts = await retention.run_retention()
    [row] = await summaries()
    assert counts["audit"] == 1
    assert row.details == {"actor_kind": "system", "counts": counts, "failed": []}
    assert (row.actor_id, row.study_id, row.new_value) == (None, None, str(sum(counts.values())))


async def _wait_for_row_lock(maker) -> None:
    """Return once another backend of this test DB waits on a row lock."""
    for _ in range(200):
        async with maker() as s:
            if await s.scalar(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ):
                return
        await asyncio.sleep(0.05)
    pytest.fail("the concurrent transaction never waited on the owner row")


def _create_late_study(session, owner_id):
    return studies_repo.create_study(
        session,
        study_id="late",
        name="late",
        file_path="late.csv",
        row_count=1,
        column_count=1,
        owner_id=owner_id,
    )


async def test_guest_purge_waits_for_an_inflight_upload_and_deletes_it(retention_db):
    guest = await _make_user(retention_db, anonymous=True)
    async with retention_db() as upload, retention_db() as purge:
        await _create_late_study(upload, guest)  # not committed yet
        purging = asyncio.create_task(studies_repo.purge_anonymous_user(purge, guest))
        await _wait_for_row_lock(retention_db)
        await upload.commit()
        assert await purging == ["late.csv"]
        await purge.commit()

    async with retention_db() as s:
        assert await s.get(Study, "late") is None  # not left behind with owner NULL
        assert await s.get(User, guest) is None


async def test_upload_for_a_guest_being_purged_is_refused(retention_db):
    guest = await _make_user(retention_db, anonymous=True)
    async with retention_db() as purge, retention_db() as upload:
        await studies_repo.purge_anonymous_user(purge, guest)  # not committed yet
        creating = asyncio.create_task(_create_late_study(upload, guest))
        await _wait_for_row_lock(retention_db)
        await purge.commit()
        with pytest.raises(AuthError):
            await creating

    async with retention_db() as s:
        assert await s.get(Study, "late") is None
