"""
MetaHarmonizer — Harmonize Router

Handles file upload, triggers the harmonization pipeline, and returns results.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import logging
import math
import re
import shutil
import uuid
from pathlib import Path

import anyio
import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AuthError, ServiceUnavailableError
from app.core.settings import settings
from app.core.storage import get_storage
from app.core.uploads import check_upload_size, read_study_frame
from app.db.models import User
from app.db.session import get_db
from app.repositories import audit as audit_repo
from app.repositories import jobs as jobs_repo
from app.repositories import mappings as mappings_repo
from app.repositories import studies as studies_repo
from app.routers.deps import (
    actor_label,
    current_user,
    ensure_study_visible,
    owned_study,
    require_role,
)
from app.schemas.harmonize import HarmonizeAccepted
from app.schemas.studies import StudyOut
from app.services import audit_trail, engine_status, schema_catalog
from app.services.harmonizer import generate_study_id
from app.workers.queue import enqueue_harmonize, has_capacity

router = APIRouter(prefix="/api/v1", tags=["harmonize"])
logger = logging.getLogger("app.harmonize")

UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "uploads"
SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "samples"
CURATED_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent
    / "metadata_samples"
    / "curated_meta.csv"
)

_ALLOWED_SUFFIXES = (".csv", ".tsv", ".txt")

# Bundled de-identified public sample datasets that execute through the real
# harmonization pipeline (one-click runnable in guest or signed-in sessions).
_BUNDLED_SAMPLES: dict[str, dict] = {
    "cptac_clinical_demo": {
        "id": "cptac_clinical_demo",
        "name": "CPTAC Pan-Cancer Clinical Sample",
        "description": (
            "18 de-identified multi-tumor clinical records modeled on CPTAC/cBioPortal "
            "conventions (demographics, primary site, diagnosis, stage, treatment, survival)."
        ),
        "filename": "cptac_clinical_demo.csv",
        "target_schema": "omicsmlprepo_cbio",
        "license": "CC0 / De-identified demo",
    },
    "microbiome_demo": {
        "id": "microbiome_demo",
        "name": "Human Gut Microbiome Sample (cMD)",
        "description": (
            "20 de-identified metagenomic metadata records modeled on curatedMetagenomicData "
            "(body site, disease status, age group, country, BMI, antibiotic use)."
        ),
        "filename": "microbiome_demo.csv",
        "target_schema": "cmd",
        "license": "CC0 / De-identified demo",
    },
}


def _sample_record(sample_id: str) -> tuple[dict, Path]:
    meta = _BUNDLED_SAMPLES.get(sample_id)
    if not meta:
        raise HTTPException(404, f"Sample dataset '{sample_id}' not found.")
    path = SAMPLES_DIR / meta["filename"]
    if not path.is_file():
        raise HTTPException(404, f"Sample file for '{sample_id}' is not installed.")
    return meta, path


def _validate_mode(mode: str) -> str:
    mode = (mode or "both").strip().lower()
    if mode not in ("both", "schema", "ontology"):
        raise HTTPException(400, "Invalid mode. Allowed: 'both', 'schema', 'ontology'.")
    return mode


def _validate_suffix(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise HTTPException(400, f"Unsupported file type '{suffix}'. Allowed: {_ALLOWED_SUFFIXES}")
    return suffix


def _parse_ontology_columns(value: str | None) -> list[str]:
    """Column names from a JSON array; any other value is the legacy
    comma-separated list, which cannot carry a name containing a comma."""
    try:
        names = json.loads(value or "[]")
    except (ValueError, RecursionError):
        names = None
    if isinstance(names, list):
        if not all(isinstance(name, str) for name in names):
            raise HTTPException(400, "ontology_columns must be a JSON array of column names.")
    else:
        names = (value or "").split(",")
    return [name.strip() for name in names if name.strip()]


async def _stream_upload(file: UploadFile, save_path: Path, max_mb: int) -> str:
    """Stream an upload to disk, enforcing the size cap without buffering it all.

    Returns the sha256 of the bytes written (used for double-submit dedup).
    """
    max_bytes = max_mb * 1024 * 1024
    hasher = hashlib.sha256()
    written = 0
    with open(save_path, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            written += len(chunk)
            if written > max_bytes:
                f.close()
                save_path.unlink(missing_ok=True)
                check_upload_size(written, max_mb)  # raises 413
            hasher.update(chunk)
            f.write(chunk)
    return hasher.hexdigest()


async def _resolve_schema(
    db: AsyncSession, schema_version_id: int | None, target_schema: str | None = None
):
    """Resolve the schema version: explicit id (which must belong to
    ``target_schema`` when both are given), else the chosen target's current,
    else the bundled curated reference."""
    from app.repositories import schema_versions as schema_repo

    if schema_version_id is not None:
        chosen = await schema_repo.get_by_id(db, schema_version_id)
        if chosen is None:
            raise HTTPException(404, f"Schema version {schema_version_id} not found.")
        if target_schema and target_schema != chosen.target_schema:
            raise HTTPException(
                400,
                f"Schema version {schema_version_id} belongs to target schema "
                f"'{chosen.target_schema}', not '{target_schema}'.",
            )
    else:
        key = target_schema or schema_catalog.default_schema_key()
        chosen = await schema_repo.get_current(db, key)
    curated_path = Path(chosen.source_path) if chosen and chosen.source_path else CURATED_PATH
    if not curated_path.exists():
        raise HTTPException(
            500, "Curated reference file not found. Place curated_meta.csv in metadata_samples/."
        )
    return chosen, curated_path


_UNCLOSED_QUOTE = re.compile(r"EOF inside string starting at row (\d+)")
_FIELD_COUNT = re.compile(r"Expected (\d+) fields in line (\d+), saw (\d+)")
_FIX_AND_RETRY = "Fix the file and upload again."


def _unreadable_file_message(exc: Exception) -> str:
    """A short reason, with the file's 1-based line number, for a failed parse."""
    if match := _UNCLOSED_QUOTE.search(str(exc)):
        # pandas numbers this row from 0 at the header line.
        line = int(match.group(1)) + 1
        return f'Line {line} opens a quote (") that is never closed. {_FIX_AND_RETRY}'
    if match := _FIELD_COUNT.search(str(exc)):
        expected, line, found = match.groups()
        return f"Line {line} has {found} fields but the header has {expected}. {_FIX_AND_RETRY}"
    if isinstance(exc, pd.errors.EmptyDataError):
        return "The file is empty."
    if isinstance(exc, UnicodeDecodeError):
        return "The file isn't UTF-8 text. Save it as UTF-8 and upload again."
    return "The file couldn't be read as a comma- or tab-separated table."


def _read_shape(save_path: Path, suffix: str) -> pd.DataFrame:
    try:
        shape_df = read_study_frame(save_path, suffix)
    except Exception as exc:
        raise HTTPException(422, _unreadable_file_message(exc)) from exc
    if shape_df.empty:
        raise HTTPException(
            400, "The file has column names but no data rows. Add at least one row and upload again."
        )
    return shape_df


def _effective_upload_mb(user: User) -> int:
    if getattr(user, "is_anonymous", False):
        return min(settings.max_upload_mb, settings.anonymous_max_upload_mb)
    return settings.max_upload_mb


def _effective_row_cap(user: User) -> int:
    if getattr(user, "is_anonymous", False):
        anon_cap = settings.anonymous_max_upload_rows
        if settings.max_upload_rows and anon_cap:
            return min(settings.max_upload_rows, anon_cap)
        return anon_cap or settings.max_upload_rows
    return settings.max_upload_rows


def _effective_active_job_cap(user: User) -> int:
    if getattr(user, "is_anonymous", False):
        return settings.anonymous_max_active_jobs
    return settings.job_max_active_per_user


def _enforce_row_cap(shape_df: pd.DataFrame, user: User | None = None) -> None:
    cap = _effective_row_cap(user) if user is not None else settings.max_upload_rows
    if cap and len(shape_df) > cap:
        hint = (
            "Create a free account for larger datasets."
            if user is not None and getattr(user, "is_anonymous", False)
            else "Contact the operator for bulk access."
        )
        raise HTTPException(
            413,
            f"File has {len(shape_df)} rows, exceeding the limit of {cap}. {hint}",
        )


async def _accepted_for_existing(db: AsyncSession, dup: dict) -> HarmonizeAccepted:
    """202 response pointing at an already in-flight study/job (dedup path)."""
    existing_job = await jobs_repo.latest_for_study(db, dup["id"])
    return HarmonizeAccepted(
        job_id=existing_job.id if existing_job else 0,
        study_id=dup["id"],
        study_name=dup["name"],
        status=dup["status"],
        row_count=dup.get("row_count") or 0,
        column_count=dup.get("column_count") or 0,
        message="This file is already being harmonized.",
    )


async def _submit_harmonize(
    *,
    db_session: AsyncSession,
    user: User,
    filename: str,
    save_path: Path,
    study_id: str,
    suffix: str,
    content_sha256: str,
    mode: str,
    schema_version_id: int | None,
    onto_cols: list[str],
    target_schema: str | None,
    no_egress: bool,
) -> HarmonizeAccepted:
    effective_no_egress = bool(no_egress or settings.nci_offline_only)
    try:
        chosen_schema, curated_path = await _resolve_schema(
            db_session, schema_version_id, target_schema
        )
        # Parsing a large upload takes seconds: keep it off the event loop.
        shape_df = await anyio.to_thread.run_sync(_read_shape, save_path, suffix)
        _enforce_row_cap(shape_df, user)
    except Exception:
        save_path.unlink(missing_ok=True)
        raise

    owner_id = getattr(user, "id", None)
    effective_target_schema = (
        chosen_schema.target_schema
        if chosen_schema is not None
        else (target_schema or schema_catalog.default_schema_key())
    )
    dedup_scope = studies_repo.build_dedup_scope(
        target_schema=effective_target_schema,
        schema_version_id=chosen_schema.id if chosen_schema else None,
        mode=mode,
        ontology_columns=onto_cols,
        no_egress=effective_no_egress,
    )

    active_cap = _effective_active_job_cap(user)
    active_jobs = 0
    if owner_id:
        # Locks the owner until this transaction ends, whichever limits are on,
        # so submissions sent at once can't all pass the checks below.
        active_jobs = await studies_repo.lock_and_count_active_for_owner(db_session, owner_id)

    # Idempotency fast path: if this owner is already harmonizing an identical
    # file with identical options, return that in-flight job instead of
    # duplicating work.
    dup = await studies_repo.find_active_by_content(
        db_session,
        owner_id=owner_id,
        content_sha256=content_sha256,
        dedup_scope=dedup_scope,
    )
    if dup is not None:
        save_path.unlink(missing_ok=True)
        return await _accepted_for_existing(db_session, dup)

    if owner_id and settings.job_quota_per_user > 0:
        wait = await jobs_repo.quota_wait_seconds(
            db_session,
            owner_id,
            limit=settings.job_quota_per_user,
            window_hours=settings.job_quota_window_hours,
        )
        if wait:
            save_path.unlink(missing_ok=True)
            hours, minutes = divmod(math.ceil(wait / 60), 60)
            raise HTTPException(
                status_code=429,
                detail=(
                    f"You have reached the limit of {settings.job_quota_per_user} harmonization "
                    f"run(s) per {settings.job_quota_window_hours} h. "
                    f"You can submit again in {hours} h {minutes} min."
                ),
                headers={"Retry-After": str(wait)},
            )

    if 0 < active_cap <= active_jobs:
        save_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=429,
            detail=(
                f"You already have {active_jobs} active harmonization job(s). "
                "Wait for one to finish before submitting another."
            ),
            headers={"Retry-After": "30"},
        )

    if (
        owner_id
        and getattr(user, "is_anonymous", False)
        and settings.anonymous_max_global_active_jobs > 0
    ):
        global_anon_active = await studies_repo.count_active_anonymous_jobs(db_session)
        if global_anon_active >= settings.anonymous_max_global_active_jobs:
            save_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=503,
                detail=(
                    "Guest harmonization capacity is currently full. "
                    "Please retry in a moment or sign in with an account."
                ),
                headers={"Retry-After": "30"},
            )

    if (
        owner_id
        and getattr(user, "is_anonymous", False)
        and settings.anonymous_max_studies > 0
    ):
        existing_count = await studies_repo.count_for_owner(db_session, owner_id)
        if existing_count >= settings.anonymous_max_studies:
            save_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Guest sessions are limited to {settings.anonymous_max_studies} studies. "
                    "Delete an older guest study or sign in with an account for unlimited workspace."
                ),
            )

    study_name = Path(filename).stem
    file_key = f"{study_id}{suffix}"
    # Stamp the KB snapshot in effect so the study's ontology mappings are
    # reproducible against the exact engine + knowledge base that produced them.
    from app.repositories import ontology_snapshots as onto_repo

    current_snapshot = await onto_repo.get_current(db_session)
    try:
        await studies_repo.create_study(
            db_session,
            study_id=study_id,
            name=study_name,
            file_path=file_key,
            row_count=len(shape_df),
            column_count=len(shape_df.columns),
            owner_id=owner_id,
            schema_version_id=chosen_schema.id if chosen_schema else None,
            ontology_snapshot_id=current_snapshot.id if current_snapshot else None,
            content_sha256=content_sha256,
            dedup_scope=dedup_scope,
        )
        await studies_repo.update_status(db_session, study_id, "queued")
        # Record the job (inline thread in dev, arq workers in prod).
        job = await jobs_repo.create_job(
            db_session, study_id=study_id, kind="harmonize", owner_id=owner_id
        )
        await db_session.commit()
    except IntegrityError:
        # Lost a race with a concurrent identical submit — the active-dedup index
        # rejected this insert. Return the winner's in-flight job.
        await db_session.rollback()
        save_path.unlink(missing_ok=True)
        dup = await studies_repo.find_active_by_content(
            db_session,
            owner_id=owner_id,
            content_sha256=content_sha256,
            dedup_scope=dedup_scope,
        )
        if dup is None:
            raise
        return await _accepted_for_existing(db_session, dup)
    except AuthError:
        # The owner was purged (guest logout or expiry) while this upload ran.
        save_path.unlink(missing_ok=True)
        raise

    job_id = job.id

    # Persist the upload to object storage now that the study row is committed;
    # the DB stores the object key. On a remote backend the local temp is gone.
    # A storage failure is compensated like a queue failure: otherwise the
    # committed study stays queued forever and dedup blocks re-submission.
    storage = get_storage()
    error_code = "storage_unavailable"
    try:
        storage.store(file_key, save_path)
        if storage.scheme != "file":
            save_path.unlink(missing_ok=True)

        error_code = "queue_unavailable"
        await enqueue_harmonize(
            job_id=job_id,
            study_id=study_id,
            file_path=file_key,
            suffix=suffix,
            curated_path=str(curated_path),
            owner_id=owner_id,
            mode=mode,
            ontology_columns=onto_cols or None,
            target_schema=effective_target_schema,
            no_egress=effective_no_egress,
        )
    except Exception as exc:  # noqa: BLE001 — storage/queue unreachable: shed load, don't run in-process
        logger.exception("Could not start harmonization for %s (%s)", study_id, error_code)
        await studies_repo.update_status(db_session, study_id, "failed")
        await jobs_repo.mark_failed(
            db_session,
            job,
            error_code=error_code,
            error_message="The upload could not be stored or submitted to the worker queue.",
        )
        await audit_trail.record_job_end(db_session, job)
        await db_session.commit()
        save_path.unlink(missing_ok=True)
        try:
            storage.delete(file_key)
        except Exception:  # noqa: BLE001 — preserve the queue error response
            logger.exception("Failed to remove upload after queue submission failed")
        raise HTTPException(
            status_code=503,
            detail="Harmonization is temporarily unavailable. Please retry shortly.",
            headers={"Retry-After": "10"},
        ) from exc

    return HarmonizeAccepted(
        job_id=job_id,
        study_id=study_id,
        study_name=study_name,
        status="queued",
        row_count=len(shape_df),
        column_count=len(shape_df.columns),
        message="Harmonization started.",
    )


@lru_cache(maxsize=1)
def _bundled_sample_catalog() -> tuple[dict, ...]:
    """Read and cache metadata for the static bundled public sample CSVs once."""
    out: list[dict] = []
    for sample_id, meta in _BUNDLED_SAMPLES.items():
        path = SAMPLES_DIR / meta["filename"]
        if not path.is_file():
            continue
        try:
            df = pd.read_csv(path, low_memory=False)
            rows, cols = int(len(df)), int(len(df.columns))
            col_names = [str(c) for c in df.columns]
        except Exception:  # noqa: BLE001
            logger.warning("Failed to inspect bundled sample %s", path, exc_info=True)
            rows, cols, col_names = 0, 0, []
        out.append(
            {
                "id": sample_id,
                "name": meta["name"],
                "description": meta["description"],
                "filename": meta["filename"],
                "target_schema": meta["target_schema"],
                "license": meta["license"],
                "rows": rows,
                "columns": cols,
                "column_names": col_names,
                "download_url": f"/api/v1/samples/{sample_id}/download",
            }
        )
    return tuple(out)


@router.get("/samples")
async def list_public_samples(response: Response) -> list[dict]:
    """List bundled, de-identified public sample datasets runnable end-to-end
    without an account (Bioinformatics Application Notes executable examples)."""
    response.headers["Cache-Control"] = "public, max-age=300, stale-while-revalidate=600"
    return [dict(item) for item in _bundled_sample_catalog()]


@router.get("/samples/{sample_id}/download")
async def download_public_sample(sample_id: str) -> PlainTextResponse:
    """Download a bundled public sample CSV for inspection or manual upload."""
    meta, path = _sample_record(sample_id)
    return PlainTextResponse(
        content=path.read_text(encoding="utf-8"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename={meta['filename']}",
            "Cache-Control": "public, max-age=300, stale-while-revalidate=600",
        },
    )


@router.post("/samples/{sample_id}/harmonize", response_model=HarmonizeAccepted, status_code=202)
async def harmonize_public_sample(
    sample_id: str,
    mode: str = Form("both"),
    target_schema: str | None = Form(None),
    no_egress: bool = Form(False),
    user: User = Depends(require_role("curator")),
    db_session: AsyncSession = Depends(get_db),
) -> HarmonizeAccepted:
    """Run a bundled public sample dataset through the real harmonization pipeline."""
    meta, sample_path = _sample_record(sample_id)
    mode = _validate_mode(mode)
    if target_schema and not schema_catalog.is_valid_schema(target_schema):
        raise HTTPException(400, f"Unknown target schema '{target_schema}'.")
    chosen_target = target_schema or meta.get("target_schema")
    if chosen_target and not schema_catalog.is_valid_schema(chosen_target):
        chosen_target = None

    if mode in ("both", "ontology"):
        if error := engine_status.runtime_asset_error():
            raise ServiceUnavailableError(error)

    if not await has_capacity():
        raise ServiceUnavailableError(
            "The harmonization queue is at capacity. Please retry shortly."
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = meta["filename"]
    suffix = Path(filename).suffix.lower()
    study_id = generate_study_id(filename)
    save_path = UPLOAD_DIR / f"{study_id}{suffix}"
    shutil.copyfile(sample_path, save_path)
    content_sha256 = hashlib.sha256(save_path.read_bytes()).hexdigest()

    return await _submit_harmonize(
        db_session=db_session,
        user=user,
        filename=filename,
        save_path=save_path,
        study_id=study_id,
        suffix=suffix,
        content_sha256=content_sha256,
        mode=mode,
        schema_version_id=None,
        onto_cols=[],
        target_schema=chosen_target,
        no_egress=no_egress,
    )


@router.post("/harmonize", response_model=HarmonizeAccepted, status_code=202)
async def harmonize_study(
    file: UploadFile = File(...),
    mode: str = Form("both"),
    schema_version_id: int | None = Form(None),
    ontology_columns: str | None = Form(None),
    target_schema: str | None = Form(None),
    no_egress: bool = Form(False),
    user: User = Depends(require_role("curator")),
    db_session: AsyncSession = Depends(get_db),
):
    """Upload a metadata file and enqueue harmonization.

    Returns 202 with a ``job_id``; the pipeline runs off the request path and
    the client polls ``/api/v1/jobs/{study_id}``. ``mode`` is ``both`` /
    ``schema`` / ``ontology``; ``schema_version_id`` pins a target-schema
    version (default: the current version of ``target_schema``; 400 when it
    belongs to another target); ``ontology_columns`` (a JSON array of column
    names) scopes the ontology pass; ``no_egress=true`` disables outbound NCI
    EVS lookups for this run.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")

    mode = _validate_mode(mode)
    suffix = _validate_suffix(file.filename)
    onto_cols = _parse_ontology_columns(ontology_columns)
    if mode in ("both", "ontology"):
        if error := engine_status.runtime_asset_error():
            raise ServiceUnavailableError(error)

    # Validate the curator's chosen target schema (GDC / cBioPortal / cMD / …).
    if target_schema and not schema_catalog.is_valid_schema(target_schema):
        raise HTTPException(400, f"Unknown target schema '{target_schema}'.")

    # Backpressure: refuse before doing any work (upload/parse) when the queue is full.
    if not await has_capacity():
        raise ServiceUnavailableError(
            "The harmonization queue is at capacity. Please retry shortly."
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # Use an opaque study_id for anonymous custom uploads so raw uploaded
    # filenames never appear in object-storage keys or logs.
    if getattr(user, "is_anonymous", False):
        study_id = f"guest_{uuid.uuid4().hex[:12]}"
    else:
        study_id = generate_study_id(file.filename)
    save_path = UPLOAD_DIR / f"{study_id}{suffix}"

    max_mb = _effective_upload_mb(user)
    content_sha256 = await _stream_upload(file, save_path, max_mb)
    return await _submit_harmonize(
        db_session=db_session,
        user=user,
        filename=file.filename,
        save_path=save_path,
        study_id=study_id,
        suffix=suffix,
        content_sha256=content_sha256,
        mode=mode,
        schema_version_id=schema_version_id,
        onto_cols=onto_cols,
        target_schema=target_schema,
        no_egress=no_egress,
    )


@router.get("/schema-versions")
async def list_target_schemas(
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """List the registered target schemas a curator can map an upload against."""
    from app.repositories import schema_versions as schema_repo

    return await schema_repo.list_versions(db)


@router.get("/target-schemas")
async def list_engine_target_schemas(
    response: Response,
    user: User = Depends(require_role("curator")),
) -> list[dict]:
    """Target schemas the engine can map into (GDC / cBioPortal / cMD / …), for
    the upload picker. Reads the installed SchemaRegistry artifacts — no engine
    import, so it's cheap even on a cold server."""
    response.headers["Cache-Control"] = "private, max-age=300"
    return schema_catalog.available_schemas()


@router.get("/harmonize/{job_id}")
async def get_harmonization_results(
    job_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get the schema mapping results for a harmonization job (owner-scoped)."""
    study = ensure_study_visible(await studies_repo.get_study(db, job_id), user)

    mappings = await mappings_repo.get_mappings(db, job_id)
    return {
        "study": study,
        "mappings": mappings,
        "total": len(mappings),
    }


@router.get("/studies", response_model=list[StudyOut])
async def list_studies(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """List the caller's own active studies (completed ones are filed away)."""
    return await studies_repo.list_studies(
        db, owner_id=getattr(user, "id", None), include_completed=False
    )


@router.get("/studies/{study_id}", response_model=StudyOut)
async def get_study(study: dict = Depends(owned_study)):
    """Get study details (owner-scoped)."""
    return study


def _refuse_while_active(study: dict) -> None:
    # The active-job caps count queued/processing studies; filing or deleting
    # one would free its slot while the worker still runs the job.
    if studies_repo.is_active(study):
        raise HTTPException(
            409,
            "This study is still being harmonized. "
            "Cancel the job or wait for it to finish, then try again.",
        )


@router.delete("/studies/{study_id}", status_code=204)
async def delete_study(
    study_id: str,
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Delete one of the caller's studies, its mappings/ontology rows, and its
    stored upload blob."""
    study = ensure_study_visible(await studies_repo.get_study(db, study_id), user)
    _refuse_while_active(study)
    await studies_repo.delete_study(db, study_id)
    await audit_repo.add_audit_entry(
        db,
        study_id=study_id,
        action="study_delete",
        new_value=study.get("name"),
        actor_id=user.id,
        curator=actor_label(user),
    )
    await db.commit()
    file_key = study.get("file_path")
    if file_key:
        try:
            get_storage().delete(file_key)
        except Exception:  # noqa: BLE001 — DB deletion already committed; retention sweeps strays
            logger.warning("Failed to remove stored upload %s after deleting study %s", file_key, study_id, exc_info=True)


@router.post("/studies/{study_id}/complete", response_model=StudyOut)
async def complete_study(
    study_id: str,
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Mark a study completed: it's kept (so its work still counts toward the
    dashboard) but filed away — excluded from the work-list pickers and exempt
    from idle-expiry."""
    study = ensure_study_visible(await studies_repo.get_study(db, study_id), user)
    _refuse_while_active(study)
    result = await studies_repo.mark_completed(db, study_id)
    await audit_repo.add_audit_entry(
        db,
        study_id=study_id,
        action="study_complete",
        new_value=study.get("name"),
        actor_id=user.id,
        curator=actor_label(user),
    )
    await db.commit()
    return result
