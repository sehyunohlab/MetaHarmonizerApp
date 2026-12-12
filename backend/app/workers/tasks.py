"""
Harmonize job task (Sprint 4).

The single source of truth for *running* a harmonization, shared by both the
arq worker (``queue`` mode) and the inline executor (``inline`` mode). It:

- drives the job_runs lifecycle (queued -> running -> succeeded/failed/cancelled),
- publishes stage-by-stage progress on the Redis bus (so every connected user
  sees live updates regardless of which process runs the work),
- checks the cancel flag at each stage boundary,
- runs the CPU-heavy engine pipeline in a worker thread so the API event loop
  stays responsive for other concurrent users.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from datetime import datetime, timedelta, timezone

import anyio
import pandas as pd
from arq.constants import expires_extra_ms

from app.core.jobs import (
    JobCancelled,
    clear_cancel,
    is_cancelled,
    notify_user,
    publish_progress,
)
from app.core.settings import JOB_FAILURE_MARGIN_SEC, settings
from app.core.storage import get_storage
from app.db.session import SessionLocal
from app.engine_adapter import get_engine
from app.repositories import audit as audit_repo
from app.repositories import engine_proposals as proposal_repo
from app.repositories import jobs as jobs_repo
from app.repositories import mappings as mappings_repo
from app.repositories import ontology as ontology_repo
from app.repositories import studies as studies_repo
from app.repositories import users as users_repo
from app.services import engine_proposal_cache as proposal_cache

logger = logging.getLogger("app.jobs")


class RetryableJobError(RuntimeError):
    def __init__(self, message: str, attempt: int):
        super().__init__(message)
        self.attempt = attempt


class PermanentJobError(RuntimeError):
    pass


def retry_delay_sec(attempt: int) -> int:
    return settings.job_retry_delay_sec * (2 ** (attempt - 1))

# Stage weights for a smooth progress bar (parse, schema, ontology, finalize).
_STAGES = [
    ("parse", "Reading file", 10),
    ("schema", "Mapping columns to schema", 55),
    ("ontology", "Resolving ontology terms", 90),
    ("done", "Finalizing", 100),
]


async def _emit(study_id: str, *, stage: str, message: str, pct: int, state: str = "running") -> None:
    await publish_progress(
        study_id,
        {"type": "progress", "stage": stage, "message": message, "pct": pct, "state": state},
    )


async def _checkpoint(study_id: str) -> None:
    """Raise if a cancel was requested — called at every stage boundary."""
    if await is_cancelled(study_id):
        raise JobCancelled()


async def _set_status(study_id: str, status: str) -> None:
    """Persist a study status change in its own short-lived transaction."""
    async with SessionLocal() as session:
        await studies_repo.update_status(session, study_id, status)
        await session.commit()


def _load_study_table(file_path: str, suffix: str) -> tuple[pd.DataFrame, list[str], dict[str, str]]:
    """Download, validate, and parse the uploaded table once per harmonize job."""
    sep = "\t" if suffix in (".tsv", ".txt") else ","
    with get_storage().local(file_path) as local_csv:
        max_bytes = settings.max_upload_mb * 1024 * 1024
        size = local_csv.stat().st_size
        if size > max_bytes:
            raise PermanentJobError(
                f"Stored upload is {size} bytes, exceeding the {max_bytes}-byte limit."
            )
        raw_df = pd.read_csv(local_csv, sep=sep, low_memory=False)
        if settings.max_upload_rows and len(raw_df) > settings.max_upload_rows:
            raise PermanentJobError(
                f"Stored upload has {len(raw_df)} rows, exceeding the "
                f"{settings.max_upload_rows}-row limit."
            )
        str_df = pd.read_csv(local_csv, sep=sep, dtype=str, keep_default_na=True)
    columns, value_fingerprints = proposal_cache.column_signatures_from_df(str_df)
    return raw_df, columns, value_fingerprints


def _run_pipeline(
    study_id: str,
    file_path: str,
    suffix: str,
    curated_path: str,
    *,
    mode: str = "both",
    ontology_columns: list[str] | None = None,
    target_schema: str | None = None,
    no_egress: bool = False,
    cached_schema: list[dict] | None = None,
    cached_ontology: list[dict] | None = None,
    raw_df: pd.DataFrame | None = None,
) -> dict:
    """Synchronous, CPU-heavy engine work — executed in a worker thread.

    ``mode`` selects which mappers run:

    - ``"both"``      : schema mapping then value→ontology mapping (default).
    - ``"schema"``    : SchemaMapper only — column→field, no ontology pass.
    - ``"ontology"``  : OntologyMapper only — return just the value→ontology
                        results. Schema mapping is still run *internally* to
                        resolve each column's curated field, because the
                        ontology vocabularies are keyed by curated field (e.g.
                        ``sex``, ``body_site``) — not by the raw column name.
                        Without that resolution a column like ``gender`` would
                        never route to the ``sex`` value dictionary, so the
                        ontology output would silently differ from ``both``.
                        The internal schema mappings are not persisted.

    ``ontology_columns`` scopes the ontology pass (in both ``"both"`` and
    ``"ontology"`` modes): when provided, only those columns are value-mapped.
    Leave it empty to resolve every column.

    Returns the raw engine results; persistence happens back on the event loop
    via async repositories (a worker thread can't use the async session)."""
    sep = "\t" if suffix in (".tsv", ".txt") else ","
    scope = {c.strip() for c in (ontology_columns or []) if c and c.strip()}
    need_schema_run = cached_schema is None and mode in ("both", "schema", "ontology")

    schema_results: list[dict] = []
    onto_results: list[dict] = []
    schema_all: list[dict] = cached_schema if cached_schema is not None else []

    if raw_df is None or need_schema_run:
        with get_storage().local(file_path) as local_csv:
            if raw_df is None:
                max_bytes = settings.max_upload_mb * 1024 * 1024
                size = local_csv.stat().st_size
                if size > max_bytes:
                    raise PermanentJobError(
                        f"Stored upload is {size} bytes, exceeding the {max_bytes}-byte limit."
                    )
                raw_df = pd.read_csv(local_csv, sep=sep, low_memory=False)
                if settings.max_upload_rows and len(raw_df) > settings.max_upload_rows:
                    raise PermanentJobError(
                        f"Stored upload has {len(raw_df)} rows, exceeding the "
                        f"{settings.max_upload_rows}-row limit."
                    )
            if need_schema_run:
                curated_df = pd.read_csv(curated_path, low_memory=False)
                schema_all = get_engine().harmonize_schema(
                    raw_df,
                    curated_df,
                    csv_path=str(local_csv),
                    target_schema=target_schema,
                    schema_version_path=curated_path,
                    no_egress=bool(no_egress or settings.nci_offline_only),
                )

    # Only "both" and "schema" expose the schema mappings to the curator.
    if mode in ("both", "schema"):
        schema_results = schema_all

    if cached_ontology is not None:
        onto_results = cached_ontology
    elif mode in ("both", "ontology"):
        schema_for_onto = schema_all
        if scope:
            schema_for_onto = [
                m for m in schema_all if m.get("raw_column") in scope
            ]
        onto_results = (
            get_engine().map_values(raw_df, schema_for_onto, target_schema=target_schema) or []
        )

    return {
        "schema_results": schema_results,
        "onto_results": onto_results,
        "mode": mode,
        "columns": len(schema_results),
        "rows": int(len(raw_df)),
        "ontology_values": len(onto_results),
        "cache_schema_results": schema_all,
        "schema_cache_hit": cached_schema is not None,
        "ontology_cache_hit": cached_ontology is not None,
    }


async def run_harmonize(
    *,
    job_id: int,
    study_id: str,
    file_path: str,
    suffix: str,
    curated_path: str,
    owner_id: int | None = None,
    mode: str = "both",
    ontology_columns: list[str] | None = None,
    target_schema: str | None = None,
    no_egress: bool = False,
) -> None:
    """Execute one harmonize attempt and raise when another attempt is due."""
    # arq's hard-timeout clock starts with this task: fail cleanly before it fires.
    deadline = (
        asyncio.get_running_loop().time()
        + settings.job_hard_timeout_sec
        - JOB_FAILURE_MARGIN_SEC
    )
    async with SessionLocal() as session:
        job = await jobs_repo.get_job(session, job_id)
        if job is None:
            logger.warning("run_harmonize: job %s not found", job_id)
            return
        if job.state in ("succeeded", "failed", "cancelled"):
            # e.g. failed by the stale-job reaper before arq re-ran it.
            logger.warning("run_harmonize: job %s already %s", job_id, job.state)
            return
        await jobs_repo.mark_running(session, job)
        attempt = job.attempt
        if attempt > 1:
            from sqlalchemy import delete

            from app.db.models import Mapping, OntologyMapping

            await session.execute(delete(Mapping).where(Mapping.study_id == study_id))
            await session.execute(
                delete(OntologyMapping).where(OntologyMapping.study_id == study_id)
            )
        await session.commit()

    try:
        await _checkpoint(study_id)
        if mode in ("both", "ontology"):
            from app.engine_adapter._ontology import runtime_asset_error

            if error := runtime_asset_error():
                raise PermanentJobError(error)
        await _emit(study_id, stage="parse", message="Reading file", pct=10)

        await _set_status(study_id, "processing")
        _schema_msg = (
            "Resolving ontology terms"
            if mode == "ontology"
            else "Mapping columns to schema"
        )
        await _emit(study_id, stage="schema", message=_schema_msg, pct=30)

        effective_no_egress = bool(no_egress or settings.nci_offline_only)
        raw_df, columns, value_fingerprints = await anyio.to_thread.run_sync(
            _load_study_table, file_path, suffix
        )
        owner_is_anonymous = False
        async with SessionLocal() as session:
            study = await studies_repo.get_study(session, study_id)
            if study is None:
                raise RuntimeError(f"study {study_id} disappeared before processing")
            if owner_id is not None:
                owner = await users_repo.get_by_id(session, owner_id)
                owner_is_anonymous = bool(owner and getattr(owner, "is_anonymous", False))

            health = get_engine().health()
            schema_scope, ontology_scope = proposal_cache.scopes(
                schema_version_id=study.get("schema_version_id"),
                ontology_snapshot_id=study.get("ontology_snapshot_id"),
                target_schema=target_schema,
                engine_version=health.version,
                engine_ref=getattr(health, "engine_ref", None),
                nci_offline=effective_no_egress,
            )
            schema_key_map = proposal_cache.schema_keys(columns, value_fingerprints)
            schema_cached = await proposal_repo.lookup(
                session,
                scope_key=schema_scope,
                kind="schema",
                keys=list(schema_key_map),
            )
            cached_schema = proposal_cache.hydrate_schema(
                columns, schema_cached, value_fingerprints
            )

            cached_ontology: list[dict] | None = None
            if cached_schema is not None and mode in ("both", "ontology"):
                ontology_inputs = await anyio.to_thread.run_sync(
                    functools.partial(
                        proposal_cache.ontology_inputs_from_df,
                        raw_df,
                        cached_schema,
                        ontology_columns,
                        target_schema,
                    )
                )
                ontology_cached = await proposal_repo.lookup(
                    session,
                    scope_key=ontology_scope,
                    kind="ontology",
                    keys=list(ontology_inputs),
                )
                cached_ontology = proposal_cache.hydrate_ontology(
                    ontology_inputs, ontology_cached
                )
            await session.commit()

        # Heavy engine work off the event loop; re-check cancel before & after.
        await _checkpoint(study_id)
        try:
            async with asyncio.timeout_at(deadline) as job_timeout:
                result = await anyio.to_thread.run_sync(
                    functools.partial(
                        _run_pipeline,
                        study_id,
                        file_path,
                        suffix,
                        curated_path,
                        mode=mode,
                        ontology_columns=ontology_columns,
                        target_schema=target_schema,
                        no_egress=effective_no_egress,
                        cached_schema=cached_schema,
                        cached_ontology=cached_ontology,
                        raw_df=raw_df,
                    )
                )
        except TimeoutError as exc:
            if not job_timeout.expired():
                raise
            # Python threads cannot be killed: the engine thread may keep running.
            raise PermanentJobError(
                "Harmonization exceeded the "
                f"{settings.job_hard_timeout_sec}-second job time limit."
            ) from exc
        await _checkpoint(study_id)

        # Persist engine output on the event loop via async repositories.
        schema_results = result.pop("schema_results")
        onto_results = result.pop("onto_results")
        cache_schema_results = result.pop("cache_schema_results")
        async with SessionLocal() as session:
            # Never persist ephemeral anonymous guest column names or cell values
            # into the permanent shared engine_proposals table (guests still benefit
            # from read-only cache hits on common / sample inputs above).
            if not owner_is_anonymous:
                await proposal_repo.upsert_many(
                    session,
                    scope_key=schema_scope,
                    kind="schema",
                    proposals=proposal_cache.schema_proposals(
                        cache_schema_results, value_fingerprints
                    ),
                    engine_version=health.version,
                )
                await proposal_repo.upsert_many(
                    session,
                    scope_key=ontology_scope,
                    kind="ontology",
                    proposals=proposal_cache.ontology_proposals(onto_results),
                    engine_version=health.version,
                )
            await mappings_repo.insert_mappings(session, study_id, schema_results)
            if onto_results:
                await ontology_repo.insert_ontology_mappings(
                    session, study_id, onto_results
                )
            # Pre-apply the curator's remembered decisions (ADR-0002 read path).
            await session.flush()
            from app.services.learned_apply import apply_learned_decisions

            n_kb = await apply_learned_decisions(
                session,
                study_id,
                owner_id,
                target_schema=(
                    None if study.get("schema_version_id") else target_schema
                ),
            )
            await session.commit()
        if n_kb:
            logger.info("kb: pre-applied %d learned decision(s) for study %s",
                        n_kb, study_id)

        # Record the engine bundle that produced this study (reproducibility /
        # G4): engine version + loaded models go to the append-only audit log so
        # "what produced this mapping?" is always answerable. Best-effort:
        # provenance must never fail an otherwise-good harmonize.
        try:
            health = get_engine().health()
            async with SessionLocal() as session:
                await audit_repo.add_audit_entry(
                    session,
                    study_id=study_id,
                    action="harmonize.completed",
                    actor_id=owner_id,
                    new_value=f"{health.name} {health.version}",
                    details={
                        "engine": health.name,
                        "engine_version": health.version,
                        "models": health.loaded_models,
                        "mode": mode,
                        "no_egress": effective_no_egress,
                        "schema_cache_hit": result["schema_cache_hit"],
                        "ontology_cache_hit": result["ontology_cache_hit"],
                    },
                )
                await session.commit()
        except Exception:  # noqa: BLE001 — provenance is best-effort
            logger.warning(
                "engine-bundle provenance not recorded for study %s", study_id, exc_info=True
            )

        await _emit(study_id, stage="ontology", message="Resolving ontology terms", pct=90)
        await _set_status(study_id, "review")

        async with SessionLocal() as session:
            job = await jobs_repo.get_job(session, job_id)
            if job:
                await jobs_repo.mark_succeeded(session, job)
                await session.commit()

        await clear_cancel(study_id)
        await publish_progress(
            study_id,
            {
                "type": "complete",
                "stage": "done",
                "state": "succeeded",
                "pct": 100,
                "message": f"Harmonization complete — {result['columns']} columns.",
                "result": result,
            },
        )
        if owner_id:
            await notify_user(
                owner_id,
                {"type": "job_complete", "study_id": study_id, "result": result},
            )

    except JobCancelled:
        await _set_status(study_id, "cancelled")
        async with SessionLocal() as session:
            job = await jobs_repo.get_job(session, job_id)
            if job:
                await jobs_repo.mark_cancelled(session, job)
                await session.commit()
        await clear_cancel(study_id)
        await publish_progress(
            study_id,
            {"type": "cancelled", "stage": "done", "state": "cancelled", "pct": 0,
             "message": "Harmonization cancelled."},
        )

    except asyncio.CancelledError:
        # arq cancels this task at its hard timeout (never re-run) or on worker
        # shutdown (re-run while tries remain); inline mode never re-runs. A
        # cancel at or after our own deadline can only be the hard timeout, so
        # that and the last attempt must record a terminal state here; an
        # earlier attempt stopped by a shutdown stays running for arq's re-run.
        if (
            settings.job_mode != "queue"
            or attempt >= _max_attempts()
            or asyncio.get_running_loop().time() >= deadline
        ):
            try:
                await asyncio.shield(
                    _record_failure(
                        job_id,
                        study_id,
                        attempt,
                        "Harmonization was interrupted by a worker timeout or shutdown.",
                        exhausted=True,
                    )
                )
            except Exception:  # noqa: BLE001 — keep the cancel; the reaper fails the job later
                logger.exception("could not record interrupted harmonize job %s", job_id)
        raise

    except Exception as exc:
        logger.exception("harmonize job %s failed", job_id)
        exhausted = isinstance(exc, PermanentJobError) or attempt >= _max_attempts()
        await _record_failure(job_id, study_id, attempt, str(exc), exhausted=exhausted)
        if not exhausted:
            raise RetryableJobError(str(exc), attempt) from exc


async def _record_failure(
    job_id: int, study_id: str, attempt: int, error: str, *, exhausted: bool
) -> None:
    """Persist a failed attempt: dead-lettered when exhausted, else re-queued."""
    async with SessionLocal() as session:
        job = await jobs_repo.get_job(session, job_id)
        if job is not None and job.state != "running":
            return  # already finished, e.g. cancelled just after it succeeded
        await studies_repo.update_status(
            session, study_id, "failed" if exhausted else "queued"
        )
        if job:
            if exhausted:
                await jobs_repo.mark_failed(
                    session,
                    job,
                    error_code="ENGINE_ERROR",
                    error_message=error,
                    dead_letter=True,
                )
            else:
                await jobs_repo.mark_retrying(
                    session,
                    job,
                    error_code="ENGINE_ERROR",
                    error_message=error,
                )
        await session.commit()
    await publish_progress(
        study_id,
        {
            "type": "failed" if exhausted else "retrying",
            "stage": "done",
            "state": "failed" if exhausted else "queued",
            "pct": 0,
            "message": (
                "Harmonization failed. Please try again."
                if exhausted
                else f"Harmonization attempt {attempt} failed; retrying shortly."
            ),
        },
    )


# A job arq can no longer finish: still `running` past the hard timeout (its
# worker died, or it was cancelled without recording an outcome), or still
# `queued` after arq expired it (a job not started within a day is dropped).
# The margin absorbs clock skew and the cancel handler's own writes.
_STALE_JOB_MARGIN = timedelta(minutes=5)


async def reap_stale_jobs() -> int:
    """Fail jobs that arq will never finish and free their studies."""
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        jobs = await jobs_repo.list_stale(
            session,
            started_before=now - timedelta(seconds=settings.job_hard_timeout_sec)
            - _STALE_JOB_MARGIN,
            queued_before=now - timedelta(milliseconds=expires_extra_ms) - _STALE_JOB_MARGIN,
        )
        for job in jobs:
            await jobs_repo.mark_failed(
                session,
                job,
                error_code="TIMEOUT",
                error_message="The job was lost by its worker or queue and was marked failed.",
                dead_letter=True,
            )
        study_ids = [job.study_id for job in jobs if job.study_id]
        await studies_repo.fail_active(session, study_ids)
        await session.commit()
    for study_id in study_ids:
        await publish_progress(
            study_id,
            {"type": "failed", "stage": "done", "state": "failed", "pct": 0,
             "message": "Harmonization failed. Please try again."},
        )
    return len(jobs)


def _max_attempts() -> int:
    return settings.job_max_attempts


async def nightly_labeled_export() -> dict:
    """Write the global labeled dataset (G9/U16) to ``backend/data/exports/labeled/``.

    Dumps every study's curator-confirmed schema + ontology mappings as a dated
    CSV and JSONL plus a stable ``labeled-latest.*`` pointer, so a consumer can
    pull the confirmed-mapping corpus without recomputing. Runs nightly via the
    arq cron; safe to invoke manually. Never raises — a failure is logged."""
    import datetime as _dt
    from pathlib import Path

    from app.services.exporter import export_all_labeled

    out_dir = Path(__file__).resolve().parents[2] / "data" / "exports" / "labeled"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.date.today().isoformat()
    written: dict[str, str] = {}
    try:
        async with SessionLocal() as session:
            for ext in ("csv", "jsonl"):
                content = await export_all_labeled(session, ext)
                (out_dir / f"labeled-{stamp}.{ext}").write_text(content, encoding="utf-8")
                (out_dir / f"labeled-latest.{ext}").write_text(content, encoding="utf-8")
                written[ext] = str(out_dir / f"labeled-{stamp}.{ext}")
        logger.info("nightly_labeled_export wrote %s", written)
    except Exception:  # noqa: BLE001 — a scheduled job must not crash the worker
        logger.exception("nightly_labeled_export failed")
    return written
