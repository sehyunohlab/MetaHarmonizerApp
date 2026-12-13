"""
Job endpoints: the SPA polls a study's job state and can cancel the job.

The progress snapshot lives in Redis, written by whichever process runs the
job, so any API instance can answer the poll.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jobs import get_snapshot, request_cancel
from app.db.models import User
from app.db.session import get_db
from app.repositories import jobs as jobs_repo
from app.repositories import studies as studies_repo
from app.routers.deps import current_user, ensure_study_visible, require_role

router = APIRouter(prefix="/api/v1", tags=["jobs"])


@router.get("/jobs/{study_id}")
async def job_status(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """Latest job state for a study, with its latest progress snapshot."""
    ensure_study_visible(await studies_repo.get_study(db, study_id), user)
    job = await jobs_repo.latest_for_study(db, study_id)
    snapshot = await get_snapshot(study_id)
    return {
        "study_id": study_id,
        "state": job.state if job else None,
        "attempt": job.attempt if job else 0,
        "error_code": job.error_code if job else None,
        "progress": snapshot,
    }


@router.post("/jobs/{study_id}/cancel", status_code=202)
async def cancel_job(
    study_id: str,
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """Request cancellation of a running harmonize job.

    Owner-scoped via ``ensure_study_visible`` so a caller cannot cancel another
    user's harmonization job. Sets the Redis cancel flag the worker polls at
    each stage boundary; the worker then records the terminal ``cancelled``
    state.
    """
    ensure_study_visible(await studies_repo.get_study(db, study_id), user)
    await request_cancel(study_id)
    return {"study_id": study_id, "cancel_requested": True}
