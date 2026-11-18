from __future__ import annotations

import json
import pytest

from edara.framework.bench.decomposed_eval import (
    DIMENSIONS,
    SCHEMA_VERSION,
    aggregate_bidirectional,
    build_pairwise_prompts,
    evaluate_pair,
    project_artifact_card,
    summarize_cohort,
)
from edara.framework.domain.contracts import FrameworkError
from tests.framework.test_preflight_audit import _base_plan_payload


def test_project_artifact_card_supports_idea_method_proposal_and_plan():
    plan = _base_plan_payload()
    card = project_artifact_card("experiment_plan", plan, case_id="case-1", label="E")
    assert card["kind"] == "experiment_plan"
    assert card["case_id"] == "case-1"
    assert "length_matched_control" in card["controls"]
    assert "calibration_error" in " ".join(card["metrics"])
    assert card["alternative_explanations"] == ["Length confounds may inflate calibration differences."]

    idea_card = project_artifact_card(
        "idea",
        {
            "title": "Idea X",
            "mechanism": "Sparse routing isolates confound.",
            "prediction": "Improves accuracy.",
            "falsifier": "Fails if flat.",
        },
    )
    assert idea_card["hypothesis"] == "Improves accuracy."
    assert idea_card["falsification"] == "Fails if flat."

    with pytest.raises(FrameworkError, match="Unsupported card artifact kind"):
        project_artifact_card("unknown_kind", {"a": 1})


def test_bidirectional_aggregation_handles_swap_consensus_tie_and_position_bias():
    # Candidate A wins consistently in both directions (forward A wins, reversed B wins -> swapped A wins).
    fwd_win = {
        "dimensions": {d: "A" for d in DIMENSIONS},
        "overall": "A",
        "rationale": "Candidate A has clearer controls.",
    }
    rev_win = {
        "dimensions": {d: "B" for d in DIMENSIONS},
        "overall": "B",
        "rationale": "Candidate B (actually A) has clearer controls.",
    }
    win_res = aggregate_bidirectional(fwd_win, rev_win)
    assert win_res["schema_version"] == SCHEMA_VERSION
    assert win_res["overall"] == "win"
    assert win_res["score_sum_delta"] == 5.0

    # Pure position bias: judge picks slot "A" regardless of swap -> unresolved conflict!
    pos_bias = aggregate_bidirectional(fwd_win, fwd_win)
    assert pos_bias["overall"] == "unresolved"
    assert pos_bias["score_sum_delta"] == 0.0
    assert all(item["outcome"] == "unresolved" for item in pos_bias["dimensions"].values())

    # Asymmetric tie: "A" in forward + "tie" in reversed -> win with +0.5 dimension delta.
    rev_tie = {
        "dimensions": {**{d: "tie" for d in DIMENSIONS}, "grounding": "B"},
        "overall": "tie",
        "rationale": "Mostly tied.",
    }
    half_res = aggregate_bidirectional(fwd_win, rev_tie)
    assert half_res["overall"] == "win"
    assert half_res["dimensions"]["grounding"]["delta"] == 1.0
    assert half_res["dimensions"]["testability"]["delta"] == 0.5
    assert half_res["score_sum_delta"] == 3.0


def test_evaluate_pair_strips_identity_labels_and_summarizes_cohort():
    card_a = project_artifact_card("experiment_plan", _base_plan_payload(), case_id="case-1", label="TreatmentArm")
    card_b = project_artifact_card(
        "experiment_plan",
        _base_plan_payload(objective="Baseline naive decoding without confound control."),
        case_id="case-1",
        label="BaselineArm",
    )
    fwd, rev = build_pairwise_prompts(card_a, card_b, topic="Calibration routing")
    assert "TreatmentArm" not in fwd["user"]
    assert "BaselineArm" not in rev["user"]

    def fake_judge(prompt: dict) -> dict:
        payload = json.loads(prompt["user"])
        a_title = payload["candidate_A"]["title"]
        winner = "A" if "held-out cases" in a_title else "B"
        return {
            "dimensions": {d: winner for d in DIMENSIONS},
            "overall": winner,
            "rationale": "Structured confound control wins.",
        }

    pair = evaluate_pair(card_a, card_b, fake_judge, topic="Calibration routing")
    assert pair["overall"] == "win"
    assert pair["case_id"] == "case-1"

    summary = summarize_cohort([pair])
    assert summary["total"] == 1
    assert summary["win"] == 1
    assert summary["net_wins"] == 1.0
    assert summary["mean_score_sum_delta"] == 5.0
