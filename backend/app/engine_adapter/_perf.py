"""
Performance and no-egress patches for the upstream ``metaharmonizer`` engine.

This module lives inside ``engine_adapter/`` — the ONLY place the project is
allowed to import ``metaharmonizer`` (enforced by
``scripts/check_engine_boundary.py``).

Upstream ``metaharmonizer`` (>= 4552be2f) natively caches ``SentenceTransformer``
instances via ``metaharmonizer.utils.model_loader.load_sentence_transformer_cached``.
This module handles two additional runtime concerns for ``NCIClientSync``:

1. **Persistent shared NCI EVS cache.** Upstream keeps NCI EVS lookups in
   per-instance dicts discarded on engine rebuild. We share process-wide dicts
   backed by Redis (with a local JSON fallback) so common clinical values are
   fetched at most once across studies and restarts.

2. **Strict no-egress / offline mode.** When ``NCI_OFFLINE_ONLY=true`` or a
   per-run ``nci_offline_context(True)`` is active, cached NCI hits resolve
   locally, cache misses make zero outbound HTTP calls, and misses are never
   written as negative entries that would poison later online runs.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Iterator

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
_thread_state = threading.local()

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
    """True when outbound HTTP calls to the NCI EVS REST API are disabled.

    Active when either the global setting ``NCI_OFFLINE_ONLY`` is enabled or a
    per-run ``nci_offline_context(True)`` is active on the current worker thread.
    """
    if bool(getattr(_thread_state, "nci_offline", False)):
        return True
    env_flag = os.getenv("NCI_OFFLINE_ONLY")
    if env_flag is not None and env_flag.strip().lower() in {"1", "true", "yes", "on"}:
        return True
    cfg = _settings_optional()
    return bool(cfg.nci_offline_only) if cfg is not None else False


@contextmanager
def nci_offline_context(enabled: bool = False) -> Iterator[None]:
    """Scope per-run no-egress mode to the current thread."""
    prev = getattr(_thread_state, "nci_offline", False)
    _thread_state.nci_offline = bool(prev or enabled)
    try:
        yield
    finally:
        _thread_state.nci_offline = prev


def _patch_nci_client() -> None:
    from collections import defaultdict
    from metaharmonizer.utils.ncit_match_utils import NCIClientSync, NCIT_DICT

    if getattr(NCIClientSync, "_mh_cache_patched", False):
        return
    orig_init = NCIClientSync.__init__
    orig_get_json = NCIClientSync._get_json
    orig_classify_code = NCIClientSync.classify_code
    orig_map_value_to_schema = NCIClientSync.map_value_to_schema

    def patched_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        # Share the SAME dicts across every instance/study so lookups
        # accumulate process-wide and persist across restarts.
        self.term2code = _nci_term2code
        self.code2category = _nci_code2category

    def patched_get_json(self, url: str, params: dict):
        if is_nci_offline() or getattr(self, "_mh_offline", False):
            return None
        return orig_get_json(self, url, params)

    def patched_classify_code(self, code: str):
        if not (is_nci_offline() or getattr(self, "_mh_offline", False)):
            return orig_classify_code(self, code)
        if code in self.code2category:
            return self.code2category[code] or []
        hits = [
            catname
            for root, catname in NCIT_DICT.items()
            if code in self.desc_sets.get(root, ())
        ]
        if hits:
            self.code2category[code] = hits
        return hits

    def patched_map_value_to_schema(self, values):
        if not (is_nci_offline() or getattr(self, "_mh_offline", False)):
            return orig_map_value_to_schema(self, values)
        # Strict offline / no-egress mode: serve local/Redis cache hits only,
        # never make outbound HTTP requests, and never write negative cache
        # entries that would poison later online runs.
        if isinstance(values, str):
            values = [values]
        hits: dict[str, list[str]] = defaultdict(list)
        for value in values:
            if not value or not isinstance(value, str):
                continue
            term_norm = self.normalize(value)
            code = self.term2code.get(term_norm)
            if code:
                for cat in patched_classify_code(self, code):
                    hits[cat].append(value)
        return dict(hits)

    NCIClientSync.__init__ = patched_init
    NCIClientSync._get_json = patched_get_json
    NCIClientSync.classify_code = patched_classify_code
    NCIClientSync.map_value_to_schema = patched_map_value_to_schema
    NCIClientSync._mh_cache_patched = True  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def install_patches() -> None:
    """Idempotently install all engine performance + no-egress patches."""
    global _installed
    if _installed:
        return
    with _install_lock:
        if _installed:
            return
        _patch_nci_client()
        _load_nci_cache()
        _installed = True
