"""Unit tests for the Application Note evaluation suite helpers."""

from __future__ import annotations

import json

import pytest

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
    # Curator B starts at Study 2 (index 1) and inherits Curator A's promoted shared rule!
    assert res["regimes"]["shared"]["kb_reused_schema"] == 1
    assert res["regimes"]["shared"]["second_half_reduction_pct"] == 100.0
    assert res["cross_schema_collision_audit"]["unscoped_key_collisions"] == 1
    assert res["cross_schema_collision_audit"]["scoped_key_collisions"] == 0


@pytest.mark.parametrize("target_schema", ["cmd", ""])
def test_scoped_collisions_count_rules_a_cmd_lookup_would_still_see(target_schema):
    studies = [
        (
            "s1.csv",
            [{"raw_column": "Age", "matched_field": "age", "confidence_score": 0.6, "status": "pending"}],
            [],
        )
    ]
    res = eval_an.run_reuse_ablation(studies, target_schema=target_schema, cmd_columns=["age"])

    assert res["cross_schema_collision_audit"]["unscoped_key_collisions"] == 1
    assert res["cross_schema_collision_audit"]["scoped_key_collisions"] == 1


def test_reuse_ablation_scores_accuracy_only_against_external_ground_truth():
    # Every engine proposal is wrong, yet each one is the engine's own consensus.
    studies = [
        (
            "s1.csv",
            [
                {"raw_column": "gender", "matched_field": "body_site", "confidence_score": 0.6, "status": "pending"},
                {"raw_column": "tumour_site", "matched_field": "sex", "confidence_score": 0.9, "status": "accepted"},
                {"raw_column": "notes", "matched_field": "comment", "confidence_score": 0.3, "status": "pending"},
            ],
            [],
        ),
        (
            "s2.csv",
            [{"raw_column": "gender", "matched_field": "body_site", "confidence_score": 0.6, "status": "pending"}],
            [],
        ),
    ]

    unscored = eval_an.run_reuse_ablation(studies, target_schema="omicsmlprepo_cbio")
    assert unscored["accuracy_measured"] is False
    for regime in unscored["regimes"].values():
        assert regime["conflict_overrides"] is None
        assert regime["micro_f1"] is None
        assert regime["wrong_target_error_rate"] is None
        assert {row["f1"] for row in regime["per_study"]} == {None}

    # "notes" has no ground truth, so it is left out of the scored columns.
    truth = {"s1.csv": {"gender": "sex", "tumour_site": "body_site"}, "s2.csv": {"gender": "sex"}}
    scored = eval_an.run_reuse_ablation(studies, target_schema="omicsmlprepo_cbio", external_gt=truth)
    assert scored["oracle_type"] == "external_manual_ground_truth"
    assert scored["accuracy_measured"] is True
    off, personal = scored["regimes"]["off"], scored["regimes"]["personal"]
    assert (off["micro_f1"], off["wrong_target_error_rate"]) == (0.0, 1.0)
    # Study 1's remembered decision overrides the engine and corrects Study 2.
    assert personal["conflict_overrides"] == 1
    assert (personal["micro_f1"], personal["wrong_target_error_rate"]) == (0.3333, 0.6667)


def test_ground_truth_rejection_is_remembered_and_reused_as_a_true_negative():
    # The engine proposes a field for "notes" in both tables, but no field is correct.
    pending_notes = {"raw_column": "notes", "matched_field": "comment", "confidence_score": 0.3, "status": "pending"}
    studies = [("s1.csv", [dict(pending_notes)], []), ("s2.csv", [dict(pending_notes)], [])]
    truth = {"s1.csv": {"notes": ""}, "s2.csv": {"notes": ""}}

    res = eval_an.run_reuse_ablation(studies, target_schema="omicsmlprepo_cbio", external_gt=truth)

    assert res["regimes"]["off"]["per_study"][1]["accuracy"] == 0.0
    for regime in ("personal", "shared"):
        reused = res["regimes"][regime]
        # Study 2 reuses Study 1's rejection, overriding the engine's proposal.
        assert (reused["kb_reused_schema"], reused["conflict_overrides"]) == (1, 1)
        assert reused["per_study"][1]["accuracy"] == 1.0


def test_ground_truth_needs_its_columns_and_must_match_the_evaluated_tables(tmp_path, capsys):
    good = tmp_path / "truth.csv"
    good.write_text("table,raw_column,correct_field\ns1.csv,gender,sex\ns1.csv,notes,\n", encoding="utf-8")
    assert eval_an.load_ground_truth(good) == {"s1.csv": {"gender": "sex", "notes": ""}}

    bad = tmp_path / "bad.csv"
    bad.write_text("table,column,field\ns1.csv,gender,sex\n", encoding="utf-8")
    with pytest.raises(ValueError, match="correct_field, raw_column"):
        eval_an.load_ground_truth(bad)
    with pytest.raises(SystemExit):
        eval_an.main(["--ground-truth", str(bad)])
    assert "missing column(s) correct_field, raw_column" in capsys.readouterr().err

    studies = [
        (
            "s1.csv",
            [{"raw_column": "gender", "matched_field": "sex", "confidence_score": 0.9, "status": "pending"}],
            [],
        )
    ]
    with pytest.raises(ValueError, match="s1.csv/genre"):
        eval_an.run_reuse_ablation(studies, target_schema="cmd", external_gt={"s1.csv": {"genre": "sex"}})


def test_published_summary_is_the_rendering_of_published_results():
    out_dir = eval_an.BACKEND_DIR / "benchmarks" / "application_note"
    results = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))

    assert eval_an._render_markdown(results) == (out_dir / "SUMMARY.md").read_text(encoding="utf-8")
