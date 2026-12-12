"""Retention job tests (spec §6.8).

The directory-purge logic is tested in isolation with a temp dir (no DB needed);
the DB purges run against the isolated test Postgres.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as db_session
import app.workers.retention as retention
from app.db.models import Session as SessionModel, Study, User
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
        await s.commit()
        uid = user.id

    purged = await _purge_revoked_sessions(90, dry_run=False)
    assert purged >= 1  # the 100-day-old one is gone

    async with db_session.SessionLocal() as s:
        remaining = await s.scalar(
            sa.select(sa.func.count()).select_from(SessionModel).where(SessionModel.user_id == uid)
        )
        assert remaining == 1  # recent revoked session survives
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
