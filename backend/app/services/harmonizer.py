"""Dashboard-owned value-to-ontology helpers (the engine pipeline lives behind
``app.engine_adapter``).

Exposes:
- ``ONTOLOGY_MAP``          curated raw→canonical mappings + fallback source.
- ``_STATIC_NCIT``          canonical term → NCIt/UBERON/HANCESTRO code table.
- ``_load_field_value_dict``  field → canonical values (field_value_dict.json).
- ``dictionary_fingerprint``  hash of those tables (part of the proposal-cache scope).
- ``run_ontology_mapping``  the dashboard's value-mapping routine.
- ``generate_study_id``     filename → unique study id.
"""

from __future__ import annotations

import csv
import hashlib
import json as _json
import logging
import os
import re
import uuid
from functools import lru_cache
from pathlib import Path

import pandas as pd
from rapidfuzz import fuzz, process

from app.core.auto_accept import auto_accept_status

logger = logging.getLogger(__name__)


# Paths

# backend/data/ — dashboard-owned read-only assets (curated value dictionaries,
# the NCI EVS cache, etc.). Survives removal of the legacy vendored engine.
_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_SCHEMA_DIR = _DATA_DIR / "schema"
_NCI_CACHE_PATH = _DATA_DIR / "nci_cache.json"

_VALID_CURIE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}:[A-Za-z0-9._-]+$")


def is_valid_ontology_curie(code: str | None) -> bool:
    """True when ``code`` is a syntactically valid, non-placeholder ontology CURIE."""
    if not code:
        return False
    text = str(code).strip()
    if not _VALID_CURIE_RE.fullmatch(text):
        return False
    local = text.split(":", 1)[1].strip().lower()
    return bool(local) and local != "unknown"


def _corpus_root_dir() -> Path:
    env = os.environ.get("METAHARMONIZER_DATA_DIR")
    return (Path(env) if env else _DATA_DIR) / "corpus"


def _corpus_csv_paths() -> tuple[Path, ...]:
    root = _corpus_root_dir()
    found: list[Path] = []
    for sub in ("retrieved_ontologies", "fields"):
        folder = root / sub
        if folder.is_dir():
            found.extend(sorted(folder.glob("*_corpus.csv")))
    return tuple(found)


def corpus_files_stamp() -> tuple[tuple[str, int, int], ...]:
    """Lightweight fingerprint of on-disk ontology corpus CSVs for cache invalidation."""
    stamp: list[tuple[str, int, int]] = []
    for p in _corpus_csv_paths():
        try:
            st = p.stat()
        except OSError:
            continue
        stamp.append((str(p), st.st_mtime_ns, st.st_size))
    return tuple(stamp)


@lru_cache(maxsize=2)
def _load_corpus_terms_cached(
    stamp: tuple[tuple[str, int, int], ...],
) -> tuple[tuple[tuple[str, str], ...], dict[str, str]]:
    """Read real ``(label, obo_id)`` pairs from on-disk KB corpus CSVs without
    importing the engine/torch stack."""
    terms: list[tuple[str, str]] = []
    label_to_id: dict[str, str] = {}
    for path_str, _mtime, _size in stamp:
        try:
            with open(path_str, encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    label = (row.get("label") or "").strip()
                    obo_id = (row.get("obo_id") or "").strip()
                    if not label or not obo_id:
                        continue
                    if label.lower().startswith("obsolete"):
                        continue
                    if "_" in obo_id and ":" not in obo_id:
                        prefix, local = obo_id.split("_", 1)
                        if prefix.isalpha():
                            obo_id = f"{prefix}:{local}"
                    if not is_valid_ontology_curie(obo_id):
                        continue
                    key = label.lower()
                    if key not in label_to_id:
                        label_to_id[key] = obo_id
                        terms.append((label, obo_id))
        except OSError as exc:
            logger.debug("Could not read ontology corpus CSV %s: %s", path_str, exc)
    return tuple(terms), label_to_id


def load_corpus_terms() -> tuple[tuple[str, str], ...]:
    """Return deduplicated ``(label, obo_id)`` pairs from installed on-disk corpora."""
    terms, _ = _load_corpus_terms_cached(corpus_files_stamp())
    return terms


def resolve_term_curie(term: str, field: str | None = None) -> str | None:
    """Resolve a canonical ontology term to a real verified CURIE.

    Lookup order:
      1. Verified static table (``_STATIC_NCIT``).
      2. Installed on-disk ontology corpora (NCIt/UBERON/MONDO/EFO/per-field).
      3. Verified ``ONTOLOGY_MAP`` entries (same field first, then any field).
    Never invents placeholder codes such as ``NCIT:unknown``.
    """
    key = (term or "").strip().lower()
    if not key:
        return None

    code = _STATIC_NCIT.get(key)
    if code:
        prefix = "UBERON" if code.startswith("UBERON") else "NCIT"
        resolved = code if ":" in code else f"{prefix}:{code}"
        if is_valid_ontology_curie(resolved):
            return resolved

    _, corpus_map = _load_corpus_terms_cached(corpus_files_stamp())
    corpus_id = corpus_map.get(key)
    if corpus_id and is_valid_ontology_curie(corpus_id):
        return corpus_id

    if field:
        vmap = ONTOLOGY_MAP.get(field.strip().lower(), {})
        for _raw, (mapped_term, mapped_id) in vmap.items():
            if mapped_term.lower() == key and is_valid_ontology_curie(mapped_id):
                return mapped_id

    for vmap in ONTOLOGY_MAP.values():
        for _raw, (mapped_term, mapped_id) in vmap.items():
            if mapped_term.lower() == key and is_valid_ontology_curie(mapped_id):
                return mapped_id

    return None


# Static term → ontology code table: the first lookup for a canonical value's
# code, before the NCI EVS cache. Each code is the concept of that name (or
# synonym) in its ontology; scripts/verify_ontology_codes.py checks every entry
# against NCI EVS and OLS4 and records what it found in
# data/schema/ontology_code_labels.json (pinned by tests). Age groups and
# ancestry follow the lab's cBioPortal data dictionary (OmicsMLRepoData,
# inst/extdata/cBioPortal_data_dictionary.csv): its age-group codes, and the
# children of HANCESTRO:0004 for ancestry. Unprefixed codes are NCIt.

_STATIC_NCIT: dict[str, str] = {
    # sex
    "male": "C20197", "female": "C16576",
    # vital_status
    "alive": "C37987", "dead": "C28554",
    # cancer_status
    "tumor free": "C156848", "with tumor": "C156849",
    "no evidence of disease": "C40413",
    # specimen_type
    "biopsy specimen": "C18202", "bone marrow aspirate": "C133261",
    "cell line": "C16403", "peripheral blood": "C173496",
    "resection": "C158758", "xenograft": "C12932",
    "organoid": "C172259", "leukocyte sample": "C189087",
    "patient derived xenograft": "C122936",
    "circulating cell-free dna": "C128274",
    # sample_type
    "primary neoplasm": "C8509", "metastatic neoplasm": "C3261",
    "recurrent neoplasm": "C4798", "neoplasm": "C3262",
    "benign neoplasm": "C3677", "clinical relapse": "C191345",
    "distant metastasis": "C18206", "locally recurrent disease": "C176551",
    # age_group
    "newborn": "C16731", "infant": "C27956", "child": "C16423",
    "adolescent": "C27954", "adult": "C17600", "elderly": "C16268",
    # ancestry
    "african ancestry": "HANCESTRO:0010",
    "african american or afro-caribbean ancestry": "HANCESTRO:0016",
    "asian ancestry": "HANCESTRO:0008",
    "european ancestry": "HANCESTRO:0005",
    "greater middle eastern (middle eastern or north african or persian)": "HANCESTRO:0015",
    "indigenous american": "HANCESTRO:0013",
    "latin or admixed american": "HANCESTRO:0014",
    "oceanian": "HANCESTRO:0017",
    # country (names, and ISO 3166 alpha-3 codes)
    "australia": "C16311", "aus": "C16311",
    "brazil": "C16364", "bra": "C16364",
    "bulgaria": "C16368",
    "canada": "C16380", "can": "C16380",
    "china": "C16428", "chn": "C16428",
    "croatia": "C16474",
    "denmark": "C16496", "dnk": "C16496",
    "finland": "C16584", "fin": "C16584",
    "france": "C16592", "fra": "C16592",
    "germany": "C16636", "deu": "C16636",
    "india": "C16727", "ind": "C16727",
    "iraq": "C16756",
    "italy": "C16761", "ita": "C16761",
    "japan": "C16764", "jpn": "C16764",
    "korea, republic of": "C16774", "south korea": "C16774", "kor": "C16774",
    "mexico": "C16850",
    "moldova, republic of": "C16871",
    "netherlands": "C16903", "nld": "C16903",
    "philippines": "C16978",
    "poland": "C17002", "pol": "C17002",
    "romania": "C17108",
    "russian federation": "C17111",
    "serbia": "C64377",
    "singapore": "C17134", "sgp": "C17134",
    "spain": "C17152", "esp": "C17152",
    "sweden": "C17180", "swe": "C17180",
    "ukraine": "C17229",
    "united kingdom": "C17233", "gbr": "C17233",
    "united states": "C17234", "usa": "C17234",
    "viet nam": "C17252", "vnm": "C17252",
    # body_site
    "feces": "UBERON:0001988", "stool": "UBERON:0001988",
    "blood": "UBERON:0000178", "colon": "UBERON:0001155",
    # disease
    "adenoma": "C2855",
    "colorectal carcinoma": "C2955", "colorectal cancer": "C2955", "crc": "C2955",
    "inflammatory bowel disease": "C3138", "ibd": "C3138",
    "crohn disease": "C2965", "cd": "C2965",
    "ulcerative colitis": "C2952", "uc": "C2952",
    "type 1 diabetes": "C2986", "t1d": "C2986",
    "type 2 diabetes": "C26747", "t2d": "C26747",
    # study_design
    "case-control": "C15197",
    # treatment_type (a subset – there are 100 values; key ones below)
    "surgery": "C17173", "chemotherapy": "C15632", "radiation": "C15313",
    "immunotherapy": "C15262",
}

# ---------------------------------------------------------------------------
# Ontology value mappings kept for legacy fallback + ontology router index.
# The live run_ontology_mapping() also uses field_value_dict.json (broader).
# ---------------------------------------------------------------------------

ONTOLOGY_MAP: dict[str, dict[str, tuple[str, str]]] = {
    "body_site": {
        "stool": ("feces", "UBERON:0001988"),
        "feces": ("feces", "UBERON:0001988"),
        "blood": ("Blood", "UBERON:0000178"),
        "colon": ("Colon", "UBERON:0001155"),
        "liver": ("Liver", "UBERON:0002107"),
        "lung": ("Lung", "UBERON:0002048"),
        "skin": ("Skin", "UBERON:0002097"),
    },
    "sex": {
        "male": ("Male", "NCIT:C20197"),
        "female": ("Female", "NCIT:C16576"),
        "m": ("Male", "NCIT:C20197"),
        "f": ("Female", "NCIT:C16576"),
        "1": ("Male", "NCIT:C20197"),
        "2": ("Female", "NCIT:C16576"),
    },
    "country": {
        "can": ("Canada", "NCIT:C16380"),
        "canada": ("Canada", "NCIT:C16380"),
        "usa": ("United States", "NCIT:C17234"),
        "us": ("United States", "NCIT:C17234"),
        "united states": ("United States", "NCIT:C17234"),
        "italy": ("Italy", "NCIT:C16761"),
        "ita": ("Italy", "NCIT:C16761"),
        "chn": ("China", "NCIT:C16428"),
        "china": ("China", "NCIT:C16428"),
        "gbr": ("United Kingdom", "NCIT:C17233"),
        "uk": ("United Kingdom", "NCIT:C17233"),
        "deu": ("Germany", "NCIT:C16636"),
        "germany": ("Germany", "NCIT:C16636"),
        "fra": ("France", "NCIT:C16592"),
        "france": ("France", "NCIT:C16592"),
        "aus": ("Australia", "NCIT:C16311"),
        "australia": ("Australia", "NCIT:C16311"),
        "swe": ("Sweden", "NCIT:C17180"),
        "sweden": ("Sweden", "NCIT:C17180"),
        "nld": ("Netherlands", "NCIT:C16903"),
        "esp": ("Spain", "NCIT:C17152"),
        "spain": ("Spain", "NCIT:C17152"),
        "jpn": ("Japan", "NCIT:C16764"),
        "japan": ("Japan", "NCIT:C16764"),
        "kor": ("South Korea", "NCIT:C16774"),
        "ind": ("India", "NCIT:C16727"),
        "india": ("India", "NCIT:C16727"),
        "bra": ("Brazil", "NCIT:C16364"),
        "brazil": ("Brazil", "NCIT:C16364"),
        "dnk": ("Denmark", "NCIT:C16496"),
        "fin": ("Finland", "NCIT:C16584"),
        "sgp": ("Singapore", "NCIT:C17134"),
        "vnm": ("Viet Nam", "NCIT:C17252"),
        "pol": ("Poland", "NCIT:C17002"),
    },
    "disease": {
        "adenoma": ("Adenoma", "NCIT:C2855"),
        "healthy": ("Healthy Subject", "NCIT:C49651"),
        "normal": ("Normal", "NCIT:C14165"),
        # The lab's disease map: COLORECTAL CANCER -> Colorectal Carcinoma.
        "crc": ("Colorectal Carcinoma", "NCIT:C2955"),
        "colorectal cancer": ("Colorectal Carcinoma", "NCIT:C2955"),
        "ibd": ("Inflammatory Bowel Disease", "NCIT:C3138"),
        "cd": ("Crohn Disease", "NCIT:C2965"),
        "crohn disease": ("Crohn Disease", "NCIT:C2965"),
        "uc": ("Ulcerative Colitis", "NCIT:C2952"),
        "ulcerative colitis": ("Ulcerative Colitis", "NCIT:C2952"),
        "t1d": ("Type 1 Diabetes Mellitus", "NCIT:C2986"),
        "t2d": ("Type 2 Diabetes Mellitus", "NCIT:C26747"),
    },
    # The lab dictionary's age groups; its Child is 2 to under 11 years.
    "age_group": {
        "newborn": ("Newborn", "NCIT:C16731"),
        "infant": ("Infant", "NCIT:C27956"),
        "child": ("Child", "NCIT:C16423"),
        "children 2-11 years old": ("Child", "NCIT:C16423"),
        "adolescent": ("Adolescent", "NCIT:C27954"),
        "adult": ("Adult", "NCIT:C17600"),
        "elderly": ("Elderly", "NCIT:C16268"),
    },
    "vital_status": {
        "alive": ("Alive", "NCIT:C37987"),
        "dead": ("Dead", "NCIT:C28554"),
        "deceased": ("Dead", "NCIT:C28554"),
        "living": ("Alive", "NCIT:C37987"),
        "dead with tumor": ("Dead", "NCIT:C28554"),
    },
    "cancer_status": {
        "tumor free": ("Tumor Free", "NCIT:C156848"),
        "with tumor": ("With Tumor", "NCIT:C156849"),
        "ned": ("No Evidence of Disease", "NCIT:C40413"),
        "no evidence of disease": ("No Evidence of Disease", "NCIT:C40413"),
    },
    "specimen_type": {
        "biopsy": ("Biopsy Specimen", "NCIT:C18202"),
        "biopsy specimen": ("Biopsy Specimen", "NCIT:C18202"),
        "blood": ("Peripheral Blood", "NCIT:C173496"),
        "peripheral blood": ("Peripheral Blood", "NCIT:C173496"),
        "resection": ("Resection", "NCIT:C158758"),
        "cell line": ("Cell Line", "NCIT:C16403"),
        "xenograft": ("Xenograft", "NCIT:C12932"),
        "organoid": ("Organoid", "NCIT:C172259"),
    },
    # Children of HANCESTRO:0004, whose synonyms include european, caucasian and white.
    "ancestry": {
        "african": ("African Ancestry", "HANCESTRO:0010"),
        "african ancestry": ("African Ancestry", "HANCESTRO:0010"),
        "african american": ("African American or Afro-Caribbean Ancestry", "HANCESTRO:0016"),
        "asian": ("Asian Ancestry", "HANCESTRO:0008"),
        "asian ancestry": ("Asian Ancestry", "HANCESTRO:0008"),
        "european": ("European Ancestry", "HANCESTRO:0005"),
        "european ancestry": ("European Ancestry", "HANCESTRO:0005"),
        "caucasian": ("European Ancestry", "HANCESTRO:0005"),
        "white": ("European Ancestry", "HANCESTRO:0005"),
        "hispanic": ("Latin or Admixed American", "HANCESTRO:0014"),
        "latino": ("Latin or Admixed American", "HANCESTRO:0014"),
    },
    "sample_type": {
        "primary": ("Primary Neoplasm", "NCIT:C8509"),
        "primary neoplasm": ("Primary Neoplasm", "NCIT:C8509"),
        "metastatic": ("Metastatic Neoplasm", "NCIT:C3261"),
        "metastatic neoplasm": ("Metastatic Neoplasm", "NCIT:C3261"),
        "recurrent": ("Recurrent Neoplasm", "NCIT:C4798"),
        "recurrent neoplasm": ("Recurrent Neoplasm", "NCIT:C4798"),
        "benign": ("Benign Neoplasm", "NCIT:C3677"),
    },
    "study_design": {
        "case-control": ("Case-Control Study", "NCIT:C15197"),
        "observational": ("Observational Study", "NCIT:C16084"),
        "longitudinal": ("Longitudinal Study", "NCIT:C15273"),
        "cross-sectional": ("Cross-Sectional Study", "NCIT:C53310"),
        "cross-sectional observational": ("Cross-Sectional Study", "NCIT:C53310"),
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise(name: str) -> str:
    """Lowercase, strip, replace separators with underscore."""
    s = name.strip().lower()
    s = re.sub(r"[\s\-\.]+", "_", s)
    return s


# Cached field_value_dict.json (loaded once on first ontology mapping call)
_cached_field_value_dict: dict | None = None


def _load_field_value_dict() -> dict[str, list[str]]:
    """
    Load field_value_dict.json from backend/data/schema/.

    Returns {field_name: [canonical_value, ...]} for the curated fields.
    Cached at module level after first call.
    """
    global _cached_field_value_dict
    if _cached_field_value_dict is not None:
        return _cached_field_value_dict

    path = _SCHEMA_DIR / "field_value_dict.json"
    if path.exists():
        try:
            with open(path) as f:
                _cached_field_value_dict = _json.load(f)
            logger.info(
                "Loaded field_value_dict: %d fields",
                len(_cached_field_value_dict),
            )
        except Exception as e:
            logger.warning("Could not load field_value_dict.json: %s", e)
            _cached_field_value_dict = {}
    else:
        logger.warning("field_value_dict.json not found at %s", path)
        _cached_field_value_dict = {}
    return _cached_field_value_dict


def dictionary_fingerprint() -> str:
    """Short hash of the value dictionaries ``run_ontology_mapping`` reads
    (``ONTOLOGY_MAP``, ``_STATIC_NCIT``, field_value_dict.json)."""
    payload = _json.dumps(
        [ONTOLOGY_MAP, _STATIC_NCIT, _load_field_value_dict()], sort_keys=True
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def supports_ontology_mapping(field: str | None, target_schema: str | None = None) -> bool:
    """True when a field's values are mapped to ontology terms: by the value
    dictionary, or by the ontology engine (an engine corpus for the field, or
    one its target schema's data dictionary declares)."""
    if not field:
        return False
    key = _normalise(field)
    if key in ONTOLOGY_MAP or key in {_normalise(name) for name in _load_field_value_dict()}:
        return True
    from app.engine_adapter import is_ontology_field

    return is_ontology_field(field, target_schema)


def _resolve_ncit_id(
    term: str,
    nci_term2code: dict,
    field: str,
    corpus_map: dict[str, str] | None = None,
) -> str | None:
    """
    Resolve a canonical term name to a real verified ontology CURIE.
    Lookup order:
      1. Static _STATIC_NCIT table (term lowercase key)
      2. Installed on-disk ontology corpora (NCIt/UBERON/MONDO/EFO/fields)
      3. Persisted NCI API cache (nci_term2code, term lowercase key)
      4. ONTOLOGY_MAP for the same field.
    """
    key = term.strip().lower()

    # 1. Static table
    code = _STATIC_NCIT.get(key)
    if code:
        prefix = "UBERON" if code.startswith("UBERON") else "NCIT"
        resolved = code if ":" in code else f"{prefix}:{code}"
        if is_valid_ontology_curie(resolved):
            return resolved

    # 2. Installed on-disk ontology corpora
    if corpus_map:
        corpus_id = corpus_map.get(key)
        if corpus_id and is_valid_ontology_curie(corpus_id):
            return corpus_id

    # 3. NCI API cache (populated by previous live API runs)
    code = nci_term2code.get(key)
    if code:
        resolved = code if ":" in code else f"NCIT:{code}"
        if is_valid_ontology_curie(resolved):
            return resolved

    # 4. Check ONTOLOGY_MAP legacy entries for this term
    field_key = field.strip().lower()
    for _field, vmap in ONTOLOGY_MAP.items():
        if _field != field_key:
            continue
        for _raw, (mapped_term, mapped_id) in vmap.items():
            if mapped_term.lower() == key and is_valid_ontology_curie(mapped_id):
                return mapped_id

    return None


def run_ontology_mapping(
    raw_df: pd.DataFrame,
    schema_mappings: list[dict],
) -> list[dict]:
    """
    Map raw column values to canonical ontology terms and IDs.

    Primary source: backend/data/schema/field_value_dict.json (curated values
    for fields like treatment_type, vital_status, ancestry, cancer_status,
    specimen_type, sample_type, country, sex, …).

    Supplemental source: ONTOLOGY_MAP (covers body_site, disease, age_group,
    sample_type additions, ancestry, vital_status, cancer_status, specimen_type,
    study_design — extends the value-dict coverage).

    Matching:
      - Exact lowercase match → score 1.0
      - RapidFuzz token_sort_ratio ≥ 70 → score proportional to ratio
      - Below 70 → term=None, id=None, score=0.0 (recorded for audit)

    Ontology CURIEs are resolved via _STATIC_NCIT → installed on-disk corpora →
    NCI API cache → ONTOLOGY_MAP fallback.
    """
    onto_results: list[dict] = []

    field_value_dict = _load_field_value_dict()
    _, corpus_map = _load_corpus_terms_cached(corpus_files_stamp())

    nci_term2code: dict[str, str] = {}
    try:
        if _NCI_CACHE_PATH.exists():
            with open(_NCI_CACHE_PATH) as f:
                cache_data = _json.load(f)
            nci_term2code = {
                k.lower(): v for k, v in cache_data.get("term2code", {}).items()
            }
    except Exception as e:
        logger.debug("Could not read NCI cache for ontology lookup: %s", e)

    # Merge: primary value_dict + ONTOLOGY_MAP (keyed by lowercase field + value).
    # Structure: combined_map[field_lower][raw_lower] = (canonical_term, resolved_id_or_None)
    def _build_combined_map() -> dict[str, dict[str, tuple[str, str | None]]]:
        combined: dict[str, dict[str, tuple[str, str | None]]] = {}

        for field, values in field_value_dict.items():
            fkey = field.strip().lower()
            combined.setdefault(fkey, {})
            for v in values:
                v_lower = v.strip().lower()
                resolved_id = _resolve_ncit_id(v, nci_term2code, fkey, corpus_map)
                combined[fkey][v_lower] = (v, resolved_id)

        for field, vmap in ONTOLOGY_MAP.items():
            fkey = field.strip().lower()
            combined.setdefault(fkey, {})
            for raw_lower, (term, ont_id) in vmap.items():
                existing = combined[fkey].get(raw_lower)
                if existing is None or (existing[1] is None and ont_id):
                    combined[fkey][raw_lower] = (term, ont_id if ont_id else None)

        return combined

    combined_map = _build_combined_map()

    for mapping in schema_mappings:
        if (mapping.get("status") or "").strip().lower() == "rejected":
            continue
        raw_target = mapping.get("curator_field") or mapping.get("matched_field")
        if not raw_target:
            continue
        matched_label = str(raw_target).strip()
        matched_key = matched_label.lower()
        if matched_key not in combined_map:
            continue

        raw_col = mapping["raw_column"]
        if raw_col not in raw_df.columns:
            continue

        value_map = combined_map[matched_key]
        known_lower_list = list(value_map.keys())
        unique_vals = raw_df[raw_col].dropna().unique()

        for val in unique_vals:
            val_str = str(val)
            if not val_str.strip():
                continue
            val_lower = val_str.strip().lower()

            if val_lower in value_map:
                term, ont_id = value_map[val_lower]
                score = 1.0
            else:
                fuzzy_result = process.extractOne(
                    val_lower, known_lower_list, scorer=fuzz.token_sort_ratio
                )
                if fuzzy_result and fuzzy_result[1] >= 70:
                    matched_dict_key = fuzzy_result[0]
                    term, ont_id = value_map[matched_dict_key]
                    score = round(fuzzy_result[1] / 100, 3)
                else:
                    term = None
                    ont_id = None
                    score = 0.0

            onto_results.append({
                "field_name": matched_label,
                "raw_value": val_str,
                "ontology_term": term,
                "ontology_id": ont_id,
                "confidence_score": score,
                "status": auto_accept_status(score),
            })

    return onto_results


def generate_study_id(filename: str) -> str:
    """Create a safe, URL- and header-safe study ID from an uploaded filename."""
    raw_stem = Path(filename).stem
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_stem).strip("._-")[:48] or "study"
    short_uuid = uuid.uuid4().hex[:8]
    return f"{safe_stem}_{short_uuid}"
