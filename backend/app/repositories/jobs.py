"""
job_runs lifecycle (Sprint 4, spec §6.3).

State machine: queued -> running -> {succeeded | failed | cancelled}.
On terminal failure after retries, a row is also written to ``job_failures``
(dead-letter) for the admin re-queue/discard surface.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import JobFailure, JobRun


async def create_job(
    db: AsyncSession, *, study_id: str, kind: str, owner_id: int | None = None
) -> JobRun:
    job = JobRun(study_id=study_id, owner_id=owner_id, kind=kind, state="queued", attempt=0)
    db.add(job)
    await db.flush()
    return job


async def quota_wait_seconds(
    db: AsyncSession, owner_id: int, *, limit: int, window_hours: int
) -> int:
    """Seconds until the account may submit again: 0 while it has fewer than
    ``limit`` runs in the last ``window_hours``, else until its ``limit``-th
    newest run leaves that window. A run that failed before a worker started it
    (storage or queue unavailable) doesn't count."""
    now = datetime.now(timezone.utc)
    window = timedelta(hours=window_hours)
    frees_a_slot = await db.scalar(
        select(JobRun.created_at)
        .where(
            JobRun.owner_id == owner_id,
            JobRun.created_at > now - window,
            or_(JobRun.state != "failed", JobRun.started_at.is_not(None)),
        )
        .order_by(JobRun.created_at.desc())
        .offset(limit - 1)
        .limit(1)
    )
    if frees_a_slot is None:
        return 0
    return math.ceil((frees_a_slot + window - now).total_seconds())


async def get_job(db: AsyncSession, job_id: int) -> JobRun | None:
    return await db.get(JobRun, job_id)


async def latest_for_study(db: AsyncSession, study_id: str) -> JobRun | None:
    stmt = (
        select(JobRun)
        .where(JobRun.study_id == study_id)
        .order_by(JobRun.created_at.desc())
        .limit(1)
    )
    return await db.scalar(stmt)


async def list_stale(
    db: AsyncSession, *, started_before: datetime, queued_before: datetime
) -> list[JobRun]:
    """Jobs still ``running`` that started before ``started_before`` or still
    ``queued`` that were created before ``queued_before``, locked for update."""
    stmt = (
        select(JobRun)
        .where(
            or_(
                and_(JobRun.state == "running", JobRun.started_at < started_before),
                and_(JobRun.state == "queued", JobRun.created_at < queued_before),
            )
        )
        .with_for_update(skip_locked=True)
    )
    return list(await db.scalars(stmt))


async def mark_running(db: AsyncSession, job: JobRun) -> None:
    job.state = "running"
    job.attempt += 1
    job.started_at = datetime.now(timezone.utc)
    await db.flush()


async def mark_retrying(
    db: AsyncSession,
    job: JobRun,
    *,
    error_code: str,
    error_message: str,
) -> None:
    job.state = "queued"
    job.error_code = error_code
    job.error_message = error_message[:2000]
    job.finished_at = None
    await db.flush()


async def mark_succeeded(db: AsyncSession, job: JobRun) -> None:
    job.state = "succeeded"
    job.finished_at = datetime.now(timezone.utc)
    await db.flush()


async def mark_cancelled(db: AsyncSession, job: JobRun) -> None:
    job.state = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    await db.flush()


async def mark_failed(
    db: AsyncSession,
    job: JobRun,
    *,
    error_code: str,
    error_message: str,
    dead_letter: bool = False,
) -> None:
    job.state = "failed"
    job.error_code = error_code
    job.error_message = error_message[:2000]
    job.finished_at = datetime.now(timezone.utc)
    if dead_letter:
        db.add(
            JobFailure(
                job_run_id=job.id,
                study_id=job.study_id,
                kind=job.kind,
                error_code=error_code,
                error_message=error_message[:2000],
                attempts=job.attempt,
            )
        )
    await db.flush()
