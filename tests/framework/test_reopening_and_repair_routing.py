"""Offline deterministic tests for M2.2 reopening, repair_routing, LOCKED_FIELDS, authorization_scope & facade."""
from __future__ import annotations

import json
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, inherited_execution_context
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, transaction
from edara.framework.experiments import responsibility
from edara.framework.p1a.db import Database, now
from edara.framework.p2.db import ensure_schema as ensure_p2_schema
from edara.framework.policy import plan_revision, reopening, research_tree, tree_store
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.tree_engine import (
    PROTOCOL as V2_PROTOCOL,
    TreePipelineEngine,
    build_world_state_summary,
    compute_stage_dependency_digest,
)
from edara.framework.research import repair_routing
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.models import ExecutionContext, ReviewRequest, VersionRequest
from edara.framework.research.policy import LIGHT_POLICY
from edara.framework.research.reviews import Reviewer, run_bundle
from edara.framework.research.service import ResearchService
from tests.framework.test_tree_pipeline_engine import CountingAuthorClient, _sample_plan_payload


def _setup_research_db(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db = Database(ws / "research.db")
    RuntimeService(db.conn).initialize()
    svc = ResearchService(db.conn)
    svc.initialize()
    ensure_p2_schema(db)
    tree_store.ensure_tree_schema(db.conn)
    preview = svc.review_policy_preview(LIGHT_POLICY)
    svc.apply_review_policy(
        preview,
        idempotency_key="init-light",
        execution_context={"source": "test", "actor": "setup"},
    )
    contract = svc.register_contract(
        {
            "topic": "Reopening & repair routing verification",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does the contrast hold?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
        }
    )
    stamp = now()
    with transaction(db.conn):
        db.conn.execute(
            "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("p-1", "Paper 1", "fixture", "raw-1", "raw/1", "fake", "parsed", stamp),
        )
        db.conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("s-1", "p-1", 1, "Results", "Effect observed.", "sec-1", stamp),
        )
        db.conn.execute(
            "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("e-1", "p-1", "s-1", "atom", "Effect observed.", "{}", "Effect observed.", "admitted", "accepted", stamp),
        )
        db.conn.execute(
            "INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("g-1", "gap", "Gap claim", '["e-1"]', "[]", "[]", "Reason", '["rq-1"]', stamp),
        )
    return ws, db, svc, contract


def _review_eligible(db: Database, svc: ResearchService, version: dict, *, key: str) -> dict:
    reviewers = fake_reviewers(db)
    policy = svc.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = svc.prepare_review(
        ReviewRequest(
            version_id=version["version_id"],
            expected_head=version["version_id"],
            expected_topic_contract_version=version["topic_contract_version"],
            idempotency_key=key,
            mode="fake",
            execution_context=ExecutionContext(source="test", actor="reviewer"),
        ),
        policy,
    )
    run_bundle(db, bundle["bundle_id"], reviewers)
    return svc.eligibility(version["version_id"])


def _seed_reviewed_proposal(db: Database, svc: ResearchService, contract: dict, execution_id: str | None = None) -> tuple[dict, dict, dict]:
    ectx = ExecutionContext(source="test", actor="author")
    idea = svc.create_version(
        VersionRequest(
            artifact_id="art-idea-1",
            kind="idea",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(),
            payload={
                "title": "Idea 1",
                "gap_id": "g-1",
                "mechanism": "Dynamic gating",
                "prediction": "Higher accuracy",
                "falsifier": "Fails if delta <= 0",
                "evidence_ids": ["e-1"],
                "rq_ids": ["rq-1"],
            },
            idempotency_key="v-idea-1",
            reason="idea",
            execution_context=ectx,
        )
    )
    _review_eligible(db, svc, idea, key="rev-idea-1")
    method = svc.create_version(
        VersionRequest(
            artifact_id="art-method-1",
            kind="method",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(idea["version_id"],),
            payload={
                "title": "Method 1",
                "steps": ["Compare arms"],
                "validation": ["Paired delta"],
                "required_evidence": ["e-1"],
            },
            idempotency_key="v-method-1",
            reason="method",
            execution_context=ectx,
        )
    )
    _review_eligible(db, svc, method, key="rev-method-1")
    proposal = svc.create_version(
        VersionRequest(
            artifact_id="art-prop-1",
            kind="proposal",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(method["version_id"],),
            payload={
                "title": "Proposal 1",
                "problem": "Contrast problem",
                "gap": "No controlled ablation",
                "idea": "Dynamic gating",
                "method": ["Compare arms"],
                "validation": ["Paired delta"],
                "rq_coverage": {"rq-1": "direct"},
                "claims": [{"section": "method", "text": "Grounded claim", "evidence_ids": ["e-1"]}],
            },
            idempotency_key="v-prop-1",
            reason="proposal",
            execution_context=ectx,
        )
    )
    _review_eligible(db, svc, proposal, key="rev-prop-1")
    return idea, method, proposal


# ---------------------------------------------------------------------------
# 1. Tier B Confirmation Gate & Single-Use Binding
# ---------------------------------------------------------------------------


def test_tier_b_confirmation_gate_immutable_receipt_and_single_use_binding(tmp_path):
    ws, db, svc, contract = _setup_research_db(tmp_path)
    try:
        rt = RuntimeService(db.conn)
        ex = rt.submit(
            {"kind": "policy"},
            idempotency_key="tierb-exec",
            budget_microusd=50_000,
            config={"execution_profile": "tree_research", "authorization_scope": "full_research"},
        )
        eid = ex["execution_id"]
        _, _, proposal = _seed_reviewed_proposal(db, svc, contract, eid)

        # Ensure trigger timestamp is strictly after review bundle finished_at.
        time.sleep(0.02)
        trg_payload = {"summary": "Tier B downstream feedback suggests revising validation"}
        src_sha = digest(trg_payload)
        trg = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=eid,
            source_version_id=proposal["version_id"],
            target_version_id=proposal["version_id"],
            target_kind="proposal",
            trigger_kind="user_change",
            trigger_ref="tier-b-ref-1",
            source_sha256=src_sha,
            affected_fields=["validation"],
            failure_attribution="method_design",
            empirically_validated=False,
            payload=trg_payload,
            actor="downstream-experiment",
        )
        assert trg["empirically_validated"] == 0

        # 1) Unconfirmed Tier B rejected across reopening & tree_store & TreePipelineEngine.
        assert reopening.candidates(db.conn, proposal["version_id"], eid) == []

        basis = {
            "target_version": proposal["version_id"],
            "trigger_kind": "user_change",
            "trigger_ref": "tier-b-ref-1",
            "affected_fields": ["validation"],
            "reason": "Downstream observation needs validation revision",
        }
        with pytest.raises(FrameworkError) as exc_src:
            reopening.source_for_basis(db.conn, basis, eid)
        assert exc_src.value.code in {"reopen_trigger_unconfirmed", "qualified_plan_reopen_source_invalid"}

        with pytest.raises(FrameworkError) as exc_ver:
            reopening.verify_reopen(
                db.conn,
                {
                    "target_version": proposal["version_id"],
                    "parameters": {
                        "reopen_contract": reopening.RESEARCH_PROTOCOL,
                        "reopen_basis": basis,
                        "reopen_source_sha256": src_sha,
                    },
                },
            )
        assert exc_ver.value.code in {"reopen_trigger_unconfirmed", "qualified_plan_reopen_source_invalid"}

        br = tree_store.insert_branch(
            db.conn, branch_id="br-tb-1", execution_id=eid, artifact_id="art-tb-1", kind="proposal", fork_reason="initial"
        )
        with pytest.raises(FrameworkError) as exc_ckpt:
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-tb-unconf",
                execution_id=eid,
                branch_id=br["branch_id"],
                stage="stage_5",
                stage_status="active",
                evidence_bundle_sha256="sha-tb",
                stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-tb"),
                reopen_trigger_id=trg["trigger_id"],
                world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
            )
        assert exc_ckpt.value.code == "reopen_trigger_unconfirmed"

        eng = TreePipelineEngine(
            ws, db=db, execution_id=eid, mode="fake", config={"execution_profile": "tree_research", "authorization_scope": "full_research"}
        )
        with pytest.raises(FrameworkError) as exc_fork:
            eng.fork_branch(
                origin_branch_id=br["branch_id"],
                origin_version_id=proposal["version_id"],
                target_stage="stage_5",
                target_kind="proposal",
                fork_reason="user_change",
                reopen_trigger_id=trg["trigger_id"],
            )
        assert exc_fork.value.code == "reopen_trigger_unconfirmed"

        # Downstream-experiment actor cannot self-confirm Tier B.
        with pytest.raises(FrameworkError) as exc_actor:
            tree_store.confirm_reopen_trigger(db.conn, trigger_id=trg["trigger_id"], actor="downstream-experiment")
        assert exc_actor.value.code == "reopen_trigger_confirmation_invalid"

        # 2) Confirm Tier B via immutable execution_commands receipt (NEVER updating reopen_triggers).
        before_trg_row = dict(db.fetchone("SELECT * FROM reopen_triggers WHERE trigger_id=?", (trg["trigger_id"],)))
        receipt = tree_store.confirm_reopen_trigger(
            db.conn,
            trigger_id=trg["trigger_id"],
            actor="human",
            reason="Verified downstream feedback warrants proposal update",
        )
        assert receipt["confirmed"] is True
        after_trg_row = dict(db.fetchone("SELECT * FROM reopen_triggers WHERE trigger_id=?", (trg["trigger_id"],)))
        assert after_trg_row == before_trg_row
        assert after_trg_row["empirically_validated"] == 0
        cmd_row = db.fetchone(
            "SELECT kind, result_json FROM execution_commands WHERE kind='reopen_trigger_confirmed' AND execution_id=?",
            (eid,),
        )
        assert cmd_row is not None and json.loads(cmd_row["result_json"])["trigger_id"] == trg["trigger_id"]

        # Confirmed Tier B now surfaces in candidates, source_for_basis, and verify_reopen.
        cands = reopening.candidates(db.conn, proposal["version_id"], eid)
        assert len(cands) == 1 and cands[0]["trigger_id"] == trg["trigger_id"] and cands[0]["confirmed"] is True
        src = reopening.source_for_basis(db.conn, basis, eid)
        assert src["trigger_id"] == trg["trigger_id"] and src["body"] == trg_payload
        reopening.verify_reopen(
            db.conn,
            {
                "target_version": proposal["version_id"],
                "parameters": {
                    "reopen_contract": reopening.RESEARCH_PROTOCOL,
                    "reopen_basis": basis,
                    "reopen_source_sha256": src_sha,
                },
            },
        )

        # 3) Single-use binding consumes the trigger and prevents reuse.
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="ckpt-tb-0",
            execution_id=eid,
            branch_id=br["branch_id"],
            stage="stage_5",
            stage_status="active",
            version_id=proposal["version_id"],
            evidence_bundle_sha256="sha-tb",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-tb"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
        )
        forked = eng.fork_branch(
            origin_branch_id=br["branch_id"],
            origin_version_id=proposal["version_id"],
            target_stage="stage_5",
            target_kind="proposal",
            fork_reason="user_change",
            reopen_trigger_id=trg["trigger_id"],
        )
        assert forked["checkpoint"]["reopen_trigger_id"] == trg["trigger_id"]
        assert reopening._used(db.conn, proposal["version_id"], "tier-b-ref-1") is True
        assert reopening.candidates(db.conn, proposal["version_id"], eid) == []
        assert len(reopening.candidates(db.conn, proposal["version_id"], eid, include_consumed=True)) == 1
        with pytest.raises(FrameworkError) as exc_consumed:
            reopening.verify_reopen(
                db.conn,
                {
                    "target_version": proposal["version_id"],
                    "parameters": {
                        "reopen_contract": reopening.RESEARCH_PROTOCOL,
                        "reopen_basis": basis,
                        "reopen_source_sha256": src_sha,
                    },
                },
            )
        assert exc_consumed.value.code == "qualified_plan_reopen_consumed"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. LOCKED_FIELDS (editable_fields) Enforcement
# ---------------------------------------------------------------------------


def test_locked_fields_enforced_in_reopening_and_tree_engine(tmp_path):
    ws, db, svc, contract = _setup_research_db(tmp_path)
    try:
        plan_editable = reopening.editable_fields("experiment_plan")
        assert not (plan_editable & plan_revision.LOCKED_FIELDS)
        assert {"sampling_plan", "protocol", "resource_requirements", "units"} <= plan_editable

        available = [
            {
                "target_version": "plan-1",
                "trigger_kind": "implementation_finding",
                "trigger_ref": "prep-1",
            },
            {
                "target_version": "plan-1",
                "trigger_kind": "review_finding",
                "trigger_ref": "bundle-1",
                "affected_fields": ["sampling_plan"],
            },
        ]
        for locked in sorted(plan_revision.LOCKED_FIELDS):
            errs = reopening.basis_errors(
                {
                    "target_version": "plan-1",
                    "trigger_kind": "implementation_finding",
                    "trigger_ref": "prep-1",
                    "affected_fields": [locked],
                    "reason": "Attempt to mutate locked field",
                },
                "plan-1",
                available,
                kind="experiment_plan",
            )
            assert errs == ["qualified_plan_reopen_scope_invalid"]

        # review_finding requires exact match with routed affected_fields
        errs_mismatch = reopening.basis_errors(
            {
                "target_version": "plan-1",
                "trigger_kind": "review_finding",
                "trigger_ref": "bundle-1",
                "affected_fields": ["protocol"],
                "reason": "Mismatch with routed field",
            },
            "plan-1",
            available,
            kind="experiment_plan",
        )
        assert errs_mismatch == ["qualified_plan_reopen_scope_invalid"]

        # TreePipelineEngine.fork_branch rejects LOCKED_FIELDS
        eng = TreePipelineEngine(
            ws, db=db, mode="fake", config={"execution_profile": "tree_research", "authorization_scope": "full_research"}
        )
        ex = eng._ensure_execution(idempotency_key="locked-exec")
        br = tree_store.insert_branch(
            db.conn, branch_id="br-lock-1", execution_id=ex["execution_id"], artifact_id="art-lock-1", kind="experiment_plan", fork_reason="initial"
        )
        for locked in ("proposal_version_id", "mandate_version", "rq_ids", "exposed_result_ids", "result_informed", "design_contract"):
            with pytest.raises(FrameworkError) as exc_lock:
                eng.fork_branch(
                    origin_branch_id=br["branch_id"],
                    target_stage="stage_5b",
                    target_kind="experiment_plan",
                    fork_reason="implementation_finding",
                    affected_fields=[locked],
                )
            assert exc_lock.value.code == "qualified_plan_reopen_scope_invalid"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. authorization_scope Fencing & preparation_authorized('tree-pipeline/v2')
# ---------------------------------------------------------------------------


def test_authorization_scope_fencing_and_preparation_authorized_v2(tmp_path):
    ws, db, svc, contract = _setup_research_db(tmp_path)
    try:
        rt = RuntimeService(db.conn)
        # 1) research_plan allows upstream_reopen for idea|method|proposal (rejects experiment_plan)
        for kind in ("idea", "method", "proposal"):
            view = {
                "upstream_reopen_protocol": reopening.UPSTREAM_PROTOCOL,
                "qualified_reopen_protocol": reopening.RESEARCH_PROTOCOL,
                "mandate": {
                    "authorization_scope": "research_plan",
                    "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
                },
                "research_tree": {
                    "authorization_scope": "research_plan",
                    "active_version_ids": ["v-target"],
                },
                "research": {
                    "artifacts": [
                        {"version_id": "v-target", "kind": kind, "eligibility": {"qualification": "eligible"}}
                    ]
                },
                "plan_reopen_candidates": [{"target_version": "v-target"}],
            }
            assert reopening.upstream_reopen(view, "author_artifact", kind, "reopen", "v-target") is True
        view_plan = {
            **view,
            "research": {"artifacts": [{"version_id": "v-target", "kind": "experiment_plan", "eligibility": {"qualification": "eligible"}}]},
        }
        assert reopening.upstream_reopen(view_plan, "author_artifact", "experiment_plan", "reopen", "v-target") is False

        # 2) deny_plan_execution hard-blocks Stage 6 execution under research_plan
        with pytest.raises(FrameworkError) as exc_deny:
            responsibility.deny_plan_execution(db.conn, config={"authorization_scope": "research_plan"})
        assert exc_deny.value.code == "research_plan_only"

        eng_plan = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={
                "execution_profile": "tree_research",
                "authorization_scope": "research_plan",
                "research_tree": {"protocol": V2_PROTOCOL, "completion_target": "plan_reviewed"},
            },
        )
        ex_plan = eng_plan._ensure_execution(idempotency_key="scope-plan-exec")
        br_plan = tree_store.insert_branch(
            db.conn, branch_id="br-sp-1", execution_id=ex_plan["execution_id"], artifact_id="art-sp-1", kind="proposal", fork_reason="initial"
        )
        with pytest.raises(FrameworkError) as exc_s6_fork:
            eng_plan.fork_branch(
                origin_branch_id=br_plan["branch_id"],
                target_stage="stage_6",
                target_kind="experiment_plan",
                fork_reason="review_finding",
            )
        assert exc_s6_fork.value.code == "research_plan_only"

        # 3) preparation_authorized accepts 'tree-pipeline/v2' (use fresh DB so queued eng_plan does not block start)
        ws_p, db_p, svc_p, contract_p = _setup_research_db(tmp_path / "prep")
        try:
            rt_p = RuntimeService(db_p.conn)
            prep_cfg = {
                "authorization_scope": "research_preparation",
                "execution_profile": "tree_research",
                "research_tree": {"protocol": V2_PROTOCOL, "completion_target": "preparation_ready"},
            }
            ex_prep = rt_p.submit({"kind": "policy"}, idempotency_key="prep-v2-exec", budget_microusd=50_000, config=prep_cfg)
            eid = ex_prep["execution_id"]
            owner = rt_p.claim_owner("prep-owner", ttl_seconds=120)
            rt_p.start(eid, owner)
            try:
                with inherited_execution_context(
                    {
                        "database": str((ws_p / "research.db").resolve()),
                        "execution_id": eid,
                        "owner_token": owner,
                        "control_revision": ex_prep["control_revision"],
                    }
                ):
                    idea, method, proposal = _seed_reviewed_proposal(db_p, svc_p, contract_p)
                    ps = PolicyScienceService(db_p.conn)
                    ps.initialize()
                    mandate = ps.ensure_mandate(contract_p["version_id"])
                    # Authorize experiment_plan creation under research_preparation before creating plan
                    with transaction(db_p.conn):
                        mandate = ps._save_mandate(
                            {
                                "active": True,
                                "authorization_scope": "research_preparation",
                                "target_stage": "experiment_plan",
                                "plan_proposal_version_id": proposal["version_id"],
                                "allowed_actions": ["inspect", "author_artifact", "review_version", "prepare_resources", "implement_experiment", "verify_implementation", "conclude"],
                                "allowed_artifact_kinds": ["idea", "method", "proposal", "experiment_plan"],
                                "topic_contract_version": contract_p["version_id"],
                            },
                            mandate["mandate_version"],
                        )
                    plan = svc_p.create_version(
                        VersionRequest(
                            artifact_id="art-plan-v2",
                            kind="experiment_plan",
                            expected_head=None,
                            topic_contract_version=contract_p["version_id"],
                            dependency_version_ids=(proposal["version_id"],),
                            payload=_sample_plan_payload(proposal["version_id"], mandate["mandate_version"]),
                            idempotency_key="v-plan-prep",
                            reason="plan",
                            execution_context=ExecutionContext(source="test", actor="author", execution_id=eid),
                        )
                    )
                    _review_eligible(db_p, svc_p, plan, key="rev-plan-prep")

                    # Set up active tree_store branch/checkpoint & preparation mandate
                    br_p = tree_store.insert_branch(
                        db_p.conn,
                        branch_id="br-prep-1",
                        execution_id=eid,
                        artifact_id="art-plan-v2",
                        kind="experiment_plan",
                        fork_reason="initial",
                    )
                    ckpt_p = tree_store.insert_checkpoint(
                        db_p.conn,
                        checkpoint_id="ckpt-prep-1",
                        execution_id=eid,
                        branch_id=br_p["branch_id"],
                        stage="stage_5b",
                        stage_status="active",
                        version_id=plan["version_id"],
                        evidence_bundle_sha256="sha-prep",
                        stage_dependency_digest=compute_stage_dependency_digest(contract_p["version_id"], "sha-prep"),
                        world_state_summary=build_world_state_summary(topic_contract_version=contract_p["version_id"]),
                    )
                    rt_p.update_tree_cursor(eid, active_branch_id=br_p["branch_id"], active_checkpoint_id=ckpt_p["checkpoint_id"], tree_status="active")

                    # Configure preparation mandate pointing to plan['version_id']
                    with transaction(db_p.conn):
                        ps._save_mandate(
                            {
                                "active": True,
                                "authorization_scope": "research_preparation",
                                "target_stage": "experiment_plan",
                                "preparation_plan_version_id": plan["version_id"],
                                "plan_proposal_version_id": proposal["version_id"],
                                "allowed_actions": ["inspect", "author_artifact", "review_version", "prepare_resources", "implement_experiment", "verify_implementation", "conclude"],
                                "allowed_artifact_kinds": ["experiment_plan"],
                                "topic_contract_version": contract_p["version_id"],
                            },
                            mandate["mandate_version"],
                        )
                    assert responsibility.preparation_authorized(db_p.conn, prep_cfg, plan_version_id=plan["version_id"]) is True
                    # Wrong plan_version_id is rejected
                    assert responsibility.preparation_authorized(db_p.conn, prep_cfg, plan_version_id="rv-wrong") is False
            finally:
                rt_p.release(owner)
        finally:
            db_p.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. repair_routing.external_confirmation & upstream_change in TreePipelineEngine
# ---------------------------------------------------------------------------


def test_repair_routing_external_confirmation_and_upstream_change_in_tree_engine(tmp_path):
    ws, db, svc, contract = _setup_research_db(tmp_path)
    try:
        rt = RuntimeService(db.conn)
        ex = rt.submit(
            {"kind": "policy"},
            idempotency_key="ext-conf-exec",
            budget_microusd=50_000,
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
        )
        eid = ex["execution_id"]
        summary = {
            "plan_version_id": "plan-ext-1",
            "review_bundle_id": "bundle-ext-1",
            "execution_id": eid,
            "external_only": True,
        }
        assert repair_routing.external_confirmation(db.conn, summary) is None

        # A) Confirmation via execution_commands(kind='external_limit_confirmation')
        with transaction(db.conn):
            db.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (
                    "ext-cmd-1",
                    digest({"cmd": 1}),
                    "external_limit_confirmation",
                    eid,
                    canonical(
                        {
                            "step_id": "ext-step-1",
                            "plan_version_id": "plan-ext-1",
                            "review_bundle_id": "bundle-ext-1",
                            "confirmed": True,
                            "protocol": repair_routing.CONFIRMATION_PROTOCOL,
                            "decision": {"action": "external_limit"},
                        }
                    ),
                    now(),
                ),
            )
        found_cmd = repair_routing.external_confirmation(db.conn, summary)
        assert found_cmd is not None and found_cmd["step_id"] == "ext-step-1"

        # B) Confirmation via reopen_triggers when execution_commands absent
        summary2 = {
            "plan_version_id": "plan-ext-2",
            "review_bundle_id": "bundle-ext-2",
            "execution_id": eid,
            "external_only": True,
        }
        trg_ext = tree_store.insert_reopen_trigger(
            db.conn,
            execution_id=eid,
            source_version_id="plan-ext-2",
            target_version_id="plan-ext-2",
            target_kind="experiment_plan",
            trigger_kind="user_change",
            trigger_ref="ext-trg-ref",
            source_sha256="sha-ext",
            affected_fields=["resource_requirements"],
            empirically_validated=False,
            payload={
                "external_limit_confirmation_protocol": repair_routing.CONFIRMATION_PROTOCOL,
                "confirmation_review_bundle_id": "bundle-ext-2",
                "decision": {"action": "external_limit"},
            },
            actor="downstream-experiment",
        )
        # Unconfirmed Tier B downstream-experiment actor is NOT returned
        assert repair_routing.external_confirmation(db.conn, summary2) is None
        tree_store.confirm_reopen_trigger(db.conn, trigger_id=trg_ext["trigger_id"], actor="human")
        found_trg = repair_routing.external_confirmation(db.conn, summary2)
        assert found_trg is not None and found_trg["step_id"] == trg_ext["trigger_id"]

        # C) upstream_change blocker routing in TreePipelineEngine (Stage 5 review triggers fork_branch to Stage 4)
        ws2, db2, svc2, contract2 = _setup_research_db(tmp_path / "up")
        try:
            stage4_calls = 0
            s5_calls = 0

            async def s0(eng, _ctx):
                return {"contract": contract2, "llm_calls": 1}

            async def s12(eng, _c, _ctx):
                return {"evidence_bundle_sha256": "sha-up", "admitted_evidence_ids": ["e-1"], "contradictions": [], "llm_calls": 2}

            async def s3(eng, ctx):
                v = eng._create_prospective_version(
                    kind="idea",
                    artifact_id=ctx["branch"]["artifact_id"],
                    contract_version=ctx["contract"]["version_id"],
                    dependencies=(),
                    payload={
                        "title": "Upstream Routing Idea",
                        "gap_id": "g-1",
                        "mechanism": "Dynamic gating",
                        "prediction": "Higher accuracy",
                        "falsifier": "Fails if delta <= 0",
                        "evidence_ids": ["e-1"],
                        "rq_ids": ["rq-1"],
                    },
                    exec_ctx=ctx["execution_context"],
                    reason="upstream routing stage 3",
                )
                rev = eng._review_version(v, stage="stage_3", exec_ctx=ctx["execution_context"])
                return {"version": v, "review": rev, "llm_calls": 9}

            async def s4(eng, ctx):
                nonlocal stage4_calls
                stage4_calls += 1
                return await eng._default_stage_4(eng, ctx)

            async def s5(eng, ctx):
                nonlocal s5_calls
                s5_calls += 1
                res = await eng._default_stage_5(eng, ctx)
                if s5_calls == 1:
                    ver = res["version"]
                    method_up = ctx["method"]
                    pkt = {
                        "review_routing_protocol": repair_routing.DESIGN_V4,
                        "target": {"kind": "proposal", "version_id": ver["version_id"], "payload": ver["payload"]},
                        "upstream": [{"kind": "method", "version_id": method_up["version_id"], "payload": method_up["payload"]}],
                        "required_criteria": ["rubric:prb-01"],
                        "evidence": [],
                        "topic": ctx["contract"]["payload"],
                    }
                    raw_out = {
                        "items": {
                            "rubric:prb-01": {
                                "verdict": "partial",
                                "reason": "Upstream method steps omit stratified control.",
                                "required_changes": ["Update method steps."],
                                "artifact_refs": ["packet:/upstream/0/payload/steps"],
                                "rubric": {
                                    "level": "major_gap",
                                    "applicability": "current",
                                    "responsible_version": method_up["version_id"],
                                    "verification_stage": "design",
                                },
                            }
                        },
                        "repair_routing": {
                            "protocol": repair_routing.DESIGN_V4,
                            "blockers": [
                                {
                                    "criterion": "rubric:prb-01",
                                    "action": "upstream_change",
                                    "responsible_version": method_up["version_id"],
                                    "affected_fields": ["steps"],
                                    "conflict_refs": [
                                        "packet:/upstream/0/payload/steps",
                                        "packet:/target/payload/method",
                                    ],
                                    "reason": "Upstream method steps omit stratified control.",
                                    "epistemic_status": "design_requirement",
                                    "verification_stage": "design",
                                }
                            ],
                        },
                    }
                    norm = repair_routing.normalize_review_output(raw_out, pkt)
                    blockers = (norm.get("repair_routing") or {}).get("blockers") or []
                    assessment = {
                        "bundle_id": res["review"].get("bundle_id") or "bundle-s5-up",
                        "review_routing_protocol": repair_routing.DESIGN_V4,
                        "blocking_reasons": ["rubric:prb-01"],
                        "items": {
                            "rubric:prb-01": {
                                **norm["items"]["rubric:prb-01"],
                                "votes": [
                                    {
                                        "reviewer_id": "rev-up-1",
                                        "verdict": "partial",
                                        "repair_routing": blockers,
                                    }
                                ],
                            }
                        },
                    }
                    res["review"] = {**res["review"], **assessment, "routing_summary": repair_routing.summary(assessment)}
                return res

            revs = [
                Reviewer("rev-up-1", "fam-1", "h1", FakeStageClient(db2)),
                Reviewer("rev-up-2", "fam-2", "h2", FakeStageClient(db2)),
                Reviewer("rev-up-3", "fam-3", "h3", FakeStageClient(db2)),
            ]
            eng_up = TreePipelineEngine(
                ws2,
                db=db2,
                mode="fake",
                config={
                    "execution_profile": "tree_research",
                    "authorization_scope": "research_plan",
                    "research_tree": {"protocol": V2_PROTOCOL, "completion_target": "proposal_reviewed"},
                },
                author_client=CountingAuthorClient(),
                reviewers=revs,
                stage_adapters={"stage_0": s0, "stage_1_2": s12, "stage_3": s3, "stage_4": s4, "stage_5": s5},
            )
            res_up = eng_up.run(idempotency_key="upstream-route-run")
            assert res_up["status"] == "proposal_reviewed"
            assert stage4_calls == 2  # Initial Stage 4 + fork_upstream backtrack to Stage 4
            trgs = tree_store.list_reopen_triggers(db2.conn, eng_up.execution_id)
            assert any(t["trigger_kind"] == "review_finding" and t["target_kind"] == "method" for t in trgs)
        finally:
            db2.close()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. research_tree.py Thin Facade Compatibility
# ---------------------------------------------------------------------------


def test_research_tree_facade_v2_compatibility(tmp_path):
    assert research_tree.V2_PROTOCOL == "tree-pipeline/v2"
    assert "proposal" in research_tree.ROUTE_KINDS
    assert research_tree.ROUTE_KINDS == {"idea", "method", "proposal", "experiment_plan"}
    assert not hasattr(research_tree, "_no_pending")

    assert research_tree.validate_config(
        {"protocol": "tree-pipeline/v2", "authorization_scope": "research_plan"}
    ) is True
    assert research_tree.validate_config(
        {"authorization_scope": "research_preparation", "research_tree": {"protocol": "tree-pipeline/v2"}}
    ) is True
    with pytest.raises(FrameworkError) as exc_bad:
        research_tree.validate_config(
            {
                "protocol": "tree-pipeline/v2",
                "authorization_scope": "research_plan",
                "preparation": {"unexpected": True},
            }
        )
    assert exc_bad.value.code == "research_plan_authorization_invalid"

    ws, db, svc, contract = _setup_research_db(tmp_path)
    try:
        eng = TreePipelineEngine(
            ws,
            db=db,
            mode="fake",
            config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
        )
        ex = eng._ensure_execution(idempotency_key="facade-exec")
        tree_store.insert_branch(
            db.conn,
            branch_id="br-fac-1",
            execution_id=ex["execution_id"],
            artifact_id="art-fac-1",
            kind="idea",
            fork_reason="initial",
        )
        view = research_tree.v2_view(db.conn, ex["execution_id"])
        assert view["protocol"] == "tree-pipeline/v2"
        assert view["execution_id"] == ex["execution_id"]
        assert view["total_branches"] == 1
        assert len(view["branches"]) == 1
    finally:
        db.close()
