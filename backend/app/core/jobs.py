"""Redis-backed job state: progress snapshots and cancellation flags.

All state lives in Redis (never in-process) so it works across many concurrent
jobs and multiple API/worker instances. Redis ops here are best-effort — a blip
logs at debug and must never fail the job itself.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.core.redis import get_redis

logger = logging.getLogger(__name__)


# ── key helpers ───────────────────────────────────────────────────────────────
def _snapshot_key(study_id: str) -> str:
    return f"job:snapshot:{study_id}"


def _cancel_key(study_id: str) -> str:
    return f"job:cancel:{study_id}"


# ── progress snapshot ─────────────────────────────────────────────────────────
async def publish_progress(study_id: str, payload: dict[str, Any]) -> None:
    """Store a progress event as the study's latest snapshot (1h TTL)."""
    payload = {"study_id": study_id, **payload}
    try:
        await get_redis().set(_snapshot_key(study_id), json.dumps(payload), ex=3600)
    except Exception:
        # Best-effort: a Redis blip must never fail the job itself.
        logger.debug("publish_progress failed for %s", study_id, exc_info=True)


async def get_snapshot(study_id: str) -> dict[str, Any] | None:
    try:
        raw = await get_redis().get(_snapshot_key(study_id))
        return json.loads(raw) if raw else None
    except Exception:
        logger.debug("get_snapshot failed for %s", study_id, exc_info=True)
        return None


# ── cancellation ──────────────────────────────────────────────────────────────
async def request_cancel(study_id: str) -> None:
    try:
        await get_redis().set(_cancel_key(study_id), "1", ex=3600)
    except Exception:
        logger.debug("request_cancel failed for %s", study_id, exc_info=True)


async def is_cancelled(study_id: str) -> bool:
    try:
        return bool(await get_redis().get(_cancel_key(study_id)))
    except Exception:
        logger.debug("is_cancelled failed for %s", study_id, exc_info=True)
        return False


async def clear_cancel(study_id: str) -> None:
    try:
        await get_redis().delete(_cancel_key(study_id))
    except Exception:
        logger.debug("clear_cancel failed for %s", study_id, exc_info=True)


class JobCancelled(Exception):
    """Raised inside the task when a cancel flag is observed at a stage boundary."""
