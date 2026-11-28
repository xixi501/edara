"""E-DARA v2.2 Step 1 Tests: PilotProbeSpec, ExperimentTiersSpec, preflight-audit/v3, and Pilot RSI round-trip."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest, transaction
from edara.framework.experiments import store as exp_store
from edara.framework.experiments.downstream_handoff import (
    FEEDBACK_SCHEMA,
    build_handoff,
    ingest_downstream_feedback,
)
from edara.framework.experiments.models import AnalysisDefinition, ExperimentPlan
from edara.framework.p1a.db import now
from edara.framework.policy import tree_store
from edara.framework.research.models import VersionRequest
from edara.framework.research.preflight import (
    PROTOCOL,
    audit_inline_citations,
    audit_pilot_probe,
    audit_tiered_budget,
    validate_preflight_v3,
)
from tests.framework.test_downstream_handoff import _chain, _make_ro_manifest
from tests.framework.test_research_versions import approve, research


def _tiered_pilot_plan_payload(proposal_version_id: str, mandate_version: str, **overrides) -> dict:
    payload = {
        "proposal_version_id": proposal_version_id,
        "mandate_version": mandate_version,
        "rq_ids": ["rq-1"],
        "purpose": "confirmatory",
        "dataset_split_id": "split-confirmatory-test-v1",
        "objective": "Evaluate whether calibrated gating improves accuracy over matched controls.",
        "hypothesis": "Calibrated gating improves held-out accuracy by >= 4% over matched controls.",
        "alternative_explanations": ["Extra compute overhead rather than routing calibration drives accuracy gains."],
        "conditions": [
            "baseline_compute_matched",
            "calibrated_gating_proposed",
            "random_gating_ablation",
            "depth_sweep_extended",
        ],
        "falsification": "Refuted if accuracy delta vs baseline_compute_matched is < 1.5% (p >= 0.05) on held-out units.",
        "independent_unit": "item",
        "sampling_plan": "Evaluate n=200 paired held-out items across 3 seeds.",
        "sample_size_rationale": "Power > 0.85 for 4% absolute paired accuracy gain.",
        "units": ["item-1", "item-2"],
        "randomization": "Stratified pairing by difficulty bucket.",
        "seeds": [0, 1, 2],
        "protocol": [
            {
                "node_id": "pilot_signal_check",
                "kind": "compute",
                "purpose": "Measure proxy signal variance on isolated pilot split before full run.",
                "dependencies": [],
            },
            {
                "node_id": "core_eval",
                "kind": "compute",
                "purpose": "Run baseline_compute_matched vs calibrated_gating_proposed vs random_gating_ablation to control compute overhead.",
                "dependencies": ["pilot_signal_check"],
            },
            {
                "node_id": "ext_depth_sweep",
                "kind": "compute",
                "purpose": "Optional depth_sweep_extended triggered only after core_eval passes.",
                "dependencies": ["core_eval"],
            },
        ],
        "data": [],
        "analysis": AnalysisDefinition(
            estimand="Paired accuracy delta on held-out items",
            metrics=("accuracy", "compute_flops"),
            independent_unit="item",
            aggregation="mean across paired items",
            missing_rule="error",
            uncertainty_method="paired bootstrap 95% CI",
            interpretation_rules=("Support if accuracy gain >= 4% and p < 0.05 over baseline_compute_matched.",),
        ).model_dump(mode="json"),
        "resource_requirements": {
            "compute": [
                {"need_id": "gpu-main", "kind": "compute", "reason": "Full 3-tier execution", "minimum": {"gpu_hours": 100, "vram_gb": 24}}
            ],
            "model_api": [],
            "access": [],
        },
        "stop_conditions": ["Stop immediately if pilot kill_criterion triggers or budget reaches 100 GPU-hours."],
        "decision_rules": ["Support hypothesis if accuracy gain >= 4% (p < 0.05) vs baseline_compute_matched."],
        "pilot_probe": {
            "uncertainty_target": "Whether calibration entropy correlates with downstream error on this backbone.",
            "voi_rationale": "Literature lacks correlation data for this regime; spending 12 GPU-hours prevents wasting 88 GPU-hours if signal is flat.",
            "pilot_split_id": "split-pilot-dev-v1",
            "pilot_gpu_hours": 12.0,
            "budget_share_pct": 12.0,
            "probe_protocol_node_ids": ["pilot_signal_check"],
            "go_criterion": "Proceed to core_eval if pilot Spearman rho >= 0.35 (p < 0.05).",
            "pivot_criterion": "Pivot method calibration layer if 0.15 <= rho < 0.35.",
            "kill_criterion": "Kill core hypothesis if Spearman rho < 0.15 or negative correlation observed.",
            "pivot_target_kind": "method",
            "kill_target_kind": "idea",
        },
        "execution_tiers": {
            "core_decisive_test": {
                "condition_ids": ["baseline_compute_matched", "calibrated_gating_proposed", "random_gating_ablation"],
                "protocol_node_ids": ["core_eval"],
                "gpu_hours": 55.0,
                "objective_summary": "Primary 3-arm decisive test of calibrated gating against compute-matched & random controls.",
            },
            "extended_ablations": {
                "condition_ids": ["depth_sweep_extended"],
                "protocol_node_ids": ["ext_depth_sweep"],
                "gpu_hours": 33.0,
                "trigger_condition": "Run only if core_decisive_test achieves >= 4% accuracy gain (p < 0.05).",
            },
        },
    }
    payload.update(overrides)
    return payload


def test_pilot_probe_and_execution_tiers_schema_invariants():
    valid = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    plan = ExperimentPlan.model_validate(valid)
    assert plan.pilot_probe is not None
    assert plan.pilot_probe.pilot_split_id == "split-pilot-dev-v1"
    assert plan.execution_tiers is not None
    assert plan.execution_tiers.core_decisive_test.gpu_hours == 55.0

    # 1. Non-substitutability: pilot_probe cannot accompany purpose='exploratory'
    with pytest.raises(ValidationError, match="confirmatory"):
        ExperimentPlan.model_validate(_tiered_pilot_plan_payload("prop-1", "mandate-1", purpose="exploratory"))

    # 2. Split isolation: pilot_split_id == dataset_split_id rejected
    same_split = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    same_split["pilot_probe"] = {**same_split["pilot_probe"], "pilot_split_id": "split-confirmatory-test-v1"}
    with pytest.raises(ValidationError, match="disjoint"):
        ExperimentPlan.model_validate(same_split)

    # 3. Budget share pct > 20.0 rejected by PilotProbeSpec
    over_pct = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    over_pct["pilot_probe"] = {**over_pct["pilot_probe"], "budget_share_pct": 25.0}
    with pytest.raises(ValidationError):
        ExperimentPlan.model_validate(over_pct)

    # 4. Pilot protocol node cannot reference non-existent node_id
    bad_node = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    bad_node["pilot_probe"] = {**bad_node["pilot_probe"], "probe_protocol_node_ids": ["nonexistent_node"]}
    with pytest.raises(ValidationError, match="protocol"):
        ExperimentPlan.model_validate(bad_node)


def test_preflight_v3_pilot_tiered_budget_and_inline_citations():
    assert PROTOCOL == "preflight-audit/v3"
    topic = {"user_constraints": ["Total compute budget <= 100 GPU-hours."]}
    clean = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    rep = validate_preflight_v3("experiment_plan", clean, {"topic": topic}, raise_on_block=True)
    assert rep["protocol"] == "preflight-audit/v3"
    assert rep["blocking_issues"] == []

    # 1. Pilot GPU-hours > 20% of declared total (25 / 100)
    over_pilot = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    over_pilot["pilot_probe"] = {**over_pilot["pilot_probe"], "pilot_gpu_hours": 25.0, "budget_share_pct": 18.0}
    pilot_issues = audit_pilot_probe("experiment_plan", over_pilot, topic=topic)
    assert any(i["kind"] == "pilot_budget_share_exceeded" for i in pilot_issues)

    # 2. Non-quantitative pilot Go/Kill criterion blocked
    vague_pilot = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    vague_pilot["pilot_probe"] = {**vague_pilot["pilot_probe"], "go_criterion": "Proceed if pilot results look promising."}
    assert any(i["kind"] == "pilot_non_quantitative_gate" for i in audit_pilot_probe("experiment_plan", vague_pilot, topic=topic))

    # 3. Tier sum (12 + 55 + 40 = 107 > 100) blocked
    over_tiers = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    over_tiers["execution_tiers"] = {
        **over_tiers["execution_tiers"],
        "extended_ablations": {**over_tiers["execution_tiers"]["extended_ablations"], "gpu_hours": 40.0},
    }
    tier_issues = audit_tiered_budget("experiment_plan", over_tiers, topic=topic)
    assert any(i["kind"] == "tiered_budget_exceeds_declared" for i in tier_issues)

    # 4. Core budget > 65% when extended_ablations exist blocked
    heavy_core = _tiered_pilot_plan_payload("prop-1", "mandate-1")
    heavy_core["execution_tiers"] = {
        "core_decisive_test": {**heavy_core["execution_tiers"]["core_decisive_test"], "gpu_hours": 72.0},
        "extended_ablations": {**heavy_core["execution_tiers"]["extended_ablations"], "gpu_hours": 15.0},
    }
    assert any(i["kind"] == "core_budget_share_exceeded" for i in audit_tiered_budget("experiment_plan", heavy_core, topic=topic))

    # 5. Inline citation grounding: unknown ev-... blocks; enforce_min_citations requires >= 2 distinct papers
    evidence = [
        {"evidence_id": "ev-aaaa1111", "paper_id": "paper-1", "claim": "Paper 1 claim"},
        {"evidence_id": "ev-bbbb2222", "paper_id": "paper-2", "claim": "Paper 2 claim"},
    ]
    bad_ev_method = {
        "title": "Method",
        "steps": ["Compare against fabricated baseline (ev-deadbeef)."],
        "validation": ["Measure accuracy."],
    }
    issues_unknown, _ = audit_inline_citations("method", bad_ev_method, evidence=evidence, enforce_min_citations=True)
    assert any(i["kind"] == "unknown_inline_evidence_id" for i in issues_unknown)

    one_paper_method = {
        "title": "Method",
        "steps": ["Prior work Smith et al. (ev-aaaa1111) shows routing drift."],
        "validation": ["Measure accuracy."],
    }
    issues_low, summary_low = audit_inline_citations("method", one_paper_method, evidence=evidence, enforce_min_citations=True)
    assert any(i["kind"] == "low_inline_citation_grounding" for i in issues_low)
    assert summary_low["cited_paper_ids"] == ["paper-1"]

    two_paper_method = {
        "title": "Method",
        "steps": [
            "Prior work Smith et al. (ev-aaaa1111) shows routing drift, whereas Jones et al. (ev-bbbb2222) report calibration decay."
        ],
        "validation": ["Measure accuracy."],
    }
    issues_ok, summary_ok = audit_inline_citations("method", two_paper_method, evidence=evidence, enforce_min_citations=True)
    assert issues_ok == []
    assert summary_ok["cited_paper_ids"] == ["paper-1", "paper-2"]


def _setup_waiting_pilot_tree(research_fixture, label: str):
    db, svc, contract = research_fixture
    chain = _chain(research_fixture, label, with_plan=False)
    idea, method, proposal, mandate = chain["idea"], chain["method"], chain["proposal"], chain["mandate"]

    plan = svc.create_version(
        VersionRequest(
            artifact_id="plan-pilot-" + label,
            kind="experiment_plan",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(proposal["version_id"],),
            idempotency_key="plan-pilot-" + label,
            reason="Confirmatory plan with bounded pilot_probe and tiered execution",
            execution_context={"source": "test", "actor": "designer"},
            payload=_tiered_pilot_plan_payload(proposal["version_id"], mandate["mandate_version"]),
        )
    )
    assert approve(db, svc, plan)["qualification"] == "eligible"

    rt = RuntimeService(db.conn)
    exec_rec = rt.submit(
        {"kind": "policy", "policy_run_id": f"pilot-rsi-{label}"},
        idempotency_key=f"pilot-rsi-exec-{label}",
        source="cli",
        actor="tester",
        budget_microusd=100_000,
        config={"mode": "fake", "execution_profile": "tree_research", "research_tree": {"protocol": "priority-dfs/v1"}},
    )
    owner = rt.claim_owner(f"pilot-owner-{label}", ttl_seconds=60)
    started = rt.start(exec_rec["execution_id"], owner)
    rt.control(
        exec_rec["execution_id"],
        "pause",
        expected_control_revision=started["control_revision"],
        idempotency_key=f"pilot-pause-{label}",
        reason="Waiting for downstream pilot execution",
    )
    rt.release(owner)

    with transaction(db.conn):
        b0 = tree_store.insert_branch(
            db.conn,
            branch_id=f"pilot-root-{label}",
            execution_id=exec_rec["execution_id"],
            round_id="default",
            artifact_id=plan["artifact_id"],
            kind="experiment_plan",
            fork_reason="initial",
            origin_version_id=plan["version_id"],
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id=f"pilot-ckpt-{label}",
            branch_id=b0["branch_id"],
            execution_id=exec_rec["execution_id"],
            round_id="default",
            stage="stage_5b",
            stage_status="waiting_downstream",
            version_id=plan["version_id"],
            stage_dependency_digest=digest([idea["version_id"], method["version_id"], proposal["version_id"], plan["version_id"]]),
        )
        db.conn.execute(
            "INSERT INTO jobs(job_id,execution_id,paper_id,kind,phase,status,payload,error,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (f"pilot-wait-job-{label}", exec_rec["execution_id"], "research", "policy_experiment_plan", "policy", "blocked", "{}", "execution_waiting", now()),
        )
        db.conn.execute(
            "UPDATE execution_state SET active_branch_id=?, tree_status='waiting_downstream' WHERE execution_id=?",
            (b0["branch_id"], exec_rec["execution_id"]),
        )
    return db, exec_rec, b0, idea, method, proposal, plan


def test_pilot_probe_rsi_go_pivot_and_kill_roundtrips(research, tmp_path):
    hmac_key = b"pilot-rsi-tier-a-key"

    # Case 1: pilot_decision='go' records pilot_split_id exposure, does NOT close main hypothesis
    db, exec_go, b_go, _idea, _method, _prop, plan_go = _setup_waiting_pilot_tree(research, "Go")
    handoff_go = build_handoff(db.conn, target_version_id=plan_go["version_id"])
    assert "execution_phases" in handoff_go
    assert handoff_go["execution_phases"]["pilot_probe"]["pilot_split_id"] == "split-pilot-dev-v1"
    assert handoff_go["execution_phases"]["confirmatory_dataset_split_id"] == "split-confirmatory-test-v1"

    manifest_go = _make_ro_manifest(
        tmp_path / "pilot_go_ro",
        manifest_id="man-pilot-go",
        metrics={"spearman_rho": 0.48},
        stdout_text="spearman_rho=0.48\n",
        hmac_key=hmac_key,
    )
    res_go = ingest_downstream_feedback(
        db.conn,
        {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff_go["handoff_sha256"],
            "target_version_id": plan_go["version_id"],
            "branch_id": b_go["branch_id"],
            "execution_phase": "pilot_probe",
            "pilot_decision": "go",
            "summary": "Pilot Spearman rho reached 0.48 on pilot split; cleared for core test.",
            "observed_metrics": {"spearman_rho": 0.48},
            "metrics_manifest": manifest_go.model_dump(mode="json"),
        },
        idempotency_key="pilot-go-1",
        hmac_key=hmac_key,
        artifact_store_root=tmp_path / "pilot_go_ro",
    )
    assert res_go["status"] == "pilot_passed_ready_for_core"
    assert res_go["pilot_validated"] is True
    assert res_go["empirically_validated"] is False  # Main hypothesis NOT prematurely validated!
    assert res_go["dataset_split_id"] == "split-pilot-dev-v1"
    assert res_go["next_dataset_split_id"] == "split-confirmatory-test-v1"
    assert res_go["wakeup_executed"] is False

    # Case 2: pilot_decision='pivot' wakes up TreePipelineEngine, forks to method, inherits exposed pilot_split_id
    db2, exec_piv, b_piv, _idea2, method2, _prop2, plan_piv = _setup_waiting_pilot_tree(research, "Pivot")
    handoff_piv = build_handoff(db2.conn, target_version_id=plan_piv["version_id"])
    manifest_piv = _make_ro_manifest(
        tmp_path / "pilot_piv_ro",
        manifest_id="man-pilot-piv",
        metrics={"spearman_rho": 0.21},
        stdout_text="spearman_rho=0.21\n",
        hmac_key=hmac_key,
    )
    res_piv = ingest_downstream_feedback(
        db2.conn,
        {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff_piv["handoff_sha256"],
            "target_version_id": plan_piv["version_id"],
            "branch_id": b_piv["branch_id"],
            "execution_phase": "pilot_probe",
            "pilot_decision": "pivot",
            "summary": "Pilot rho was 0.21, triggering method calibration layer pivot.",
            "observed_metrics": {"spearman_rho": 0.21},
            "affected_fields": ["steps"],
            "metrics_manifest": manifest_piv.model_dump(mode="json"),
        },
        idempotency_key="pilot-pivot-1",
        hmac_key=hmac_key,
        artifact_store_root=tmp_path / "pilot_piv_ro",
    )
    assert res_piv["status"] == "reopen_triggered"
    assert res_piv["execution_phase"] == "pilot_probe"
    assert res_piv["pilot_decision"] == "pivot"
    assert res_piv["resolved_target_kind"] == "method"
    assert res_piv["resolved_target_version_id"] == method2["version_id"]
    assert res_piv["dataset_split_id"] == "split-pilot-dev-v1"
    assert res_piv["wakeup_executed"] is True
    forked_ckpt = tree_store.get_checkpoint(db2.conn, res_piv["checkpoint_id"])
    assert forked_ckpt is not None
    assert "split-pilot-dev-v1" in (forked_ckpt["world_state_summary"].get("exposed_dataset_split_ids") or [])

    # Case 3: pilot_decision='kill' wakes up TreePipelineEngine and forks directly back to idea
    db3, exec_kill, b_kill, idea3, _method3, _prop3, plan_kill = _setup_waiting_pilot_tree(research, "Kill")
    handoff_kill = build_handoff(db3.conn, target_version_id=plan_kill["version_id"])
    manifest_kill = _make_ro_manifest(
        tmp_path / "pilot_kill_ro",
        manifest_id="man-pilot-kill",
        metrics={"spearman_rho": 0.04},
        stdout_text="spearman_rho=0.04\n",
        hmac_key=hmac_key,
    )
    res_kill = ingest_downstream_feedback(
        db3.conn,
        {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff_kill["handoff_sha256"],
            "target_version_id": plan_kill["version_id"],
            "branch_id": b_kill["branch_id"],
            "execution_phase": "pilot_probe",
            "pilot_decision": "kill",
            "summary": "Pilot rho was 0.04, killing the entropy-gating core hypothesis.",
            "observed_metrics": {"spearman_rho": 0.04},
            "affected_fields": ["mechanism"],
            "metrics_manifest": manifest_kill.model_dump(mode="json"),
        },
        idempotency_key="pilot-kill-1",
        hmac_key=hmac_key,
        artifact_store_root=tmp_path / "pilot_kill_ro",
    )
    assert res_kill["status"] == "reopen_triggered"
    assert res_kill["pilot_decision"] == "kill"
    assert res_kill["resolved_target_kind"] == "idea"
    assert res_kill["resolved_target_version_id"] == idea3["version_id"]
    assert res_kill["wakeup_executed"] is True
    kill_ckpt = tree_store.get_checkpoint(db3.conn, res_kill["checkpoint_id"])
    assert kill_ckpt is not None
    constraints = kill_ckpt["world_state_summary"].get("failed_branch_constraints") or []
    assert any("0.04" in str(c.get("falsified_mechanism_or_constraint") or "") for c in constraints)
