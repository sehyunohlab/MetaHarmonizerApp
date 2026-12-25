"""Apply the two-layer curation KB during harmonize (ADR-0002 — read path).

After the engine produces a study's mappings, pre-apply any remembered curator
decisions (personal → shared precedence) so curators stop re-deciding the same
obvious mappings. Every KB-driven application writes a ``kb_apply`` audit row,
so it is fully traceable (ADR: "never silent"). Only fresh ``pending`` rows are
touched — a decision already made on this study is never overwritten. A rule,
not a person, decides these rows, so they record no reviewer (``reviewed_by``).
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import audit as audit_repo
from app.repositories import learned_decisions as ld_repo
from app.repositories import mappings as mappings_repo
from app.repositories import ontology as ontology_repo
from app.repositories import schema_versions as schema_versions_repo
from app.repositories import studies as studies_repo
from app.repositories import users as users_repo
from app.services import audit_trail
from app.services.ontology_rerun import rerun_column_ontology

logger = logging.getLogger(__name__)


async def resolve_study_target_schema(
    db: AsyncSession, study: dict | None
) -> str:
    """Resolve the normalized target_schema string for a study, or ``''``."""
    if not study or not study.get("schema_version_id"):
        return ""
    version = await schema_versions_repo.get_by_id(db, study["schema_version_id"])
    return ld_repo.normalize_target_schema(version.target_schema if version else "")


async def apply_learned_decisions(
    db: AsyncSession,
    study_id: str,
    owner_id: int | None,
    *,
    target_schema: str | None = None,
    mode: str = "both",
    ontology_columns: list[str] | None = None,
) -> int:
    """Pre-apply remembered decisions to ``study_id``'s pending mappings.

    Scoped to the study's ``target_schema`` so rules learned on one standard
    never collide when harmonizing against another. Anonymous sessions do not
    participate in persistent Personal/Shared learned knowledge.

    ``mode`` and ``ontology_columns`` are the run's options: a schema rule
    re-maps its column's values only where the run's ontology pass would have
    (never in a ``"schema"`` run, nor for columns outside the chosen scope).

    Returns the number of rows the KB touched. The caller commits.
    """
    if owner_id is None:
        return 0

    if await users_repo.is_anonymous(db, owner_id):
        return 0

    study = await studies_repo.get_study(db, study_id)
    effective_schema = (
        ld_repo.normalize_target_schema(target_schema)
        if target_schema is not None
        else await resolve_study_target_schema(db, study)
    )

    applied = 0

    # ── Schema (column-name) decisions ──────────────────────────────────────
    schema = await mappings_repo.get_mappings(db, study_id)
    schema_keys = {
        m["id"]: ld_repo.schema_key(m["raw_column"])
        for m in schema
        if m.get("raw_column")
    }
    schema_hits = await ld_repo.lookup_batch(
        db,
        kind="schema",
        keys=list(set(schema_keys.values())),
        owner_id=owner_id,
        target_schema=effective_schema,
    )
    schema_sync: list[tuple[dict, str | None]] = []
    for m in schema:
        if m.get("reviewed_at"):
            continue
        hit = schema_hits.get(schema_keys.get(m["id"]))
        if not hit:
            continue
        source_tag = "personal_rule" if hit["scope"] == "personal" else "shared_rule"
        if hit["decision"] == "reject":
            after = await mappings_repo.update_mapping_status(
                db,
                m["id"],
                "rejected",
                decision_source=source_tag,
            )
            schema_sync.append((m, None))
        else:
            target_field = hit.get("target_field") or m.get("matched_field")
            after = await mappings_repo.update_mapping_status(
                db,
                m["id"],
                "accepted",
                curator_field=target_field or None,
                decision_source=source_tag,
            )
            schema_sync.append((m, target_field))
        await audit_repo.add_audit_entry(
            db, study_id=study_id, action="kb_apply", mapping_id=m["id"],
            old_value=m.get("status"), new_value=hit["decision"],
            actor_id=owner_id, curator=f"learned:{hit['scope']}#{hit['id']}",
            actor_kind="rule",
            details={
                "rule_id": hit["id"],
                "rule_scope": hit["scope"],
                **audit_trail.schema_change(m, after),
            },
        )
        applied += 1

    scope = {c.strip() for c in (ontology_columns or []) if c and c.strip()}
    for mapping, new_field in schema_sync:
        if mode == "schema" or (scope and mapping.get("raw_column") not in scope):
            continue
        await rerun_column_ontology(
            db,
            study_id=study_id,
            file_key=study.get("file_path") if study else None,
            raw_column=mapping.get("raw_column") or "",
            old_field=mapping.get("curator_field") or mapping.get("matched_field"),
            new_field=new_field,
        )

    # ── Ontology (value) decisions ──────────────────────────────────────────
    onto = await ontology_repo.get_ontology_mappings(db, study_id)
    onto_keys = {
        o["id"]: ld_repo.ontology_key(o.get("field_name") or "", o.get("raw_value") or "")
        for o in onto
    }
    onto_hits = await ld_repo.lookup_batch(
        db,
        kind="ontology",
        keys=list(set(onto_keys.values())),
        owner_id=owner_id,
        target_schema=effective_schema,
    )
    for o in onto:
        if o.get("reviewed_at"):
            continue
        hit = onto_hits.get(onto_keys.get(o["id"]))
        if not hit:
            continue
        source_tag = "personal_rule" if hit["scope"] == "personal" else "shared_rule"
        if hit["decision"] == "reject":
            after = await ontology_repo.update_ontology_mapping(
                db,
                o["id"],
                status="rejected",
                decision_source=source_tag,
            )
        else:
            after = await ontology_repo.update_ontology_mapping(
                db,
                o["id"],
                status="accepted",
                curator_term=hit.get("target_term"),
                curator_id=hit.get("target_id"),
                decision_source=source_tag,
            )
        await audit_repo.add_audit_entry(
            db, study_id=study_id, action="kb_apply", mapping_id=o["id"],
            old_value=o.get("status"), new_value=hit["decision"],
            actor_id=owner_id, curator=f"learned:{hit['scope']}#{hit['id']}",
            actor_kind="rule",
            details={
                "rule_id": hit["id"],
                "rule_scope": hit["scope"],
                **audit_trail.ontology_change(o, after),
            },
        )
        applied += 1

    return applied
