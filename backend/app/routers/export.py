"""
MetaHarmonizer — Export Router

Exports harmonized data in CSV, cBioPortal format, and JSON audit reports.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

import anyio
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.core.storage import get_storage
from app.core.uploads import read_study_frame
from app.db.models import User
from app.repositories import audit as audit_repo
from app.repositories import studies as studies_repo
from app.routers.deps import (
    actor_label,
    current_user,
    ensure_study_visible,
    require_role,
)
from app.schemas.export import ExportPreview
from app.services.export_preview import UnknownColumnError, build_preview
from app.services.exporter import (
    build_harmonized_table,
    export_all_labeled,
    export_cbioportal,
    export_cbioportal_study,
    export_harmonized_csv,
    export_labeled_dataset,
    export_mapping_report,
    export_sssom_tsv,
    linkml_check,
)

router = APIRouter(prefix="/api/v1/export", tags=["export"])


def _attachment_header(filename: str) -> dict[str, str]:
    """Build a quoted, header-injection-safe Content-Disposition header."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name).strip("._") or "download"
    return {"Content-Disposition": f'attachment; filename="{safe}"'}


async def _record_download(
    db: AsyncSession,
    user: User,
    study_id: str | None,
    export: str,
    content: str | bytes,
    **options: object,
) -> None:
    """Audit a download: which export and options, and the file's size and
    SHA-256, so a copy found later can be traced to its download."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    await audit_repo.add_audit_entry(
        db,
        study_id=study_id,
        action="export.downloaded",
        new_value=export,
        actor_id=user.id,
        curator=actor_label(user),
        details={
            "export": export,
            "options": options,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
    )


@router.get("/labeled")
async def export_all_labeled_endpoint(
    format: str = "csv",
    human_only: bool = Query(
        False,
        description="When true, include only explicitly human-confirmed rows (excluding engine auto-accepted and rule-applied rows).",
    ),
    admin: User = Depends(require_role("admin")),
    db: AsyncSession = Depends(get_db),
):
    """Pull the global labeled dataset — every study's accepted schema and
    ontology mappings as one corpus with explicit ``decision_source`` provenance
    (G9/U16). Admin-only because it spans all users' studies and sample values.
    ``format=csv`` (default) or ``jsonl``; set ``human_only=true`` to restrict
    strictly to human-reviewed decisions.
    """
    fmt = format.lower()
    if fmt not in ("csv", "jsonl"):
        raise HTTPException(status_code=400, detail="format must be 'csv' or 'jsonl'")
    content = await export_all_labeled(db, fmt, human_only=human_only)
    await _record_download(
        db, admin, None, "labeled_all", content, format=fmt, human_only=human_only
    )
    await db.commit()
    media = "text/csv" if fmt == "csv" else "application/x-ndjson"
    ext = "csv" if fmt == "csv" else "jsonl"
    return PlainTextResponse(
        content=content,
        media_type=media,
        headers=_attachment_header(f"labeled_all.{ext}"),
    )


async def _load_raw_frames(
    db: AsyncSession,
    study_id: str,
    user: User,
    *,
    mark_export: bool = True,
    with_text: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """Load the original uploaded file for a study (owner-scoped).

    Returns the type-inferred frame and, when ``with_text``, the same file as
    exact cell text (no number or missing-value parsing).
    """
    study = ensure_study_visible(await studies_repo.get_study(db, study_id), user)

    key = study.get("file_path")
    storage = get_storage()
    if not key or not storage.exists(key):
        raise HTTPException(
            status_code=410,
            detail=(
                "This study's original upload is no longer stored (data retention may "
                "have removed it), so it can't be exported. Re-upload the file to "
                "harmonize it again."
            ),
        )

    suffix = Path(key).suffix.lower()
    # Exporting is the "done" signal — mark the study so it's cleaned up at the
    # next logout. Pre-export checks and previews pass ``mark_export=False``.
    if mark_export:
        await studies_repo.mark_exported(db, study_id)

    def _read_frames() -> tuple[pd.DataFrame, pd.DataFrame | None]:
        with storage.local(key) as local_csv:
            df = read_study_frame(local_csv, suffix)
            text_df = (
                read_study_frame(local_csv, suffix, text=True, keep_default_na=False)
                if with_text
                else None
            )
        return df, text_df

    return await anyio.to_thread.run_sync(_read_frames)


async def _load_raw_df(
    db: AsyncSession, study_id: str, user: User, *, mark_export: bool = True
) -> pd.DataFrame:
    """Load the original uploaded CSV for a study (owner-scoped)."""
    raw_df, _ = await _load_raw_frames(db, study_id, user, mark_export=mark_export)
    return raw_df


@router.get("/{study_id}/harmonized")
async def export_harmonized(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export harmonized CSV with renamed columns."""
    raw_df, raw_text = await _load_raw_frames(db, study_id, user, with_text=True)
    csv_text = await export_harmonized_csv(db, study_id, raw_df, raw_text)
    await _record_download(db, user, study_id, "harmonized", csv_text)
    await db.commit()
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers=_attachment_header(f"{study_id}_harmonized.csv"),
    )


@router.get("/{study_id}/preview", response_model=ExportPreview)
async def export_preview(
    study_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    changed_only: bool = False,
    column: list[str] | None = Query(None),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Compare the harmonized CSV with the original upload, cell by cell.

    Read-only: the study is not marked exported. ``changed_only`` keeps rows
    with at least one changed cell; repeat ``column`` to consider only those
    export columns (``rows.changed_total`` counts the rows changed in them).
    ``offset`` and ``limit`` page through the kept rows.
    """
    raw_df, raw_text = await _load_raw_frames(
        db, study_id, user, mark_export=False, with_text=True
    )
    table = await build_harmonized_table(db, study_id, raw_df, raw_text)
    try:
        return await anyio.to_thread.run_sync(
            lambda: build_preview(
                study_id,
                raw_text,
                table,
                offset=offset,
                limit=limit,
                changed_only=changed_only,
                columns=column,
            )
        )
    except UnknownColumnError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{study_id}/cbioportal")
async def export_cbioportal_format(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export in cBioPortal clinical data format (tab-separated with header lines)."""
    raw_df, raw_text = await _load_raw_frames(db, study_id, user, with_text=True)
    tsv_text = await export_cbioportal(db, study_id, raw_df, raw_text)
    await _record_download(db, user, study_id, "cbioportal", tsv_text)
    await db.commit()
    return PlainTextResponse(
        content=tsv_text,
        media_type="text/tab-separated-values",
        headers=_attachment_header(f"data_clinical_{study_id}.txt"),
    )


@router.get("/{study_id}/cbioportal-study")
async def export_cbioportal_study_folder(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export a validateData.py-ready cBioPortal study folder (zip with meta files)."""
    raw_df, raw_text = await _load_raw_frames(db, study_id, user, with_text=True)
    zip_bytes = await export_cbioportal_study(db, study_id, raw_df, raw_text=raw_text)
    await _record_download(db, user, study_id, "cbioportal_study", zip_bytes)
    await db.commit()
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers=_attachment_header(f"{study_id}_cbioportal_study.zip"),
    )


@router.get("/{study_id}/labeled")
async def export_labeled(
    study_id: str,
    format: str = "csv",
    human_only: bool = Query(
        False,
        description="When true, include only explicitly human-confirmed rows.",
    ),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export accepted mappings as a labeled dataset with explicit provenance (G9).

    ``format=csv`` (default) or ``format=jsonl``. Every row records
    ``decision_source`` (``human``, ``personal_rule``, ``shared_rule``, or
    ``engine_auto``) and the study's ``ontology_version`` snapshot. Pass
    ``human_only=true`` to export only human-confirmed decisions.
    """
    fmt = format.lower()
    if fmt not in ("csv", "jsonl"):
        raise HTTPException(status_code=400, detail="format must be 'csv' or 'jsonl'")
    raw_df = await _load_raw_df(db, study_id, user)
    content = await export_labeled_dataset(db, study_id, raw_df, fmt, human_only=human_only)
    await _record_download(
        db, user, study_id, "labeled", content, format=fmt, human_only=human_only
    )
    await db.commit()
    media = "text/csv" if fmt == "csv" else "application/x-ndjson"
    ext = "csv" if fmt == "csv" else "jsonl"
    return PlainTextResponse(
        content=content,
        media_type=media,
        headers=_attachment_header(f"{study_id}_labeled.{ext}"),
    )


@router.get("/{study_id}/sssom")
async def export_sssom(
    study_id: str,
    include_pending: bool = Query(
        False,
        description="Include pending (unreviewed) suggestions alongside accepted mappings.",
    ),
    human_only: bool = Query(
        False,
        description="Export only human-confirmed mappings.",
    ),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export schema and ontology mappings in SSSOM 1.0 TSV format with YAML
    front-matter metadata and SEMAPV mapping justifications."""
    ensure_study_visible(await studies_repo.get_study(db, study_id), user)
    await studies_repo.mark_exported(db, study_id)
    tsv_text = await export_sssom_tsv(
        db,
        study_id,
        include_pending=include_pending,
        human_only=human_only,
    )
    await _record_download(
        db, user, study_id, "sssom", tsv_text,
        include_pending=include_pending, human_only=human_only,
    )
    await db.commit()
    return PlainTextResponse(
        content=tsv_text,
        media_type="text/tab-separated-values",
        headers=_attachment_header(f"{study_id}.sssom.tsv"),
    )


@router.get("/{study_id}/linkml-check")
async def export_linkml_check(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Run the LinkML controlled-vocabulary gate on the harmonized output (G9).

    Returns ``{ok, violations}`` — the checklist-vocabulary half of the export
    gate. Does not mark the study exported (it's a pre-export validation).
    """
    raw_df, raw_text = await _load_raw_frames(
        db, study_id, user, mark_export=False, with_text=True
    )
    result = await linkml_check(db, study_id, raw_df, raw_text)
    return JSONResponse(content=result)


@router.get("/{study_id}/report")
async def export_report(
    study_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export full JSON mapping report / audit trail."""
    ensure_study_visible(await studies_repo.get_study(db, study_id), user)

    await studies_repo.mark_exported(db, study_id)
    report = await export_mapping_report(db, study_id)
    await _record_download(db, user, study_id, "report", report)
    await db.commit()
    return PlainTextResponse(
        content=report,
        media_type="application/json",
        headers=_attachment_header(f"{study_id}_report.json"),
    )
