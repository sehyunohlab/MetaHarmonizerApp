"""Mappings router: curator accept/reject/edit + batch, on-demand Stage-4 LLM
rematch, and field suggestions."""

from __future__ import annotations

import functools
import json
import logging

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User
from app.db.session import get_db
from app.repositories import audit as audit_repo
from app.repositories import learned_decisions as ld_repo
from app.repositories import mappings as mappings_repo
from app.repositories import schema_versions as schema_versions_repo
from app.repositories import studies as studies_repo
from app.routers.deps import (
    actor_label as _actor_label,
    ensure_study_visible,
    owned_study,
    require_registered_user,
    require_role,
)
from app.schemas.mappings import (
    BatchUpdateRequest,
    BatchUpdateResponse,
    MappingEditRequest,
    MappingOut,
)
from app.services import active_learning, audit_trail
from app.services.learned_apply import resolve_study_target_schema
from app.services.llm_rematch import LLMMatchUnavailable, llm_suggestions
from app.services.ontology_rerun import rerun_column_ontology

router = APIRouter(prefix="/api/v1/mappings", tags=["mappings"])


async def _sync_mapping_ontology(
    db: AsyncSession, mapping: dict, new_field: str | None
) -> dict[str, int]:
    field = mapping.get("curator_field") or mapping.get("matched_field")
    study = await studies_repo.get_study(db, mapping["study_id"])
    return await rerun_column_ontology(
        db,
        study_id=mapping["study_id"],
        file_key=study.get("file_path") if study else None,
        raw_column=mapping.get("raw_column") or "",
        old_field=field,
        new_field=new_field,
    )


@router.get("/{study_id}", response_model=list[MappingOut])
async def get_study_mappings(
    study_id: str,
    _study: dict = Depends(owned_study),
    db: AsyncSession = Depends(get_db),
):
    """Get all mappings for a study (owner-scoped)."""
    return await mappings_repo.get_mappings(db, study_id)


@router.get("/{study_id}/review-queue")
async def get_review_queue(
    study_id: str,
    _study: dict = Depends(owned_study),
    db: AsyncSession = Depends(get_db),
):
    """Active-learning review queue (G7): pending mappings ordered risky-first
    and grouped by suggested target so look-alikes are adjacent and batchable.

    Returns ``{ items, stats }``. ``items`` are pending mappings each annotated
    with ``group_key`` / ``group_size`` / ``group_min_confidence``; ``stats``
    summarizes the queue shape (pending, groups, batchable_groups, risky).
    Ordering only — no mapping is changed or hidden.
    """
    mappings = await mappings_repo.get_mappings(db, study_id)
    queue = active_learning.build_review_queue(mappings)
    return {"items": queue, "stats": active_learning.queue_stats(queue)}


@router.post("/{mapping_id}/accept", response_model=MappingOut)
async def accept_mapping(
    mapping_id: int,
    remember: bool = Query(True, description="Remember this decision for the curator's future studies (ADR-0002)."),
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Accept an automated mapping."""
    mapping = await mappings_repo.get_mapping(db, mapping_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, mapping["study_id"]), user,
        detail="Mapping not found",
    )

    old_status = mapping["status"]
    result = await mappings_repo.update_mapping_status(
        db, mapping_id, "accepted", reviewed_by=user.id, decision_source="human"
    )

    await audit_repo.add_audit_entry(
        db,
        study_id=mapping["study_id"],
        action="accept",
        mapping_id=mapping_id,
        old_value=old_status,
        new_value="accepted",
        actor_id=user.id,
        curator=_actor_label(user),
        details=audit_trail.schema_change(mapping, result),
    )
    # The accepted field is the one the review page shows: the curator's edit,
    # else the suggestion. Anonymous sessions do not persist learned KB rules.
    field = mapping.get("curator_field") or mapping.get("matched_field")
    if remember and mapping.get("raw_column") and not getattr(user, "is_anonymous", False):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="schema",
            target_schema=ts,
            source_key=ld_repo.schema_key(mapping["raw_column"]),
            decision="accept",
            target_field=field,
            origin_study_id=mapping["study_id"],
        )
    await db.commit()

    try:
        summary = await _sync_mapping_ontology(db, mapping, field)
        if summary["added"] or summary["removed"]:
            await db.commit()
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "ontology re-run after schema acceptance failed", exc_info=True
        )
    return result


@router.post("/{mapping_id}/reject", response_model=MappingOut)
async def reject_mapping(
    mapping_id: int,
    remember: bool = Query(True, description="Remember this decision for the curator's future studies (ADR-0002)."),
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Reject an automated mapping."""
    mapping = await mappings_repo.get_mapping(db, mapping_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, mapping["study_id"]), user,
        detail="Mapping not found",
    )

    old_status = mapping["status"]
    result = await mappings_repo.update_mapping_status(
        db, mapping_id, "rejected", reviewed_by=user.id, decision_source="human"
    )

    await audit_repo.add_audit_entry(
        db,
        study_id=mapping["study_id"],
        action="reject",
        mapping_id=mapping_id,
        old_value=old_status,
        new_value="rejected",
        actor_id=user.id,
        curator=_actor_label(user),
        details=audit_trail.schema_change(mapping, result),
    )
    if remember and mapping.get("raw_column") and not getattr(user, "is_anonymous", False):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="schema",
            target_schema=ts,
            source_key=ld_repo.schema_key(mapping["raw_column"]),
            decision="reject",
            origin_study_id=mapping["study_id"],
        )
    await db.commit()
    try:
        summary = await _sync_mapping_ontology(db, mapping, None)
        if summary["added"] or summary["removed"]:
            await db.commit()
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "ontology cleanup after schema rejection failed", exc_info=True
        )
    return result


@router.post("/{mapping_id}/edit", response_model=MappingOut)
async def edit_mapping(
    mapping_id: int,
    body: MappingEditRequest,
    remember: bool = Query(True, description="Remember this decision for the curator's future studies (ADR-0002)."),
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Curator manually edits a mapping to a different field."""
    mapping = await mappings_repo.get_mapping(db, mapping_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, mapping["study_id"]), user,
        detail="Mapping not found",
    )

    old_field = mapping.get("curator_field") or mapping.get("matched_field")
    result = await mappings_repo.update_mapping_status(
        db,
        mapping_id,
        status="accepted",
        curator_field=body.new_field,
        curator_note=body.note,
        reviewed_by=user.id,
        decision_source="human",
    )

    await audit_repo.add_audit_entry(
        db,
        study_id=mapping["study_id"],
        action="edit",
        mapping_id=mapping_id,
        old_value=old_field,
        new_value=body.new_field,
        actor_id=user.id,
        curator=_actor_label(user),
        details=audit_trail.schema_change(mapping, result),
        reason=body.note,
    )
    if remember and mapping.get("raw_column") and not getattr(user, "is_anonymous", False):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="schema",
            target_schema=ts,
            source_key=ld_repo.schema_key(mapping["raw_column"]),
            decision="accept",
            target_field=body.new_field,
            origin_study_id=mapping["study_id"],
        )
    await db.commit()

    # Keep the value→ontology mappings consistent with the curator's new field:
    # add codes when a column moves into an ontology-bearing field, drop stale
    # ones when it moves out. Best-effort — must never fail the edit itself.
    if mapping.get("raw_column"):
        try:
            study = await studies_repo.get_study(db, mapping["study_id"])
            summary = await rerun_column_ontology(
                db,
                study_id=mapping["study_id"],
                file_key=study.get("file_path") if study else None,
                raw_column=mapping["raw_column"],
                old_field=old_field,
                new_field=body.new_field,
            )
            if summary["added"] or summary["removed"]:
                await db.commit()
        except Exception:  # noqa: BLE001 — ontology re-run must not break the edit
            logging.getLogger(__name__).warning(
                "ontology re-run after schema edit failed", exc_info=True
            )
    return result


@router.post("/batch", response_model=BatchUpdateResponse)
async def batch_update_mappings(
    body: BatchUpdateRequest,
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Batch accept or reject multiple mappings."""
    if not body.mapping_ids:
        raise HTTPException(status_code=400, detail="No mapping IDs provided")

    # Per-owner isolation: every id must belong to one of the caller's studies,
    # else a curator could mutate another owner's mappings by guessing ids.
    checked: dict[str, dict] = {}
    mappings: list[dict] = []
    for mid in body.mapping_ids:
        m = await mappings_repo.get_mapping(db, mid)
        if not m:
            raise HTTPException(status_code=404, detail="Mapping not found")
        if m["study_id"] not in checked:
            checked[m["study_id"]] = ensure_study_visible(
                await studies_repo.get_study(db, m["study_id"]), user,
                detail="Mapping not found",
            )
        mappings.append(m)

    updated = await mappings_repo.batch_update_mapping_status(
        db, body.mapping_ids, body.action, reviewed_by=user.id, decision_source="human"
    )

    if body.remember and not getattr(user, "is_anonymous", False):
        ts_by_study: dict[str, str] = {}
        for sid, st in checked.items():
            ts_by_study[sid] = await resolve_study_target_schema(db, st)
        for mapping in mappings:
            target = (
                mapping.get("curator_field") or mapping.get("matched_field")
                if body.action == "accepted"
                else None
            )
            await ld_repo.record_personal(
                db,
                owner_id=user.id,
                kind="schema",
                target_schema=ts_by_study.get(mapping["study_id"], ""),
                source_key=ld_repo.schema_key(mapping["raw_column"]),
                decision="accept" if body.action == "accepted" else "reject",
                target_field=target,
                origin_study_id=mapping["study_id"],
            )

    # One audit row per study, listing what changed for each of its mappings.
    by_study: dict[str, list[dict]] = {}
    for mapping in {m["id"]: m for m in mappings}.values():
        by_study.setdefault(mapping["study_id"], []).append(mapping)
    for sid, rows in by_study.items():
        await audit_repo.add_audit_entry(
            db,
            study_id=sid,
            action=f"batch_{body.action}",
            old_value=f"{len(rows)} mappings",
            new_value=body.action,
            actor_id=user.id,
            curator=_actor_label(user),
            details={
                "mapping_ids": [m["id"] for m in rows],
                "changes": [
                    audit_trail.schema_change(m, {**m, "status": body.action})
                    for m in rows
                ],
            },
        )

    await db.commit()

    changed = False
    for mapping in mappings:
        new_field = (
            mapping.get("curator_field") or mapping.get("matched_field")
            if body.action == "accepted"
            else None
        )
        try:
            summary = await _sync_mapping_ontology(db, mapping, new_field)
            changed = changed or bool(summary["added"] or summary["removed"])
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "ontology sync after batch schema decision failed",
                exc_info=True,
            )
    if changed:
        await db.commit()
    return BatchUpdateResponse(updated=updated, action=body.action)


# Stage 4 — on-demand LLM rematch

@router.post("/{mapping_id}/llm")
async def llm_rematch(
    mapping_id: int,
    user: User = Depends(require_registered_user),
    db: AsyncSession = Depends(get_db),
):
    """Re-run Stage 4 (LLM / Gemini) for one mapping on demand (needs
    GEMINI_API_KEY). Registered accounts only (prevents anonymous API-key
    billing abuse). Returns suggested matches without accepting them."""
    from app.core.settings import settings

    if not settings.llm_enabled:
        raise HTTPException(
            status_code=503,
            detail="LLM matching is disabled (GEMINI_API_KEY not set).",
        )

    mapping = await mappings_repo.get_mapping(db, mapping_id)
    if not mapping:
        raise HTTPException(status_code=404, detail="Mapping not found")

    study = await studies_repo.get_study(db, mapping["study_id"])
    ensure_study_visible(study, user, detail="Mapping not found")
    if not study or not study.get("file_path"):
        raise HTTPException(status_code=404, detail="Study CSV not found")

    # Suggest fields of the schema version the study was mapped against; run off
    # the event loop because constructing SchemaMapEngine + calling Gemini blocks.
    target_schema = await resolve_study_target_schema(db, study) or None
    version_id = study.get("schema_version_id")
    version = await schema_versions_repo.get_by_id(db, version_id) if version_id else None
    try:
        suggestions = await anyio.to_thread.run_sync(
            functools.partial(
                llm_suggestions,
                study["file_path"],
                mapping["raw_column"],
                target_schema=target_schema,
                schema_version_path=version.source_path if version else None,
            )
        )
    except LLMMatchUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    await audit_repo.add_audit_entry(
        db,
        study_id=mapping["study_id"],
        action="llm_rematch",
        mapping_id=mapping_id,
        old_value=mapping.get("matched_field"),
        new_value=suggestions[0]["field"] if suggestions else None,
        actor_id=user.id,
        curator=_actor_label(user),
        details={"target": audit_trail.schema_target(mapping)},
    )
    await db.commit()

    return {
        "mapping_id": mapping_id,
        "raw_column": mapping["raw_column"],
        "suggestions": suggestions,
    }


# Column context — sample values to help a curator pick the right term

@router.get("/{study_id}/columns/{column}/context")
async def get_column_context(
    study_id: str,
    column: str,
    limit: int = 15,
    user: User = Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Return sample distinct values (with counts) for one raw column, capped so
    a huge column can't blow up the response — helps a curator disambiguate."""
    study = await studies_repo.get_study(db, study_id)
    ensure_study_visible(study, user, detail="Study not found")
    if not study or not study.get("file_path"):
        raise HTTPException(status_code=404, detail="Study CSV not found")

    from app.core.storage import get_storage
    from app.core.uploads import read_study_frame

    key = study["file_path"]
    capped_limit = max(1, min(limit, 100))

    def _read_column_summary() -> dict:
        with get_storage().local(key) as local_csv:
            # Only the requested column is read into memory (offloaded off event loop).
            series = read_study_frame(local_csv, key, text=True, usecols=[column])[column]
        total = int(len(series))
        non_null = series.dropna()
        null_count = total - int(len(non_null))
        counts = non_null.value_counts()
        samples = [
            {"value": str(v), "count": int(c)} for v, c in counts.head(capped_limit).items()
        ]
        return {
            "study_id": study_id,
            "column": column,
            "total_rows": total,
            "distinct_values": int(counts.shape[0]),
            "null_count": null_count,
            "samples": samples,
        }

    try:
        return await anyio.to_thread.run_sync(_read_column_summary)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Column '{column}' not found")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Failed to read column: {exc}")


# ---------------------------------------------------------------------------
# Field suggestions — expose low-confidence / unmapped columns with alternatives
# ---------------------------------------------------------------------------

@router.get("/{study_id}/suggestions")
async def get_field_suggestions(
    study_id: str,
    confidence_threshold: float = Query(0.5, ge=0.0, le=1.0),
    _study: dict = Depends(owned_study),
    db: AsyncSession = Depends(get_db),
):
    """
    Return columns that are unmapped or below the confidence threshold,
    together with the engine's ranked alternative suggestions (owner-scoped).

    Use these as curator "work items" — the alternatives come from the
    `alternatives` JSON column written by the schema mapping pipeline.
    """
    all_mappings = await mappings_repo.get_mappings(db, study_id)
    suggestions = []

    for m in all_mappings:
        # Skip columns that are already curated
        if m.get("status") in ("accepted", "rejected") and m.get("curator_field"):
            continue

        is_unmapped = (m.get("stage") or "").lower() == "unmapped"
        low_confidence = (m.get("confidence_score") or 0.0) < confidence_threshold

        if not (is_unmapped or low_confidence):
            continue

        # Parse stored alternatives JSON
        alts_raw = m.get("alternatives")
        alternatives: list[dict] = []
        if alts_raw:
            try:
                parsed = json.loads(alts_raw) if isinstance(alts_raw, str) else alts_raw
                for item in parsed[:5]:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        alternatives.append({"field": item[0], "confidence": round(float(item[1]), 4)})
                    elif isinstance(item, dict):
                        alternatives.append(item)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

        suggestions.append({
            "mapping_id": m["id"],
            "raw_column": m["raw_column"],
            "current_match": m.get("matched_field"),
            "current_confidence": m.get("confidence_score"),
            "stage": m.get("stage"),
            "status": m.get("status"),
            "alternatives": alternatives,
        })

    return {"study_id": study_id, "suggestions": suggestions, "count": len(suggestions)}
