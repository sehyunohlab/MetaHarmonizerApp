"""add job_runs (study_id, created_at) index for job-status polls

Every job-status poll loads a study's newest run (``WHERE study_id = ?
ORDER BY created_at DESC LIMIT 1``); without an index each poll scanned the
whole job_runs table, which only ever grows.

Revision ID: ab79b0fc0f89
Revises: e8f9a0b1c2d3
Create Date: 2026-12-12
"""

from __future__ import annotations

from typing import Union

from alembic import op

revision: str = "ab79b0fc0f89"
down_revision: Union[str, None] = "e8f9a0b1c2d3"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.create_index("ix_job_runs_study_created", "job_runs", ["study_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_job_runs_study_created", table_name="job_runs")
