from __future__ import annotations

from copy import deepcopy
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.policy.plan_revision import configure_plan_packet
from edara.framework.research.review_changes import (
    PRESERVATION_PROTOCOL,
    check_design_preservation,
    recommended_revision_fields,
)
from tests.framework.test_preflight_audit import _base_plan_payload


def _plan_revision_packet(target_payload: dict) -> dict:
    payload = {**target_payload, "resource_requirements": {}}
    value = {
        "topic": {"scope_rq_ids": ["rq-1"]},
        "task": {},
        "target": payload,
        "upstream": [{"kind": "proposal", "version_id": "prop-1"}],
        "mandate_version": "mandate-1",
        "evidence": [],
        "materials": [],
        "problems": [],
        "experimental_materials": {
            "target_rq_ids": ["rq-1"],
            "resources": [],
            "resource_inventory": {"entries": []},
        },
        "design_preservation_protocol": PRESERVATION_PROTOCOL,
    }
    return configure_plan_packet(
        value,
        base_version_id="plan-v1",
        version="experiment-plan-design/v3",
    )


def test_design_preservation_blocks_anchor_deletion_and_new_regressions():
    base = _base_plan_payload()
    pkt = _plan_revision_packet(base)

    # Erasing declared alternative_explanations must be blocked as correctable.
    dropped_alt = {
        "base_version_id": "plan-v1",
        "reason": "Remove alternative explanations during revision.",
        "replacements": {"alternative_explanations": []},
    }
    with pytest.raises(FrameworkError) as exc:
        validate_author_payload("experiment_plan", dropped_alt, pkt)
    assert exc.value.code == "design_preservation_violated"
    assert exc.value.diagnostics["correctable"] is True

    # Shrinking discriminating conditions below 2 must be blocked.
    shrunk_cond = {
        "base_version_id": "plan-v1",
        "reason": "Simplify to one condition.",
        "replacements": {"conditions": ["standard_decoding"]},
    }
    with pytest.raises(FrameworkError) as exc2:
        validate_author_payload("experiment_plan", shrunk_cond, pkt)
    assert exc2.value.code == "design_preservation_violated"

    # Introducing a brand-new threshold contradiction between hypothesis and decision_rules must be blocked.
    bad_threshold = {
        "base_version_id": "plan-v1",
        "reason": "Adjust threshold in hypothesis only.",
        "replacements": {
            "hypothesis": "Structured routing reduces calibration error by at least 15% relative to standard decoding.",
        },
    }
    with pytest.raises(FrameworkError) as exc3:
        validate_author_payload("experiment_plan", bad_threshold, pkt)
    assert exc3.value.code == "design_preservation_violated"


def test_design_preservation_permits_coherent_multifield_repair_and_in_place_clarification():
    # Start from a plan with 1 unaddressed alternative explanation and fix it coherently across coupled fields.
    base = _base_plan_payload(
        alternative_explanations=[
            "Length confounds may inflate calibration differences.",
            "Ordering bias across prompt templates may affect scores.",
        ],
    )
    pkt = _plan_revision_packet(base)

    coherent_fix = {
        "base_version_id": "plan-v1",
        "reason": "Clarify threshold in place and add ordering counterbalanced arm and analysis metric.",
        "replacements": {
            "hypothesis": "Structured routing reduces calibration error by at least 8% relative to standard decoding.",
            "conditions": [
                "standard_decoding",
                "structured_routing",
                "length_matched_control",
                "ordering_counterbalanced_control",
            ],
            "decision_rules": ["Accept if improvement is at least 8% across length_matched_control and ordering_counterbalanced_control."],
            "analysis": {
                **base["analysis"],
                "interpretation_rules": ["Support hypothesis if structured routing improves by at least 8% over controls."],
            },
        },
    }
    result = validate_author_payload("experiment_plan", coherent_fix, pkt)
    assert "ordering_counterbalanced_control" in result["conditions"]
    check = check_design_preservation("experiment_plan", base, result)
    assert check["preserved"] is True


def test_idea_preservation_protects_bound_gap_and_experiment_unit():
    base_idea = {
        "gap_id": "gap-1",
        "rq_ids": ["rq-1"],
        "mechanism_ids": ["mech-1"],
        "experiment": {
            "hypothesis": "Method improves accuracy.",
            "manipulation": "Toggle routing.",
            "factors": [{"name": "routing", "levels": ["off", "on"]}],
            "conditions": [
                {"label": "control", "factor_levels": {"routing": "off"}},
                {"label": "treatment", "factor_levels": {"routing": "on"}},
            ],
            "baseline": ["control"],
            "primary_outcome": "accuracy",
            "data": ["heldout"],
            "repetitions": 2,
            "analysis_unit": "problem_id",
            "resource_envelope": "1 GPU",
        },
    }
    dropped = deepcopy(base_idea)
    dropped["gap_id"] = "gap-999"
    dropped["experiment"]["analysis_unit"] = "token_id"
    res = check_design_preservation("idea", base_idea, dropped)
    assert res["preserved"] is False
    assert {item["field"] for item in res["removed_anchors"]} == {"gap_id", "experiment.analysis_unit"}


def test_recommended_revision_fields_maps_problems_and_preflight():
    fields = recommended_revision_fields(
        "experiment_plan",
        problems=[{"criterion": "rubric:att-02", "feedback": [{"artifact_refs": ["packet:/target/payload/protocol/0"]}]}],
        preflight={
            "confound_gaps": [{"field": "alternative_explanations[0]", "kind": "unaddressed_alternative_explanation"}],
            "unverified_entities": [{"field": "objective", "entity": "ExternalBench"}],
        },
    )
    assert "alternative_explanations" in fields
    assert "conditions" in fields
    assert "protocol" in fields
    assert "objective" in fields
