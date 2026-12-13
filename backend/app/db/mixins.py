"""
Reusable column mixins.

- TimestampMixin     : created_at / updated_at (server-side UTC, auto-updated).
- OptimisticVersionMixin : a ``version`` column (default 1). Nothing bumps or
                       checks it today: review decisions are last-writer-wins.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, func
from sqlalchemy.orm import Mapped, mapped_column


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OptimisticVersionMixin:
    """Adds a ``version`` column, reserved for optimistic concurrency.

    No code bumps or checks it yet, so concurrent writes are last-writer-wins.
    """

    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
