"""Behavior tests for unified design/rubrics.py, research/rubrics.py, and preflight-audit/v2."""
from __future__ import annotations

from copy import deepcopy
import pytest

from edara.framework.design import rubrics as design_rubrics
from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.research import rubrics as research_rubrics
from edara.framework.research.preflight import (
    PROTOCOL,
    audit_artifact_payload,
    extract_gpu_hour_ceiling,
    validate_preflight_v2,
)


def _valid_v2_plan(**overrides) -> dict:
    plan = {
        "proposal_version_id": "prop-1",
        "mandate_version": "mandate-1",
        "rq_ids": ["rq-1"],
        "purpose": "confirmatory",
        "dataset_split_id": "split-heldout-v1",
        "objective": "Evaluate whether calibrated routing lowers error rate on held-out pairs.",
        "hypothesis": "Calibrated routing increases exact accuracy by >= 5% over baseline decoding.",
        "alternative_explanations": ["Sequence length inflation may bias token accuracy."],
        "conditions": ["baseline_decoding", "calibrated_routing", "length_matched_control"],
        "falsification": "Refuted if accuracy gain is <= 1.5% or one-sided bootstrap p >= 0.05 against length_matched_control.",
        "independent_unit": "case_id",
        "sampling_plan": "Evaluate 200 paired held-out prompts across 2 seeds.",
        "sample_size_rationale": "80% power at alpha=0.05 for >= 5% accuracy delta.",
        "units": ["u1", "u2"],
        "randomization": "Fixed seed pairing across conditions.",
        "seeds": [11, 22],
        "protocol": [
            {
                "node_id": "eval_model",
                "kind": "model",
                "purpose": "Run conditions including length_matched_control.",
                "user": "Score the prompt under assigned condition.",
                "max_calls": 12,
            },
        ],
        "data": [],
        "analysis": {
            "estimand": "Mean paired accuracy delta",
            "metrics": ["exact_accuracy", "sequence_length"],
            "independent_unit": "case_id",
            "aggregation": "Mean over cases",
            "missing_rule": "error",
            "uncertainty_method": "Paired bootstrap 95% CI",
            "interpretation_rules": ["Support hypothesis if exact accuracy improves by >= 5% over controls."],
        },
        "resource_requirements": {
            "compute": [{"need_id": "gpu-pool", "kind": "compute", "reason": "Run paired eval", "minimum": {"gpus": 1, "gpu_hours": 40, "vram_gb": 24}}],
            "model_api": [{"need_id": "eval-llm", "kind": "model", "reason": "Evaluate model", "minimum": {"vram_gb": 16, "max_calls": 12}}],
            "access": [],
        },
        "stop_conditions": ["Stop on provider outage."],
        "decision_rules": ["Confirm hypothesis if accuracy gain >= 5% and p < 0.05; refute if gain <= 1.5%."],
    }
    plan.update(overrides)
    return plan


def test_design_rubrics_consolidates_v10_and_substance_before_style():
    assert design_rubrics.SPEC["schema_version"] == "edara.stage-rubrics/v10"
    assert design_rubrics.SPEC["version"] == "v10"
    assert set(design_rubrics.QUESTIONS) == {
        "idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis",
    }
    criterion_ids = {item["criterion_id"] for item in design_rubrics.SPEC["criteria"]}
    assert "mea-01" in criterion_ids
    assert len(criterion_ids) == 15
    assert "att-02" in design_rubrics.CORE_CRITERIA_BY_STAGE["experiment_plan"]
    for stage in ("idea", "method", "proposal", "experiment_plan"):
        expected = set(design_rubrics.CORE_CRITERIA_BY_STAGE[stage]) | {"constraints", "grounding", "alignment"}
        assert design_rubrics.SUBSTANTIVE_CRITERIA_BY_STAGE[stage] == expected
        assert design_rubrics.substantive_blocking_criteria(stage) == expected
        proj = design_rubrics.projection(stage)
        assert set(proj["stage_policy"]["acceptance_questions"]) == {stage}
        assert stage in proj["stage_policy"]["authoring_guidance"]


def test_research_rubrics_legacy_descriptors_and_plain_error_without_recovery():
    assert research_rubrics.PREFLIGHT_PROTOCOL == "stage-rubrics/v10"
    assert len(research_rubrics.STAGE_SYSTEM.splitlines()) <= 30
    for proto in research_rubrics.PROTOCOLS:
        desc = research_rubrics.descriptor(proto)
        assert desc["protocol"] == proto
        assert "spec_sha256" in desc
    # validate_finding raises standard FrameworkError without review_reference_recovery
    packet = {
        "target": {"version_id": "v-target", "kind": "idea", "payload": {"mechanism": "Test"}},
        "upstream": [],
        "canonical_rubrics": {
            **research_rubrics.descriptor(research_rubrics.PREFLIGHT_PROTOCOL),
            **research_rubrics._content(research_rubrics.PREFLIGHT_PROTOCOL, "idea"),
            "stage": "idea",
            "current_transition": "idea_to_method",
            "responsibility_versions": [{"version_id": "v-target", "kind": "idea"}],
        },
        "required_criteria": ["rubric:prb-01"],
    }
    bad_item = {
        "verdict": "pass",
        "reason": "Adequate.",
        "evidence_ids": [],
        "required_changes": [],
        "artifact_refs": ["packet:/evidence/ev-1"],
        "rubric": {
            "level": "stage_adequate",
            "applicability": "current",
            "responsible_version": "v-target",
            "required_by": None,
            "verification_stage": None,
        },
    }
    with pytest.raises(FrameworkError) as exc:
        research_rubrics.validate_finding(bad_item, packet, criterion="rubric:prb-01")
    assert exc.value.code == "review_output_invalid"


def test_preflight_v2_passes_clean_plan_and_downgrades_camelcase_entities_to_advisory():
    assert PROTOCOL == "preflight-audit/v2"
    plan = _valid_v2_plan(
        objective="Compare CalibratedRouter against ExternalBenchName on held-out cases.",
    )
    report = validate_preflight_v2(
        "experiment_plan",
        plan,
        {"topic": {"user_constraints": ["Keep total compute <= 100 GPU-hours."]}},
        raise_on_block=True,
    )
    assert report["protocol"] == "preflight-audit/v2"
    assert report["blocking_issues"] == []
    assert any(h["entity"] == "ExternalBenchName" for h in report["advisory_hints"])
    assert report["status"] == "advisory"


def test_preflight_v2_blocks_gpu_ceiling_quant_falsifier_jaccard_and_polarity_mismatch():
    topic = {"user_constraints": ["Total compute budget <= 80 GPU-hours."]}
    assert extract_gpu_hour_ceiling(topic) == 80.0

    # 1. GPU-hour ceiling exceeded
    over_gpu = _valid_v2_plan(
        resource_requirements={"compute": [{"need_id": "gpu", "kind": "compute", "reason": "Run", "minimum": {"gpu_hours": 120}}]},
    )
    with pytest.raises(FrameworkError) as exc_gpu:
        validate_preflight_v2("experiment_plan", over_gpu, {"topic": topic})
    assert exc_gpu.value.code == "preflight_blocked"
    assert "correctable" not in exc_gpu.value.diagnostics
    assert exc_gpu.value.diagnostics["blocking_issues"][0]["kind"] == "gpu_hour_ceiling"

    # 2. Non-quantitative falsifier
    vague_fal = _valid_v2_plan(falsification="Refuted if calibrated routing performs poorly compared to baseline.")
    with pytest.raises(FrameworkError) as exc_q:
        validate_preflight_v2("experiment_plan", vague_fal, {"topic": topic})
    assert any(b["kind"] == "quantitative_falsifier" for b in exc_q.value.diagnostics["blocking_issues"])

    # 3. Degenerate falsifier (Jaccard >= 0.68)
    mirror_fal = _valid_v2_plan(
        hypothesis="Calibrated routing increases exact accuracy over baseline decoding on heldout pairs.",
        falsification="Calibrated routing fails to increase exact accuracy over baseline decoding on heldout pairs by >= 5%.",
    )
    with pytest.raises(FrameworkError) as exc_j:
        validate_preflight_v2("experiment_plan", mirror_fal, {"topic": topic})
    assert any(b["kind"] == "degenerate_falsifier" for b in exc_j.value.diagnostics["blocking_issues"])

    # 4. Contradictory threshold polarity (>= 5% predicted vs <= 5% support in decision_rules)
    bad_polarity = _valid_v2_plan(
        hypothesis="Calibrated routing increases exact accuracy by >= 5% over baseline decoding.",
        decision_rules=["Support hypothesis if accuracy gain is <= 5% over controls."],
        analysis={
            **_valid_v2_plan()["analysis"],
            "interpretation_rules": ["Accept hypothesis when gain <= 5%."],
        },
    )
    with pytest.raises(FrameworkError) as exc_pol:
        validate_preflight_v2("experiment_plan", bad_polarity, {"topic": topic})
    assert any(b["kind"] == "threshold_mismatch" for b in exc_pol.value.diagnostics["blocking_issues"])


def test_preflight_v2_blocks_vram_scheduled_calls_unit_and_split_id_without_length_shrinkage():
    # 1. scheduled_calls = 2 * 3 * 2 = 12 > max_calls=8
    low_calls = _valid_v2_plan(
        protocol=[{"node_id": "eval_model", "kind": "model", "purpose": "Run", "user": "Score", "max_calls": 8}],
    )
    with pytest.raises(FrameworkError) as exc_calls:
        validate_preflight_v2("experiment_plan", low_calls)
    assert any(b["kind"] == "insufficient_model_max_calls" for b in exc_calls.value.diagnostics["blocking_issues"])

    # 2. VRAM budget exceeded (model needs 48 GB > compute 24 GB)
    over_vram = _valid_v2_plan(
        resource_requirements={
            "compute": [{"need_id": "gpu", "kind": "compute", "reason": "Run", "minimum": {"gpus": 1, "gpu_hours": 10, "vram_gb": 24}}],
            "model_api": [{"need_id": "m", "kind": "model", "reason": "Eval", "minimum": {"vram_gb": 48, "max_calls": 12}}],
        },
    )
    with pytest.raises(FrameworkError) as exc_vram:
        validate_preflight_v2("experiment_plan", over_vram)
    assert any(b["kind"] == "vram_budget_exceeded" for b in exc_vram.value.diagnostics["blocking_issues"])

    # 3. independent_unit mismatch
    bad_unit = _valid_v2_plan(
        analysis={**_valid_v2_plan()["analysis"], "independent_unit": "prompt_batch"},
    )
    with pytest.raises(FrameworkError) as exc_unit:
        validate_preflight_v2("experiment_plan", bad_unit)
    assert any(b["kind"] == "independent_unit_mismatch" for b in exc_unit.value.diagnostics["blocking_issues"])

    # 4. Missing/empty dataset_split_id
    no_split = _valid_v2_plan(dataset_split_id="   ")
    with pytest.raises(FrameworkError) as exc_split:
        validate_preflight_v2("experiment_plan", no_split)
    assert any(b["kind"] == "missing_dataset_split_id" for b in exc_split.value.diagnostics["blocking_issues"])

    # 5. Fragile length-shrinkage from removed design_preservation.py must NOT block concise revisions
    concise_idea_packet = {
        "design_oversight_protocol": "research-design/v4",
        "evidence": [{"evidence_id": "ev-1", "paper_id": "p-1"}],
        "materials": [{"kind": "gap", "id": "gap-1"}, {"kind": "mechanism", "id": "mech-1"}],
        "topic": {"scope_rq_ids": ["rq-1"]},
        "target": {
            "title": "Idea Title",
            "gap_id": "gap-1",
            "operator": "novel_mechanism",
            "mechanism": "A" * 200 + " detailed mechanism prose that was overly verbose.",
            "prediction": "Improves accuracy by >= 5%.",
            "falsifier": "Refuted if accuracy gain < 2%.",
            "evidence_ids": ["ev-1"],
            "rq_ids": ["rq-1"],
            "mechanism_ids": ["mech-1"],
        },
    }
    concise_idea = {
        "title": "Idea Title",
        "gap_id": "gap-1",
        "operator": "custom_sparse_route",
        "mechanism": "Route high-entropy tokens through calibrated residual gate.",
        "prediction": "Improves accuracy by >= 5%.",
        "falsifier": "Refuted if accuracy gain < 2%.",
        "evidence_ids": ["ev-1"],
        "rq_ids": ["rq-1"],
        "mechanism_ids": ["mech-1"],
        "experiment": {
            "hypothesis": "Calibrated routing improves accuracy.",
            "manipulation": "Toggle gate.",
            "factors": [{"name": "gate", "levels": ["off", "on"]}],
            "conditions": [{"label": "off", "factor_levels": {"gate": "off"}}, {"label": "on", "factor_levels": {"gate": "on"}}],
            "baseline": ["off"],
            "primary_outcome": "Improves accuracy by >= 5%.",
            "data": ["heldout"],
            "repetitions": 2,
            "analysis_unit": "case_id",
            "resource_envelope": "1 GPU",
        },
    }
    out = validate_author_payload("idea", concise_idea, concise_idea_packet)
    assert out["operator"] == "custom_sparse_route"
    # Verify non-blocking advisory report
    audit = audit_artifact_payload("idea", concise_idea)
    assert audit["protocol"] == "preflight-audit/v2"
    assert audit["blocking_issues"] == []


def test_preflight_v2_blocks_reverse_polarity_unattested_claims_and_confound_gaps():
    # Reverse polarity: hypothesis predicts <= 5% error while decision rule requires >= 5%
    rev_pol = _valid_v2_plan(
        hypothesis="Calibrated routing keeps error <= 5% relative to baseline.",
        decision_rules=["Support hypothesis if error >= 5%."],
        analysis={
            **_valid_v2_plan()["analysis"],
            "interpretation_rules": ["Accept hypothesis if error >= 5%."],
        },
    )
    with pytest.raises(FrameworkError) as exc_rev:
        validate_preflight_v2("experiment_plan", rev_pol)
    assert any(b["kind"] == "threshold_mismatch" for b in exc_rev.value.diagnostics["blocking_issues"])

    # Unattested process claim
    hyped = _valid_v2_plan(
        objective="We have already validated this routing method on held-out cases.",
    )
    with pytest.raises(FrameworkError) as exc_proc:
        validate_preflight_v2("experiment_plan", hyped)
    assert any(b["kind"] == "unattested_process_claim" for b in exc_proc.value.diagnostics["blocking_issues"])

    # Unaddressed alternative explanation
    unaddressed = _valid_v2_plan(
        alternative_explanations=[
            "Sequence length inflation may bias token accuracy.",
            "Tokenizer vocabulary mismatch could alter perplexity.",
        ],
    )
    with pytest.raises(FrameworkError) as exc_conf:
        validate_preflight_v2("experiment_plan", unaddressed)
    assert any(b["kind"] == "unaddressed_alternative_explanation" for b in exc_conf.value.diagnostics["blocking_issues"])

    # validate_author_payload propagates preflight_blocked (without correctable=True)
    plan_packet = {
        "design_oversight_protocol": "research-design/v4",
        "mandate_version": "mandate-1",
        "upstream": [{"kind": "proposal", "version_id": "prop-1"}],
        "experimental_materials": {"target_rq_ids": ["rq-1"]},
        "topic": {"scope_rq_ids": ["rq-1"], "user_constraints": ["Total compute <= 20 GPU-hours."]},
        "evidence": [],
    }
    over_budget = _valid_v2_plan()  # uses 40 GPU-hours > 20 ceiling
    with pytest.raises(FrameworkError) as exc_auth:
        validate_author_payload("experiment_plan", over_budget, plan_packet)
    assert exc_auth.value.code == "preflight_blocked"
    assert "correctable" not in exc_auth.value.diagnostics


def test_policy_actions_cross_family_unconditional_and_max_sections_unlocked():
    import inspect
    from edara.framework.policy import tree_engine
    from edara.framework.research import policy as research_policy
    from edara.framework.scout import admission, query as scout_query

    # Cross-family review is unconditionally enforced by research.policy.select_reviewers
    same_family_pool = [
        {"reviewer_id": "r-1", "model_family": "openai", "config_hash": "h1"},
        {"reviewer_id": "r-2", "model_family": "openai", "config_hash": "h2"},
    ]
    mixed_pool = [
        {"reviewer_id": "r-1", "model_family": "openai", "config_hash": "h1"},
        {"reviewer_id": "r-2", "model_family": "anthropic", "config_hash": "h2"},
    ]
    with pytest.raises(FrameworkError):
        research_policy.select_reviewers(
            same_family_pool, 1, author_family="openai", require_cross_family=True
        )
    selected = research_policy.select_reviewers(
        mixed_pool, 1, author_family="openai", require_cross_family=True
    )
    assert [r["reviewer_id"] for r in selected] == ["r-2"]
    with pytest.raises(FrameworkError):
        research_policy.select_reviewers(mixed_pool, 1, author_family=None, require_cross_family=True, live=True)

    # TreePipelineEngine enforces require_cross_family=True unconditionally & removes legacy limits
    engine_src = inspect.getsource(tree_engine.TreePipelineEngine._review_version)
    assert "require_cross_family=True" in engine_src
    full_engine_src = inspect.getsource(tree_engine)
    assert "idea_portfolio_direction_limit" not in full_engine_src
    assert "design_preservation" not in full_engine_src

    # Section triage cap is unlocked (>= 3 sections, not capped at 2)
    admit_sig = inspect.signature(admission.AdmissionRunner.run)
    assert admit_sig.parameters["max_sections"].default == 3
    triage_sig = inspect.signature(admission.AdmissionRunner.triage_sections)
    assert triage_sig.parameters["max_sections"].default == 3
    assert scout_query.DEFAULT_LIMITS["max_sections"] >= 3

