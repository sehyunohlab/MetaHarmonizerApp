"""add target-schema learned-decision scoping, study dedup_scope, decision_source provenance, and anonymous users

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-12-04
"""

from __future__ import annotations

from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: Union[str, None] = "d7e8f9a0b1c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Anonymous ephemeral session accounts.
    op.add_column(
        "users",
        sa.Column("is_anonymous", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_index(
        "ix_users_anonymous_created",
        "users",
        ["is_anonymous", "created_at"],
    )

    # 2. Scoped active content-hash deduplication on studies.
    op.add_column(
        "studies",
        sa.Column("dedup_scope", sa.String(length=64), nullable=False, server_default=""),
    )
    op.drop_index("uq_studies_active_content", table_name="studies")
    op.create_index(
        "uq_studies_active_content",
        "studies",
        ["owner_id", "content_sha256", "dedup_scope"],
        unique=True,
        postgresql_where=sa.text("status in ('pending','queued','processing')"),
    )

    # 3. Explicit decision_source provenance on mappings & ontology_mappings.
    op.add_column(
        "mappings",
        sa.Column("decision_source", sa.String(length=20), nullable=True),
    )
    op.create_check_constraint(
        "mapping_decision_source_valid",
        "mappings",
        "decision_source is null or decision_source in "
        "('human','personal_rule','shared_rule','engine_auto')",
    )
    op.add_column(
        "ontology_mappings",
        sa.Column("decision_source", sa.String(length=20), nullable=True),
    )
    op.create_check_constraint(
        "ontology_decision_source_valid",
        "ontology_mappings",
        "decision_source is null or decision_source in "
        "('human','personal_rule','shared_rule','engine_auto')",
    )

    # Backfill existing accepted/rejected rows conservatively:
    # 1. Rows applied by the two-layer curation KB (recorded in audit_events as
    #    action='kb_apply' with details->>'curator' = 'learned:personal#...' / 'learned:shared#...').
    # 2. Unreviewed accepted rows came from engine_auto.
    # 3. Remaining reviewed rows came from human curation.
    op.execute(
        sa.text(
            """
            UPDATE mappings m
            SET decision_source = CASE
                WHEN (ae.details->>'curator') LIKE 'learned:personal#%' THEN 'personal_rule'
                ELSE 'shared_rule'
            END
            FROM audit_events ae
            WHERE ae.mapping_id = m.id
              AND ae.study_id = m.study_id
              AND ae.action = 'kb_apply'
              AND m.decision_source IS NULL
              AND m.reviewed_at IS NOT NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE ontology_mappings om
            SET decision_source = CASE
                WHEN (ae.details->>'curator') LIKE 'learned:personal#%' THEN 'personal_rule'
                ELSE 'shared_rule'
            END
            FROM audit_events ae
            WHERE ae.mapping_id = om.id
              AND ae.study_id = om.study_id
              AND ae.action = 'kb_apply'
              AND om.decision_source IS NULL
              AND om.reviewed_at IS NOT NULL
            """
        )
    )
    op.execute(
        sa.text(
            "UPDATE mappings SET decision_source = 'engine_auto' "
            "WHERE decision_source IS NULL AND status = 'accepted' AND reviewed_at IS NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE mappings SET decision_source = 'human' "
            "WHERE decision_source IS NULL AND reviewed_at IS NOT NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE ontology_mappings SET decision_source = 'engine_auto' "
            "WHERE decision_source IS NULL AND status = 'accepted' AND reviewed_at IS NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE ontology_mappings SET decision_source = 'human' "
            "WHERE decision_source IS NULL AND reviewed_at IS NOT NULL"
        )
    )

    # 4. Target-schema scoping on learned_decisions, dismissals, and federation_mappings.
    op.add_column(
        "learned_decisions",
        sa.Column("target_schema", sa.String(length=100), nullable=False, server_default=""),
    )
    # Backfill personal/shared rows whose origin_study_id links to a SchemaVersion.
    op.execute(
        sa.text(
            """
            UPDATE learned_decisions ld
            SET target_schema = lower(sv.target_schema)
            FROM studies s
            JOIN schema_versions sv ON sv.id = s.schema_version_id
            WHERE ld.origin_study_id = s.id
              AND ld.target_schema = ''
              AND sv.target_schema IS NOT NULL
            """
        )
    )
    # Backfill shared rows with no origin_study_id when agreeing personal rows
    # identify a single unambiguous target_schema.
    op.execute(
        sa.text(
            """
            UPDATE learned_decisions shared_ld
            SET target_schema = inferred.ts
            FROM (
                SELECT kind, source_key, MIN(target_schema) AS ts
                FROM learned_decisions
                WHERE scope = 'personal' AND target_schema <> ''
                GROUP BY kind, source_key
                HAVING COUNT(DISTINCT target_schema) = 1
            ) inferred
            WHERE shared_ld.scope = 'shared'
              AND shared_ld.target_schema = ''
              AND shared_ld.kind = inferred.kind
              AND shared_ld.source_key = inferred.source_key
            """
        )
    )

    op.drop_index("uq_learned_personal", table_name="learned_decisions")
    op.drop_index("uq_learned_shared", table_name="learned_decisions")
    op.drop_index("ix_learned_decisions_lookup", table_name="learned_decisions")
    op.create_index(
        "ix_learned_decisions_lookup",
        "learned_decisions",
        ["kind", "target_schema", "source_key"],
    )
    op.create_index(
        "uq_learned_personal",
        "learned_decisions",
        ["owner_id", "kind", "target_schema", "source_key"],
        unique=True,
        postgresql_where=sa.text("scope = 'personal'"),
    )
    op.create_index(
        "uq_learned_shared",
        "learned_decisions",
        ["kind", "target_schema", "source_key"],
        unique=True,
        postgresql_where=sa.text("scope = 'shared'"),
    )

    op.add_column(
        "learned_decision_dismissals",
        sa.Column("target_schema", sa.String(length=100), nullable=False, server_default=""),
    )
    op.drop_index("ix_learned_dismissals_source", table_name="learned_decision_dismissals")
    op.create_index(
        "ix_learned_dismissals_source",
        "learned_decision_dismissals",
        ["kind", "target_schema", "source_key"],
    )

    op.add_column(
        "federation_mappings",
        sa.Column("target_schema", sa.String(length=100), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("federation_mappings", "target_schema")

    op.drop_index("ix_learned_dismissals_source", table_name="learned_decision_dismissals")
    op.drop_column("learned_decision_dismissals", "target_schema")
    op.create_index(
        "ix_learned_dismissals_source",
        "learned_decision_dismissals",
        ["kind", "source_key"],
    )

    # Deduplicate before restoring narrower unique indexes without target_schema.
    op.execute(
        sa.text(
            """
            DELETE FROM learned_decisions a
            USING learned_decisions b
            WHERE a.scope = 'personal' AND b.scope = 'personal'
              AND a.owner_id = b.owner_id
              AND a.kind = b.kind
              AND a.source_key = b.source_key
              AND a.id < b.id
            """
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM learned_decisions a
            USING learned_decisions b
            WHERE a.scope = 'shared' AND b.scope = 'shared'
              AND a.kind = b.kind
              AND a.source_key = b.source_key
              AND a.id < b.id
            """
        )
    )
    op.drop_index("uq_learned_shared", table_name="learned_decisions")
    op.drop_index("uq_learned_personal", table_name="learned_decisions")
    op.drop_index("ix_learned_decisions_lookup", table_name="learned_decisions")
    op.drop_column("learned_decisions", "target_schema")
    op.create_index(
        "ix_learned_decisions_lookup",
        "learned_decisions",
        ["kind", "source_key"],
    )
    op.create_index(
        "uq_learned_personal",
        "learned_decisions",
        ["owner_id", "kind", "source_key"],
        unique=True,
        postgresql_where=sa.text("scope = 'personal'"),
    )
    op.create_index(
        "uq_learned_shared",
        "learned_decisions",
        ["kind", "source_key"],
        unique=True,
        postgresql_where=sa.text("scope = 'shared'"),
    )

    op.drop_constraint("ontology_decision_source_valid", "ontology_mappings", type_="check")
    op.drop_column("ontology_mappings", "decision_source")
    op.drop_constraint("mapping_decision_source_valid", "mappings", type_="check")
    op.drop_column("mappings", "decision_source")

    op.drop_index("uq_studies_active_content", table_name="studies")
    op.drop_column("studies", "dedup_scope")
    op.create_index(
        "uq_studies_active_content",
        "studies",
        ["owner_id", "content_sha256"],
        unique=True,
        postgresql_where=sa.text("status in ('pending','queued','processing')"),
    )

    op.drop_index("ix_users_anonymous_created", table_name="users")
    op.drop_column("users", "is_anonymous")
