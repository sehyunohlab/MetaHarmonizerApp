"""
Performance patches for the upstream ``metaharmonizer`` engine.

This module lives inside ``engine_adapter/`` — the ONLY place the project is
allowed to import ``metaharmonizer`` (enforced by
``scripts/check_engine_boundary.py``).

Upstream ``metaharmonizer`` (>= 4552be2f) natively caches ``SentenceTransformer``
instances via ``metaharmonizer.utils.model_loader.load_sentence_transformer_cached``.
This module adds a **persistent shared NCI EVS cache**: upstream keeps NCI EVS
lookups in per-instance dicts discarded on engine rebuild. We share
process-wide dicts backed by Redis (with a local JSON fallback) so common
clinical values are fetched at most once across studies and restarts.

No-egress runs (``NCI_OFFLINE_ONLY=true`` or a per-run ``no_egress``) need no
patch: the adapter builds the engine with ``nci_ontology=False``, so the pinned
engine creates no NCI EVS client at all.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _settings_optional():
    """Lazily load app settings; returns ``None`` in standalone offline scripts
    (``build_kb``, ``warm_schema_cache``, ``kb_probe``, ``real-engine.yml``)
    that invoke the engine adapter without web-server auth env vars."""
    try:
        from app.core.settings import settings

        return settings
    except Exception:  # noqa: BLE001 — standalone engine scripts omit JWT_SECRET
        return None

# ---------------------------------------------------------------------------
# Module state (process-wide, guarded by locks)
# ---------------------------------------------------------------------------
_installed = False
_install_lock = threading.Lock()

# Persistent, shared NCI EVS lookup cache.
# Stored alongside the dashboard's other data assets. Kept separate from the
# dashboard-owned ``nci_cache.json`` (different schema/owner).
_NCI_CACHE_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "nci_schema_cache.json"
)
_nci_term2code: dict[str, Any] = {}       # normalized term -> code | None
_nci_code2category: dict[str, Any] = {}   # code -> [category, ...] | None
_nci_lock = threading.Lock()
_nci_loaded = False
# Keys already persisted to the shared store, so each flush only writes deltas.
_nci_persisted_terms: set[str] = set()
_nci_persisted_codes: set[str] = set()

# Shared store (Redis) keys. When Redis is reachable the cache is shared across
# every api/worker process and survives restarts/redeploys; the JSON file above
# stays as a local fallback for single-process / no-Redis dev.
_REDIS_TERM_KEY = "mh:nci:schema:term2code"
_REDIS_CAT_KEY = "mh:nci:schema:code2category"
_NEG = "\x00"  # sentinel for a cached negative lookup (term -> no code)


def _redis_sync():
    """Best-effort sync Redis client from settings; ``None`` if unavailable."""
    cfg = _settings_optional()
    redis_url = cfg.redis_url if cfg is not None else os.getenv("REDIS_URL")
    if not redis_url:
        return None
    try:
        import redis  # redis-py ships a sync client alongside redis.asyncio

        return redis.Redis.from_url(
            redis_url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("sync Redis unavailable for NCI cache: %s", exc)
        return None


def warm_model() -> None:
    """Load the default field model once via upstream's shared cache."""
    try:
        from metaharmonizer.models.schema_mapper.config import FIELD_MODEL
        from metaharmonizer.utils.model_loader import (
            load_sentence_transformer_cached,
        )

        load_sentence_transformer_cached(FIELD_MODEL)
    except Exception as exc:  # noqa: BLE001 — warming is best-effort at startup
        logger.warning("Failed to warm schema SentenceTransformer model: %s", exc)


# ---------------------------------------------------------------------------
# Patch 2: persistent, shared NCI cache
# ---------------------------------------------------------------------------
def _load_from_redis() -> bool:
    """Seed the in-memory dicts from the shared Redis store. Returns success."""
    client = _redis_sync()
    if client is None:
        return False
    try:
        terms = client.hgetall(_REDIS_TERM_KEY) or {}
        cats = client.hgetall(_REDIS_CAT_KEY) or {}
    except Exception:
        return False
    for term, code in terms.items():
        _nci_term2code[term] = None if code == _NEG else code
        _nci_persisted_terms.add(term)
    for code, cat_json in cats.items():
        try:
            _nci_code2category[code] = json.loads(cat_json)
        except Exception:
            continue
        _nci_persisted_codes.add(code)
    return True


def _load_from_disk() -> None:
    try:
        if _NCI_CACHE_PATH.exists():
            raw = json.loads(_NCI_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw.get("term2code"), dict):
                _nci_term2code.update(raw["term2code"])
            if isinstance(raw.get("code2category"), dict):
                _nci_code2category.update(raw["code2category"])
    except Exception:
        # A corrupt cache must never break harmonization; start empty.
        pass


def _load_nci_cache() -> None:
    global _nci_loaded
    if _nci_loaded:
        return
    with _nci_lock:
        if _nci_loaded:
            return
        # Prefer the shared store; fall back to the local file when Redis is
        # unreachable (single-process dev). Load both so a machine that warmed
        # its file cache still contributes on first Redis flush.
        _load_from_redis()
        _load_from_disk()
        _nci_loaded = True


def _flush_to_redis() -> None:
    """Write only the new (unpersisted) entries to the shared Redis store."""
    new_terms = {k: v for k, v in _nci_term2code.items() if k not in _nci_persisted_terms}
    new_cats = {k: v for k, v in _nci_code2category.items() if k not in _nci_persisted_codes}
    if not new_terms and not new_cats:
        return
    client = _redis_sync()
    if client is None:
        return
    try:
        if new_terms:
            client.hset(_REDIS_TERM_KEY,
                        mapping={k: (_NEG if v is None else v) for k, v in new_terms.items()})
        if new_cats:
            client.hset(_REDIS_CAT_KEY,
                        mapping={k: json.dumps(v) for k, v in new_cats.items()})
    except Exception:
        return
    _nci_persisted_terms.update(new_terms)
    _nci_persisted_codes.update(new_cats)


def save_nci_cache() -> None:
    """Flush the shared NCI cache to Redis (shared) and the local file (fallback)."""
    if not _nci_loaded:
        return
    with _nci_lock:
        _flush_to_redis()
        try:
            payload = {
                "term2code": _nci_term2code,
                "code2category": _nci_code2category,
            }
            _NCI_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _NCI_CACHE_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, _NCI_CACHE_PATH)
        except Exception:
            pass


def is_nci_offline() -> bool:
    """True when the global setting ``NCI_OFFLINE_ONLY`` disables outbound
    calls to the NCI EVS REST API."""
    env_flag = os.getenv("NCI_OFFLINE_ONLY")
    if env_flag is not None and env_flag.strip().lower() in {"1", "true", "yes", "on"}:
        return True
    cfg = _settings_optional()
    return bool(cfg.nci_offline_only) if cfg is not None else False


def _patch_nci_client() -> None:
    from metaharmonizer.utils.ncit_match_utils import NCIClientSync

    if getattr(NCIClientSync, "_mh_cache_patched", False):
        return
    orig_init = NCIClientSync.__init__

    def patched_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        # Share the SAME dicts across every instance/study so lookups
        # accumulate process-wide and persist across restarts.
        self.term2code = _nci_term2code
        self.code2category = _nci_code2category

    NCIClientSync.__init__ = patched_init
    NCIClientSync._mh_cache_patched = True  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def install_patches() -> None:
    """Idempotently install the shared NCI EVS cache patch."""
    global _installed
    if _installed:
        return
    with _install_lock:
        if _installed:
            return
        _patch_nci_client()
        _load_nci_cache()
        _installed = True
