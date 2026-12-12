"""scope federation mapping dedup to the import

A newer bundle from a peer must be able to stage records that an earlier
pending or rejected import from that peer already carried, so ``dedup_key`` is
unique per import instead of per source instance.

Revision ID: 3844af42f996
Revises: ad7775524ec9
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa


revision = "3844af42f996"
down_revision = "ad7775524ec9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "federation_mapping_source_dedup", "federation_mappings", type_="unique"
    )
    op.create_unique_constraint(
        "federation_mapping_import_dedup",
        "federation_mappings",
        ["import_id", "dedup_key"],
    )


def downgrade() -> None:
    # Keep one row per (source, dedup_key) before restoring the narrower
    # constraint: an approved import's row first, else the earliest staged.
    op.execute(
        sa.text(
            """
            DELETE FROM federation_mappings
            WHERE id IN (
                SELECT id FROM (
                    SELECT m.id, row_number() OVER (
                        PARTITION BY m.source_instance, m.dedup_key
                        ORDER BY (i.status = 'approved') DESC, m.id
                    ) AS rn
                    FROM federation_mappings m
                    JOIN federation_imports i ON i.id = m.import_id
                ) ranked
                WHERE rn > 1
            )
            """
        )
    )
    op.drop_constraint(
        "federation_mapping_import_dedup", "federation_mappings", type_="unique"
    )
    op.create_unique_constraint(
        "federation_mapping_source_dedup",
        "federation_mappings",
        ["source_instance", "dedup_key"],
    )
