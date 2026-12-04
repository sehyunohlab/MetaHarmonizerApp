"""Unit tests for the Application Note evaluation suite helpers."""

from __future__ import annotations

from scripts import eval_application_note as eval_an


def test_quantify_grouped_triage_counts_exact_rank_scatter_events_avoided():
    """Accepting the lowest-confidence member of group 'sex' (0.40, 0.85) would
    make naive confidence re-sorting scatter 'sex' behind group 'age' (0.60),
    whereas rank-stable grouped triage keeps 'sex' anchored at index 0."""
    mappings = [
        {"raw_column": "c_sex_low", "matched_field": "sex", "confidence_score": 0.40, "status": "pending"},
        {"raw_column": "c_sex_hi", "matched_field": "sex", "confidence_score": 0.85, "status": "pending"},
        {"raw_column": "c_age", "matched_field": "age", "confidence_score": 0.60, "status": "pending"},
        {"raw_column": "c_auto", "matched_field": "patient_id", "confidence_score": 0.99, "status": "accepted"},
    ]
    res = eval_an.quantify_grouped_triage("synthetic.csv", mappings)

    assert res["total_columns"] == 4
    assert res["pending_columns"] == 3
    assert res["target_groups"] == 2
    assert res["batchable_groups"] == 1
    assert res["columns_in_batchable_groups"] == 2
    assert res["rank_scatter_events_naive"] == 1
    assert res["rank_scatter_events_stable"] == 0
    assert res["rank_scatter_events_avoided"] == 1
    assert res["naive_total_rank_displacement"] == 1


def test_reuse_ablation_measures_personal_shared_and_cross_schema_collisions():
    studies = [
        (
            "s1.csv",
            [
                {"raw_column": "gender_raw", "matched_field": "sex", "confidence_score": 0.6, "status": "pending"},
                {"raw_column": "age_col", "matched_field": "age", "confidence_score": 0.95, "status": "accepted"},
            ],
            [],
        ),
        (
            "s2.csv",
            [
                {"raw_column": "gender_raw", "matched_field": "other", "confidence_score": 0.5, "status": "pending"},
                {"raw_column": "age_col", "matched_field": "age", "confidence_score": 0.95, "status": "accepted"},
            ],
            [],
        ),
    ]
    res = eval_an.run_reuse_ablation(
        studies,
        target_schema="omicsmlprepo_cbio",
        cmd_columns=["gender_raw", "body_site"],
    )

    assert res["regimes"]["off"]["kb_reused_schema"] == 0
    assert res["regimes"]["personal"]["kb_reused_schema"] == 1
    assert res["regimes"]["personal"]["conflict_overrides"] == 1
    # Curator B starts at Study 2 (index 1) and inherits Curator A's promoted shared rule!
    assert res["regimes"]["shared"]["kb_reused_schema"] == 1
    assert res["regimes"]["shared"]["second_half_reduction_pct"] == 100.0
    assert res["cross_schema_collision_audit"]["unscoped_key_collisions"] == 1
    assert res["cross_schema_collision_audit"]["scoped_key_collisions"] == 0
