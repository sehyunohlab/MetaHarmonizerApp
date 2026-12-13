"""Reproducible Application Note evaluation suite for MetaHarmonizerApp.

Produces deterministic, machine-readable JSON/CSV results and a concise Markdown
summary covering four empirical analyses without committing any private/raw
tables to git:

  A. Cross-study decision-reuse ablation (Study 1 -> N chronologically):
     Memory OFF vs Personal (single curator) vs Shared (team promotion +
     second-curator cold start), plus target-schema collision audit.
  B. Rank-stable grouped triage quantification across all supplied tables:
     pending columns, target groups, multi-column batchable groups, batch
     compression ratio, and exact rank-scatter events avoided compared to naive
     confidence re-sorting after deciding the lowest-confidence member.
  C. Dictionary-scoped corpus-unit deduplication audit across all installed
     target schemas (declared (schema, field, unit) mappings vs unique indexed
     Unit objects, deduplication ratio, and concrete shared-unit examples).
  D. Real worked end-to-end trace on the bundled public sample (and optional
     cMD table): raw columns -> engine proposals -> memory application ->
     grouped review -> provenance labeled export + SSSOM 1.0 TSV + LinkML/
     cBioPortal validation.

Usage (from backend/)::

    python -m scripts.eval_application_note \\
      --tables-dir ..\\sehyun-input\\source-tables\\source-tables \\
      --cmd-file ..\\sehyun-input\\_cmd_tables\\AsnicarF_2017.csv \\
      --out-dir benchmarks/application_note

Analysis A scores accuracy (precision/recall/F1, wrong-target error rate) and
conflict overrides only against curator ground truth given with
``--ground-truth`` (CSV columns ``table,raw_column,correct_field``). Without it
they are written as ``null`` (not measured): the fallback consensus oracle is
the engine's own top answer, so agreement with it is not accuracy.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow running the standalone offline evaluation CLI without a server .env file
# without mutating AUTH_MODE when pytest or a configured runtime already sets JWT_SECRET.
if "JWT_SECRET" not in os.environ and "AUTH_MODE" not in os.environ:
    os.environ["AUTH_MODE"] = "none"

import pandas as pd

from app.engine_adapter import _field_corpora, _schema_registry, schema_dicts
from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter
from app.repositories import learned_decisions as ld_repo
from app.services import active_learning, exporter, linkml_gate
from app.services.harmonizer import run_ontology_mapping
from app.services.mapping_evaluation import evaluate_accuracy

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_SAMPLE = BACKEND_DIR / "data" / "samples" / "cptac_clinical_demo.csv"


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest_sha256(files: list[Path]) -> str:
    lines = [f"{p.name}\t{_file_sha256(p)}\n" for p in sorted(files, key=lambda x: x.name)]
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _wheel_info() -> dict[str, str]:
    wheels = sorted((BACKEND_DIR / "vendor").glob("metaharmonizer-*.whl"))
    wheel = wheels[0] if wheels else None
    return {
        "engine_ref": schema_dicts.engine_ref_fingerprint(),
        "wheel_name": wheel.name if wheel else "unknown",
        "wheel_sha256": _file_sha256(wheel) if wheel else "",
    }


# ---------------------------------------------------------------------------
# Analysis B helper: rank-stable grouped triage vs naive confidence re-sort
# ---------------------------------------------------------------------------
def _naive_group_order(mappings: list[dict[str, Any]]) -> list[str]:
    """Order groups strictly by the minimum confidence of their REMAINING
    pending members (naive re-sorting, without MetaHarmonizer's all-status
    anchor)."""
    pending_min: dict[str, float] = {}
    for m in mappings:
        if m.get("status") != "pending":
            continue
        key = active_learning._group_key(m)
        c = active_learning._confidence(m)
        if key not in pending_min or c < pending_min[key]:
            pending_min[key] = c
    return sorted(pending_min, key=lambda k: (pending_min[k], k))


def _stable_group_order(mappings: list[dict[str, Any]]) -> list[str]:
    queue = active_learning.build_review_queue(mappings)
    seen: list[str] = []
    for item in queue:
        gk = item["group_key"]
        if not seen or seen[-1] != gk:
            if gk not in seen:
                seen.append(gk)
    return seen


def quantify_grouped_triage(table_name: str, mappings: list[dict[str, Any]]) -> dict[str, Any]:
    """Quantify grouped triage compression and exact rank-scatter events avoided
    for one table's schema mappings."""
    queue = active_learning.build_review_queue(mappings)
    stats = active_learning.queue_stats(queue)

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in queue:
        groups[item["group_key"]].append(item)

    batchable_columns = sum(len(members) for members in groups.values() if len(members) > 1)
    pending = stats["pending"]
    n_groups = stats["groups"]
    compression = round(pending / n_groups, 3) if n_groups else 1.0
    click_reduction_pct = round((1.0 - n_groups / pending) * 100.0, 2) if pending else 0.0

    # Simulate deciding (accepting) the lowest-confidence member of each
    # multi-member pending group and compare rank stability against naive
    # pending-only re-sorting.
    naive_scatter_events = 0
    naive_total_displacement = 0
    stable_scatter_events = 0
    evaluated_multi_groups = 0

    for gk, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        evaluated_multi_groups += 1
        lowest_col = members[0]["raw_column"]

        before_naive = _naive_group_order(mappings)
        before_stable = _stable_group_order(mappings)
        idx_naive_before = before_naive.index(gk)
        idx_stable_before = before_stable.index(gk)

        after_mappings = [
            ({**m, "status": "accepted"} if m["raw_column"] == lowest_col else dict(m))
            for m in mappings
        ]
        after_naive = _naive_group_order(after_mappings)
        after_stable = _stable_group_order(after_mappings)
        idx_naive_after = after_naive.index(gk)
        idx_stable_after = after_stable.index(gk)

        if idx_naive_after != idx_naive_before:
            naive_scatter_events += 1
            naive_total_displacement += abs(idx_naive_after - idx_naive_before)
        if idx_stable_after != idx_stable_before:
            stable_scatter_events += 1

    return {
        "table": table_name,
        "total_columns": len(mappings),
        "auto_accepted": sum(1 for m in mappings if m.get("status") == "accepted"),
        "pending_columns": pending,
        "target_groups": n_groups,
        "batchable_groups": stats["batchable_groups"],
        "columns_in_batchable_groups": batchable_columns,
        "risky_columns": stats["risky"],
        "batch_compression_ratio": compression,
        "click_reduction_pct": click_reduction_pct,
        "evaluated_multi_groups": evaluated_multi_groups,
        "rank_scatter_events_naive": naive_scatter_events,
        "rank_scatter_events_stable": stable_scatter_events,
        "rank_scatter_events_avoided": naive_scatter_events - stable_scatter_events,
        "naive_total_rank_displacement": naive_total_displacement,
    }


# ---------------------------------------------------------------------------
# Analysis A helper: cross-study decision-reuse ablation (Study 1 -> N)
# ---------------------------------------------------------------------------
# Fields scored against the oracle; without external ground truth they would
# only score the engine against its own consensus, so they are not measured.
_ORACLE_SCORED_REGIME_FIELDS = (
    "conflict_overrides",
    "micro_precision",
    "micro_recall",
    "micro_f1",
    "wrong_target_count",
    "wrong_target_error_rate",
)
_ORACLE_SCORED_STUDY_FIELDS = (
    "conflict_overrides",
    "precision",
    "recall",
    "f1",
    "accuracy",
    "wrong_target",
)


def load_ground_truth(path: Path) -> dict[str, dict[str, str]]:
    """Read curator ground truth as ``{table: {raw_column: correct_field}}``.

    The CSV needs ``table`` (file name in ``--tables-dir``), ``raw_column`` and
    ``correct_field`` columns; an empty ``correct_field`` means the column has
    no correct target field.
    """
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = {"table", "raw_column", "correct_field"} - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing column(s) {', '.join(sorted(missing))}")
        truth: dict[str, dict[str, str]] = defaultdict(dict)
        for row in reader:
            truth[row["table"]][row["raw_column"]] = (row["correct_field"] or "").strip()
    if not truth:
        raise ValueError(f"{path}: no ground-truth rows")
    return dict(truth)


def _build_consensus_oracle(
    studies: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]],
    external_gt: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, dict[str, str]], str]:
    """Return ``({table_name: {raw_column: ref_target}}, oracle_label)``.

    Uses external manual ground truth if supplied (it must cover every study
    and name only existing columns); otherwise builds a frozen, deterministic
    consensus oracle across the study series (for each normalized raw column,
    the highest-confidence engine target observed across the corpus, with ties
    broken deterministically). The consensus only drives the simulated
    curator's decisions: it is the engine's own answer, so nothing is scored
    against it.
    """
    if external_gt:
        columns = {name: {m["raw_column"] for m in rows} for name, rows, _onto in studies}
        unknown = sorted(
            f"{table}/{col}"
            for table, truth in external_gt.items()
            for col in truth
            if col not in columns.get(table, set())
        )
        missing = sorted(set(columns) - set(external_gt))
        if unknown or missing:
            raise ValueError(
                f"ground truth does not match the evaluated tables: {len(unknown)} unknown "
                f"table/column entries {unknown[:10]}, tables without ground truth {missing}"
            )
        return external_gt, "external_manual_ground_truth"

    best_by_key: dict[str, tuple[float, str]] = {}
    for _name, schema_rows, _onto_rows in studies:
        for m in schema_rows:
            key = ld_repo.schema_key(m.get("raw_column") or "")
            target = (m.get("matched_field") or "").strip()
            score = float(m.get("confidence_score") or 0.0)
            if not key:
                continue
            prev = best_by_key.get(key)
            if prev is None or (score, target) > prev:
                best_by_key[key] = (score, target)

    oracle: dict[str, dict[str, str]] = {}
    for name, schema_rows, _onto_rows in studies:
        oracle[name] = {}
        for m in schema_rows:
            col = m["raw_column"]
            key = ld_repo.schema_key(col)
            _best_score, best_target = best_by_key.get(key, (0.0, ""))
            oracle[name][col] = best_target
    return oracle, "frozen_corpus_consensus_oracle"


def run_reuse_ablation(
    studies: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]],
    *,
    target_schema: str,
    cmd_columns: list[str] | None = None,
    external_gt: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Simulate Memory OFF vs Personal (1->N) vs Shared (Curator A 1..5 -> Curator B 6..N)
    using the exact ``learned_decisions`` normalization & target_schema scoping.

    Accuracy and conflict overrides are measured only against ``external_gt``;
    without it they are ``None`` (not measured).
    """
    oracle, oracle_label = _build_consensus_oracle(studies, external_gt)
    ts = ld_repo.normalize_target_schema(target_schema)

    def _simulate(regime: str) -> dict[str, Any]:
        # Keyed by (target_schema, source_key) — mirrors learned_decisions table.
        personal_schema_a: dict[tuple[str, str], str] = {}
        personal_schema_b: dict[tuple[str, str], str] = {}
        shared_schema: dict[tuple[str, str], str] = {}

        personal_onto_a: dict[tuple[str, str], tuple[str, str | None]] = {}
        personal_onto_b: dict[tuple[str, str], tuple[str, str | None]] = {}
        shared_onto: dict[tuple[str, str], tuple[str, str | None]] = {}

        split_idx = len(studies) // 2  # Curator A: 0..split_idx-1, Curator B: split_idx..end
        per_study: list[dict[str, Any]] = []
        tot_cols = tot_auto = tot_pending_raw = tot_reused_schema = tot_manual_schema = 0
        tot_conflicts = tot_onto_pending = tot_reused_onto = 0
        tot_tp = tot_fp = tot_fn = tot_tn = tot_wrong_target = tot_evaluated = 0

        for idx, (name, schema_rows, onto_rows) in enumerate(studies):
            curator_is_b = regime in ("shared", "personal_two_curators") and idx >= split_idx
            personal_schema = personal_schema_b if curator_is_b else personal_schema_a
            personal_onto = personal_onto_b if curator_is_b else personal_onto_a

            auto_cols = pending_raw = reused_schema = manual_schema = conflicts = 0
            evaluated_rows: list[dict[str, Any]] = []

            for m in schema_rows:
                row = dict(m)
                col = row["raw_column"]
                key = (ts, ld_repo.schema_key(col))
                ref_target = oracle[name].get(col, "")
                if row.get("status") == "accepted":
                    auto_cols += 1
                    evaluated_rows.append(row)
                    continue

                pending_raw += 1
                hit_target: str | None = None
                if regime in ("personal", "personal_two_curators"):
                    hit_target = personal_schema.get(key)
                elif regime == "shared":
                    # Personal > Shared precedence (ADR-0002).
                    hit_target = personal_schema[key] if key in personal_schema else shared_schema.get(key)

                if hit_target is not None:
                    reused_schema += 1
                    if (row.get("matched_field") or "").strip().lower() != hit_target.strip().lower():
                        conflicts += 1
                    if hit_target:
                        row["curator_field"] = hit_target
                        row["status"] = "accepted"
                    else:
                        row["status"] = "rejected"
                else:
                    manual_schema += 1
                    # Curator resolves the pending column and remembers the decision;
                    # ground truth with no correct field is remembered as a rejection
                    # (""), as the app remembers and re-applies a reject.
                    if external_gt and col in oracle[name]:
                        resolved: str | None = ref_target
                    else:
                        resolved = ref_target or row.get("matched_field") or None
                    if regime in ("personal", "personal_two_curators", "shared") and resolved is not None:
                        personal_schema[key] = resolved
                        # In the Shared regime, admin promotes Curator A's confirmed
                        # rules after Study 5 so Curator B inherits them on Studies 6..N.
                        if regime == "shared" and not curator_is_b:
                            shared_schema[key] = resolved
                evaluated_rows.append(row)

            # Evaluate pre-manual-review predictions (engine auto + KB-applied
            # decisions) against the reference oracle using our fixed evaluator.
            eval_res = evaluate_accuracy(name, evaluated_rows, oracle[name])

            onto_pending = reused_onto = 0
            for o in onto_rows:
                if o.get("status") == "accepted":
                    continue
                onto_pending += 1
                okey = (ts, ld_repo.ontology_key(o.get("field_name") or "", o.get("raw_value") or ""))
                ohit = None
                if regime in ("personal", "personal_two_curators"):
                    ohit = personal_onto.get(okey)
                elif regime == "shared":
                    ohit = personal_onto.get(okey) or shared_onto.get(okey)
                if ohit is not None:
                    reused_onto += 1
                elif regime in ("personal", "personal_two_curators", "shared"):
                    term = o.get("ontology_term") or o.get("raw_value")
                    oid = o.get("ontology_id")
                    personal_onto[okey] = (str(term), oid)
                    if regime == "shared" and not curator_is_b:
                        shared_onto[okey] = (str(term), oid)

            tot_cols += len(schema_rows)
            tot_auto += auto_cols
            tot_pending_raw += pending_raw
            tot_reused_schema += reused_schema
            tot_manual_schema += manual_schema
            tot_conflicts += conflicts
            tot_onto_pending += onto_pending
            tot_reused_onto += reused_onto
            tot_tp += eval_res["tp"]
            tot_fp += eval_res["fp"]
            tot_fn += eval_res["fn"]
            tot_tn += eval_res["tn"]
            tot_wrong_target += eval_res["wrong_target"]
            tot_evaluated += eval_res["evaluated_columns"]

            per_study.append(
                {
                    "study_index": idx + 1,
                    "table": name,
                    "curator": "B" if curator_is_b else "A",
                    "columns": len(schema_rows),
                    "engine_auto": auto_cols,
                    "pending_before_kb": pending_raw,
                    "kb_reused_schema": reused_schema,
                    "manual_review_schema": manual_schema,
                    "conflict_overrides": conflicts,
                    "reuse_rate_of_pending_pct": round(
                        (reused_schema / pending_raw * 100.0) if pending_raw else 0.0, 2
                    ),
                    "onto_pending_before_kb": onto_pending,
                    "kb_reused_onto": reused_onto,
                    "precision": eval_res["precision"],
                    "recall": eval_res["recall"],
                    "f1": eval_res["f1"],
                    "accuracy": eval_res["accuracy"],
                    "wrong_target": eval_res["wrong_target"],
                }
            )

        precision = tot_tp / (tot_tp + tot_fp) if (tot_tp + tot_fp) else 0.0
        recall = tot_tp / (tot_tp + tot_fn) if (tot_tp + tot_fn) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        error_rate = tot_wrong_target / tot_evaluated if tot_evaluated else 0.0
        second_half = per_study[split_idx:]
        second_half_pending = sum(r["pending_before_kb"] for r in second_half)
        second_half_reused = sum(r["kb_reused_schema"] for r in second_half)

        return {
            "regime": regime,
            "total_columns": tot_cols,
            "engine_auto_accepted": tot_auto,
            "pending_before_kb": tot_pending_raw,
            "kb_reused_schema": tot_reused_schema,
            "manual_review_schema": tot_manual_schema,
            "schema_pending_reduction_pct": round(
                (tot_reused_schema / tot_pending_raw * 100.0) if tot_pending_raw else 0.0, 2
            ),
            "second_half_pending": second_half_pending,
            "second_half_reused": second_half_reused,
            "second_half_reduction_pct": round(
                (second_half_reused / second_half_pending * 100.0) if second_half_pending else 0.0, 2
            ),
            "conflict_overrides": tot_conflicts,
            "onto_pending_before_kb": tot_onto_pending,
            "kb_reused_onto": tot_reused_onto,
            "micro_precision": round(precision, 4),
            "micro_recall": round(recall, 4),
            "micro_f1": round(f1, 4),
            "wrong_target_count": tot_wrong_target,
            "wrong_target_error_rate": round(error_rate, 4),
            "per_study": per_study,
            "learned_schema_keys": set(personal_schema_a) | set(shared_schema),
        }

    off = _simulate("off")
    personal = _simulate("personal")
    personal_two = _simulate("personal_two_curators")
    shared = _simulate("shared")

    # Quantify cross-schema collision risk avoided by target_schema scoping
    # (CPTAC learned keys vs cMD table columns).
    learned = personal.pop("learned_schema_keys")
    off.pop("learned_schema_keys", None)
    personal_two.pop("learned_schema_keys", None)
    shared.pop("learned_schema_keys", None)
    cptac_keys = {k for _ts, k in learned}
    cmd_keys = {ld_repo.schema_key(c) for c in (cmd_columns or []) if c}
    overlapping_keys = sorted(cptac_keys & cmd_keys)
    # A cMD study looks rules up under its own target_schema or the legacy
    # unscoped '' (as learned_decisions.lookup_batch does).
    cmd_ts = ld_repo.normalize_target_schema("cmd")
    scoped_collisions = [
        k for k in overlapping_keys if (cmd_ts, k) in learned or ("", k) in learned
    ]

    regimes = {
        "off": off,
        "personal": personal,
        "personal_two_curators": personal_two,
        "shared": shared,
    }
    accuracy_measured = bool(external_gt)
    if not accuracy_measured:
        for data in regimes.values():
            data.update(dict.fromkeys(_ORACLE_SCORED_REGIME_FIELDS))
            for row in data["per_study"]:
                row.update(dict.fromkeys(_ORACLE_SCORED_STUDY_FIELDS))

    return {
        "oracle_type": oracle_label,
        "accuracy_measured": accuracy_measured,
        "target_schema": target_schema,
        "study_count": len(studies),
        "regimes": regimes,
        "cross_schema_collision_audit": {
            "cptac_learned_keys": len(cptac_keys),
            "cmd_column_keys": len(cmd_keys),
            "unscoped_key_collisions": len(overlapping_keys),
            "scoped_key_collisions": len(scoped_collisions),
            "example_colliding_keys": overlapping_keys[:15],
        },
    }


# ---------------------------------------------------------------------------
# Analysis C: Dictionary-scoped corpus-unit deduplication audit
# ---------------------------------------------------------------------------
def audit_corpus_unit_deduplication() -> dict[str, Any]:
    """Audit declared (schema, field, ontology_layer) mappings vs unique indexed
    Unit objects built by ``app.engine_adapter._field_corpora``."""
    installed_schemas = _schema_registry.available_schemas()
    schema_keys = [s["key"] for s in installed_schemas]

    declared_pairs: list[tuple[str, str, str, str, bool]] = []
    unit_consumers: dict[str, list[dict[str, str]]] = defaultdict(list)
    unit_meta: dict[str, dict[str, Any]] = {}
    per_schema: list[dict[str, Any]] = []

    for key in schema_keys:
        corpora = _field_corpora.field_corpora(key)
        schema_declared = 0
        schema_units_set: set[str] = set()
        for field_name, fc in sorted(corpora.items()):
            for unit in fc.units:
                schema_declared += 1
                schema_units_set.add(unit.key)
                declared_pairs.append(
                    (key, field_name, unit.key, unit.ontology, unit.official is not None)
                )
                unit_consumers[unit.key].append({"schema": key, "field": field_name})
                unit_meta[unit.key] = {
                    "unit_id": unit.key,
                    "ontology": unit.ontology,
                    "root": unit.root,
                    "prop": unit.prop,
                    "fixed_term_count": len(unit.terms),
                    "reuses_official_engine_corpus": unit.official is not None,
                    "official_corpus": "/".join(unit.official) if unit.official else None,
                }
        per_schema.append(
            {
                "schema": key,
                "fields_with_corpus": len(corpora),
                "declared_unit_layers": schema_declared,
                "unique_units_in_schema": len(schema_units_set),
            }
        )

    unique_units = _field_corpora.schema_units(schema_keys)
    declared_total = len(declared_pairs)
    unique_total = len(unique_units)
    official_total = sum(1 for u in unique_units if u.official is not None)
    custom_total = unique_total - official_total
    dedup_ratio = round(declared_total / unique_total, 3) if unique_total else 1.0
    reduction_pct = (
        round((1.0 - unique_total / declared_total) * 100.0, 2) if declared_total else 0.0
    )

    shared_examples = []
    for ukey, consumers in sorted(
        unit_consumers.items(), key=lambda kv: (-len(kv[1]), kv[0])
    ):
        if len(consumers) < 2:
            continue
        shared_examples.append(
            {
                **unit_meta[ukey],
                "consumer_count": len(consumers),
                "consumers": consumers,
            }
        )

    return {
        "schemas_audited": schema_keys,
        "declared_schema_field_unit_mappings": declared_total,
        "unique_units_built": unique_total,
        "official_engine_corpus_units": official_total,
        "custom_indexed_field_units": custom_total,
        "deduplication_ratio": dedup_ratio,
        "reduction_pct": reduction_pct,
        "per_schema": per_schema,
        "shared_unit_examples": shared_examples,
    }


# ---------------------------------------------------------------------------
# Analysis D: Worked real public end-to-end trace (for Figure 1)
# ---------------------------------------------------------------------------
def build_worked_trace(
    adapter: MetaHarmonizerAdapter,
    sample_csv: Path,
    *,
    target_schema: str = "omicsmlprepo_cbio",
    no_egress: bool = True,
) -> dict[str, Any]:
    """Run one complete, real end-to-end trace on a public CSV:
    raw columns -> engine proposals -> simulated memory application ->
    grouped triage -> 4-column provenance labeled export -> SSSOM 1.0 TSV ->
    cBioPortal clinical TSV + LinkML validation."""
    raw_df = pd.read_csv(sample_csv, low_memory=False)
    schema_rows = adapter.harmonize_schema(
        raw_df,
        pd.DataFrame(),
        csv_path=str(sample_csv),
        target_schema=target_schema,
        no_egress=no_egress,
    )
    for row in schema_rows:
        row["decision_source"] = "engine_auto" if row["status"] == "accepted" else None

    onto_rows = run_ontology_mapping(raw_df, schema_rows)
    for row in onto_rows:
        row["decision_source"] = "engine_auto" if row["status"] == "accepted" else None

    # Capture grouped review queue before simulated human/memory decisions.
    triage_before = quantify_grouped_triage(sample_csv.name, schema_rows)
    queue_before = active_learning.build_review_queue(schema_rows)

    # Capture pre-review LinkML gate result on raw engine proposals.
    raw_col_specs = exporter._clinical_column_specs(schema_rows, raw_df)
    raw_cols = [
        exporter._id_spec(
            "PATIENT_ID",
            exporter._id_raw_source(schema_rows, raw_df, "PATIENT_ID", exporter.PATIENT_ID_CANDIDATES),
            "Patient Identifier",
            "Unique patient identifier",
        ),
        exporter._id_spec(
            "SAMPLE_ID",
            exporter._id_raw_source(schema_rows, raw_df, "SAMPLE_ID", exporter.SAMPLE_ID_CANDIDATES),
            "Sample Identifier",
            "Unique sample identifier",
        ),
        *raw_col_specs,
    ]
    pre_cbio_tsv = exporter._write_clinical_tsv(raw_cols, raw_df, {})
    pre_linkml_violations = linkml_gate.validate_clinical_columns(
        exporter._parse_clinical_columns(pre_cbio_tsv)
    )

    # Simulate curator review: 1 remembered personal rule (CASE_ID -> patientId)
    # + human corrections of Stage-3 semantic mistakes (tumor_stage -> tumor_staging_ajcc,
    # overall_survival_months -> OS_MONTHS, vital_status -> OS_STATUS for cBioPortal).
    _human_schema_overrides = {
        "tumor_stage": ("tumor_staging_ajcc", "Corrected Stage-3 semantic proposal (body_site -> tumor_staging_ajcc)"),
        "overall_survival_months": ("OS_MONTHS", "Corrected Stage-3 semantic proposal (vital_status -> OS_MONTHS)"),
        "vital_status": ("OS_STATUS", "Aligned survival status field for cBioPortal 0:LIVING / 1:DECEASED prefixing"),
    }
    reviewed_schema = [dict(r) for r in schema_rows]
    memory_applied: list[str] = []
    human_confirmed: list[str] = []
    for row in reviewed_schema:
        raw_col = row["raw_column"]
        if raw_col in _human_schema_overrides:
            target_field, note = _human_schema_overrides[raw_col]
            row["status"] = "accepted"
            row["decision_source"] = "human"
            row["curator_field"] = target_field
            row["curator_note"] = note
            human_confirmed.append(raw_col)
            continue
        if row["status"] != "pending":
            continue
        if not memory_applied and row.get("matched_field"):
            row["status"] = "accepted"
            row["decision_source"] = "personal_rule"
            row["curator_field"] = row["matched_field"]
            memory_applied.append(raw_col)
        elif row.get("matched_field"):
            row["status"] = "accepted"
            row["decision_source"] = "human"
            row["curator_field"] = row["matched_field"]
            human_confirmed.append(raw_col)

    reviewed_onto = [dict(o) for o in onto_rows]
    for o in reviewed_onto:
        if o["field_name"] == "treatment_type" and o["raw_value"] == "Surgery":
            o["status"] = "accepted"
            o["decision_source"] = "human"
            o["curator_term"] = "Surgery"
            o["curator_id"] = "NCIT:C17173"
        elif o["status"] == "pending" and o.get("ontology_term"):
            o["status"] = "accepted"
            o["decision_source"] = "human"

    # Build provenance labeled export rows + SSSOM 1.0 TSV.
    tool_ver = f"0.4.1@{schema_dicts.engine_ref_fingerprint()}"
    sssom_tsv = exporter.build_sssom_tsv(
        study_id=sample_csv.stem,
        study_name=sample_csv.stem,
        mappings=reviewed_schema,
        ontology_mappings=reviewed_onto,
        target_schema=target_schema,
        schema_version=f"{target_schema}:v1",
        ontology_version=f"{tool_ver}+local",
        tool_version=tool_ver,
    )
    sssom_data_lines = [ln for ln in sssom_tsv.splitlines() if not ln.startswith("#")]
    sssom_rows = list(csv.DictReader(io.StringIO("\n".join(sssom_data_lines)), delimiter="\t"))

    # Build cBioPortal clinical TSV + LinkML controlled-vocabulary check.
    col_specs = exporter._clinical_column_specs(reviewed_schema, raw_df)
    patient_src = exporter._id_raw_source(
        reviewed_schema, raw_df, "PATIENT_ID", exporter.PATIENT_ID_CANDIDATES
    )
    sample_src = exporter._id_raw_source(
        reviewed_schema, raw_df, "SAMPLE_ID", exporter.SAMPLE_ID_CANDIDATES
    )
    cols = [
        exporter._id_spec("PATIENT_ID", patient_src, "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", sample_src, "Sample Identifier", "Unique sample identifier"),
        *col_specs,
    ]
    field_rewrites: dict[str, exporter.FieldRewrites] = {}
    for o in reviewed_onto:
        if o.get("status") != "accepted":
            continue
        term = o.get("curator_term") or o.get("ontology_term")
        if not term:
            continue
        lookup = field_rewrites.setdefault(o["field_name"], exporter.FieldRewrites())
        raw_val = str(o["raw_value"])
        lookup[raw_val] = str(term)
        lookup.ids[raw_val] = str(o.get("curator_id") or o.get("ontology_id") or "")
    rewrites = exporter._rewrites_by_target(field_rewrites)
    cbio_tsv = exporter._write_clinical_tsv(cols, raw_df, rewrites)
    cbio_cols = exporter._parse_clinical_columns(cbio_tsv)
    linkml_violations = linkml_gate.validate_clinical_columns(cbio_cols)

    provenance_counts = Counter(
        r.get("decision_source") or "pending" for r in reviewed_schema + reviewed_onto
    )
    semapv_counts = Counter(r["mapping_justification"] for r in sssom_rows)

    return {
        "sample_file": sample_csv.name,
        "sample_sha256": _file_sha256(sample_csv),
        "target_schema": target_schema,
        "rows": int(len(raw_df)),
        "columns": int(len(raw_df.columns)),
        "raw_columns": list(raw_df.columns),
        "schema_proposals": [
            {
                "raw_column": r["raw_column"],
                "matched_field": r["matched_field"],
                "confidence_score": r["confidence_score"],
                "stage": r["stage"],
                "method": r["method"],
                "initial_status": r["status"],
            }
            for r in schema_rows
        ],
        "ontology_mappings_count": len(onto_rows),
        "ontology_sample_rows": onto_rows[:10],
        "grouped_triage_before_review": triage_before,
        "review_queue_order": [
            {
                "raw_column": q["raw_column"],
                "group_key": q["group_key"],
                "group_size": q["group_size"],
                "confidence_score": q["confidence_score"],
            }
            for q in queue_before
        ],
        "simulated_memory_applied": memory_applied,
        "simulated_human_confirmed": human_confirmed,
        "provenance_breakdown": dict(provenance_counts),
        "sssom_row_count": len(sssom_rows),
        "sssom_justification_breakdown": dict(semapv_counts),
        "sssom_preview_lines": sssom_tsv.splitlines()[:25],
        "_sssom_tsv": sssom_tsv,
        "cbioportal_exported_columns": list(cbio_cols.keys()),
        "linkml_violations_before_review": len(pre_linkml_violations),
        "linkml_ok": len(linkml_violations) == 0,
        "linkml_violations_count": len(linkml_violations),
    }


def _metric(value: float | None, spec: str = ".4f") -> str:
    """Format a metric, or ``n/a`` when it was not measured."""
    return "n/a" if value is None else format(value, spec)


def _render_markdown(results: dict[str, Any]) -> str:
    meta = results["metadata"]
    lines = [
        "# MetaHarmonizerApp — Application Note Empirical Evaluation",
        "",
        f"- Generated (UTC): `{meta['generated_at']}`",
        f"- Engine ref: `{meta['engine']['engine_ref']}` (`{meta['engine']['wheel_name']}`, SHA-256 `{meta['engine']['wheel_sha256'][:16]}...`)",
        f"- No-egress mode: `{meta['no_egress']}`",
        f"- Target schema (CPTAC): `{meta['target_schema']}`",
        "",
    ]

    if results.get("corpus_unit_deduplication"):
        c = results["corpus_unit_deduplication"]
        lines.extend(
            [
                "## 1. Dictionary-Scoped Corpus-Unit Deduplication",
                "",
                f"- Schemas audited: `{', '.join(c['schemas_audited'])}`",
                f"- Declared `(schema, field, ontology_layer)` mappings: **{c['declared_schema_field_unit_mappings']}**",
                f"- Unique indexed `Unit` objects: **{c['unique_units_built']}** "
                f"({c['official_engine_corpus_units']} official engine corpora + "
                f"{c['custom_indexed_field_units']} custom field units)",
                f"- Deduplication ratio: **{c['deduplication_ratio']}x** "
                f"(**{c['reduction_pct']}%** fewer indexed corpora)",
                "",
                "| Shared Unit | Ontology | Consumers | Fields |",
                "|---|---|---:|---|",
            ]
        )
        for ex in c["shared_unit_examples"][:8]:
            fields_str = ", ".join(f"{x['schema']}.{x['field']}" for x in ex["consumers"])
            lines.append(
                f"| `{ex['unit_id']}` | `{ex['ontology']}` | {ex['consumer_count']} | {fields_str} |"
            )
        lines.append("")

    if results.get("grouped_triage"):
        gt = results["grouped_triage"]
        agg = gt["aggregate"]
        lines.extend(
            [
                "## 2. Rank-Stable Grouped Triage Quantification",
                "",
                f"- Tables evaluated: **{agg['tables']}** ({agg['total_columns']} total columns)",
                f"- Pending columns: **{agg['pending_columns']}** across **{agg['target_groups']}** target groups",
                f"- Multi-column batchable groups: **{agg['batchable_groups']}** "
                f"(covering **{agg['columns_in_batchable_groups']}** pending columns)",
                f"- Overall batch compression ratio: **{agg['batch_compression_ratio']}x** "
                f"(**{agg['click_reduction_pct']}%** batch click reduction)",
                f"- Rank-scatter events avoided vs naive confidence re-sorting: "
                f"**{agg['rank_scatter_events_avoided']}** / {agg['evaluated_multi_groups']} multi-member groups "
                f"(total rank displacement avoided: **{agg['naive_total_rank_displacement']}** positions; "
                f"rank-stable scatter events: **{agg['rank_scatter_events_stable']}**)",
                "",
                "| Table | Cols | Pending | Groups | Batchable | Compression | Scatter Avoided |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in gt["per_table"]:
            lines.append(
                f"| `{row['table']}` | {row['total_columns']} | {row['pending_columns']} | "
                f"{row['target_groups']} | {row['batchable_groups']} | "
                f"{row['batch_compression_ratio']}x | {row['rank_scatter_events_avoided']} |"
            )
        lines.append("")

    if results.get("reuse_ablation"):
        ra = results["reuse_ablation"]
        lines.extend(
            [
                "## 3. Cross-Study Decision-Reuse Ablation (Study 1 -> N)",
                "",
                f"- Studies: **{ra['study_count']}** (oracle: `{ra['oracle_type']}`)",
            ]
        )
        if not ra["accuracy_measured"]:
            lines.append(
                "- Conflicts, Micro F1 and Error Rate: not measured. Without external ground "
                "truth the oracle is the engine's own highest-confidence target per column, so "
                "scoring against it would only measure self-agreement. Real accuracy requires "
                "re-running with external ground truth (`--ground-truth`)."
            )
        lines.extend(
            [
                "",
                "| Regime | Total Cols | Pending (Raw) | KB Reused (Schema) | Manual Needed | Pending Reduction | Studies 6-10 Reduction | KB Reused (Onto) | Conflicts | Micro F1 | Error Rate |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for key in ("off", "personal", "personal_two_curators", "shared"):
            r = ra["regimes"][key]
            lines.append(
                f"| `{key}` | {r['total_columns']} | {r['pending_before_kb']} | "
                f"{r['kb_reused_schema']} | {r['manual_review_schema']} | "
                f"{r['schema_pending_reduction_pct']}% | {r['second_half_reduction_pct']}% | "
                f"{r['kb_reused_onto']}/{r['onto_pending_before_kb']} | "
                f"{_metric(r['conflict_overrides'], 'd')} | {_metric(r['micro_f1'])} | "
                f"{_metric(r['wrong_target_error_rate'])} |"
            )
        cs = ra["cross_schema_collision_audit"]
        lines.extend(
            [
                "",
                f"- Cross-schema collision audit (`{ra['target_schema']}` vs `cmd`): "
                f"**{cs['unscoped_key_collisions']}** overlapping normalized keys would collide without "
                f"`target_schema` scoping → **{cs['scoped_key_collisions']}** collisions with scoped KB.",
                "",
            ]
        )

    if results.get("worked_trace"):
        wt = results["worked_trace"]
        lines.extend(
            [
                "## 4. Worked Public End-to-End Trace (Figure 1 Reference)",
                "",
                f"- Input: `{wt['sample_file']}` ({wt['rows']} rows × {wt['columns']} columns, target `{wt['target_schema']}`)",
                f"- Schema proposals: {len(wt['schema_proposals'])} columns; "
                f"ontology mappings: {wt['ontology_mappings_count']} unique value rows",
                f"- Provenance breakdown: `{json.dumps(wt['provenance_breakdown'])}`",
                f"- SSSOM 1.0 TSV: **{wt['sssom_row_count']}** mapping rows "
                f"(`{json.dumps(wt['sssom_justification_breakdown'])}`)",
                f"- cBioPortal clinical TSV exported columns: **{len(wt['cbioportal_exported_columns'])}**; "
                f"LinkML vocabulary gate: **{wt['linkml_violations_before_review']} violations before review → "
                f"{wt['linkml_violations_count']} after review** (ok=`{wt['linkml_ok']}`)",
                "",
            ]
        )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

    parser = argparse.ArgumentParser(
        description="Run reproducible empirical benchmarks for the Bioinformatics Application Note."
    )
    parser.add_argument(
        "--tables-dir",
        type=Path,
        default=None,
        help="Directory of CPTAC source CSVs (e.g. 10 tables, 569 columns).",
    )
    parser.add_argument(
        "--cmd-file",
        type=Path,
        default=None,
        help="Optional curatedMetagenomicData CSV (e.g. AsnicarF_2017.csv).",
    )
    parser.add_argument(
        "--target-schema",
        default="omicsmlprepo_cbio",
        help="Target schema key for CPTAC tables (default: omicsmlprepo_cbio).",
    )
    parser.add_argument(
        "--ground-truth",
        type=Path,
        default=None,
        help=(
            "Curator ground-truth CSV for the CPTAC tables with columns "
            "table,raw_column,correct_field (table = file name in --tables-dir; empty "
            "correct_field = no correct field). Without it, accuracy and conflict "
            "overrides are not measured."
        ),
    )
    parser.add_argument(
        "--sample-file",
        type=Path,
        default=DEFAULT_SAMPLE,
        help="Public sample CSV for the worked end-to-end trace.",
    )
    parser.add_argument(
        "--allow-egress",
        action="store_true",
        help="Allow outbound NCI EVS REST lookups (default: strict no-egress mode).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=BACKEND_DIR / "benchmarks" / "application_note",
        help="Directory to write JSON, CSV, and Markdown outputs.",
    )
    args = parser.parse_args(argv)
    no_egress = not args.allow_egress
    try:
        external_gt = load_ground_truth(args.ground_truth) if args.ground_truth else None
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    t0 = time.perf_counter()
    adapter = MetaHarmonizerAdapter(mode="manual")

    # C. Dictionary-scoped corpus-unit deduplication audit
    corpus_audit = audit_corpus_unit_deduplication()

    # Run real engine on CPTAC tables + optional cMD table
    cptac_files: list[Path] = []
    if args.tables_dir and args.tables_dir.is_dir():
        cptac_files = sorted(
            p for p in args.tables_dir.glob("*.csv") if not p.name.startswith("._")
        )
    if external_gt and not cptac_files:
        parser.error("--ground-truth needs the CPTAC tables in --tables-dir")

    cptac_runs: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]] = []
    triage_rows: list[dict[str, Any]] = []

    for csv_path in cptac_files:
        t_table = time.perf_counter()
        raw_df = pd.read_csv(csv_path, low_memory=False)
        schema_rows = adapter.harmonize_schema(
            raw_df,
            pd.DataFrame(),
            csv_path=str(csv_path),
            target_schema=args.target_schema,
            no_egress=no_egress,
        )
        onto_rows = run_ontology_mapping(raw_df, schema_rows)
        cptac_runs.append((csv_path.name, schema_rows, onto_rows))
        triage = quantify_grouped_triage(csv_path.name, schema_rows)
        triage["target_schema"] = args.target_schema
        triage["elapsed_sec"] = round(time.perf_counter() - t_table, 2)
        triage_rows.append(triage)
        print(
            f"[eval] {csv_path.name}: {len(schema_rows)} cols, "
            f"pending={triage['pending_columns']}, groups={triage['target_groups']}, "
            f"scatter_avoided={triage['rank_scatter_events_avoided']} ({triage['elapsed_sec']}s)"
        )

    cmd_columns: list[str] = []
    if args.cmd_file and args.cmd_file.is_file():
        t_cmd = time.perf_counter()
        cmd_df = pd.read_csv(args.cmd_file, low_memory=False)
        cmd_columns = [str(c) for c in cmd_df.columns]
        cmd_schema_rows = adapter.harmonize_schema(
            cmd_df,
            pd.DataFrame(),
            csv_path=str(args.cmd_file),
            target_schema="cmd",
            no_egress=no_egress,
        )
        cmd_triage = quantify_grouped_triage(args.cmd_file.name, cmd_schema_rows)
        cmd_triage["target_schema"] = "cmd"
        cmd_triage["elapsed_sec"] = round(time.perf_counter() - t_cmd, 2)
        triage_rows.append(cmd_triage)
        print(
            f"[eval] {args.cmd_file.name} (cmd): {len(cmd_schema_rows)} cols, "
            f"pending={cmd_triage['pending_columns']}, groups={cmd_triage['target_groups']}, "
            f"scatter_avoided={cmd_triage['rank_scatter_events_avoided']} ({cmd_triage['elapsed_sec']}s)"
        )

    # Aggregate grouped triage
    grouped_triage_out: dict[str, Any] | None = None
    if triage_rows:
        tot_cols = sum(r["total_columns"] for r in triage_rows)
        tot_auto = sum(r["auto_accepted"] for r in triage_rows)
        tot_pending = sum(r["pending_columns"] for r in triage_rows)
        tot_groups = sum(r["target_groups"] for r in triage_rows)
        tot_batchable = sum(r["batchable_groups"] for r in triage_rows)
        tot_batchable_cols = sum(r["columns_in_batchable_groups"] for r in triage_rows)
        tot_eval_multi = sum(r["evaluated_multi_groups"] for r in triage_rows)
        tot_naive_scatter = sum(r["rank_scatter_events_naive"] for r in triage_rows)
        tot_stable_scatter = sum(r["rank_scatter_events_stable"] for r in triage_rows)
        tot_disp = sum(r["naive_total_rank_displacement"] for r in triage_rows)
        grouped_triage_out = {
            "aggregate": {
                "tables": len(triage_rows),
                "total_columns": tot_cols,
                "auto_accepted": tot_auto,
                "pending_columns": tot_pending,
                "target_groups": tot_groups,
                "batchable_groups": tot_batchable,
                "columns_in_batchable_groups": tot_batchable_cols,
                "batch_compression_ratio": round(tot_pending / tot_groups, 3) if tot_groups else 1.0,
                "click_reduction_pct": round((1.0 - tot_groups / tot_pending) * 100.0, 2) if tot_pending else 0.0,
                "evaluated_multi_groups": tot_eval_multi,
                "rank_scatter_events_naive": tot_naive_scatter,
                "rank_scatter_events_stable": tot_stable_scatter,
                "rank_scatter_events_avoided": tot_naive_scatter - tot_stable_scatter,
                "naive_total_rank_displacement": tot_disp,
            },
            "per_table": triage_rows,
        }

    # A. Cross-study reuse ablation
    reuse_out = (
        run_reuse_ablation(
            cptac_runs,
            target_schema=args.target_schema,
            cmd_columns=cmd_columns,
            external_gt=external_gt,
        )
        if cptac_runs
        else None
    )

    # D. Worked public end-to-end trace
    worked_trace = (
        build_worked_trace(
            adapter,
            args.sample_file,
            target_schema=args.target_schema,
            no_egress=no_egress,
        )
        if args.sample_file and args.sample_file.is_file()
        else None
    )

    all_inputs = list(cptac_files)
    if args.cmd_file and args.cmd_file.is_file():
        all_inputs.append(args.cmd_file)

    results = {
        "metadata": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "engine": _wheel_info(),
            "target_schema": args.target_schema,
            "no_egress": no_egress,
            "input_table_count": len(all_inputs),
            "input_manifest_sha256": _manifest_sha256(all_inputs) if all_inputs else "",
        },
        "corpus_unit_deduplication": corpus_audit,
        "grouped_triage": grouped_triage_out,
        "reuse_ablation": reuse_out,
        "worked_trace": worked_trace,
    }

    worked_sssom_tsv = worked_trace.pop("_sssom_tsv", "") if worked_trace else ""

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "results.json"
    md_path = args.out_dir / "SUMMARY.md"
    json_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_render_markdown(results), encoding="utf-8")

    if grouped_triage_out:
        pd.DataFrame(grouped_triage_out["per_table"]).to_csv(
            args.out_dir / "grouped_triage.csv", index=False
        )
    if reuse_out:
        ablation_rows = []
        for regime, data in reuse_out["regimes"].items():
            for row in data["per_study"]:
                ablation_rows.append({"regime": regime, **row})
        pd.DataFrame(ablation_rows).to_csv(
            args.out_dir / "reuse_ablation.csv", index=False
        )
    if worked_sssom_tsv:
        (args.out_dir / "worked_trace.sssom.tsv").write_text(
            worked_sssom_tsv, encoding="utf-8"
        )

    print(f"[eval] wrote {json_path} and {md_path} in {results['metadata']['elapsed_seconds']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
