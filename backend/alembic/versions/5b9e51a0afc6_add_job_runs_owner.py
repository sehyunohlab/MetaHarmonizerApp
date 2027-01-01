"""add job_runs.owner_id for the per-account job quota

A run was linked to its account only through its study, which the account can
delete, so counting runs through studies would let it reset its own quota.

Additive: the previous release ignores the nullable column and runs unchanged
against this schema. Existing runs keep a NULL owner, so every account's count
starts at the upgrade. Downgrading drops only those counts.

Revision ID: 5b9e51a0afc6
Revises: 4799218c78c3
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "5b9e51a0afc6"
down_revision: Union[str, None] = "4799218c78c3"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.add_column("job_runs", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_index("ix_job_runs_owner_created", "job_runs", ["owner_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_job_runs_owner_created", table_name="job_runs")
    op.drop_column("job_runs", "owner_id")
