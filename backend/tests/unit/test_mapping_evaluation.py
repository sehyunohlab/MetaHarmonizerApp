"""Unit tests for the mapping-accuracy evaluator (pure, no DB)."""

from __future__ import annotations

from app.services.mapping_evaluation import evaluate_accuracy


def test_empty_mappings_returns_error():
    assert "error" in evaluate_accuracy("s1", [], {"a": "age"})


def test_precision_recall_f1():
    mappings = [
        {"raw_column": "AGE", "matched_field": "age", "confidence_score": 0.9},   # TP
        {"raw_column": "SEX", "matched_field": "gender", "confidence_score": 0.8},  # FP+FN (wrong target)
        {"raw_column": "DOB", "matched_field": "", "confidence_score": 0.0},        # FN
        {"raw_column": "NOTE", "matched_field": "notes", "confidence_score": 0.5},  # FP (no truth)
        {"raw_column": "EXTRA", "matched_field": "", "confidence_score": 0.0},      # TN
    ]
    ground_truth = {
        "AGE": "age",
        "SEX": "sex",
        "DOB": "birth_date",
        "NOTE": "",
        "EXTRA": "",
    }
    res = evaluate_accuracy("s1", mappings, ground_truth)

    assert (res["tp"], res["fp"], res["fn"], res["tn"]) == (1, 2, 2, 1)
    assert res["wrong_target"] == 1
    assert res["precision"] == round(1 / 3, 4)
    assert res["recall"] == round(1 / 3, 4)
    assert res["f1"] == round(1 / 3, 4)
    assert res["accuracy"] == round(2 / 5, 4)
    assert res["evaluated_columns"] == 5


def test_one_correct_and_one_wrong_target_penalizes_recall():
    """Regression guard: 1 correct + 1 wrong mapping must report recall=0.5, not 1.0."""
    mappings = [
        {"raw_column": "AGE", "matched_field": "age", "confidence_score": 0.95},
        {"raw_column": "SEX", "matched_field": "gender", "confidence_score": 0.85},
    ]
    ground_truth = {"AGE": "age", "SEX": "sex"}

    res = evaluate_accuracy("s1", mappings, ground_truth)

    assert res["tp"] == 1
    assert res["fp"] == 1
    assert res["fn"] == 1
    assert res["tn"] == 0
    assert res["wrong_target"] == 1
    assert res["precision"] == 0.5
    assert res["recall"] == 0.5
    assert res["f1"] == 0.5
    assert res["accuracy"] == 0.5
    assert res["evaluated_columns"] == 2
    by_col = {row["column"]: row for row in res["per_column"]}
    assert by_col["AGE"]["result"] == "TP"
    assert by_col["SEX"]["result"] == "FP_FN"


def test_curator_field_overrides_matched_field():
    mappings = [
        {"raw_column": "AGE", "matched_field": "wrong", "curator_field": "age",
         "confidence_score": 0.9},
    ]
    res = evaluate_accuracy("s1", mappings, {"AGE": "age"})
    assert res["tp"] == 1 and res["fp"] == 0 and res["fn"] == 0 and res["wrong_target"] == 0
    assert res["recall"] == 1.0 and res["accuracy"] == 1.0


def test_rejected_mappings_count_as_unpredicted():
    mappings = [
        {"raw_column": "NOTE", "matched_field": "body_site", "status": "rejected", "confidence_score": 0.65},
        {"raw_column": "AGE", "matched_field": "age", "status": "accepted", "confidence_score": 0.95},
        {"raw_column": "STAGE", "matched_field": "body_site", "status": "rejected", "confidence_score": 0.71},
    ]
    ground_truth = {"NOTE": "", "AGE": "age", "STAGE": "tumor_staging_ajcc"}
    res = evaluate_accuracy("s1", mappings, ground_truth)
    assert (res["tp"], res["fp"], res["fn"], res["tn"]) == (1, 0, 1, 1)
    assert res["wrong_target"] == 0
    assert res["precision"] == 1.0
    assert res["recall"] == 0.5
