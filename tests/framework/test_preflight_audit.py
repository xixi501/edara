from __future__ import annotations

from copy import deepcopy

from edara.framework.domain.review_packet import project as project_review_packet
from edara.framework.experiments.models import AnalysisDefinition, ExperimentPlan, ProtocolNode
from edara.framework.research import rubrics
from edara.framework.research.preflight import (
    PROTOCOL as PREFLIGHT_AUDIT_PROTOCOL,
    audit_artifact_payload,
    audit_confound_coverage,
    audit_design_consistency,
    scan_unverified_entities,
)
from edara.framework.research.models import ExecutionContext
from edara.framework.research.policy import active_policy
from edara.framework.research.reviews import _freeze_prompts
from tests.framework.experiment_fixture import make_version
from tests.framework.test_research_versions import approve, idea_request, promotion, research


def adopt(service, key='restore-canonical-rubric', *, protocol=rubrics.LEGACY_PROTOCOL):
    before = service.conn.total_changes
    preview = service.review_policy_preview(active_policy(service.conn), rubric_policy=protocol)
    assert service.conn.total_changes == before and preview['applicable'], preview
    assert preview['assessments'] == []
    return service.apply_review_policy(
        preview,
        idempotency_key=key,
        execution_context=ExecutionContext(source='test', actor='explicit-human-rubric-choice'),
    )


def _base_plan_payload(**overrides) -> dict:
    payload = {
        "proposal_version_id": "prop-1",
        "mandate_version": "mandate-1",
        "rq_ids": ["rq-1"],
        "purpose": "confirmatory",
        "objective": "Test whether structured routing improves calibration error on held-out cases.",
        "hypothesis": "Structured routing reduces calibration error by at least 5% relative to standard decoding.",
        "alternative_explanations": ["Length confounds may inflate calibration differences."],
        "conditions": ["standard_decoding", "structured_routing", "length_matched_control"],
        "falsification": "Refuted if calibration error reduction is < 2% (p >= 0.05) relative to standard decoding or length-matched control.",
        "independent_unit": "case_id",
        "sampling_plan": "Evaluate all held-out cases once.",
        "sample_size_rationale": "Uses fixed benchmark split.",
        "units": ["case-1", "case-2"],
        "randomization": "Deterministic pairing across conditions.",
        "seeds": [1, 2],
        "protocol": [
            {"node_id": "run_eval", "kind": "compute", "purpose": "Run conditions including length_matched_control."},
        ],
        "data": [],
        "analysis": {
            "estimand": "Mean calibration error difference",
            "metrics": ["calibration_error", "response_length"],
            "independent_unit": "case_id",
            "aggregation": "Mean across cases",
            "missing_rule": "error",
            "uncertainty_method": "Paired bootstrap CI",
            "interpretation_rules": ["Support hypothesis if structured routing improves by at least 5% over controls."],
        },
        "resource_requirements": {"models": [], "compute": [], "access": []},
        "stop_conditions": ["Stop on provider failure."],
        "decision_rules": ["Accept if improvement is at least 5% across length_matched_control."],
    }
    payload.update(overrides)
    ExperimentPlan.model_validate(payload)
    return payload


def test_scan_unverified_entities_uses_packet_corpus_and_stays_domain_agnostic():
    payload = {
        "title": "MyMethod: Selective Routing for General Tasks",
        "mechanism": (
            "We propose MyMethod to calibrate outputs using AdmittedCorpus-v2. "
            "Unlike UnverifiedSys-Alpha or ExternalBench, we compare on held-out examples; "
            "optional transfer to ExternalHedged-v1 (absent from supplied sources) stays deferred. "
            "Also ignore MyMethod-based normalization and GPU-bound scheduling."
        ),
        "prediction": "Outputs stabilize across seeds.",
        "falsifier": "Fails if outputs diverge across seeds.",
    }
    findings = scan_unverified_entities(
        "idea",
        payload,
        topic={"topic": "General calibration study"},
        evidence=[{"evidence_id": "ev-1", "title": "AdmittedCorpus-v2 Baseline Analysis", "claim": "Reported on AdmittedCorpus-v2."}],
    )
    entities = {item["entity"] for item in findings}
    assert "UnverifiedSys-Alpha" in entities
    assert "ExternalBench" in entities
    assert "AdmittedCorpus-v2" not in entities
    assert "ExternalHedged-v1" not in entities
    assert "MyMethod" not in entities
    assert "GPU" not in entities


def test_consistency_checks_threshold_conflict_degenerate_falsifier_and_prospective_rules():
    conflict_plan = _base_plan_payload(
        decision_rules=["Reject null only if improvement is at least 12% across controls."],
        analysis={
            **_base_plan_payload()["analysis"],
            "interpretation_rules": ["Require gain of at least 12% over length_matched_control."],
        },
    )
    issues = audit_design_consistency("experiment_plan", conflict_plan)
    assert any(item["kind"] == "threshold_mismatch" for item in issues)

    prospective_plan = _base_plan_payload(
        decision_rules=["Apply the pre-registered decision rule once evaluation completes."],
    )
    assert not any(item["kind"] == "unattested_process_claim" for item in audit_design_consistency("experiment_plan", prospective_plan))

    # Comma/conjunction-separated phrases ('pre-registered contamination levels, and the audit split')
    # MUST NOT bridge across clauses into a false-positive unattested_process_claim.
    prospective_idea = {
        "mechanism": (
            "Boundary conditions are explicit: nominal alpha, pre-registered contamination levels, "
            "and the audit split's ability to certify the coverage constraint; outside those conditions "
            "the method reports low validity."
        ),
        "prediction": "Reduces disparity by at least 20% under 10% contamination.",
        "falsifier": "Disconfirmed if disparity reduction is below 20% under 10% contamination.",
    }
    assert not any(item["kind"] == "unattested_process_claim" for item in audit_design_consistency("idea", prospective_idea))

    hyped_plan = _base_plan_payload(
        objective="We have already validated this method and use a pre-registered split on unseen data.",
    )
    hyped_issues = audit_design_consistency("experiment_plan", hyped_plan)
    assert any(item["kind"] == "unattested_process_claim" for item in hyped_issues)

    # Real pre-registered split with intervening adjectives MUST still be flagged.
    hyped_adj = _base_plan_payload(
        objective="Evaluate on a pre-registered held-out validation split.",
    )
    assert any(item["kind"] == "unattested_process_claim" for item in audit_design_consistency("experiment_plan", hyped_adj))

    # Same-polarity near-duplicate falsifier flags; explicit negated opposite does not.
    deg_idea = {
        "prediction": "Treatment increases exact accuracy significantly over baseline across all subsets.",
        "falsifier": "Treatment increases exact accuracy significantly over baseline across all subsets.",
    }
    assert any(item["kind"] == "degenerate_falsifier" for item in audit_design_consistency("idea", deg_idea))

    valid_idea = {
        "prediction": "Treatment increases exact accuracy over baseline across held-out subsets.",
        "falsifier": "Refuted if treatment does not increase exact accuracy over baseline across held-out subsets.",
    }
    assert not any(item["kind"] == "degenerate_falsifier" for item in audit_design_consistency("idea", valid_idea))


def test_confound_coverage_checks_unified_operational_fields():
    # Clean plan addresses confound across conditions/protocol/analysis/decision_rules -> clear.
    clean_plan = _base_plan_payload()
    assert audit_confound_coverage("experiment_plan", clean_plan) == []

    # Unaddressed alternative explanation with no operational arm/metric/check -> flagged.
    unaddressed = _base_plan_payload(
        alternative_explanations=[
            "Length confounds may inflate calibration differences.",
            "Prompt formatting order sensitivity could bias multi-turn scoring.",
        ],
    )
    gaps = audit_confound_coverage("experiment_plan", unaddressed)
    assert len(gaps) == 1
    assert gaps[0]["kind"] == "unaddressed_alternative_explanation"
    assert gaps[0]["field"] == "alternative_explanations[1]"

    # Confirmatory plan without any alternative explanations -> flagged.
    missing = _base_plan_payload(alternative_explanations=[])
    gaps_missing = audit_confound_coverage("experiment_plan", missing)
    assert any(item["kind"] == "missing_alternative_explanations" for item in gaps_missing)


def test_review_packet_scope_projection_isolates_preflight_entities():
    from types import SimpleNamespace

    brief = SimpleNamespace(
        topic="Scoped calibration",
        research_questions=["Primary Question About AlphaBench", "Out-of-Scope Question About SecretBench"],
    )
    scoped_contract = SimpleNamespace(
        rq_ids=("rq-1", "rq-2"),
        scope_rq_ids=("rq-1",),
        primary_rq_ids=("rq-1",),
        brief=brief,
    )
    packet = project_review_packet(
        scoped_contract,
        {
            "rq_ids": ["rq-1", "rq-2"],
            "rq-2": "Evidence mentions SecretBench inside out-of-scope branch.",
            "mechanism": "Test on AlphaBench and compare against SecretBench.",
        },
        kind="idea",
    )
    # Convert to review packet dict shape for preflight_audit.
    audit = audit_artifact_payload(
        "idea",
        packet.artifact,
        topic={"topic": packet.topic, "questions": [q.model_dump() for q in (*packet.primary_questions, *packet.supporting_questions)]},
    )
    flagged = {e["entity"] for e in audit["unverified_entities"]}
    assert "AlphaBench" not in flagged
    assert "SecretBench" in flagged


def test_stage_rubrics_v10_attaches_preflight_audit_and_locks_experiment_plan_att02(research):
    from edara.framework.research.models import ExecutionContext
    from edara.framework.research.policy import PLAN_POLICY

    db, service, contract = research
    # Collapsed STAGE_SYSTEM is concise and includes preflight_audit & rubric:att-02 without 8 stacked blocks.
    v10 = _freeze_prompts({"rubric_protocol": rubrics.PREFLIGHT_PROTOCOL})
    assert "preflight_audit" in v10["prompts"]["reviewer"]["text"]
    assert "rubric:att-02" in v10["prompts"]["reviewer"]["text"]
    assert len(rubrics.STAGE_SYSTEM.splitlines()) <= 30

    service.apply_review_policy(
        service.review_policy_preview(PLAN_POLICY),
        idempotency_key="plan-policy-v10",
        execution_context=ExecutionContext(source="test", actor="fixture"),
    )
    adopt(service, key="adopt-v10", protocol=rubrics.PREFLIGHT_PROTOCOL)
    idea = service.create_version(idea_request(contract))
    idea_packet = service.review_packet(idea["version_id"])
    assert idea_packet["canonical_rubrics"]["protocol"] == rubrics.PREFLIGHT_PROTOCOL
    assert idea_packet["preflight_audit"]["protocol"] == PREFLIGHT_AUDIT_PROTOCOL
    assert "att-02" in rubrics.PREFLIGHT_CORE_CRITERIA["experiment_plan"]
    assert idea_packet["canonical_rubrics"]["spec"]["stage_policy"]["core_criterion_ids"]["idea"] == ["prb-01", "att-01", "dat-01"]

    # v10 locks att-02 as a mandatory current gate at experiment_plan and exposes att-02 in stage criteria.
    assert "att-02" in rubrics.PREFLIGHT_QUESTIONS["experiment_plan"]
    plan_packet_stub = {
        "target": {"kind": "experiment_plan"},
        "canonical_rubrics": {
            "protocol": rubrics.PREFLIGHT_PROTOCOL,
            "stage": "experiment_plan",
        },
    }
    assert not rubrics.supports_future(plan_packet_stub, "rubric:att-02")
    assert rubrics.supports_future(plan_packet_stub, "rubric:res-01")
