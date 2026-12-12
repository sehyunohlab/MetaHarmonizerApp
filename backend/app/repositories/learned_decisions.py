"""Two-layer curation KB data access (ADR-0002).

Remembered curator decisions reused across studies. A ``personal`` layer is
owned by each curator; an admin-promoted ``shared`` layer applies to everyone.
Lookup precedence is personal → shared (a curator's own row overrides the team
baseline for that curator only).

Only this module (plus the services/routers that call it) touches the
``learned_decisions`` table.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LearnedDecision, LearnedDecisionDismissal

# Normalization shared by the writer and the reader so keys match across studies:
# lowercase, trim, and collapse any run of whitespace/punctuation/underscore to a
# single space (so "Body_Site", "body-site", "  body   site " all agree).
_COLLAPSE = re.compile(r"[\s\W_]+")

# Values keep '+'/'-' (clinically significant: ER+ vs ER-, PR+/PR-, HER2+/HER2-,
# blood type O+/O-) and comparison symbols (<18 vs >18, >=65 vs >65, ≤5 vs ≥5).
# Collapse only whitespace, underscore, and other punctuation.
_COLLAPSE_VALUE = re.compile(r"(?:[^\w+<>=≤≥-]|_)+")


def normalize(value: str | None) -> str:
    if not value:
        return ""
    return _COLLAPSE.sub(" ", value.strip().lower()).strip()


def normalize_value(value: str | None) -> str:
    """Normalize an ontology *value*, preserving '+'/'-' and comparison symbols
    so clinically opposite values (ER+ vs ER-, <18 vs >18) never collapse to
    the same KB key."""
    if not value:
        return ""
    return _COLLAPSE_VALUE.sub(" ", value.strip().lower()).strip()


def schema_key(raw_column: str) -> str:
    """Lookup key for a schema (column-name) decision."""
    return normalize(raw_column)


def ontology_key(field_name: str, raw_value: str) -> str:
    """Lookup key for an ontology (value) decision: ``field::value`` normalized.

    The value uses ``normalize_value`` (keeps '+'/'-' and comparison symbols) so
    clinically opposite values like ER+ / ER- or <18 / >18 can't share a
    learned-decision key.
    """
    return f"{normalize(field_name)}::{normalize_value(raw_value)}"


def normalize_target_schema(target_schema: str | None) -> str:
    """Normalize a target-schema key for KB scoping (``''`` when unscoped)."""
    return (target_schema or "").strip().lower()


def candidate_key(
    *,
    kind: str,
    source_key: str,
    decision: str,
    target_schema: str = "",
    target_field: str | None = None,
    target_term: str | None = None,
    target_id: str | None = None,
) -> str:
    payload = [
        kind,
        normalize_target_schema(target_schema),
        source_key,
        decision,
        target_field,
        target_term,
        target_id,
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


async def record_personal(
    db: AsyncSession,
    *,
    owner_id: int,
    kind: str,
    source_key: str,
    decision: str,
    target_schema: str = "",
    target_field: str | None = None,
    target_term: str | None = None,
    target_id: str | None = None,
    origin_study_id: str | None = None,
) -> None:
    """Upsert a curator's personal decision, bumping ``support_count`` on repeat.

    Conflicts resolve on the partial unique index over
    ``(owner_id, kind, target_schema, source_key) WHERE scope='personal'``.
    """
    ts = normalize_target_schema(target_schema)
    stmt = pg_insert(LearnedDecision).values(
        scope="personal",
        owner_id=owner_id,
        kind=kind,
        target_schema=ts,
        source_key=source_key,
        decision=decision,
        target_field=target_field,
        target_term=target_term,
        target_id=target_id,
        origin_study_id=origin_study_id,
        support_count=1,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["owner_id", "kind", "target_schema", "source_key"],
        index_where=text("scope = 'personal'"),
        set_={
            "decision": stmt.excluded.decision,
            "target_field": stmt.excluded.target_field,
            "target_term": stmt.excluded.target_term,
            "target_id": stmt.excluded.target_id,
            "support_count": LearnedDecision.support_count + 1,
            "updated_at": func.now(),
        },
    )
    await db.execute(stmt)


async def lookup_batch(
    db: AsyncSession,
    *,
    kind: str,
    keys: list[str],
    owner_id: int | None,
    target_schema: str = "",
) -> dict[str, dict[str, Any]]:
    """Resolve many keys at once within ``target_schema``. Returns ``{source_key: decision-dict}``.

    Precedence (highest to lowest):
      1. personal rule matching exact ``target_schema``
      2. shared rule matching exact ``target_schema``
      3. legacy pre-migration unscoped (``target_schema == ''``) personal rule
      4. legacy pre-migration unscoped (``target_schema == ''``) shared rule

    Rules learned against one explicit target schema never match a different
    target schema; falling back only to ``''`` preserves pre-migration
    production rules whose origin studies were already purged.
    """
    if not keys:
        return {}
    ts = normalize_target_schema(target_schema)
    allowed_schemas = [ts, ""] if ts else [""]
    rows = (
        await db.execute(
            select(LearnedDecision).where(
                LearnedDecision.kind == kind,
                LearnedDecision.target_schema.in_(allowed_schemas),
                LearnedDecision.source_key.in_(keys),
                (
                    (LearnedDecision.scope == "shared")
                    | (LearnedDecision.owner_id == owner_id)
                ),
            )
        )
    ).scalars().all()

    def _priority(row_ts: str, row_scope: str) -> tuple[int, int]:
        return (1 if (ts and row_ts == ts) else 0, 1 if row_scope == "personal" else 0)

    out: dict[str, dict[str, Any]] = {}
    best_rank: dict[str, tuple[int, int]] = {}
    for r in rows:
        rank = _priority(r.target_schema, r.scope)
        prev_rank = best_rank.get(r.source_key)
        if prev_rank is not None and prev_rank >= rank:
            continue
        best_rank[r.source_key] = rank
        out[r.source_key] = {
            "id": r.id,
            "scope": r.scope,
            "target_schema": r.target_schema,
            "decision": r.decision,
            "target_field": r.target_field,
            "target_term": r.target_term,
            "target_id": r.target_id,
        }
    return out


async def list_for_owner(db: AsyncSession, owner_id: int) -> list[dict[str, Any]]:
    """A curator's own personal decisions (most recent first)."""
    rows = (
        await db.execute(
            select(LearnedDecision)
            .where(
                LearnedDecision.scope == "personal",
                LearnedDecision.owner_id == owner_id,
            )
            .order_by(LearnedDecision.updated_at.desc())
        )
    ).scalars().all()
    return [_to_dict(r) for r in rows]


async def list_shared(db: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(LearnedDecision)
            .where(LearnedDecision.scope == "shared")
            .order_by(LearnedDecision.updated_at.desc())
        )
    ).scalars().all()
    return [
        {
            **_to_dict(row),
            "promoted_by": row.promoted_by,
            "updated_at": row.updated_at.isoformat(),
        }
        for row in rows
    ]


async def unpromote(db: AsyncSession, ids: list[int]) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(LearnedDecision).where(
                LearnedDecision.id.in_(ids),
                LearnedDecision.scope == "shared",
            )
        )
    ).scalars().all()
    if rows:
        await db.execute(
            delete(LearnedDecision).where(
                LearnedDecision.id.in_([row.id for row in rows]),
                LearnedDecision.scope == "shared",
            )
        )
    return [
        {
            "id": row.id,
            "kind": row.kind,
            "target_schema": row.target_schema,
            "source_key": row.source_key,
        }
        for row in rows
    ]


async def promotion_candidates(
    db: AsyncSession, *, min_support: int = 1, target_schema: str | None = None
) -> list[dict[str, Any]]:
    """Personal decisions aggregated for the admin promotion queue.

    Groups agreeing personal rows by
    ``(kind, target_schema, source_key, decision, target*)`` and reports how
    many distinct curators confirmed each — the promotion analytics.
    """
    ld = LearnedDecision
    q = (
        select(
            ld.kind,
            ld.target_schema,
            ld.source_key,
            ld.decision,
            ld.target_field,
            ld.target_term,
            ld.target_id,
            func.count(func.distinct(ld.owner_id)).label("curators"),
            func.sum(ld.support_count).label("support"),
        )
        .where(ld.scope == "personal")
        .group_by(
            ld.kind,
            ld.target_schema,
            ld.source_key,
            ld.decision,
            ld.target_field,
            ld.target_term,
            ld.target_id,
        )
        .having(func.count(func.distinct(ld.owner_id)) >= min_support)
        .order_by(func.count(func.distinct(ld.owner_id)).desc())
    )
    if target_schema is not None:
        q = q.where(ld.target_schema == normalize_target_schema(target_schema))
    # Exclude candidates already promoted to shared for the same target_schema.
    shared = {
        (r.kind, r.target_schema, r.source_key)
        for r in (
            await db.execute(
                select(ld.kind, ld.target_schema, ld.source_key).where(ld.scope == "shared")
            )
        ).all()
    }
    dismissed = set(
        (await db.execute(select(LearnedDecisionDismissal.candidate_key))).scalars()
    )
    out = []
    for r in (await db.execute(q)).all():
        if (r.kind, r.target_schema, r.source_key) in shared:
            continue
        key = candidate_key(
            kind=r.kind,
            target_schema=r.target_schema,
            source_key=r.source_key,
            decision=r.decision,
            target_field=r.target_field,
            target_term=r.target_term,
            target_id=r.target_id,
        )
        if key in dismissed:
            continue
        out.append({
            "candidate_key": key,
            "kind": r.kind,
            "target_schema": r.target_schema,
            "source_key": r.source_key,
            "decision": r.decision,
            "target_field": r.target_field,
            "target_term": r.target_term,
            "target_id": r.target_id,
            "curators": int(r.curators),
            "support": int(r.support or 0),
        })
    return out


async def promote(
    db: AsyncSession,
    *,
    kind: str,
    source_key: str,
    decision: str,
    admin_id: int,
    target_schema: str = "",
    target_field: str | None = None,
    target_term: str | None = None,
    target_id: str | None = None,
) -> dict[str, Any]:
    """Upsert a ``shared`` row (admin promotion). Personal rows are left intact
    (they override the shared baseline for their owner — ADR precedence)."""
    ts = normalize_target_schema(target_schema)
    stmt = pg_insert(LearnedDecision).values(
        scope="shared",
        owner_id=None,
        kind=kind,
        target_schema=ts,
        source_key=source_key,
        decision=decision,
        target_field=target_field,
        target_term=target_term,
        target_id=target_id,
        promoted_by=admin_id,
        support_count=1,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["kind", "target_schema", "source_key"],
        index_where=text("scope = 'shared'"),
        set_={
            "decision": stmt.excluded.decision,
            "target_field": stmt.excluded.target_field,
            "target_term": stmt.excluded.target_term,
            "target_id": stmt.excluded.target_id,
            "promoted_by": admin_id,
            "updated_at": func.now(),
        },
    ).returning(LearnedDecision.id)
    new_id = (await db.execute(stmt)).scalar_one()
    return {
        "id": new_id,
        "scope": "shared",
        "kind": kind,
        "target_schema": ts,
        "source_key": source_key,
    }


async def dismiss(
    db: AsyncSession,
    *,
    kind: str,
    source_key: str,
    decision: str,
    admin_id: int,
    target_schema: str = "",
    target_field: str | None = None,
    target_term: str | None = None,
    target_id: str | None = None,
) -> dict[str, Any]:
    ts = normalize_target_schema(target_schema)
    key = candidate_key(
        kind=kind,
        target_schema=ts,
        source_key=source_key,
        decision=decision,
        target_field=target_field,
        target_term=target_term,
        target_id=target_id,
    )
    stmt = pg_insert(LearnedDecisionDismissal).values(
        candidate_key=key,
        kind=kind,
        target_schema=ts,
        source_key=source_key,
        decision=decision,
        target_field=target_field,
        target_term=target_term,
        target_id=target_id,
        dismissed_by=admin_id,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["candidate_key"],
        set_={"dismissed_by": admin_id, "updated_at": func.now()},
    ).returning(LearnedDecisionDismissal.id)
    dismissal_id = (await db.execute(stmt)).scalar_one()
    return {
        "id": dismissal_id,
        "candidate_key": key,
        "kind": kind,
        "target_schema": ts,
        "source_key": source_key,
    }


def _to_dict(r: LearnedDecision) -> dict[str, Any]:
    return {
        "id": r.id,
        "scope": r.scope,
        "kind": r.kind,
        "target_schema": r.target_schema,
        "source_key": r.source_key,
        "decision": r.decision,
        "target_field": r.target_field,
        "target_term": r.target_term,
        "target_id": r.target_id,
        "support_count": r.support_count,
        "origin_study_id": r.origin_study_id,
    }
