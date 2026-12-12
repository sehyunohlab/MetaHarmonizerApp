"""
MetaHarmonizer Dashboard — Exporter Service

Generates harmonized output files in multiple formats:
- CSV (harmonized metadata)
- cBioPortal clinical data format
- JSON mapping report (audit trail)
"""

from __future__ import annotations

from datetime import date
import csv
import io
import json
import re
from urllib.parse import quote
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import anyio
import numpy as np
import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auto_accept import auto_accept_threshold
from app.repositories import audit as audit_repo
from app.repositories import mappings as mappings_repo
from app.repositories import ontology as ontology_repo
from app.repositories import ontology_snapshots as ontology_snapshots_repo
from app.repositories import schema_versions as schema_versions_repo
from app.repositories import studies as studies_repo
from app.services import schema_catalog


# cBioPortal auto-populates these; they must not appear in a clinical data file.
BANNED_ATTRS: set[str] = {"MUTATION_COUNT", "FRACTION_GENOME_ALTERED"}

# Checklist: columns to strip before import (verbatim from the Study-checklist;
# extensible). Matched against the normalized attribute id and raw column name.
BANNED_SOURCE_COLUMNS: set[str] = {
    "PART_A_CONSENT",
    "PART_C_CONSENT",
    "MSI_COMMENTS",
    "IMPACT_CVR_TMB",
    "IMPACT_TMB",
    "COLLABORATION_ID",
    "PATIENTCURRENTAGE",
    "RELIGION",
}

# Smart (curly) quotes the checklist forbids in field values.
_SMART_QUOTES = str.maketrans({
    "\u201c": '"', "\u201d": '"',  # “ ”
    "\u2018": "'", "\u2019": "'",  # ‘ ’
})


def _norm_attr(name: str) -> str:
    """Normalize a column/attribute name for blocklist comparison."""
    return re.sub(r"[^A-Za-z0-9]+", "_", str(name).strip()).strip("_").upper()


def _is_banned(target_id: str, raw_column: str) -> bool:
    """True if the column is checklist-banned (by target id or raw name)."""
    if target_id in BANNED_ATTRS:
        return True
    return (
        _norm_attr(target_id) in BANNED_SOURCE_COLUMNS
        or _norm_attr(raw_column) in BANNED_SOURCE_COLUMNS
    )


def _strip_smart_quotes(text: str) -> str:
    """Replace curly quotes with straight ones (checklist: no smart quotes)."""
    return text.translate(_SMART_QUOTES)


# Cell values beginning with these can be executed as a formula by Excel /
# Google Sheets / LibreOffice when a CSV is opened — the classic "CSV injection".
_CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _guard_formula_injection(value: Any) -> Any:
    """Neutralize spreadsheet formula-injection in a cell value.

    Prefixes a single quote to any string whose first character a spreadsheet
    could treat as a formula, so it renders as literal text. Plain numbers
    (e.g. ``-5``, ``+3.1``) are left untouched, and non-strings pass through.
    """
    if not isinstance(value, str) or not value:
        return value
    if value[0] not in _CSV_FORMULA_TRIGGERS:
        return value
    try:
        float(value)  # keep legitimate numbers like "-5" / "+3.1" intact
        return value
    except ValueError:
        return "'" + value


# Patient-level clinical attributes (cBioPortal convention). When a study is
# exported as a folder, these go to data_clinical_patient.txt and everything
# else (that isn't an ID) goes to data_clinical_sample.txt. Survival columns
# (``*_STATUS`` / ``*_MONTHS``) are always patient-level.
PATIENT_LEVEL_ATTRS: set[str] = {
    "SEX",
    "GENDER",
    "AGE",
    "AGE_AT_DIAGNOSIS",
    "RACE",
    "ETHNICITY",
    "ANCESTRY",
    "VITAL_STATUS",
    "OS_STATUS",
    "OS_MONTHS",
    "DFS_STATUS",
    "DFS_MONTHS",
    "PFS_STATUS",
    "PFS_MONTHS",
    "DSS_STATUS",
    "DSS_MONTHS",
}


def _is_patient_level(target_id: str) -> bool:
    """True if a cBioPortal attribute belongs in the patient clinical file."""
    if target_id in PATIENT_LEVEL_ATTRS:
        return True
    # Survival pairs use a free PREFIX (e.g. ``OS_STATUS`` / ``RFS_MONTHS``).
    return target_id.endswith("_STATUS") or target_id.endswith("_MONTHS")


# cBioPortal IDs allow only letters, numbers, points, underscores and hyphens.
_ID_INVALID = re.compile(r"[^A-Za-z0-9._-]")

# Survival *_STATUS values must be prefixed 0: (no event) or 1: (event).
_SURVIVAL_PREFIX: dict[str, str] = {
    "LIVING": "0:LIVING",
    "ALIVE": "0:LIVING",
    "DECEASED": "1:DECEASED",
    "DEAD": "1:DECEASED",
    "DISEASEFREE": "0:DiseaseFree",
    "DISEASE FREE": "0:DiseaseFree",
    "RECURRED": "1:Recurred/Progressed",
    "PROGRESSED": "1:Recurred/Progressed",
    "RECURRED/PROGRESSED": "1:Recurred/Progressed",
}

# BOOLEAN attribute values must be exactly TRUE or FALSE (validateData.py).
# Keys are the lower-cased values _infer_dtype types as BOOLEAN.
_BOOLEAN_TEXT: dict[str, str] = {
    "true": "TRUE", "yes": "TRUE", "1": "TRUE",
    "false": "FALSE", "no": "FALSE", "0": "FALSE",
}

# Predefined attributes validateData.py requires to be STRING, whatever their
# values look like (a coded 1/2 SEX column included).
_STRING_ATTRS: set[str] = {
    "CANCER_TYPE", "CANCER_TYPE_DETAILED", "DFS_STATUS", "GENDER", "HISTOLOGY",
    "KNOWN_MOLECULAR_CLASSIFIER", "METASTATIC_SITE", "OS_STATUS", "OTHER_SAMPLE_ID",
    "PATIENT_DISPLAY_NAME", "PRIMARY_SITE", "SAMPLE_CLASS", "SAMPLE_DISPLAY_NAME",
    "SAMPLE_TYPE", "SEX", "TUMOR_SITE", "TUMOR_TISSUE_SITE", "TUMOR_TYPE",
}


# Helpers


def _sanitize_id(value: Any) -> str:
    """Coerce a value into a cBioPortal-legal ID (letters, numbers, . _ -)."""
    text = "" if pd.isna(value) else str(value)
    return _ID_INVALID.sub("_", text)


def _normalize_survival(value: Any) -> str:
    """Prefix a survival-status value with 0:/1: if it isn't already."""
    text = "" if pd.isna(value) else str(value).strip()
    if not text or text[:2] in ("0:", "1:"):
        return text
    return _SURVIVAL_PREFIX.get(text.upper(), text)

def _find_id_column(df: pd.DataFrame, candidates: list[str]) -> str:
    """
    Find the best existing column in `df` that matches one of the candidate
    names (case-insensitive).  If none found, return the first column that
    contains mostly unique non-null values (heuristic for an ID column).
    As a last resort, synthesize a column name — the exporter will fill it
    with row indices.
    """
    lower_cols = {c.lower(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in lower_cols:
            return lower_cols[cand.lower()]

    # Heuristic: find a column with high cardinality (likely an ID)
    for c in df.columns:
        non_null = df[c].dropna()
        if len(non_null) > 0 and non_null.nunique() / len(non_null) > 0.9:
            return c

    # Fallback: use first column
    return df.columns[0] if len(df.columns) > 0 else "_GENERATED_ID"


# Column selection (shared by every export)

# Several columns mapped to one field are merged into it the way the lab's
# curations merge them (MetaHarmonizer_Test_Data, curation/disease/
# cBioPortal_curated_Disease.qmd): each row's non-missing values, in column
# order, "separated by a special 3-character delimiter ("<;>")... implemented so
# as to preserve curated ontology terms containing semicolons"; the curated
# value lists each term once. Upstream's extract_valid_value splits on it.
# A field whose lab data dictionary names another separator (";" for
# target_condition, study_design or smoker in the cBioPortal vocabulary, and
# most curatedMetagenomicData fields) uses that one; see
# schema_catalog.field_separators. The original_<f>_value column always uses
# "<;>", as both lab curation notebooks do.
MULTI_VALUE_DELIMITER = "<;>"

# Identifier fields hold one value per row, so their columns are never merged:
# cBioPortal's PATIENT_ID / SAMPLE_ID and the names exports look for them under.
PATIENT_ID_CANDIDATES = ["subject_id", "patient_id", "participant_id", "case_id"]
SAMPLE_ID_CANDIDATES = ["sample_id", "run_id", "sampleid", "accession"]
_ID_FIELDS = {
    "PATIENT_ID",
    "SAMPLE_ID",
    *(name.upper() for name in (*PATIENT_ID_CANDIDATES, *SAMPLE_ID_CANDIDATES)),
}


def mapping_target(mapping: dict[str, Any]) -> str | None:
    """The schema field a mapping fills in an export, if any.

    An accepted mapping fills the curator's field (else the suggestion) and a
    pending one its suggestion. A rejected or unmapped column fills nothing,
    even if it still carries a ``curator_field`` from an earlier edit.
    """
    status = mapping.get("status")
    if status == "accepted":
        return mapping.get("curator_field") or mapping.get("matched_field") or None
    if status == "pending":
        return mapping.get("matched_field") or None
    return None


def _select_sources(
    mappings: list[dict[str, Any]],
    columns: Sequence[str],
    key: Callable[[str], str] | None = None,
) -> dict[str, tuple[str, str]]:
    """The highest-ranked column for each schema field: ``{field key: (column, field)}``.

    It is an identifier field's only column, and its field name is the one an
    export uses. A mapping a curator reviewed beats one the engine accepted on
    its own, which beats a pending suggestion; then higher confidence wins,
    then the column that comes first in the upload, so the choice never
    depends on the order mappings are stored in. ``key`` folds field names
    that must not repeat in an export (cBioPortal attribute ids).
    """
    position = {column: i for i, column in enumerate(columns)}
    best: dict[str, tuple[tuple[bool, bool, float, int], str, str]] = {}
    for m in mappings:
        raw, target = m.get("raw_column"), mapping_target(m)
        if raw not in position or not target:
            continue
        rank = (
            m["status"] == "accepted",
            bool(m.get("reviewed_at")),  # stamped by every curator decision
            float(m.get("confidence_score") or 0.0),
            -position[raw],
        )
        field_key = key(target) if key else target
        if field_key not in best or rank > best[field_key][0]:
            best[field_key] = (rank, raw, target)
    return {field_key: (raw, target) for field_key, (_rank, raw, target) in best.items()}


def _field_sources(
    mappings: list[dict[str, Any]],
    columns: Sequence[str],
    key: Callable[[str], str] | None = None,
) -> dict[str, tuple[str, list[str]]]:
    """The columns that fill each schema field: ``{field key: (field, columns)}``.

    The accepted columns mapped to a field fill it, in upload order, and
    exports merge their values (see :func:`harmonize_table`); in the lab's
    harmonized data every merged column is one a curator assigned to the field.
    A field without an accepted column takes its best unreviewed suggestion,
    and an identifier field only the column :func:`_select_sources` ranks first.
    """
    position = {column: i for i, column in enumerate(columns)}
    accepted: dict[str, set[str]] = {}
    for m in mappings:
        raw, target = m.get("raw_column"), mapping_target(m)
        if raw in position and target and m.get("status") == "accepted":
            accepted.setdefault(key(target) if key else target, set()).add(raw)
    fields: dict[str, tuple[str, list[str]]] = {}
    for field_key, (first, target) in _select_sources(mappings, columns, key).items():
        if _cbio_id(target) in _ID_FIELDS or field_key not in accepted:
            fields[field_key] = (target, [first])
        else:
            fields[field_key] = (target, sorted(accepted[field_key], key=position.__getitem__))
    return fields


def _join_values(values: Iterable[Any], separator: str = MULTI_VALUE_DELIMITER) -> str:
    """Distinct values, in order, joined by ``separator``."""
    return separator.join(dict.fromkeys(str(value) for value in values))


def _separator(separators: Mapping[str, str] | None, field: str) -> str:
    """The separator for ``field``'s values: its lab dictionary's, else ``<;>``."""
    return (separators or {}).get(field.lower(), MULTI_VALUE_DELIMITER)


def _has_value(value: Any) -> bool:
    return not pd.isna(value) and str(value).strip() != ""


# Harmonized CSV

ColumnAction = Literal["renamed", "matched", "merged", "kept", "dropped"]
MappingStatus = Literal["accepted", "pending", "rejected", "unmapped"]
DropReason = Literal["no_target", "duplicate_target", "name_conflict"]


@dataclass(frozen=True)
class ColumnPlan:
    """How one source column appears in the harmonized CSV."""

    source: str
    target: str | None  # export column name; None when the column is dropped
    action: ColumnAction  # merged: one of several columns combined into ``target``
    mapping_status: MappingStatus
    drop_reason: DropReason | None = None
    # For a dropped column, the source column that took its export name.
    conflicts_with: str | None = None


@dataclass(frozen=True)
class HarmonizedTable:
    """The harmonized CSV as text cells, plus the provenance of every change."""

    frame: pd.DataFrame  # exported cells (str), in export column order
    plan: list[ColumnPlan]  # one entry per source column, in source order
    rewritten: pd.DataFrame  # True where a cell was rewritten to its ontology term
    escaped: pd.DataFrame  # True where a cell was escaped against formula injection
    # The uploaded text each cell comes from: its column's cell, or for a merged
    # column its columns' values merged without ontology rewrites.
    original: pd.DataFrame

    def to_csv(self) -> str:
        safe_frame = self.frame.rename(
            columns=lambda col: _guard_formula_injection(str(col))
        )
        return safe_frame.to_csv(index=False)


def _text_view(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Text cells for a typed frame, as a plain CSV round-trip would write them.

    Fallback for callers that only have the type-inferred frame; the export
    endpoints pass the file's original text instead.
    """
    text = pd.read_csv(io.StringIO(raw_df.to_csv(index=False)), dtype=str, keep_default_na=False)
    text.columns = raw_df.columns
    text.index = raw_df.index
    return text


def harmonize_table(
    raw_text: pd.DataFrame,
    raw_df: pd.DataFrame,
    mappings: list[dict[str, Any]],
    value_rewrites: dict[str, dict[str, str]],
    separators: Mapping[str, str] | None = None,
) -> HarmonizedTable:
    """Build the harmonized table: rename raw columns to their accepted/curated
    mappings, merge the accepted columns of one field, drop unmapped columns,
    write curated fields the way the lab's harmonized files do, and escape
    formula-like strings.

    ``raw_text`` holds the upload's original cell text and ``raw_df`` the same
    file read with type inference. A field whose values were mapped to an
    ontology (a key of ``value_rewrites``), other than an identifier, is
    written as four columns (see :func:`_curated_columns`). Any other field is
    one column named after it whose cells keep the uploaded text, so numbers
    and missing-value markers are not reformatted (see :func:`_plain_column`).
    ``separators`` gives the separator of a field's merged values (field name
    in lower case; see :func:`_separator`).
    """
    fields = _field_sources(mappings, list(raw_df.columns))
    sources_of = {target: sources for target, sources in fields.values()}
    target_of = {raw: target for target, sources in fields.values() for raw in sources}
    curated = {f for f in sources_of if f in value_rewrites and _cbio_id(f) not in _ID_FIELDS}
    # The export column names each field takes, and the column that owns each.
    owner: dict[str, str] = {}
    for field, sources in sources_of.items():
        for name in _curated_names(field) if field in curated else (field,):
            owner.setdefault(name, sources[0])
    proposed = {
        m["raw_column"]: target
        for m in mappings
        if m["raw_column"] in raw_df.columns and (target := mapping_target(m))
    }
    status_by_raw = {m["raw_column"]: m["status"] for m in mappings}
    rejected_raw = {
        m["raw_column"]
        for m in mappings
        if m.get("status") == "rejected"
        and m.get("raw_column") in raw_df.columns
        and m.get("raw_column") not in owner
    }

    plan: list[ColumnPlan] = []
    columns: dict[str, pd.Series] = {}
    rewritten: dict[str, pd.Series] = {}
    escaped: dict[str, pd.Series] = {}
    original: dict[str, pd.Series] = {}
    # Preserve original column order for a stable, diff-friendly output.
    for raw in raw_df.columns:
        status = status_by_raw.get(raw, "unmapped")
        if status not in ("accepted", "pending", "rejected"):
            status = "unmapped"
        field: str | None
        if raw in target_of:
            field = target_of[raw]
            target = _curated_names(field)[1] if field in curated else field
            action: ColumnAction
            if len(sources_of[field]) > 1:
                action = "merged"
            else:
                action = "matched" if field == raw else "renamed"
        elif raw in rejected_raw:
            field, target, action = None, raw, "kept"
        else:
            if raw in proposed:
                reason: DropReason = "duplicate_target"
                winner = sources_of[proposed[raw]][0]
            elif status == "rejected":
                reason, winner = "name_conflict", owner.get(raw)
            else:
                reason, winner = "no_target", None
            plan.append(ColumnPlan(raw, None, "dropped", status, reason, winner))
            continue
        plan.append(ColumnPlan(raw, target, action, status))
        if target in columns:
            continue  # a merged field is built with its first source

        if field in curated:
            built = _curated_columns(
                raw_text, raw_df, field, sources_of[field], value_rewrites[field],
                _separator(separators, field),
            )
        else:
            # Rewrites belong to a field mapping: a kept (rejected) column is
            # exported as uploaded, even if terms for a field of the same name exist.
            lookup = value_rewrites.get(field) if field is not None else None
            sources = sources_of[field] if field is not None else [raw]
            separator = _separator(separators, field) if field is not None else MULTI_VALUE_DELIMITER
            built = {target: _plain_column(raw_text, raw_df, sources, lookup, separator)}
        for name, (text, hit, uploaded) in built.items():
            # Neutralize spreadsheet formula-injection in this human-facing CSV.
            # (The cBioPortal TSVs are machine-read by the importer, so they are
            # not escaped.)
            guarded = text.map(_guard_formula_injection)
            columns[name] = guarded
            rewritten[name] = hit
            escaped[name] = guarded != text
            original[name] = uploaded

    index = raw_text.index
    return HarmonizedTable(
        frame=pd.DataFrame(columns, index=index, dtype=object),
        plan=plan,
        rewritten=pd.DataFrame(rewritten, index=index, dtype=bool),
        escaped=pd.DataFrame(escaped, index=index, dtype=bool),
        original=pd.DataFrame(original, index=index, dtype=object),
    )


# A missing harmonized value, as the lab's harmonized files write it.
MISSING = "NA"


def _curated_names(field: str) -> tuple[str, str, str, str]:
    """A curated field's columns, as in the lab's harmonized files."""
    return (
        f"original_{field}_value",
        f"curated_{field}",
        f"curated_{field}_ontology_term_id",
        f"curated_{field}_source",
    )


Column = tuple[pd.Series, pd.Series, pd.Series]  # text, holds a term, uploaded text


def _filled(raw_text: pd.DataFrame, raw_df: pd.DataFrame, source: str) -> list[bool]:
    """Which rows of ``source`` hold a value (not blank, not a missing marker)."""
    return [typed and _has_value(text) for typed, text in zip(raw_df[source].notna(), raw_text[source])]


def _curated_columns(
    raw_text: pd.DataFrame,
    raw_df: pd.DataFrame,
    field: str,
    sources: list[str],
    lookup: Mapping[str, str],
    separator: str = MULTI_VALUE_DELIMITER,
) -> dict[str, Column]:
    """A curated field's four columns, built as in the lab's harmonized files
    (MetaHarmonizer_Test_Data, data/per_study/harmonized; reproduced there on
    17,664 merged cells). Per row, from the field's columns that hold a value,
    in upload order:

    - ``original_<f>_value``: their values joined by "<;>", repeats kept, in capitals;
    - ``curated_<f>``: each value's confirmed term, each term once, values
      without a confirmed term left out, joined by ``separator`` (the field's
      separator in the lab's data dictionary, "<;>" for most fields);
    - ``curated_<f>_ontology_term_id``: those terms' ids, in the same order;
    - ``curated_<f>_source``: the columns used, joined by ";".

    A row with no value, or no confirmed term, is written ``NA``. Only the
    curated column compares with the upload in the preview; the others
    describe it.
    """
    names = _curated_names(field)
    filled = [_filled(raw_text, raw_df, s) for s in sources]
    keys = [_term_keys(lookup, raw_df[s], raw_text[s]).tolist() for s in sources]
    texts = [raw_text[s].tolist() for s in sources]
    term_ids = getattr(lookup, "ids", {})
    originals, uploaded, curated, ids, used, hits = [], [], [], [], [], []
    for i in range(len(raw_text.index)):
        present = [k for k in range(len(sources)) if filled[k][i]]
        values = [texts[k][i] for k in present]
        terms: dict[str, str] = {}
        for k in present:
            key = keys[k][i]
            if key is not None:
                for term, term_id in _split_terms(lookup[key], term_ids.get(key)):
                    if terms.get(term, MISSING) == MISSING:
                        terms[term] = term_id
        originals.append(MULTI_VALUE_DELIMITER.join(values).upper() if values else MISSING)
        uploaded.append(separator.join(values) if values else MISSING)
        curated.append(separator.join(terms) if terms else MISSING)
        ids.append(separator.join(terms.values()) if terms else MISSING)
        used.append(";".join(sources[k] for k in present) if present else MISSING)
        hits.append(bool(terms))
    index = raw_text.index
    no_terms = pd.Series(False, index=index)

    def series(cells: list[str]) -> pd.Series:
        return pd.Series(cells, index=index, dtype=object)

    return {
        names[0]: (series(originals), no_terms, series(originals)),
        names[1]: (series(curated), pd.Series(hits, index=index, dtype=bool), series(uploaded)),
        names[2]: (series(ids), no_terms, series(ids)),
        names[3]: (series(used), no_terms, series(used)),
    }


def _split_terms(term: str, term_id: str | None) -> list[tuple[str, str]]:
    """A confirmed term and its id, split into single terms.

    In the lab's curation maps one value can have several terms ("ABDOMEN,
    PELVIS" is Abdomen and Pelvis), which a curator records joined by
    :data:`MULTI_VALUE_DELIMITER`; each id pairs with the term at its position.
    """
    names = [t.strip() for t in str(term).split(MULTI_VALUE_DELIMITER)]
    found = [t.strip() for t in str(term_id or "").split(MULTI_VALUE_DELIMITER)]
    return [
        (name, (found[n] if n < len(found) else "") or MISSING)
        for n, name in enumerate(names)
        if name
    ]


def _plain_column(
    raw_text: pd.DataFrame,
    raw_df: pd.DataFrame,
    sources: list[str],
    lookup: Mapping[str, str] | None,
    separator: str = MULTI_VALUE_DELIMITER,
) -> Column:
    """A field's one column: its text, where it holds a confirmed term, and
    the uploaded text it comes from.

    One source keeps its uploaded cells. Several are merged per row: the
    distinct values of the columns with one, in upload order, joined by
    ``separator`` (the field's separator in the lab's data dictionary, "<;>"
    for most fields). A row with no value in any of them keeps the
    first column's text (blank, or a marker such as ``NA``). ``lookup`` rewrites
    accepted raw values to their confirmed term (U5).
    """
    texts, outputs, hits = [], [], []
    for source in sources:
        text = raw_text[source]
        hit = pd.Series(False, index=text.index)
        output = text
        if lookup:
            terms = _terms(lookup, raw_df[source], text)
            hit = terms.notna()
            output = text.where(~hit, terms)
        texts.append(text)
        outputs.append(output)
        hits.append(hit)
    if len(sources) == 1:
        return outputs[0], hits[0], texts[0]

    filled = [_filled(raw_text, raw_df, s) for s in sources]
    text_cells = [t.tolist() for t in texts]
    output_cells = [o.tolist() for o in outputs]
    hit_cells = [h.tolist() for h in hits]
    merged, rewritten, uploaded = [], [], []
    for i in range(len(raw_text.index)):
        present = [k for k in range(len(sources)) if filled[k][i]]
        if not present:
            merged.append(text_cells[0][i])
            uploaded.append(text_cells[0][i])
            rewritten.append(False)
            continue
        merged.append(_join_values((output_cells[k][i] for k in present), separator))
        uploaded.append(_join_values((text_cells[k][i] for k in present), separator))
        rewritten.append(any(hit_cells[k][i] for k in present))
    index = raw_text.index
    return (
        pd.Series(merged, index=index, dtype=object),
        pd.Series(rewritten, index=index, dtype=bool),
        pd.Series(uploaded, index=index, dtype=object),
    )


async def _study_separators(db: AsyncSession, study_id: str) -> dict[str, str]:
    """The field separators of the target schema the study was mapped to
    (its schema version's), else of the default target schema."""
    study = await studies_repo.get_study(db, study_id) or {}
    version_id = study.get("schema_version_id")
    version = await schema_versions_repo.get_by_id(db, version_id) if version_id else None
    key = version.target_schema if version else schema_catalog.default_schema_key()
    return schema_catalog.field_separators(key)


async def build_harmonized_table(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    raw_text: pd.DataFrame | None = None,
) -> HarmonizedTable:
    """Load a study's mappings and confirmed rewrites, then build its table.

    The pandas work (seconds for a large upload) runs in a worker thread so the
    API's event loop keeps serving other requests."""
    mappings = await mappings_repo.get_mappings(db, study_id)
    value_rewrites = await _build_value_rewrites(db, study_id)
    separators = await _study_separators(db, study_id)
    if raw_text is None:
        raw_text = await anyio.to_thread.run_sync(_text_view, raw_df)
    return await anyio.to_thread.run_sync(
        harmonize_table, raw_text, raw_df, mappings, value_rewrites, separators
    )


async def export_harmonized_csv(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    raw_text: pd.DataFrame | None = None,
) -> str:
    """Return the harmonized CSV text (see :func:`harmonize_table`)."""
    table = await build_harmonized_table(db, study_id, raw_df, raw_text)
    return await anyio.to_thread.run_sync(table.to_csv)


class FieldRewrites(dict[str, str]):
    """One field's ``raw_value -> confirmed term`` lookup. ``reviewed`` holds
    the raw values whose term comes from a curator's decision, and ``ids``
    each term's ontology id."""

    def __init__(self) -> None:
        super().__init__()
        self.reviewed: set[str] = set()
        self.ids: dict[str, str] = {}


def _term_key(lookup: Mapping[str, str], typed: str, text: str) -> str | None:
    """The spelling under which a cell's confirmed term is recorded, if any.

    ``typed`` is the cell as the type-inferred frame spells it (``1.0``), which
    is how the pipeline keys an ontology row; ``text`` is the uploaded text
    (``1``), which is how a re-map after a schema edit keys it. A curator's
    decision wins over the engine's; otherwise the pipeline's spelling does.
    """
    keys = (typed,) if text == typed else (typed, text)
    reviewed = getattr(lookup, "reviewed", ())
    for key in sorted(keys, key=lambda k: k not in reviewed):
        if key in lookup:
            return key
    return None


def _term(lookup: Mapping[str, str], typed: str, text: str) -> str | None:
    """A cell's confirmed ontology term, if it has one (see :func:`_term_key`)."""
    key = _term_key(lookup, typed, text)
    return None if key is None else lookup[key]


def _term_keys(lookup: Mapping[str, str], values: pd.Series, text: pd.Series) -> pd.Series:
    """:func:`_term_key` for a column: each cell's key, ``None`` where it has none.

    ``values`` is the type-inferred column and ``text`` its uploaded text. A
    missing cell never has a term. Each distinct pair of spellings is looked
    up once, so a large upload costs a few lookups per value, not per cell.
    """
    typed_codes, typed_uniques = pd.factorize(values.astype(str), use_na_sentinel=False)
    text_codes, text_uniques = pd.factorize(text, use_na_sentinel=False)
    n = len(text_uniques)  # pair code = typed code * n + text code
    pairs, codes = np.unique(typed_codes.astype(np.int64) * n + text_codes, return_inverse=True)
    found = np.array(
        [_term_key(lookup, typed_uniques[p // n], text_uniques[p % n]) for p in pairs], dtype=object
    )[codes.ravel()]
    found[values.isna().to_numpy()] = None
    return pd.Series(found, index=text.index, dtype=object)


def _terms(lookup: Mapping[str, str], values: pd.Series, text: pd.Series) -> pd.Series:
    """Each cell's confirmed term, ``None`` where it has none (see :func:`_term_keys`)."""
    return _term_keys(lookup, values, text).map(lambda key: None if key is None else lookup[key])


def resolved_ontology_term_and_id(row: Mapping[str, Any]) -> tuple[str | None, str]:
    """Return ``(term, ontology_id)`` for an ontology mapping row consistently.

    - Prefers ``curator_term`` over ``ontology_term``.
    - Always honors ``curator_id`` when explicitly provided (even if
      ``curator_term`` was unchanged).
    - When a curator overrides ``curator_term`` to a different label without
      supplying ``curator_id``, does *not* silently carry forward the old term's
      now-mismatched ``ontology_id``.
    - Strips fake placeholder IDs such as ``NCIT:unknown``.
    """
    raw_cur = row.get("curator_term")
    raw_eng = row.get("ontology_term")
    cur_term = str(raw_cur).strip() if raw_cur is not None and str(raw_cur).strip() else None
    eng_term = str(raw_eng).strip() if raw_eng is not None and str(raw_eng).strip() else None
    term = cur_term or eng_term
    if not term:
        return None, ""

    cur_id = str(row.get("curator_id") or "").strip()
    eng_id = str(row.get("ontology_id") or "").strip()
    if cur_id:
        chosen = cur_id
    elif cur_term and eng_term and cur_term.lower() != eng_term.lower():
        chosen = ""
    elif cur_term and not eng_term:
        chosen = ""
    else:
        chosen = eng_id

    if chosen and chosen.split(":", 1)[-1].strip().lower() == "unknown":
        chosen = ""
    return term, chosen


async def _build_value_rewrites(
    db: AsyncSession, study_id: str
) -> dict[str, FieldRewrites]:
    """Each field whose values were mapped to an ontology, with its accepted
    ``raw_value -> term`` rewrites and their term ids. A field with ontology
    rows but no accepted term is present with an empty lookup."""
    rewrites: dict[str, FieldRewrites] = {}
    for o in await ontology_repo.get_ontology_mappings(db, study_id):
        lookup = rewrites.setdefault(o["field_name"], FieldRewrites())
        if o["status"] != "accepted":
            continue
        term, term_id = resolved_ontology_term_and_id(o)
        if not term:
            continue
        raw, reviewed = str(o["raw_value"]), bool(o.get("reviewed_at"))
        if raw in lookup.reviewed and not reviewed:
            continue  # a curator's term beats an engine row for the same value
        lookup[raw] = term
        lookup.ids[raw] = term_id
        if reviewed:
            lookup.reviewed.add(raw)
    return rewrites


# cBioPortal Format

_HIGH_PRIORITY_ATTRS: set[str] = {
    "PATIENT_ID", "SAMPLE_ID", "CANCER_TYPE", "CANCER_TYPE_DETAILED",
    "GENDER", "SEX", "AGE", "OS_STATUS", "OS_MONTHS", "TUMOR_SITE",
}


def _infer_dtype(series: pd.Series) -> str:
    """Infer a cBioPortal data type (NUMBER / BOOLEAN / STRING) for a column."""
    non_null = series.dropna()
    # TRUE/FALSE columns are read as booleans, which also pass as numbers.
    if len(non_null) and pd.api.types.infer_dtype(non_null, skipna=True) == "boolean":
        return "BOOLEAN"
    try:
        pd.to_numeric(non_null)
        return "NUMBER"
    except (ValueError, TypeError):
        pass
    try:
        unique_vals = set(non_null.astype(str).str.lower().unique())
    except (AttributeError, TypeError):
        unique_vals = set()
    if unique_vals and unique_vals <= {"true", "false", "yes", "no", "0", "1"}:
        return "BOOLEAN"
    return "STRING"


def _cbio_id(field: str) -> str:
    """cBioPortal attribute id for a schema field: ``body site`` → ``BODY_SITE``,
    and the lab vocabulary's camelCase ``patientId`` → ``PATIENT_ID``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field).upper().replace(" ", "_")


def _clinical_column_specs(
    mappings: list[dict[str, Any]],
    raw_df: pd.DataFrame,
    separators: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build cBioPortal column specs, in upload order, for the columns chosen to
    fill a schema field — the same choice as the Harmonized CSV.

    ``sources`` lists every column merged into an attribute (``raw`` is the
    first), and ``separator`` joins their values (see :func:`_separator`).
    Excludes PATIENT_ID / SAMPLE_ID (injected per-file by the caller)
    and checklist-banned columns, which can't fill an attribute.
    """
    allowed = [
        m
        for m in mappings
        if not (target := mapping_target(m))
        or not _is_banned(_cbio_id(target), str(m.get("raw_column", "")))
    ]
    fields = _field_sources(allowed, list(raw_df.columns), key=_cbio_id)
    position = {column: i for i, column in enumerate(raw_df.columns)}
    cols: list[dict[str, Any]] = []
    for target_id, (target, sources) in sorted(
        fields.items(), key=lambda field: position[field[1][1][0]]
    ):
        if target_id in {"PATIENT_ID", "SAMPLE_ID"}:
            continue
        # Merged columns of different types are text; the writer also falls
        # back to STRING when merged cells aren't numbers or yes/no values.
        dtypes = {_infer_dtype(raw_df[source]) for source in sources}
        cols.append(
            {
                "raw": sources[0],
                "sources": sources,
                "separator": _separator(separators, target),
                "target": target_id,
                "display": target.replace("_", " ").title(),
                "description": target.replace("_", " ").capitalize(),
                "dtype": "STRING" if target_id in _STRING_ATTRS or len(dtypes) > 1 else dtypes.pop(),
                "priority": 10 if target_id in _HIGH_PRIORITY_ATTRS else 1,
            }
        )
    return cols


def _id_spec(
    target_id: str, raw_src: str, display: str, description: str
) -> dict[str, Any]:
    return {
        "raw": raw_src,
        "target": target_id,
        "display": display,
        "description": description,
        "dtype": "STRING",
        "priority": 10,
    }


def _id_raw_source(
    mappings: list[dict[str, Any]],
    raw_df: pd.DataFrame,
    target_id: str,
    fallback_candidates: list[str],
) -> str:
    """The column feeding an ID attribute: the column chosen for that field
    (the same choice as every export), else a name/uniqueness heuristic."""
    winner = _select_sources(mappings, list(raw_df.columns), key=_cbio_id).get(target_id)
    return winner[0] if winner else _find_id_column(raw_df, fallback_candidates)


def _write_clinical_tsv(
    cols: list[dict[str, Any]],
    raw_df: pd.DataFrame,
    value_rewrites: dict[str, dict[str, str]] | None = None,
    raw_text: pd.DataFrame | None = None,
) -> str:
    """Write a cBioPortal 5-row-header clinical TSV for the given column specs.

    ``value_rewrites`` maps a target attribute id (e.g. ``SEX``) to a
    ``raw_value -> confirmed term`` lookup so the exported cells carry the
    curator-resolved values (U5), not the raw ones.

    ``raw_text`` is the upload's original cell text (indexed like the full
    file), so a cell that isn't rewritten keeps its uploaded text: sample
    ``0012`` stays ``0012``, as in the Harmonized CSV. Missing values are
    written empty. A spec with several ``sources`` gets their distinct values,
    in order, joined by its ``separator`` (default :data:`MULTI_VALUE_DELIMITER`).
    """
    rewrites = value_rewrites or {}
    targets = {c["target"] for c in cols}
    survival_status_with_months = {
        c["target"]
        for c in cols
        if c["target"].endswith("_STATUS") and f"{c['target'][:-7]}_MONTHS" in targets
    }
    text_df = (raw_text if raw_text is not None else _text_view(raw_df)).loc[raw_df.index]
    sources_of = [c.get("sources") or [c["raw"]] for c in cols]
    sources = {src for srcs in sources_of for src in srcs if src in raw_df.columns}
    typed_cells = {src: raw_df[src].tolist() for src in sources}
    text_cells = {src: text_df[src].tolist() for src in sources}

    def cell_text(src: str, i: int) -> str:
        value = typed_cells[src][i] if src in sources else None
        return "" if value is None or pd.isna(value) else str(text_cells[src][i])

    rows: list[list[str]] = []
    for i in range(len(raw_df)):
        out_row: list[str] = []
        for c, srcs in zip(cols, sources_of):
            target_id = c["target"]
            if target_id in ("PATIENT_ID", "SAMPLE_ID"):
                out_row.append(_sanitize_id(cell_text(srcs[0], i)))
                continue
            lookup = rewrites.get(target_id)
            parts: list[str] = []
            for src in srcs:
                text = cell_text(src, i)
                if not text:
                    continue
                if target_id in survival_status_with_months:
                    parts.append(_normalize_survival(text))
                    continue
                # Apply the curator-confirmed value rewrite (U5).
                term = _term(lookup, str(typed_cells[src][i]), text) if lookup else None
                parts.append(term if term is not None else text)
            out_row.append(
                _tsv_cell(_join_values(parts, c.get("separator", MULTI_VALUE_DELIMITER))) if parts else ""
            )
        rows.append(out_row)

    # cBioPortal accepts only TRUE / FALSE in a BOOLEAN attribute: write yes/no
    # and true/false that way, and declare a column holding anything else (for
    # example, after a value rewrite) as STRING. Likewise a NUMBER column whose
    # values were rewritten to terms.
    dtypes = [c["dtype"] for c in cols]
    for j, dtype in enumerate(dtypes):
        if dtype == "NUMBER":
            if not all(_is_number(r[j]) for r in rows if r[j].strip()):
                dtypes[j] = "STRING"
            continue
        if dtype != "BOOLEAN":
            continue
        values = {r[j].strip().lower() for r in rows if r[j].strip()}
        if values.issubset(_BOOLEAN_TEXT):
            for r in rows:
                if r[j].strip():
                    r[j] = _BOOLEAN_TEXT[r[j].strip().lower()]
        else:
            dtypes[j] = "STRING"

    # Plain tab-separated lines: cBioPortal reads quotation marks as part of a
    # value, so cells are never quoted (_tsv_cell keeps them on one line).
    # Per spec, only the FIRST field of each metadata row carries the '#'.
    header_rows = [
        [c["display"] for c in cols],
        [c["description"] for c in cols],
        dtypes,
        [str(c["priority"]) for c in cols],
    ]
    lines = ["#" + "\t".join(row) for row in header_rows]
    lines.append("\t".join(c["target"] for c in cols))  # attribute IDs (no '#')
    lines.extend("\t".join(row) for row in rows)
    return "".join(line + "\n" for line in lines)


_TSV_BREAKS = re.compile(r"[\t\r\n]+")


def _is_number(text: str) -> bool:
    """Whether validateData.py reads ``text`` as a NUMBER value."""
    try:
        float(text)
    except ValueError:
        return False
    return True


def _tsv_cell(text: str) -> str:
    """A clinical-file value on one line: tabs and line breaks become a space,
    curly quotes straight ones (checklist: no smart quotes)."""
    return _strip_smart_quotes(_TSV_BREAKS.sub(" ", text))


def _rewrites_by_target(
    field_rewrites: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Re-key field-name rewrites to cBioPortal target ids (UPPER_CASE)."""
    return {_cbio_id(field): lookup for field, lookup in field_rewrites.items()}


async def export_cbioportal(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    raw_text: pd.DataFrame | None = None,
) -> str:
    """
    Produce a single cBioPortal-format clinical data file (all attributes in
    one sample-level file), per the official spec:
    https://docs.cbioportal.org/file-formats/#clinical-data

    Header rows: display names, descriptions, data types, priority, then the
    UPPER_CASE attribute IDs. PATIENT_ID and SAMPLE_ID are always present.
    Curator-confirmed value rewrites (U5) are applied to the cells; other cells
    keep the uploaded text (``raw_text``) when given.
    """
    mappings = await mappings_repo.get_mappings(db, study_id)
    separators = await _study_separators(db, study_id)
    rewrites = _rewrites_by_target(await _build_value_rewrites(db, study_id))
    return await anyio.to_thread.run_sync(
        _clinical_tsv, mappings, separators, rewrites, raw_df, raw_text
    )


def _clinical_tsv(
    mappings: list[dict[str, Any]],
    separators: Mapping[str, str],
    rewrites: dict[str, dict[str, str]],
    raw_df: pd.DataFrame,
    raw_text: pd.DataFrame | None,
) -> str:
    """The file :func:`export_cbioportal` returns, built from loaded data (in a
    worker thread: it visits every cell)."""
    specs = _clinical_column_specs(mappings, raw_df, separators)

    patient_src = _id_raw_source(
        mappings, raw_df, "PATIENT_ID",
        PATIENT_ID_CANDIDATES,
    )
    sample_src = _id_raw_source(
        mappings, raw_df, "SAMPLE_ID",
        SAMPLE_ID_CANDIDATES,
    )

    if not specs and raw_df.columns.empty:
        return "# No mappings available for export\n"

    cols = [
        _id_spec("PATIENT_ID", patient_src, "Patient Identifier", "Unique patient identifier"),
        _id_spec("SAMPLE_ID", sample_src, "Sample Identifier", "Unique sample identifier"),
        *specs,
    ]
    return _write_clinical_tsv(cols, raw_df, rewrites, raw_text)


# cBioPortal study folder (validateData.py-ready)

def _meta_study(cancer_study_identifier: str, name: str, description: str) -> str:
    # No ``add_global_case_list`` — the checklist says not to use it; we ship an
    # explicit case_lists/cases_all.txt instead (and the two would collide).
    return (
        f"type_of_cancer: mixed\n"
        f"cancer_study_identifier: {cancer_study_identifier}\n"
        f"name: {name}\n"
        f"description: {description}\n"
    )


def _meta_clinical(cancer_study_identifier: str, datatype: str, data_filename: str) -> str:
    return (
        f"cancer_study_identifier: {cancer_study_identifier}\n"
        f"genetic_alteration_type: CLINICAL\n"
        f"datatype: {datatype}\n"
        f"data_filename: {data_filename}\n"
    )


def _case_list_all(cancer_study_identifier: str, sample_ids: list[str]) -> str:
    """The ``cases_all.txt`` case list (every sample in the study).

    cBioPortal expects a tab-separated list of sample IDs under
    ``case_lists/cases_all.txt`` with the ``<study>_all`` stable id.
    """
    ids = "\t".join(sample_ids)
    return (
        f"cancer_study_identifier: {cancer_study_identifier}\n"
        f"stable_id: {cancer_study_identifier}_all\n"
        f"case_list_category: all_cases_in_study\n"
        f"case_list_name: All samples\n"
        f"case_list_description: All samples ({len(sample_ids)} samples)\n"
        f"case_list_ids: {ids}\n"
    )


# Permissive OSS license shipped in the study folder (checklist: "make sure the
# LICENSE is added to the study folder"). The harmonized clinical data is the
# curators' to license; we ship a CC0 public-domain dedication as a safe default
# for public datahub studies. Curators can replace it.
_LICENSE_TEXT = (
    "CC0 1.0 Universal (CC0 1.0) Public Domain Dedication\n"
    "\n"
    "This clinical study folder was harmonized with MetaHarmonizer. The data\n"
    "curators are the source of, and hold any rights to, the underlying data.\n"
    "To the extent possible under law, the curators have waived all copyright\n"
    "and related or neighboring rights to this dataset. Replace this file with\n"
    "the license that applies to your data before distribution.\n"
    "\n"
    "See https://creativecommons.org/publicdomain/zero/1.0/ for the full text.\n"
)


def _id_values(raw_df: pd.DataFrame, raw_text: pd.DataFrame, column: str) -> list[str]:
    """A column's cells as cBioPortal IDs, from the uploaded text ("" if missing)."""
    if column not in raw_df.columns:
        return []
    return [
        "" if pd.isna(value) else _sanitize_id(text)
        for value, text in zip(raw_df[column], raw_text[column])
    ]


def _sample_ids_for_case_list(raw_ids: list[str]) -> list[str]:
    """Non-empty sample IDs, de-duplicated in first-seen order."""
    return list(dict.fromkeys(sid for sid in raw_ids if sid))


async def export_cbioportal_study(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    cancer_study_identifier: str | None = None,
    raw_text: pd.DataFrame | None = None,
) -> bytes:
    """
    Produce a cBioPortal study folder as a zip, ready for ``validateData.py``:

        meta_study.txt
        meta_clinical_patient.txt
        data_clinical_patient.txt
        meta_clinical_sample.txt
        data_clinical_sample.txt
        case_lists/cases_all.txt
        LICENSE

    The clinical attributes are split per the curation checklist ("the clinical
    file should be split to patient and sample level attribute files"):
    patient-level attributes (sex, survival, age, ancestry, ...) go to the
    patient file with one row per unique patient; everything else goes to the
    sample file with one row per sample. PATIENT_ID appears in both so samples
    link to patients.
    """
    study = await studies_repo.get_study(db, study_id) or {}
    mappings = await mappings_repo.get_mappings(db, study_id)
    separators = await _study_separators(db, study_id)
    rewrites = _rewrites_by_target(await _build_value_rewrites(db, study_id))
    return await anyio.to_thread.run_sync(
        _study_folder_zip,
        study_id,
        study,
        mappings,
        separators,
        rewrites,
        raw_df,
        cancer_study_identifier,
        raw_text,
    )


def _study_folder_zip(
    study_id: str,
    study: dict[str, Any],
    mappings: list[dict[str, Any]],
    separators: Mapping[str, str],
    rewrites: dict[str, dict[str, str]],
    raw_df: pd.DataFrame,
    cancer_study_identifier: str | None,
    raw_text: pd.DataFrame | None,
) -> bytes:
    """The zip :func:`export_cbioportal_study` returns, built from loaded data
    (in a worker thread: it visits every cell, then compresses the files)."""
    identifier = cancer_study_identifier or _sanitize_id(
        study.get("name") or study_id
    ).lower()
    name = study.get("name") or study_id
    description = study.get("description") or f"Harmonized clinical data for {name}."

    specs = _clinical_column_specs(mappings, raw_df, separators)

    patient_src = _id_raw_source(
        mappings, raw_df, "PATIENT_ID",
        PATIENT_ID_CANDIDATES,
    )
    sample_src = _id_raw_source(
        mappings, raw_df, "SAMPLE_ID",
        SAMPLE_ID_CANDIDATES,
    )

    patient_id_spec = _id_spec(
        "PATIENT_ID", patient_src, "Patient Identifier", "Unique patient identifier"
    )
    sample_id_spec = _id_spec(
        "SAMPLE_ID", sample_src, "Sample Identifier", "Unique sample identifier"
    )

    patient_attr_specs = [s for s in specs if _is_patient_level(s["target"])]
    sample_attr_specs = [s for s in specs if not _is_patient_level(s["target"])]

    # Patient file: one row per unique patient (cBioPortal requires unique
    # PATIENT_ID rows), by the ID as exported. Sample file: one row per sample,
    # PATIENT_ID links back.
    patient_cols = [patient_id_spec, *patient_attr_specs]
    sample_cols = [patient_id_spec, sample_id_spec, *sample_attr_specs]

    text_df = raw_text if raw_text is not None else _text_view(raw_df)
    patient_ids = _id_values(raw_df, text_df, patient_src)
    patient_df = (
        raw_df[~pd.Series(patient_ids, index=raw_df.index).duplicated().to_numpy()]
        if patient_ids
        else raw_df
    )

    data_clinical_patient = _write_clinical_tsv(patient_cols, patient_df, rewrites, text_df)
    data_clinical_sample = _write_clinical_tsv(sample_cols, raw_df, rewrites, text_df)
    sample_ids = _sample_ids_for_case_list(_id_values(raw_df, text_df, sample_src))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("meta_study.txt", _meta_study(identifier, name, description))
        zf.writestr(
            "meta_clinical_patient.txt",
            _meta_clinical(identifier, "PATIENT_ATTRIBUTES", "data_clinical_patient.txt"),
        )
        zf.writestr("data_clinical_patient.txt", data_clinical_patient)
        zf.writestr(
            "meta_clinical_sample.txt",
            _meta_clinical(identifier, "SAMPLE_ATTRIBUTES", "data_clinical_sample.txt"),
        )
        zf.writestr("data_clinical_sample.txt", data_clinical_sample)
        if sample_ids:
            zf.writestr("case_lists/cases_all.txt", _case_list_all(identifier, sample_ids))
        zf.writestr("LICENSE", _LICENSE_TEXT)
    return buf.getvalue()


# Labeled dataset export (G9 — curator-confirmed mappings for retraining)

LABELED_FIELDNAMES = [
    "record_type",
    "raw_column",
    "raw_sample_values",
    "accepted_target",
    "ontology_id",
    "confidence",
    "stage",
    "method",
    "decision_source",
    "schema_version",
    "ontology_version",
]


def _distinct_sample_values(raw_df: pd.DataFrame, column: str, limit: int = 5) -> str:
    """Up to ``limit`` distinct non-null values from a raw column, ';'-joined."""
    if column not in raw_df.columns:
        return ""
    seen: list[str] = []
    for v in raw_df[column]:
        if pd.isna(v):
            continue
        s = str(v).strip()
        if s and s not in seen:
            seen.append(s)
        if len(seen) >= limit:
            break
    return ";".join(seen)


def _infer_decision_source(row: Mapping[str, Any]) -> str:
    """Return explicit provenance for a decided row.

    Prefers the persisted ``decision_source`` column
    (``human`` | ``personal_rule`` | ``shared_rule`` | ``engine_auto``); falls
    back cleanly for pre-migration rows using ``reviewed_at``.
    """
    explicit = row.get("decision_source")
    if explicit:
        return str(explicit)
    if row.get("reviewed_at"):
        return "human"
    return "engine_auto"


async def _resolve_ontology_version(
    db: AsyncSession | None, study: Mapping[str, Any]
) -> str:
    """Resolve the human-readable + SHA ontology snapshot pin for a study."""
    snap_id = study.get("ontology_snapshot_id")
    if not snap_id or db is None:
        return ""
    snap = await ontology_snapshots_repo.get_by_id(db, int(snap_id))
    if snap is None:
        return str(snap_id)
    if snap.source and snap.source not in snap.label:
        return f"{snap.label} (sha256:{snap.source})"
    return snap.label


async def _resolve_schema_pin(
    db: AsyncSession | None, study: Mapping[str, Any]
) -> tuple[str, str]:
    """Return ``(target_schema, schema_version_label)`` for provenance exports."""
    version_id = study.get("schema_version_id")
    if not version_id or db is None:
        return (
            schema_catalog.default_schema_key(),
            "" if version_id is None else str(version_id),
        )
    ver = await schema_versions_repo.get_by_id(db, int(version_id))
    if ver is None:
        return schema_catalog.default_schema_key(), str(version_id)
    return ver.target_schema, f"{ver.target_schema}:{ver.label}"


async def _labeled_rows(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    *,
    human_only: bool = False,
) -> list[dict[str, Any]]:
    """Accepted mappings as labeled training rows (G9) with explicit provenance.

    Two record types in one dataset:
    - ``schema_mapping``: an accepted raw column -> target field, with a few
      distinct sample values as the input signal.
    - ``ontology_mapping``: an accepted value -> ontology term/id (preferring
      curator-overridden ``curator_id`` over engine ``ontology_id``).

    Every emitted row records ``decision_source`` (``human``, ``personal_rule``,
    ``shared_rule``, or ``engine_auto``) and populates ``ontology_version`` from
    the study's ``OntologySnapshot``. Pass ``human_only=True`` to restrict the
    export strictly to human-confirmed decisions.
    """
    study = await studies_repo.get_study(db, study_id) or {}
    schema_version = study.get("schema_version_id")
    schema_version = "" if schema_version is None else str(schema_version)
    ontology_version = await _resolve_ontology_version(db, study)

    rows: list[dict[str, Any]] = []

    mappings = await mappings_repo.get_mappings(db, study_id)
    # A column with few distinct values is scanned to its end: off the event loop.
    samples = await anyio.to_thread.run_sync(
        lambda: {
            m["raw_column"]: _distinct_sample_values(raw_df, m["raw_column"])
            for m in mappings
            if m["status"] == "accepted"
        }
    )
    for m in mappings:
        if m["status"] != "accepted":
            continue
        source = _infer_decision_source(m)
        if human_only and source != "human":
            continue
        target = m.get("curator_field") or m.get("matched_field")
        if not target:
            continue
        rows.append(
            {
                "record_type": "schema_mapping",
                "raw_column": m["raw_column"],
                "raw_sample_values": samples[m["raw_column"]],
                "accepted_target": target,
                "ontology_id": "",
                "confidence": m.get("confidence_score") if m.get("confidence_score") is not None else "",
                "stage": m.get("stage") or "",
                "method": m.get("method") or "",
                "decision_source": source,
                "schema_version": schema_version,
                "ontology_version": ontology_version,
            }
        )

    for o in await ontology_repo.get_ontology_mappings(db, study_id):
        if o["status"] != "accepted":
            continue
        source = _infer_decision_source(o)
        if human_only and source != "human":
            continue
        term, resolved_id = resolved_ontology_term_and_id(o)
        if not term:
            continue
        rows.append(
            {
                "record_type": "ontology_mapping",
                "raw_column": o["field_name"],
                "raw_sample_values": str(o["raw_value"]),
                "accepted_target": term,
                "ontology_id": resolved_id,
                "confidence": o.get("confidence_score") if o.get("confidence_score") is not None else "",
                "stage": "",
                "method": "",
                "decision_source": source,
                "schema_version": schema_version,
                "ontology_version": ontology_version,
            }
        )

    return rows


async def export_labeled_dataset(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    fmt: str = "csv",
    *,
    human_only: bool = False,
) -> str:
    """Accepted mappings as a labeled dataset (G9), CSV or JSONL.

    Row shape: ``(record_type, raw_column, raw_sample_values, accepted_target,
    ontology_id, confidence, stage, method, decision_source, schema_version,
    ontology_version)``. Pass ``human_only=True`` to emit only human-confirmed
    decisions.
    """
    rows = await _labeled_rows(db, study_id, raw_df, human_only=human_only)

    if fmt == "jsonl":
        return "\n".join(json.dumps(r, default=str) for r in rows) + ("\n" if rows else "")

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=LABELED_FIELDNAMES, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: _guard_formula_injection(v) for k, v in r.items()})
    return buf.getvalue()


# Global labeled dataset (G9/U16 — corpus of every confirmed mapping)

GLOBAL_LABELED_FIELDNAMES = ["study_id", *LABELED_FIELDNAMES]


async def _load_study_raw_df(study: dict[str, Any]) -> pd.DataFrame:
    """Best-effort load of a study's uploaded file; empty frame if it's gone
    (sample-value context is then omitted, but the confirmed labels still ship)."""
    from app.core.storage import get_storage

    key = study.get("file_path")
    storage = get_storage()
    if not key or not storage.exists(key):
        return pd.DataFrame()
    sep = "\t" if Path(key).suffix.lower() in (".tsv", ".txt") else ","

    def read() -> pd.DataFrame:
        with storage.local(key) as local_csv:
            return pd.read_csv(local_csv, sep=sep, low_memory=False)

    try:
        return await anyio.to_thread.run_sync(read)
    except Exception:  # noqa: BLE001 — a broken file must not abort the corpus
        return pd.DataFrame()


async def export_all_labeled(
    db: AsyncSession, fmt: str = "csv", *, human_only: bool = False
) -> str:
    """Every registered study's accepted mappings as one labeled dataset (G9/U16).

    Excludes ephemeral anonymous guest studies so unauthenticated visitors
    cannot pollute shared training corpora. Same row shape as the per-study
    export, prefixed with ``study_id``. Per-study failures are skipped so one
    bad study can't abort the corpus."""
    studies = await studies_repo.list_studies(
        db, owner_id=None, exclude_anonymous=True
    )
    all_rows: list[dict[str, Any]] = []
    for study in studies:
        sid = study.get("id")
        if not sid:
            continue
        try:
            raw_df = await _load_study_raw_df(study)
            rows = await _labeled_rows(db, sid, raw_df, human_only=human_only)
        except Exception:  # noqa: BLE001
            continue
        for r in rows:
            all_rows.append({"study_id": sid, **r})

    if fmt == "jsonl":
        return "\n".join(json.dumps(r, default=str) for r in all_rows) + (
            "\n" if all_rows else ""
        )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=GLOBAL_LABELED_FIELDNAMES, lineterminator="\n")
    writer.writeheader()
    for r in all_rows:
        writer.writerow({k: _guard_formula_injection(v) for k, v in r.items()})
    return buf.getvalue()


# SSSOM (Simple Standard for Sharing Ontological Mappings) TSV export

SSSOM_MAPPING_PROVIDER_URI = "https://w3id.org/metaharmonizer/app"

SSSOM_COLUMNS = [
    "subject_id",
    "subject_label",
    "predicate_id",
    "object_id",
    "object_label",
    "mapping_justification",
    "confidence",
    "author_id",
    "reviewer_id",
    "object_source_version",
    "mapping_provider",
    "comment",
]

_DEFAULT_SSSOM_CURIE_MAP: dict[str, str] = {
    "NCIT": "http://purl.obolibrary.org/obo/NCIT_",
    "UBERON": "http://purl.obolibrary.org/obo/UBERON_",
    "MONDO": "http://purl.obolibrary.org/obo/MONDO_",
    "EFO": "http://www.ebi.ac.uk/efo/EFO_",
    "OHMI": "http://purl.obolibrary.org/obo/OHMI_",
    "HANCESTRO": "http://purl.obolibrary.org/obo/HANCESTRO_",
    "CLO": "http://purl.obolibrary.org/obo/CLO_",
    "OBI": "http://purl.obolibrary.org/obo/OBI_",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "semapv": "https://w3id.org/semapv/vocab/",
    "mh_source": "https://w3id.org/metaharmonizer/source/",
    "mh_schema": "https://w3id.org/metaharmonizer/schema/",
    "mh_value": "https://w3id.org/metaharmonizer/value/",
    "mh_actor": "https://w3id.org/metaharmonizer/actor/",
}


def _sssom_clean(value: Any) -> str:
    """Strip tabs and newlines so TSV cells and YAML lines stay valid."""
    if value is None:
        return ""
    return re.sub(r"[\t\r\n]+", " ", str(value)).strip()


def _sssom_slug(value: str) -> str:
    return quote(str(value).strip(), safe="._-~")


def _sssom_yaml_scalar(value: Any) -> str:
    """Emit a safe YAML scalar (quoted via JSON when special YAML chars appear)."""
    cleaned = _sssom_clean(value)
    if not cleaned or any(ch in cleaned for ch in (":", "#", '"', "'", "[", "]", "{", "}", "&", "*", "!", "|", ">", "%", "@", "`")):
        return json.dumps(cleaned, ensure_ascii=False)
    return cleaned


_CURIE_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
_CURIE_LOCAL_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _normalize_curie(raw_id: str | None) -> str | None:
    if not raw_id:
        return None
    text = str(raw_id).strip()
    if not text or any(ch in text for ch in ("\r", "\n", "\t")):
        return None
    if ":" in text:
        prefix, local = text.split(":", 1)
        if (
            _CURIE_PREFIX_RE.fullmatch(prefix)
            and _CURIE_LOCAL_RE.fullmatch(local)
            and local.lower() != "unknown"
        ):
            return f"{prefix}:{local}"
        return None
    if "_" in text:
        prefix, local = text.split("_", 1)
        if (
            prefix.isalpha()
            and _CURIE_PREFIX_RE.fullmatch(prefix)
            and _CURIE_LOCAL_RE.fullmatch(local)
            and local.lower() != "unknown"
        ):
            return f"{prefix}:{local}"
    return None


def _sssom_schema_justification(source: str, stage: str, method: str) -> str:
    if source in ("human", "personal_rule", "shared_rule"):
        return "semapv:ManualMappingCuration"
    st = (stage or "").lower()
    meth = (method or "").lower()
    if st == "stage1" or any(
        tok in meth for tok in ("exact", "alias", "fuzzy", "dict", "lexical")
    ):
        return "semapv:LexicalMatching"
    return "semapv:SemanticSimilarityThresholdMatching"


def _sssom_ontology_justification(source: str, confidence: float | None) -> str:
    if source in ("human", "personal_rule", "shared_rule"):
        return "semapv:ManualMappingCuration"
    if confidence is not None and float(confidence) >= 0.999:
        return "semapv:LexicalMatching"
    return "semapv:SemanticSimilarityThresholdMatching"


def _sssom_actors(row: Mapping[str, Any], source: str) -> tuple[str, str]:
    """Return SSSOM 1.0 ``(author_id, reviewer_id)`` CURIEs.

    Distinguishes who produced the mapping (engine vs. curator/rule) from the
    human reviewer who confirmed or overrode it. Only human decisions name a
    reviewer: the recorded user (``reviewed_by_id``), else ``mh_actor:curator``
    when none was recorded. Rule- and engine-applied rows have no reviewer.
    """
    reviewed_by = row.get("reviewed_by_id")
    reviewer_curie = (
        f"mh_actor:user_{_sssom_slug(str(reviewed_by))}"
        if reviewed_by is not None and str(reviewed_by).strip()
        else "mh_actor:curator"
    )
    if source == "human":
        return (reviewer_curie, reviewer_curie)
    if source in ("personal_rule", "shared_rule"):
        return (f"mh_actor:{_sssom_slug(source)}", "")
    return ("mh_actor:metaharmonizer_engine", "")


def build_sssom_tsv(
    *,
    study_id: str,
    study_name: str,
    mappings: Sequence[Mapping[str, Any]],
    ontology_mappings: Sequence[Mapping[str, Any]],
    target_schema: str = "",
    schema_version: str = "",
    ontology_version: str = "",
    tool_version: str = "0.1.0",
    mapping_date: str | None = None,
    include_pending: bool = False,
    human_only: bool = False,
) -> str:
    """Build a spec-compliant SSSOM 1.0 TSV with embedded YAML front-matter.

    Pure builder so both the API endpoint and offline evaluation benchmarks can
    generate and validate SSSOM exports identically.
    """
    allowed_statuses = {"accepted", "pending"} if include_pending else {"accepted"}
    exact_match_from = auto_accept_threshold()
    safe_study = _sssom_slug(study_id)
    schema_key = (target_schema or "default").strip().lower()
    schema_ver_clean = _sssom_clean(schema_version) or f"{schema_key}:default"
    onto_ver_clean = _sssom_clean(ontology_version) or _sssom_clean(tool_version)

    rows: list[dict[str, str]] = []
    extra_prefixes: set[str] = set()

    for m in mappings:
        status = m.get("status") or ""
        if status not in allowed_statuses:
            continue
        source = _infer_decision_source(m)
        if human_only and source != "human":
            continue
        target = m.get("curator_field") or m.get("matched_field")
        raw_col = m.get("raw_column")
        if not target or not raw_col:
            continue
        conf = m.get("confidence_score")
        conf_str = "" if conf is None else f"{float(conf):.4f}"
        predicate = (
            "skos:exactMatch"
            if status == "accepted" or (conf is not None and float(conf) >= exact_match_from)
            else "skos:closeMatch"
        )
        justification = _sssom_schema_justification(
            source, str(m.get("stage") or ""), str(m.get("method") or "")
        )
        author_id, reviewer_id = _sssom_actors(m, source)
        comment_parts = [
            "kind=schema",
            f"status={status}",
            f"decision_source={source}",
        ]
        if m.get("stage"):
            comment_parts.append(f"stage={_sssom_clean(m['stage'])}")
        if m.get("method"):
            comment_parts.append(f"method={_sssom_clean(m['method'])}")
        if m.get("curator_note"):
            comment_parts.append(f"note={_sssom_clean(m['curator_note'])}")

        rows.append(
            {
                "subject_id": f"mh_source:{safe_study}/{_sssom_slug(str(raw_col))}",
                "subject_label": _sssom_clean(raw_col),
                "predicate_id": predicate,
                "object_id": f"mh_schema:{_sssom_slug(schema_key)}/{_sssom_slug(str(target))}",
                "object_label": _sssom_clean(target),
                "mapping_justification": justification,
                "confidence": conf_str,
                "author_id": author_id,
                "reviewer_id": reviewer_id,
                "object_source_version": schema_ver_clean,
                "mapping_provider": SSSOM_MAPPING_PROVIDER_URI,
                "comment": "; ".join(comment_parts),
            }
        )

    for o in ontology_mappings:
        status = o.get("status") or ""
        if status not in allowed_statuses:
            continue
        source = _infer_decision_source(o)
        if human_only and source != "human":
            continue
        term, resolved_id = resolved_ontology_term_and_id(o)
        field_name = o.get("field_name")
        raw_val = o.get("raw_value")
        if not term or not field_name or raw_val is None:
            continue
        curie = _normalize_curie(resolved_id)
        if curie:
            prefix = curie.split(":", 1)[0]
            if prefix not in _DEFAULT_SSSOM_CURIE_MAP:
                extra_prefixes.add(prefix)
            object_id = curie
        else:
            object_id = f"mh_schema:{_sssom_slug(schema_key)}/term/{_sssom_slug(str(term))}"
        conf = o.get("confidence_score")
        conf_str = "" if conf is None else f"{float(conf):.4f}"
        predicate = (
            "skos:exactMatch"
            if status == "accepted" or (conf is not None and float(conf) >= exact_match_from)
            else "skos:closeMatch"
        )
        justification = _sssom_ontology_justification(source, conf)
        author_id, reviewer_id = _sssom_actors(o, source)
        comment_parts = [
            "kind=ontology",
            f"field={_sssom_clean(field_name)}",
            f"status={status}",
            f"decision_source={source}",
        ]
        rows.append(
            {
                "subject_id": (
                    f"mh_value:{safe_study}/{_sssom_slug(str(field_name))}"
                    f"/{_sssom_slug(str(raw_val))}"
                ),
                "subject_label": _sssom_clean(raw_val),
                "predicate_id": predicate,
                "object_id": object_id,
                "object_label": _sssom_clean(term),
                "mapping_justification": justification,
                "confidence": conf_str,
                "author_id": author_id,
                "reviewer_id": reviewer_id,
                "object_source_version": onto_ver_clean,
                "mapping_provider": SSSOM_MAPPING_PROVIDER_URI,
                "comment": "; ".join(comment_parts),
            }
        )

    curie_map = dict(_DEFAULT_SSSOM_CURIE_MAP)
    for prefix in sorted(extra_prefixes):
        if _CURIE_PREFIX_RE.fullmatch(prefix):
            curie_map[prefix] = f"http://purl.obolibrary.org/obo/{prefix}_"

    date_str = mapping_date or date.today().isoformat()
    set_version = f"{schema_ver_clean}+{onto_ver_clean}" if onto_ver_clean else schema_ver_clean
    meta_lines = ["#curie_map:"]
    for prefix, uri in curie_map.items():
        meta_lines.append(f"#  {_sssom_yaml_scalar(prefix)}: {_sssom_yaml_scalar(uri)}")
    meta_lines.extend(
        [
            f"#mapping_set_id: https://w3id.org/metaharmonizer/mappings/{safe_study}",
            f"#mapping_set_version: {_sssom_yaml_scalar(set_version)}",
            f"#mapping_set_title: {_sssom_yaml_scalar(f'MetaHarmonizer mappings for {study_name or study_id}')}",
            f"#mapping_date: {date_str}",
            "#mapping_tool: MetaHarmonizerApp",
            f"#mapping_tool_version: {_sssom_yaml_scalar(tool_version)}",
            f"#mapping_provider: {SSSOM_MAPPING_PROVIDER_URI}",
            f"#subject_source: mh_source:{safe_study}",
            f"#object_source: mh_schema:{_sssom_slug(schema_key)}",
            f"#object_source_version: {_sssom_yaml_scalar(schema_ver_clean)}",
            "#license: https://opensource.org/licenses/MIT",
        ]
    )

    buf = io.StringIO()
    buf.write("\n".join(meta_lines) + "\n")
    writer = csv.DictWriter(
        buf,
        fieldnames=SSSOM_COLUMNS,
        delimiter="\t",
        lineterminator="\n",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


async def export_sssom_tsv(
    db: AsyncSession,
    study_id: str,
    *,
    include_pending: bool = False,
    human_only: bool = False,
) -> str:
    """Export a study's schema and ontology mappings in valid SSSOM 1.0 TSV."""
    study = await studies_repo.get_study(db, study_id) or {}
    mappings = await mappings_repo.get_mappings(db, study_id)
    onto = await ontology_repo.get_ontology_mappings(db, study_id)
    target_schema, schema_version = await _resolve_schema_pin(db, study)
    ontology_version = await _resolve_ontology_version(db, study)
    engine_ref = schema_catalog.engine_ref_fingerprint()
    tool_version = f"0.1.0+{engine_ref}" if engine_ref and engine_ref != "local" else "0.1.0"
    return build_sssom_tsv(
        study_id=study_id,
        study_name=str(study.get("name") or study_id),
        mappings=mappings,
        ontology_mappings=onto,
        target_schema=target_schema,
        schema_version=schema_version,
        ontology_version=ontology_version,
        tool_version=tool_version,
        include_pending=include_pending,
        human_only=human_only,
    )


# LinkML export gate (G9 — controlled-vocabulary check before export)


def _parse_clinical_columns(tsv_text: str) -> dict[str, list[str]]:
    """Parse a cBioPortal clinical TSV back into ``{attr_id: [values]}``.

    The 5th line (index 4) is the UPPER_CASE attribute id row; data follows.
    """
    lines = tsv_text.split("\n")
    if len(lines) <= 5:
        return {}
    header = lines[4].split("\t")
    columns: dict[str, list[str]] = {h: [] for h in header}
    for line in lines[5:]:
        if not line:
            continue
        cells = line.split("\t")
        for i, h in enumerate(header):
            columns[h].append(cells[i] if i < len(cells) else "")
    return columns


async def linkml_check(
    db: AsyncSession,
    study_id: str,
    raw_df: pd.DataFrame,
    raw_text: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Run the LinkML controlled-vocabulary gate on the harmonized output.

    Validates the exact cBioPortal sample-file values (after curator value
    rewrites + survival prefixing) against the checklist vocabularies. Returns
    ``{"ok": bool, "violations": [...]}``.
    """
    from app.services import linkml_gate

    tsv = await export_cbioportal(db, study_id, raw_df, raw_text)
    violations = await anyio.to_thread.run_sync(
        lambda: linkml_gate.validate_clinical_columns(_parse_clinical_columns(tsv))
    )
    return {"ok": not violations, "violations": violations}


# JSON Mapping Report

async def export_mapping_report(db: AsyncSession, study_id: str) -> str:
    """
    Produce a JSON audit report of all mapping decisions.
    """
    study = await studies_repo.get_study(db, study_id)
    mappings = await mappings_repo.get_mappings(db, study_id)
    onto = await ontology_repo.get_ontology_mappings(db, study_id)
    audit = await audit_repo.get_audit_log(db, study_id)

    report = {
        "study": study,
        "schema_mappings": mappings,
        "ontology_mappings": onto,
        "audit_log": audit,
        "summary": {
            "total_columns": len(mappings),
            "accepted": sum(1 for m in mappings if m["status"] == "accepted"),
            "rejected": sum(1 for m in mappings if m["status"] == "rejected"),
            "pending": sum(1 for m in mappings if m["status"] == "pending"),
        },
    }
    return json.dumps(report, indent=2, default=str)
