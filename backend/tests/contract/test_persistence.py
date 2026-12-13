"""Persistence contract tests against the dev Postgres.

Covers:
  - audit_events is append-only (UPDATE/DELETE raise) — G4 / spec §4.3

Skipped automatically if the dev Postgres is not reachable.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import AuditEvent

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def session(database_url):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    # Skip the whole module's DB tests if Postgres isn't up.
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable (run scripts/dev_services.ps1 start)")

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def test_audit_events_append_only(session):
    # INSERT allowed
    evt = AuditEvent(action="unit_test_insert")
    session.add(evt)
    await session.commit()
    evt_id = evt.id  # capture as plain int before any failed txn expires the ORM state

    # UPDATE blocked by the trigger
    with pytest.raises(DBAPIError):
        await session.execute(
            sa.text("UPDATE audit_events SET action='x' WHERE id=:i"), {"i": evt_id}
        )
    await session.rollback()

    # DELETE blocked by the trigger
    with pytest.raises(DBAPIError):
        await session.execute(
            sa.text("DELETE FROM audit_events WHERE id=:i"), {"i": evt_id}
        )
    await session.rollback()

    # The row is still there (immutable)
    still = await session.scalar(
        sa.select(AuditEvent.action).where(AuditEvent.id == evt_id)
    )
    assert still == "unit_test_insert"

