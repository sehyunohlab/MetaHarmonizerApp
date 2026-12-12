from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from typing import Any

import pandas as pd

from app.core.auto_accept import auto_accept_status
from app.core.settings import settings
from app.core.storage import get_storage
from app.repositories import learned_decisions as learned_repo
from app.services import schema_catalog
from app.services.harmonizer import dictionary_fingerprint, supports_ontology_mapping

_MAX_FINGERPRINT_VALUES = 500


@lru_cache(maxsize=1)
def content_fingerprint() -> str:
    """Short hash of the engine inputs that change without any id changing: the
    registry files a schema-registry sync rewrites in place, the app's value
    dictionaries and ``ONTOLOGY_ENGINE``. Once per process, as a deploy
    recreates the api and worker."""
    from app.engine_adapter._ontology import engine_enabled

    parts = (
        schema_catalog.registry_fingerprint(),
        dictionary_fingerprint(),
        str(engine_enabled()),
    )
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()[:12]


def scopes(
    *,
    schema_version_id: int | None,
    ontology_snapshot_id: int | None,
    target_schema: str | None,
    engine_version: str | None,
    engine_ref: str | None = None,
    alias_hash: str | None = None,
    nci_offline: bool | None = None,
) -> tuple[str, str]:
    """Compute behavior-preserving cache scopes for schema & ontology proposals.

    Incorporates schema identity, ontology snapshot, engine package version,
    exact vendored ``ENGINE_REF`` commit, effective custom-alias hash,
    no-egress/offline NCI EVS mode, and the ``content_fingerprint`` so cached
    proposals never cross behavior boundaries. The auto-accept status is left
    out: hydration re-derives it from the cached score.
    """
    schema_identity = str(schema_version_id or target_schema or "default")
    engine_identity = engine_version or "unknown"
    ref_identity = (
        engine_ref if engine_ref is not None else schema_catalog.engine_ref_fingerprint()
    )
    alias_identity = (
        alias_hash if alias_hash is not None else schema_catalog.custom_alias_fingerprint()
    )
    offline_flag = int(
        bool(settings.nci_offline_only if nci_offline is None else nci_offline)
    )
    content_identity = content_fingerprint()
    schema_scope = (
        f"schema:v3:{schema_identity}:{engine_identity}:{ref_identity}"
        f":{alias_identity}:off{offline_flag}:{content_identity}"
    )
    # OntoMapEngine runs 100% locally against the offline FAISS/SQLite KB,
    # independent of Stage-2 NCI EVS egress mode.
    ontology_scope = (
        f"ontology:v3:{schema_identity}:{ontology_snapshot_id or 0}"
        f":{engine_identity}:{ref_identity}:{content_identity}"
    )
    return schema_scope, ontology_scope


def column_value_fingerprint(series: pd.Series) -> str:
    """Deterministic fingerprint of a column's cell values (Stage 2 signal).

    Captures sorted distinct non-empty values (up to ``_MAX_FINGERPRINT_VALUES``)
    plus distinct count and null presence so two columns with the same header
    name but different value distributions never collide in the schema cache.
    """
    distinct: set[str] = set()
    has_null = False
    for raw in series:
        if pd.isna(raw):
            has_null = True
            continue
        text = str(raw).strip()
        if not text:
            has_null = True
            continue
        distinct.add(text)
    sorted_vals = sorted(distinct)
    payload = {
        "n_distinct": len(sorted_vals),
        "has_null": has_null,
        "sample": sorted_vals[:_MAX_FINGERPRINT_VALUES],
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]


def read_columns(file_key: str, suffix: str) -> list[str]:
    sep = "\t" if suffix in (".tsv", ".txt") else ","
    with get_storage().local(file_key) as local_csv:
        return list(pd.read_csv(local_csv, sep=sep, nrows=0).columns)


def column_signatures_from_df(df: pd.DataFrame) -> tuple[list[str], dict[str, str]]:
    """Compute column list and per-column cell-value fingerprints from a loaded DataFrame."""
    columns = list(df.columns)
    fingerprints = {col: column_value_fingerprint(df[col]) for col in columns}
    return columns, fingerprints


def read_column_signatures(file_key: str, suffix: str) -> tuple[list[str], dict[str, str]]:
    """Read columns and per-column cell-value fingerprints from a stored table."""
    sep = "\t" if suffix in (".tsv", ".txt") else ","
    with get_storage().local(file_key) as local_csv:
        df = pd.read_csv(local_csv, sep=sep, dtype=str, keep_default_na=True)
    return column_signatures_from_df(df)


def _schema_cache_key(column: str, value_fingerprints: dict[str, str] | None = None) -> str:
    base = learned_repo.schema_key(column)
    if value_fingerprints and column in value_fingerprints:
        return f"{base}::vf={value_fingerprints[column]}"
    return base


def schema_keys(
    columns: list[str], value_fingerprints: dict[str, str] | None = None
) -> dict[str, str]:
    return {_schema_cache_key(column, value_fingerprints): column for column in columns}


def _rebanded(cached: dict) -> dict:
    """A copy of a cached proposal whose status follows the current auto-accept
    threshold rather than the one in force when it was cached. Rejected rows
    stay rejected."""
    row = dict(cached)
    if row.get("status") in ("accepted", "pending"):
        row["status"] = auto_accept_status(float(row.get("confidence_score") or 0.0))
    return row


def hydrate_schema(
    columns: list[str],
    cached: dict[str, dict],
    value_fingerprints: dict[str, str] | None = None,
) -> list[dict] | None:
    keys = schema_keys(columns, value_fingerprints)
    if len(keys) != len(columns):
        return None
    if set(cached) != set(keys):
        return None
    rows: list[dict] = []
    for key, column in keys.items():
        row = _rebanded(cached[key])
        row["raw_column"] = column
        rows.append(row)
    return rows


def ontology_inputs_from_df(
    raw_df: pd.DataFrame,
    schema_rows: list[dict],
    ontology_columns: list[str] | None,
    target_schema: str | None = None,
) -> dict[str, list[tuple[str, str]]]:
    """Map normalized ontology cache keys to all distinct ``(field, raw_value)``
    spellings present in ``raw_df``. Keeping a list per cache key ensures
    case-variant spellings such as ``"Male"`` and ``"MALE"`` share one cache
    lookup without silently dropping either spelling on hydration.
    """
    scope = {column.strip() for column in (ontology_columns or []) if column.strip()}
    inputs: dict[str, list[tuple[str, str]]] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for mapping in schema_rows:
        if (mapping.get("status") or "").strip().lower() == "rejected":
            continue
        raw_column = mapping.get("raw_column")
        field = mapping.get("curator_field") or mapping.get("matched_field")
        if not raw_column or raw_column not in raw_df.columns:
            continue
        if scope and raw_column not in scope:
            continue
        if not supports_ontology_mapping(field, target_schema):
            continue
        field_name = str(field)
        for value in raw_df[raw_column].dropna().unique():
            raw_value = str(value)
            if not raw_value.strip():
                continue
            pair = (field_name, raw_value)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            key = learned_repo.ontology_key(field_name, raw_value)
            inputs.setdefault(key, []).append(pair)
    return inputs


def ontology_inputs(
    file_key: str,
    suffix: str,
    schema_rows: list[dict],
    ontology_columns: list[str] | None,
    target_schema: str | None = None,
) -> dict[str, list[tuple[str, str]]]:
    sep = "\t" if suffix in (".tsv", ".txt") else ","
    with get_storage().local(file_key) as local_csv:
        raw_df = pd.read_csv(local_csv, sep=sep, low_memory=False)
    return ontology_inputs_from_df(raw_df, schema_rows, ontology_columns, target_schema)


def hydrate_ontology(
    inputs: dict[str, tuple[str, str] | list[tuple[str, str]]],
    cached: dict[str, dict],
) -> list[dict] | None:
    if set(cached) != set(inputs):
        return None
    rows: list[dict] = []
    for key, target in inputs.items():
        pairs = target if isinstance(target, list) else [target]
        for field, raw_value in pairs:
            row = _rebanded(cached[key])
            row["field_name"] = field
            row["raw_value"] = raw_value
            rows.append(row)
    return rows


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=lambda item: item.item()))


def schema_proposals(
    rows: list[dict], value_fingerprints: dict[str, str] | None = None
) -> dict[str, dict]:
    return {
        _schema_cache_key(row.get("raw_column") or "", value_fingerprints): _jsonable(row)
        for row in rows
        if row.get("raw_column")
    }


def ontology_proposals(rows: list[dict]) -> dict[str, dict]:
    return {
        learned_repo.ontology_key(
            row.get("field_name") or "", row.get("raw_value") or ""
        ): _jsonable(row)
        for row in rows
        if row.get("field_name") and row.get("raw_value") is not None
    }
