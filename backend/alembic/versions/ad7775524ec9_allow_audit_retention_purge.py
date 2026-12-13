"""let the retention job purge aged audit_events

The append-only trigger rejected every DELETE, so the nightly purge of audit
rows older than RETENTION_AUDIT_DAYS crashed the retention job. DELETE now
passes only in a transaction that ran ``SET LOCAL mh.audit_purge = 'on'``,
which only the retention job does; UPDATE stays blocked for everyone.

Revision ID: ad7775524ec9
Revises: ab79b0fc0f89
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op

revision: str = "ad7775524ec9"
down_revision: Union[str, None] = "ab79b0fc0f89"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_events_block_mutation()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND current_setting('mh.audit_purge', true) = 'on' THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'audit_events is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$ LANGUAGE plpgsql;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_events_block_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
