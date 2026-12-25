"""Ontology router: search/browse ontology terms (NCIT, UBERON, OHMI), return a
study's ontology mappings, and apply curator overrides."""

from __future__ import annotations

from functools import lru_cache
import re

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from rapidfuzz import fuzz, process
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.repositories import audit as audit_repo
from app.repositories import learned_decisions as ld_repo
from app.repositories import ontology as ontology_repo
from app.repositories import ontology_snapshots as onto_snap_repo
from app.repositories import studies as studies_repo
from app.routers.deps import (
    actor_label as _actor_label,
    ensure_study_visible,
    owned_study,
    require_role,
)
from app.schemas.ontology import OntologyEditRequest, OntologyMappingOut, OntologySearchResult
from app.services import audit_trail
from app.services.harmonizer import (
    ONTOLOGY_MAP,
    _STATIC_NCIT,
    _load_field_value_dict,
    corpus_files_stamp,
    is_valid_ontology_curie,
    load_corpus_terms,
    resolve_term_curie,
)
from app.services.learned_apply import resolve_study_target_schema

router = APIRouter(prefix="/api/v1/ontology", tags=["ontology"])


# ---------------------------------------------------------------------------
# Real ontology search index combining:
#   1. Verified entries from ONTOLOGY_MAP and _STATIC_NCIT (with real CURIEs)
#   2. Real on-disk ontology corpora (NCIt, UBERON, MONDO, EFO, per-field units)
# Entries lacking a valid CURIE are never fabricated with "NCIT:unknown".
# ---------------------------------------------------------------------------

def _build_search_index(include_corpora: bool = True) -> list[dict]:
    seen_terms: set[str] = set()
    index: list[dict] = []

    def _add(term: str, extra: str, ont_id: str | None) -> None:
        clean_term = (term or "").strip()
        if not clean_term:
            return
        key = clean_term.lower()
        if key in seen_terms:
            return
        resolved = ont_id.strip() if ont_id else None
        if not resolved:
            code = _STATIC_NCIT.get(key)
            if code:
                prefix = "UBERON" if code.startswith("UBERON") else "NCIT"
                resolved = code if ":" in code else f"{prefix}:{code}"
        if not is_valid_ontology_curie(resolved):
            return
        seen_terms.add(key)
        assert resolved is not None
        prefix = resolved.split(":", 1)[0].upper()
        search_key = f"{clean_term} {extra} {resolved}".lower().strip() if extra else f"{clean_term} {resolved}".lower()
        index.append({
            "term": clean_term,
            "ontology_id": resolved,
            "ontology": prefix,
            "search_key": search_key,
            "term_lower": key,
            "id_lower": resolved.lower(),
        })

    # 1. Verified ONTOLOGY_MAP (has curated real CURIEs + raw synonyms)
    for _field, _vmap in ONTOLOGY_MAP.items():
        for _raw, (_term, _oid) in _vmap.items():
            _add(_term, _raw, _oid)

    # 2. Verified field_value_dict entries that resolve to a real CURIE
    fvd = _load_field_value_dict()
    for _field, _values in fvd.items():
        for v in _values:
            _add(v, _field, None)

    # 3. Remaining verified _STATIC_NCIT entries
    for term_lower, code in _STATIC_NCIT.items():
        prefix = "UBERON" if code.startswith("UBERON") else "NCIT"
        resolved = code if ":" in code else f"{prefix}:{code}"
        _add(term_lower.title(), "", resolved)

    # 4. Real on-disk ontology corpora (NCIt, UBERON, MONDO, EFO, per-field units)
    if include_corpora:
        for label, obo_id in load_corpus_terms():
            _add(label, "", obo_id)

    return index


@lru_cache(maxsize=2)
def _cached_search_index(
    stamp: tuple[tuple[str, int, int], ...],
) -> tuple[list[dict], dict[str, dict], dict[str, dict]]:
    del stamp  # cache key only; _build_search_index reads the current on-disk stamp
    entries = _build_search_index(include_corpora=True)
    by_term: dict[str, dict] = {}
    by_id: dict[str, dict] = {}
    for e in entries:
        by_term.setdefault(e["term_lower"], e)
        by_id.setdefault(e["id_lower"], e)
    return entries, by_term, by_id


def _get_search_index() -> tuple[list[dict], dict[str, dict], dict[str, dict]]:
    return _cached_search_index(corpus_files_stamp())


# Eager baseline view (used by unit tests and fast cold reads; always real CURIEs).
_SEARCH_INDEX: list[dict] = _get_search_index()[0]


def _rank_search_candidates(
    q: str,
    entries: list[dict],
    by_term: dict[str, dict],
    by_id: dict[str, dict],
    *,
    ontology: str = "",
    limit: int = 20,
) -> list[tuple[dict, float]]:
    """Fast tiered search over up to 100k+ real corpus terms."""
    prefix = ontology.strip().upper()
    matches: list[tuple[dict, float]] = []
    seen_ids: set[str] = set()

    def _allowed(entry: dict) -> bool:
        return not prefix or entry["ontology"] == prefix

    # Tier 1: O(1) exact label or exact CURIE match
    for exact in (by_term.get(q), by_id.get(q)):
        if exact and _allowed(exact) and exact["term_lower"] not in seen_ids:
            seen_ids.add(exact["term_lower"])
            matches.append((exact, 1.0))

    if len(matches) >= limit:
        return matches[:limit]

    # Tier 2: Fast substring pre-filter (word-boundary & prefix hits ranked first)
    pool = [e for e in entries if _allowed(e)] if prefix else entries
    substr_hits: list[tuple[dict, float]] = []
    word_re = re.compile(rf"\b{re.escape(q)}\b")
    for e in pool:
        if e["term_lower"] in seen_ids:
            continue
        sk = e["search_key"]
        if q in sk:
            if e["term_lower"].startswith(q):
                score = 0.96
            elif word_re.search(sk):
                score = 0.92
            else:
                score = max(0.75, round(len(q) / max(len(e["term_lower"]), len(q)), 3))
            substr_hits.append((e, score))
            if len(substr_hits) >= 400:
                break

    if substr_hits:
        substr_hits.sort(key=lambda item: (-item[1], len(item[0]["term"])))
        for e, score in substr_hits:
            if e["term_lower"] not in seen_ids:
                seen_ids.add(e["term_lower"])
                matches.append((e, score))
                if len(matches) >= limit:
                    return matches[:limit]

    # Tier 3: RapidFuzz fallback over curated + bounded pool when substring hits < limit
    fuzzy_pool = pool[:4000]
    keys = [e["search_key"] for e in fuzzy_pool]
    if keys:
        results = process.extract(q, keys, scorer=fuzz.partial_ratio, limit=limit * 2)
        for _match_key, raw_score, idx in results:
            entry = fuzzy_pool[idx]
            if entry["term_lower"] in seen_ids:
                continue
            seen_ids.add(entry["term_lower"])
            matches.append((entry, round(raw_score / 100.0, 3)))
            if len(matches) >= limit:
                break

    matches.sort(key=lambda item: (-item[1], len(item[0]["term"])))
    return matches[:limit]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/search", response_model=list[OntologySearchResult])
async def search_ontology(
    query: str = Query(..., min_length=1),
    ontology: str = Query(default="", description="Filter by ontology prefix: NCIT, UBERON, MONDO, EFO"),
    limit: int = Query(default=20, ge=1, le=100),
    response: Response = None,  # type: ignore[assignment]
):
    """Search real ontology terms by name, synonym, or CURIE."""
    if response is not None:
        response.headers["Cache-Control"] = "private, max-age=120"
    q = query.strip().lower()
    if not q:
        return []
    # Resolve the index in the worker thread: it is rebuilt when the corpus files change.
    ranked = await anyio.to_thread.run_sync(
        lambda: _rank_search_candidates(
            q, *_get_search_index(), ontology=ontology, limit=limit
        )
    )
    return [
        OntologySearchResult(
            term=entry["term"],
            ontology_id=entry["ontology_id"],
            ontology=entry["ontology"],
            score=round(score, 3),
        )
        for entry, score in ranked
    ]


@router.get("/snapshots")
async def list_ontology_snapshots(
    _user=Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Ontology KB snapshots (reproducibility pins), current first. The current
    snapshot is the engine + KB bundle that new studies are stamped with."""
    return await onto_snap_repo.list_snapshots(db)


@router.get("/mappings/{study_id}", response_model=list[OntologyMappingOut])
async def get_ontology_mappings(
    study_id: str,
    _study: dict = Depends(owned_study),
    db: AsyncSession = Depends(get_db),
):
    """Get all ontology value mappings for a study (owner-scoped)."""
    return await ontology_repo.get_ontology_mappings(db, study_id)


def _best_index_match(value: str) -> tuple[dict, float] | None:
    """Return (index_entry, score 0..1) for the best verified ontology match of
    ``value``, or None.

    Uses the same live index as /search (verified curated tables + installed
    on-disk corpora) and requires a whole-token boundary match to prevent
    substring false positives such as "no" inside "ade**no**ma".
    """
    q = value.lower().strip()
    if not q:
        return None
    entries, by_term, by_id = _get_search_index()
    if not entries:
        return None
    ranked = _rank_search_candidates(q, entries, by_term, by_id, limit=5)
    word_re = re.compile(rf"\b{re.escape(q)}\b")
    for entry, score in ranked:
        if word_re.search(entry["search_key"]):
            return entry, score
    return None


def _is_term_like(value: str) -> bool:
    """Skip pure numbers, identifiers, and over-long free text so we only
    suggest for values that plausibly map to a controlled-vocabulary term."""
    v = value.strip()
    if not (2 <= len(v) <= 40):
        return False
    if not re.search(r"[A-Za-z]", v):
        return False
    if re.fullmatch(r"\d+(\.\d+)?", v):
        return False
    if re.fullmatch(r"[A-Za-z]{1,4}\d{3,}", v):  # e.g. MG100208
        return False
    return True


# Matching one value scans the whole term index (~50 ms per value with 80k
# terms), so a call checks at most this many distinct values, those on the most
# rows first. Each user may have one call queued or running, and two calls run
# at a time: every extra CPU-bound thread delays each event-loop wake-up by
# about one 5 ms GIL switch interval (measured locally).
SUGGEST_MAX_VALUES = 200
_suggest_limiter = anyio.CapacityLimiter(2)
_suggesting: set[int] = set()


@router.post("/suggest/{study_id}")
async def suggest_ontology_terms(
    study_id: str,
    threshold: float = Query(default=0.85, ge=0.0, le=1.0),
    user=Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """Batch-suggest ontology terms for a study's *unmatched* values in ONE call.

    For every distinct term-like raw value that the engine left without an
    ontology term, search the in-memory ontology index and, when the best hit
    clears ``threshold``, return it keyed by mapping id. Computing this
    server-side avoids the client firing one HTTP request per value (which both
    hammers the rate limiter and is an N+1). One call checks at most
    ``SUGGEST_MAX_VALUES`` distinct values, those on the most rows first;
    ``unchecked`` counts the rest. A caller whose previous call is still queued
    or running gets 429."""
    if user.id in _suggesting:
        raise HTTPException(
            status_code=429,
            detail="Your previous suggestion search is still running. Try again when it finishes.",
            headers={"Retry-After": "10"},
        )
    _suggesting.add(user.id)
    try:
        ensure_study_visible(await studies_repo.get_study(db, study_id), user)

        rows = await ontology_repo.get_ontology_mappings(db, study_id)
        # Hand the pooled connection back before waiting for the matching below.
        await db.close()

        # Distinct term-like raw values among unmatched rows → best index match once.
        distinct: dict[str, list[int]] = {}
        for r in rows:
            term = r.get("curator_term") or r.get("ontology_term")
            if term:
                continue  # already matched
            raw = str(r.get("raw_value", ""))
            if not _is_term_like(raw):
                continue
            distinct.setdefault(raw.lower().strip(), []).append(r["id"])

        suggestions, unchecked = await anyio.to_thread.run_sync(
            _suggest, distinct, threshold, limiter=_suggest_limiter
        )
    finally:
        _suggesting.discard(user.id)
    return {
        "study_id": study_id,
        "count": len(suggestions),
        "suggestions": suggestions,
        "unchecked": unchecked,
    }


def _suggest(distinct: dict[str, list[int]], threshold: float) -> tuple[dict[str, dict], int]:
    """Confident index matches for the most frequent values, keyed by mapping
    id, and how many rarer values were left unchecked."""
    busiest = sorted(distinct.items(), key=lambda item: -len(item[1]))[:SUGGEST_MAX_VALUES]
    suggestions: dict[str, dict] = {}
    for value_key, ids in busiest:
        match = _best_index_match(value_key)
        if not match:
            continue
        entry, score = match
        if score < threshold:
            continue
        for mid in ids:
            suggestions[str(mid)] = {
                "term": entry["term"],
                "ontology_id": entry["ontology_id"],
                "score": round(score, 3),
            }
    return suggestions, len(distinct) - len(busiest)


@router.post("/mappings/{mapping_id}/accept", response_model=OntologyMappingOut)
async def accept_ontology_mapping(
    mapping_id: int,
    remember: bool = Query(True, description="Remember this decision for the curator's future studies (ADR-0002)."),
    user=Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Accept the automated ontology term assignment."""
    before = await ontology_repo.get_ontology_mapping(db, mapping_id)
    if before is None:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, before["study_id"]), user,
        detail="Ontology mapping not found",
    )
    result = await ontology_repo.update_ontology_mapping(
        db, mapping_id, status="accepted", reviewed_by=user.id, decision_source="human"
    )
    if not result:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")
    await audit_repo.add_audit_entry(
        db,
        study_id=result["study_id"],
        action="onto_accept",
        mapping_id=mapping_id,
        old_value=before["status"],
        new_value="accepted",
        actor_id=user.id,
        curator=_actor_label(user),
        details=audit_trail.ontology_change(before, result),
    )
    if (
        remember
        and result.get("field_name")
        and result.get("raw_value")
        and not getattr(user, "is_anonymous", False)
    ):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="ontology",
            target_schema=ts,
            source_key=ld_repo.ontology_key(result["field_name"], result["raw_value"]),
            decision="accept",
            target_term=result.get("curator_term") or result.get("ontology_term"),
            target_id=result.get("curator_id") or result.get("ontology_id"),
            origin_study_id=result["study_id"],
        )
    await db.commit()
    return result


@router.post("/mappings/{mapping_id}/reject", response_model=OntologyMappingOut)
async def reject_ontology_mapping(
    mapping_id: int,
    remember: bool = Query(True, description="Remember this decision for the curator's future studies (ADR-0002)."),
    user=Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """Reject the automated ontology term assignment."""
    before = await ontology_repo.get_ontology_mapping(db, mapping_id)
    if before is None:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, before["study_id"]), user,
        detail="Ontology mapping not found",
    )
    result = await ontology_repo.update_ontology_mapping(
        db, mapping_id, status="rejected", reviewed_by=user.id, decision_source="human"
    )
    if not result:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")
    await audit_repo.add_audit_entry(
        db,
        study_id=result["study_id"],
        action="onto_reject",
        mapping_id=mapping_id,
        old_value=before["status"],
        new_value="rejected",
        actor_id=user.id,
        curator=_actor_label(user),
        details=audit_trail.ontology_change(before, result),
    )
    if (
        remember
        and result.get("field_name")
        and result.get("raw_value")
        and not getattr(user, "is_anonymous", False)
    ):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="ontology",
            target_schema=ts,
            source_key=ld_repo.ontology_key(result["field_name"], result["raw_value"]),
            decision="reject",
            origin_study_id=result["study_id"],
        )
    await db.commit()
    return result


@router.patch("/mappings/{mapping_id}", response_model=OntologyMappingOut)
async def edit_ontology_mapping(
    mapping_id: int,
    body: OntologyEditRequest,
    user=Depends(require_role("curator")),
    db: AsyncSession = Depends(get_db),
):
    """
    Curator manually overrides an ontology term assignment.

    Provide the correct canonical term name (new_term) and optionally an
    explicit ontology ID (new_id, e.g. 'NCIT:C20197').  If new_id is omitted,
    the endpoint attempts to auto-resolve it from the static NCIT lookup table.
    """
    # Validate explicit CURIE (reject placeholders like NCIT:unknown) or
    # auto-resolve from verified static tables + installed on-disk corpora.
    resolved_id = body.new_id.strip() if body.new_id else None
    if resolved_id:
        if not is_valid_ontology_curie(resolved_id):
            raise HTTPException(
                status_code=422,
                detail="Invalid ontology ID. Provide a valid CURIE such as 'NCIT:C20197' or 'UBERON:0002048'.",
            )
    else:
        resolved_id = resolve_term_curie(body.new_term)

    before = await ontology_repo.get_ontology_mapping(db, mapping_id)
    if before is None:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")
    study = ensure_study_visible(
        await studies_repo.get_study(db, before["study_id"]), user,
        detail="Ontology mapping not found",
    )
    result = await ontology_repo.update_ontology_mapping(
        db,
        mapping_id,
        status="accepted",
        curator_term=body.new_term,
        curator_id=resolved_id,
        reviewed_by=user.id,
        decision_source="human",
    )
    if not result:
        raise HTTPException(status_code=404, detail="Ontology mapping not found")

    change = audit_trail.ontology_change(before, result)
    await audit_repo.add_audit_entry(
        db,
        study_id=result["study_id"],
        action="onto_edit",
        mapping_id=mapping_id,
        old_value=change["before"]["term"],
        new_value=body.new_term,
        actor_id=user.id,
        curator=_actor_label(user),
        details=change,
        reason=body.note,
    )
    if (
        body.remember
        and result.get("field_name")
        and result.get("raw_value")
        and not getattr(user, "is_anonymous", False)
    ):
        ts = await resolve_study_target_schema(db, study)
        await ld_repo.record_personal(
            db,
            owner_id=user.id,
            kind="ontology",
            target_schema=ts,
            source_key=ld_repo.ontology_key(result["field_name"], result["raw_value"]),
            decision="accept",
            target_term=body.new_term,
            target_id=resolved_id,
            origin_study_id=result["study_id"],
        )
    await db.commit()
    return result
