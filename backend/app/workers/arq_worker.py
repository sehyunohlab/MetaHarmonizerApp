"""
arq worker (Sprint 4, ``JOB_MODE=queue``).

Run with::

    cd backend
    arq app.workers.arq_worker.WorkerSettings

Each worker process pre-warms the engine once on startup and then processes one
job at a time; scale concurrency by running more worker processes/containers.
Retries (3 attempts, backoff) and the hard timeout are enforced by arq here. At
the hard timeout arq cancels the job task, but its engine thread cannot be
killed and runs on in the background; the job fails itself cleanly a minute
before that, and a reaper cron fails jobs that a lost worker left running or
that arq dropped before they started.
"""

from __future__ import annotations

import logging

from arq import Retry, cron
from arq.connections import RedisSettings

from app.core.settings import settings
from app.workers.retention import purge_expired_anonymous_sessions, run_retention
from app.workers.tasks import (
    RetryableJobError,
    nightly_labeled_export,
    reap_stale_jobs,
    retry_delay_sec,
    run_harmonize,
)

logger = logging.getLogger("app.worker")


async def harmonize_job(ctx, **kwargs) -> None:
    """arq entry point — delegates to the shared task implementation."""
    try:
        await run_harmonize(**kwargs)
    except RetryableJobError as exc:
        raise Retry(defer=retry_delay_sec(exc.attempt)) from exc


async def nightly_labeled_export_job(ctx) -> None:
    """Cron entry point — persist the global labeled dataset (G9/U16)."""
    await nightly_labeled_export()


async def retention_job(ctx) -> None:
    """Cron entry point — nightly data-retention purge (§6.8)."""
    counts = await run_retention()
    logger.info("retention purge: %s", counts)


async def anonymous_purge_job(ctx) -> None:
    """Hourly cron entry point — reclaim expired anonymous guest workspaces."""
    counts = await purge_expired_anonymous_sessions()
    if counts["users"] or counts["studies"]:
        logger.info("anonymous guest purge: %s", counts)


async def stale_job_reaper_job(ctx) -> None:
    """Cron entry point — fail harmonize jobs that arq will never finish."""
    reaped = await reap_stale_jobs()
    if reaped:
        logger.warning("failed %d lost harmonize job(s)", reaped)


async def _startup(ctx) -> None:
    # Load the engine + dictionaries once so the first job isn't cold.
    try:
        from app.engine_adapter import get_engine

        get_engine().pre_warm()
    except Exception:  # noqa: BLE001
        logger.warning("engine pre-warm skipped", exc_info=True)


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    functions = [harmonize_job]
    cron_jobs = [
        # Nightly labeled-dataset dump (G9/U16), 02:30 server time.
        cron(nightly_labeled_export_job, hour=2, minute=30, run_at_startup=False),
        # Nightly data-retention purge (§6.8), 03:30 server time.
        cron(retention_job, hour=3, minute=30, run_at_startup=False),
        # Hourly ephemeral guest cleanup so expired workspaces purge near TTL.
        cron(anonymous_purge_job, minute=15, run_at_startup=False),
        # Every 10 minutes: fail jobs a lost worker left running or arq dropped.
        cron(stale_job_reaper_job, minute=set(range(0, 60, 10)), run_at_startup=False),
    ]
    on_startup = _startup
    max_jobs = settings.worker_max_jobs
    job_timeout = settings.job_hard_timeout_sec
    max_tries = settings.job_max_attempts
    retry_jobs = True
