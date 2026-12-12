"""The auto-accept policy, owned in one place.

A mapping whose confidence is at or above ``AUTO_ACCEPT_THRESHOLD`` is accepted
automatically; below it, it waits for a curator. Both engine adapters, the
review-queue stats and the SSSOM export band scores here, and the SPA reads
the same threshold from ``/config``.
"""

from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def auto_accept_threshold() -> float:
    """``AUTO_ACCEPT_THRESHOLD``, or its 0.9 default where settings can't load
    (standalone scripts and the MCP server run without ``JWT_SECRET``)."""
    try:
        from app.core.settings import settings

        return float(settings.auto_accept_threshold)
    except Exception:  # noqa: BLE001 — never fail mapping over a config read
        return 0.9


def auto_accept_status(score: float) -> str:
    """``accepted`` at or above the auto-accept threshold, else ``pending``."""
    return "accepted" if score >= auto_accept_threshold() else "pending"
