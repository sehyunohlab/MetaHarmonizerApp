"""
Data-retention cron job (spec §6.8).

Runs nightly (arq cron in ``arq_worker.py``) and via CLI. Purges aged data so a
long-lived instance's storage/DB stay bounded:
  - files in the local upload folder that no study references (failed deletes,
    aborted uploads, s3:// staging leftovers) older than RETENTION_UPLOADS_DAYS
    (default 90; 0 = never)
  - sessions that ended, by sign-out or expiry, more than
    RETENTION_REVOKED_SESSIONS_DAYS ago (default 90)
  - idle (never-completed) studies older than RETENTION_IDLE_STUDY_DAYS
    (default 7) — rows, cascade children, AND their uploaded files
  - audit/activity events older than RETENTION_AUDIT_DAYS (default 365;
    0 = keep forever)

A run that deletes anything, or has a step fail, records its counts in one
``retention.purged`` audit row.

Idempotent and safe: no-ops on empty dirs / no matching rows. Completed studies
(with their uploads) and, by default, recent audit history are never touched:
an upload is deleted only together with its study.

    python -m app.workers.retention            # run once
    python -m app.workers.retention --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections.abc import Awaitable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, func, text

from app.core.settings import settings
from app.core.storage import LocalStorage, delete_keys
from app.db.models import AuditEvent, EngineProposal
from app.db.models import Session as SessionModel
from app.db.session import SessionLocal
from app.repositories import audit as audit_repo
from app.repositories import studies as studies_repo

logger = logging.getLogger("app.retention")


def _delete_uploads(keys: list[str]) -> None:
    """Delete purged studies' uploads; call only after their rows are committed."""
    if failed := delete_keys(keys):
        raise RuntimeError(f"Could not delete {len(failed)} purged upload(s) from storage")


def _purge_dir(
    directory: Path,
    older_than_days: int,
    *,
    dry_run: bool,
    keep: set[str] | frozenset[str] = frozenset(),
) -> int:
    """Delete files in ``directory`` older than the cutoff, except names in
    ``keep``. Returns count."""
    if not directory.exists():
        return 0
    cutoff = time.time() - older_than_days * 86400
    purged = 0
    for path in directory.iterdir():
        if not path.is_file() or path.name.startswith(".") or path.name in keep:
            continue
        if path.stat().st_mtime < cutoff:
            purged += 1
            if not dry_run:
                path.unlink(missing_ok=True)
    return purged


# The local upload folder: the file:// store itself, and with s3:// the staging
# area every upload passes through before it is copied to the bucket.
UPLOADS_DIR = LocalStorage().base


async def _purge_orphan_uploads(older_than_days: int, *, dry_run: bool) -> int:
    """Delete files in the local upload folder that no study references once
    they're older than the cutoff: strays from failed deletes and, with s3://,
    copies a failed or interrupted upload left behind. A study's upload is
    deleted only with the study, through ``Storage``."""
    if older_than_days <= 0:
        return 0
    async with SessionLocal() as db:
        live = {Path(key).name for key in await studies_repo.list_upload_keys(db)}
    return _purge_dir(UPLOADS_DIR, older_than_days, dry_run=dry_run, keep=live)


async def _purge_revoked_sessions(older_than_days: int, *, dry_run: bool) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    # A session nobody signed out of ends when its refresh token expires.
    ended = func.coalesce(
        SessionModel.revoked_at,
        SessionModel.created_at + timedelta(days=settings.refresh_ttl_days),
    )
    async with SessionLocal() as db:
        result = await db.execute(delete(SessionModel).where(ended < cutoff))
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
        return result.rowcount or 0


async def _purge_idle_studies(*, dry_run: bool) -> int:
    async with SessionLocal() as db:
        n, keys = await studies_repo.purge_idle_studies_global(db, dry_run=dry_run)
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
    _delete_uploads(keys)
    return n


async def _purge_audit(older_than_days: int, *, dry_run: bool) -> int:
    if older_than_days <= 0:
        return 0  # 0 = keep the audit/activity log forever
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    async with SessionLocal() as db:
        # The append-only trigger lets DELETE through only in a transaction that
        # sets this flag; SET LOCAL ends with the transaction.
        await db.execute(text("SET LOCAL mh.audit_purge = 'on'"))
        result = await db.execute(delete(AuditEvent).where(AuditEvent.created_at < cutoff))
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
        return result.rowcount or 0


async def _purge_engine_proposals(older_than_days: int, *, dry_run: bool) -> int:
    if older_than_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    async with SessionLocal() as db:
        result = await db.execute(
            delete(EngineProposal).where(EngineProposal.last_used_at < cutoff)
        )
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
        return result.rowcount or 0


async def purge_expired_anonymous_sessions(*, dry_run: bool = False) -> dict[str, int]:
    """Purge expired anonymous guest users, their studies, and uploaded blobs.

    Exposed for the hourly arq cron so expired guest workspaces are reclaimed
    within ~1 hour of their TTL instead of waiting for the nightly sweep.
    """
    async with SessionLocal() as db:
        counts, keys = await studies_repo.purge_expired_anonymous_users(db, dry_run=dry_run)
        if dry_run:
            await db.rollback()
        else:
            await db.commit()
    _delete_uploads(keys)
    return counts


async def run_retention(*, dry_run: bool = False) -> dict[str, int]:
    """Run all retention purges; returns a per-category count.

    Each step runs even if an earlier one fails; failures are logged, then
    raised together so the cron job and the CLI still fail."""
    counts: dict[str, int] = {}
    failed: list[str] = []

    async def step(name: str, purge: Awaitable[int | dict[str, int]]) -> None:
        try:
            result = await purge
        except Exception:
            logger.exception("Retention step %s failed", name)
            failed.append(name)
            return
        if isinstance(result, dict):
            counts.update({f"{name}_{key}": n for key, n in result.items()})
        else:
            counts[name] = result

    await step("uploads", _purge_orphan_uploads(settings.retention_uploads_days, dry_run=dry_run))
    await step(
        "revoked_sessions",
        _purge_revoked_sessions(settings.retention_revoked_sessions_days, dry_run=dry_run),
    )
    await step("idle_studies", _purge_idle_studies(dry_run=dry_run))
    await step("anonymous", purge_expired_anonymous_sessions(dry_run=dry_run))
    await step("audit", _purge_audit(settings.retention_audit_days, dry_run=dry_run))
    await step(
        "engine_proposals",
        _purge_engine_proposals(settings.retention_engine_proposals_days, dry_run=dry_run),
    )
    if not dry_run and (any(counts.values()) or failed):
        try:
            await _record_purge(counts, failed)
        except Exception:
            logger.exception("Recording the retention summary failed")
            failed.append("audit_record")
    if failed:
        raise RuntimeError(f"Retention failed in: {', '.join(failed)}; other counts: {counts}")
    return counts


async def _record_purge(counts: dict[str, int], failed: list[str]) -> None:
    async with SessionLocal() as db:
        await audit_repo.add_audit_entry(
            db,
            study_id=None,
            action="retention.purged",
            new_value=str(sum(counts.values())),
            actor_kind="system",
            details={"counts": counts, "failed": failed},
        )
        await db.commit()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    counts = asyncio.run(run_retention(dry_run=args.dry_run))
    verb = "would purge" if args.dry_run else "purged"
    print(f"{verb}: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
