"""re-key promotion dismissals stored before target-schema scoping

e8f9a0b1c2d3 added the target schema to the promotion-candidate key without
re-keying stored dismissals, and d7e8f9a0b1c2 corrected target codes on some of
them without re-keying either. Those dismissals matched no candidate, so
candidates an admin had dismissed came back to the promotion queue. This
re-keys each such row with the current key. A dismissal made before scoping
covered every target schema, so it is also recorded for each target schema its
candidate's personal decisions now carry.

Revision ID: 4799218c78c3
Revises: 3844af42f996
Create Date: 2026-12-12
"""

from __future__ import annotations

import hashlib
import json
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "4799218c78c3"
down_revision: Union[str, None] = "3844af42f996"
branch_labels = None
depends_on = None

_CANDIDATE = ("kind", "source_key", "decision", "target_field", "target_term", "target_id")


def _candidate_key(row, target_schema: str) -> str:
    # Frozen copy of app.repositories.learned_decisions.candidate_key at this
    # revision, so later changes to the app's key don't change this migration.
    payload = [
        row["kind"],
        (target_schema or "").strip().lower(),
        row["source_key"],
        row["decision"],
        row["target_field"],
        row["target_term"],
        row["target_id"],
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    dismissals = bind.execute(
        sa.text(
            "SELECT id, candidate_key, kind, target_schema, source_key, decision, target_field,"
            " target_term, target_id, dismissed_by, created_at, updated_at"
            " FROM learned_decision_dismissals"
        )
    ).mappings().all()
    stale = [d for d in dismissals if d["candidate_key"] != _candidate_key(d, d["target_schema"])]
    if not stale:
        return

    personal_schemas: dict[tuple, set[str]] = {}
    for row in bind.execute(
        sa.text(
            "SELECT DISTINCT kind, target_schema, source_key, decision, target_field,"
            " target_term, target_id FROM learned_decisions WHERE scope = 'personal'"
        )
    ).mappings():
        candidate = tuple(row[column] for column in _CANDIDATE)
        personal_schemas.setdefault(candidate, set()).add(row["target_schema"])

    insert = sa.text(
        "INSERT INTO learned_decision_dismissals (candidate_key, kind, target_schema, source_key,"
        " decision, target_field, target_term, target_id, dismissed_by, created_at, updated_at)"
        " VALUES (:candidate_key, :kind, :target_schema, :source_key, :decision, :target_field,"
        " :target_term, :target_id, :dismissed_by, :created_at, :updated_at)"
        " ON CONFLICT (candidate_key) DO NOTHING"
    )
    for d in stale:
        candidate = tuple(d[column] for column in _CANDIDATE)
        target_schemas = {d["target_schema"]}
        if not d["target_schema"]:
            target_schemas |= personal_schemas.get(candidate, set())
        bind.execute(
            sa.text("DELETE FROM learned_decision_dismissals WHERE id = :id"), {"id": d["id"]}
        )
        for target_schema in sorted(target_schemas):
            bind.execute(
                insert,
                {
                    **dict(zip(_CANDIDATE, candidate)),
                    "candidate_key": _candidate_key(d, target_schema),
                    "target_schema": target_schema,
                    "dismissed_by": d["dismissed_by"],
                    "created_at": d["created_at"],
                    "updated_at": d["updated_at"],
                },
            )


def downgrade() -> None:
    # The previous revision computes keys the same way, so re-keyed rows stay
    # valid there; the keys they replaced matched no candidate.
    pass
