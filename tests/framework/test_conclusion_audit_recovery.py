"""Offline R2 receipts prove contract migration, never scientific fulfillment."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, now, rows
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.audit import V3_COMPILER, build_audit_packet
from edara.framework.policy.conclusion_recovery import PROCESSOR, apply_recovery, preview_recovery, verified_audit
from edara.framework.policy.conclusions import proposed_report, report_audit
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.model import PolicyModel, audit_system
from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.requirements import verified_source
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_research_loop import decision_for
from tests.framework.test_research_versions import research


RAW = {"verdict": "approve", "risk": "medium", "reason": "Proceed only with the specified bounded report.",
    "required_changes": [], "prerequisites": [], "progress_assessments": [],
    "output_requirements": [
        {"text": "Keep status inconclusive and restrict claims to the admitted observations.",
         "target_ref": "action_output", "deadline": "this_stage"},
        {"text": "Carry the unresolved questions and their original reopening conditions.",
         "target_ref": "action_output", "deadline": "this_stage"}],
    "carried_limits": [{"text": "Acquire independent bridging evidence before generalizing a later method.",
                        "target_ref": "action_output", "deadline": "before_method"}]}


@pytest.fixture
def capture(research, monkeypatch):
    db, _, _ = research
    ensure_schema(db)
    observation = view(research)
    decision = PolicyDecision.model_validate(decision_for(observation, "conclude", parameters={
        "status": "inconclusive", "scope": "Only the admitted observation is described.",
        "limitations": ["No empirical generalization is established."],
        "unresolved": ["A future method requires bridging evidence."],
        "reopen_conditions": ["Independent bridging evidence is admitted."]})).model_dump(mode="json")
    profile = _profile()
    sent = []
    response = {}

    async def send(prepared, configured):
        sent.append(prepared)
        if response.get("unknown"):
            raise FrameworkError("outcome_unknown", "Uncertain transport fixture")
        return _raw(prepared, content=json.dumps(response["raw"]))

    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="policy", budget_microusd=100_000,
                         config={"profile": profile.model_dump(mode="json")}) as context:
        def make(raw=None, *, unknown=False):
            response.update(raw=deepcopy(RAW if raw is None else raw), unknown=unknown)
            packet = build_audit_packet(decision, observation, protocol=V3_COMPILER)
            payload = {"policy_run_id": "run-old", "step_id": "step-old", "decision": decision,
                       "observation": observation, "audit_protocol": V3_COMPILER}
            db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
                "budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("run-old", str(db.path.parent), "live", profile.model, profile.model, 1, 100_000,
                 "fixture-config", "waiting", now(), context["execution_id"]))
            db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("audit-old", "execution", "policy_audit", "policy_audit", "running", canonical(payload), now()))
            db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
                "action,decision_json,observation_json,status,created_at,audit_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("step-old", "run-old", 1, "step:1", digest(observation), "conclude", canonical(decision),
                 canonical(observation), "audit_blocked", now(), "audit-old"))
            db.conn.commit()
            client = LiveModelClient(db, profile, budget_microusd=100_000, phase="policy_audit")
            with pytest.raises(FrameworkError):
                client.complete_json(audit_system(V3_COMPILER), json.dumps(packet, ensure_ascii=False, sort_keys=True),
                                     job_id="audit-old", kind="policy_audit")
            db.execute("UPDATE jobs SET status='blocked',error='Original contract rejected nonempty conditions' WHERE job_id='audit-old'")
            db.execute("UPDATE policy_steps SET error='Original contract rejected nonempty conditions',audit_raw_json=? "
                       "WHERE step_id='step-old'", (canonical(response["raw"]) if not unknown else None,))
            db.conn.commit()
            return {"db": db, "operation_id": client.last_call_id, "decision": decision, "observation": observation,
                    "context": context, "sent": sent, "profile": profile, "payload": payload, "raw": response["raw"]}
        yield make


def _facts(db):
    return {name: rows(db.conn, "SELECT * FROM " + name + " ORDER BY rowid") for name in (
        "calls", "execution_operations", "execution_raw_responses", "execution_attempts", "execution_settlements",
        "policy_steps", "policy_runs", "jobs")}


def test_preview_is_readonly_and_preserves_unverified_conditions(capture):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    before, changes = _facts(db), db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        preview = preview_recovery(db.conn, operation)
        assert verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"]) is None
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert preview["allowed_actions"] == ["apply_local_recovery"]
    assert preview["model_calls_required_for_recovery"] == 0 and not preview["existing_processing"]
    assert preview["source_protocol"] == V3_COMPILER and preview["original_error"]
    for group in ("output_requirements", "carried_limits"):
        for raw, condition in zip(RAW[group], preview["audit"][group], strict=True):
            assert {key: condition[key] for key in raw} == raw
            assert condition["target_type"] == "conclusion" and condition["verification"] is None
            assert condition["report_hash"] == digest(proposed_report(item["decision"]))
    assert _facts(db) == before and len(item["sent"]) == 1


def test_apply_is_append_only_idempotent_and_cannot_approve_report(capture, monkeypatch):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    before = _facts(db)
    failures = rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'")
    money = RuntimeService(db.conn).budget()
    monkeypatch.delenv(item["profile"].credential_env)
    first = apply_recovery(db.conn, operation, job_id="audit-old")
    assert apply_recovery(db.conn, operation, job_id="audit-old") == first
    assert _facts(db) == before and RuntimeService(db.conn).budget() == money
    assert rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'") == failures
    assert len(rows(db.conn, "SELECT 1 FROM execution_processing WHERE processor_version=?", (PROCESSOR,))) == 1
    assert len(rows(db.conn, "SELECT 1 FROM execution_commands WHERE kind='conclusion_audit_recovery'")) == 1
    model = PolicyModel(LiveModelClient(db, item["profile"], budget_microusd=0, phase="policy_audit"))
    audit = model.audit(PolicyDecision.model_validate(item["decision"]),
                        {**item["observation"], "audit_protocol": V3_COMPILER}, job_id="audit-old")
    assert audit.model_dump(mode="json") == first["audit"] and len(item["sent"]) == 1
    # Normal resume may update the projections. Immutable failure receipts still
    # prove the migration after this state change, and obligations still block.
    db.execute("UPDATE jobs SET status='done',result=?,error=NULL WHERE job_id='audit-old'", (audit.model_dump_json(),))
    db.execute("UPDATE policy_steps SET status='audited',audit_json=?,error=NULL,action_job_id='action' WHERE step_id='step-old'", (audit.model_dump_json(),))
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ("action", "execution", "policy_dispatch", "policy_dispatch", "running", "{}", now()))
    RuntimeService(db.conn).bind_job("action", item["context"]["execution_id"])
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ("conclusion", "execution", "policy_conclude", "research", "running",
         canonical({"step_id": "step-old", "decision": item["decision"]}), now()))
    RuntimeService(db.conn).bind_job("conclusion", item["context"]["execution_id"], parent_job_id="action")
    assert verified_source(db.conn, job_id="conclusion", step_id="step-old", readonly=True)[1] == first["audit"]
    with pytest.raises(FrameworkError) as failure:
        report_audit(db.conn, {**proposed_report(item["decision"]), "idempotency_key": "report"}, job_id="conclusion")
    assert failure.value.code == "conclusion_requirements_open"
    assert rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'") == failures
    assert len(item["sent"]) == 1


@pytest.mark.parametrize("fault", ["nonempty_unknown", "missing_science", "invalid_reference", "illegal_deadline", "forged_fulfillment"])
def test_migration_cannot_repair_other_scientific_errors(capture, fault):
    raw = deepcopy(RAW)
    if fault == "nonempty_unknown":
        raw["risk_note"] = "Retain this scientific qualification."
    elif fault == "missing_science":
        del raw["reason"]
    elif fault == "invalid_reference":
        raw["output_requirements"][0]["target_ref"] = "invented_source"
    elif fault == "illegal_deadline":
        raw["carried_limits"][0]["deadline"] = "this_stage"
    else:
        raw["output_requirements"][0]["fulfillment"] = {"judgment": "confirmed", "report_refs": ["/status"], "reason": "Claimed by old output."}
    item = capture(raw)
    db = item["db"]
    before, changes = _facts(db), db.conn.total_changes
    with pytest.raises((FrameworkError, ValueError)):
        preview_recovery(db.conn, item["operation_id"])
    with pytest.raises((FrameworkError, ValueError)):
        apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    assert db.conn.total_changes == changes and _facts(db) == before
    assert not rows(db.conn, "SELECT 1 FROM execution_processing WHERE processor_version=?", (PROCESSOR,))
    assert len(item["sent"]) == 1


def test_unknown_has_no_interpretation_and_never_resends(capture):
    item = capture(unknown=True)
    db = item["db"]
    before = _facts(db)
    with pytest.raises(FrameworkError):
        preview_recovery(db.conn, item["operation_id"])
    with pytest.raises(FrameworkError):
        apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    assert _facts(db) == before and len(item["sent"]) == 1


def test_new_consumer_requires_explicit_continuation_and_exact_input(capture):
    raw = {**deepcopy(RAW), "protocol": V3_COMPILER}
    item = capture(raw)
    db, operation = item["db"], item["operation_id"]
    apply_recovery(db.conn, operation, job_id="audit-old")
    for identity, payload in (("new-audit", item["payload"]),
                              ("wrong-audit", {**item["payload"], "decision": {**item["decision"], "reason": "Changed scientific reason"}})):
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
            (identity, "execution", "policy_audit", "policy_audit", "running", canonical(payload), now()))
        RuntimeService(db.conn).bind_job(identity, item["context"]["execution_id"])
    with pytest.raises(FrameworkError):
        verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"], job_id="new-audit")
    with pytest.raises(FrameworkError, match="exact original decision"):
        apply_recovery(db.conn, operation, job_id="wrong-audit")
    assert not rows(db.conn, "SELECT 1 FROM execution_continuations")
    result = apply_recovery(db.conn, operation, job_id="new-audit")
    assert result["metadata"] == {"protocol": V3_COMPILER}
    assert verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"],
                          job_id="new-audit").model_dump(mode="json") == result["audit"]
    assert len(rows(db.conn, "SELECT 1 FROM execution_continuations")) == 1
    assert len(rows(db.conn, "SELECT 1 FROM execution_processing WHERE processor_version=?", (PROCESSOR,))) == 1
    assert len(item["sent"]) == 1


@pytest.mark.parametrize("valid_hash", [True, False])
def test_reconciliation_consumer_has_exact_receipt_binding_but_no_audit_authority(capture, valid_hash):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    preview = preview_recovery(db.conn, operation)
    payload = {"operation_id": operation, "expected_request_hash": preview["request_hash"] if valid_hash else "wrong",
               "evidence": {"kind": "saved_raw", "raw_id": preview["raw_id"]}}
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ("local-recovery", "execution", "operation_reconciliation", "execution_recovery", "running", canonical(payload), now()))
    RuntimeService(db.conn).bind_job("local-recovery", item["context"]["execution_id"], action_budget_microusd=0)
    before = _facts(db)
    if valid_hash:
        apply_recovery(db.conn, operation, job_id="local-recovery")
        with pytest.raises(FrameworkError, match="exact original decision"):
            verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"], job_id="local-recovery")
        assert verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"],
                              job_id="audit-old") is not None
    else:
        with pytest.raises(FrameworkError, match="exact original operation"):
            apply_recovery(db.conn, operation, job_id="local-recovery")
        assert not rows(db.conn, "SELECT 1 FROM execution_continuations")
    assert _facts(db) == before and len(item["sent"]) == 1


@pytest.mark.parametrize("field", ["decision", "observation"])
def test_persisted_interpretation_rejects_changed_caller_input(capture, field):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    apply_recovery(db.conn, operation, job_id="audit-old")
    decision, observation = deepcopy(item["decision"]), deepcopy(item["observation"])
    if field == "decision":
        decision["parameters"]["scope"] = "An unreviewed different report."
    else:
        observation["problems"] = []
    with pytest.raises(FrameworkError, match="different decision or observation"):
        verified_audit(db.conn, operation, decision=decision, observation=observation, job_id="audit-old")
    assert len(item["sent"]) == 1


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_pause_and_stop_forbid_publication(capture, control):
    item = capture()
    db = item["db"]
    runtime = RuntimeService(db.conn)
    runtime.control(item["context"]["execution_id"], control, expected_control_revision=0,
                    reason="Cooperative control", idempotency_key=control)
    with pytest.raises(FrameworkError):
        apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    assert not rows(db.conn, "SELECT 1 FROM execution_processing WHERE processor_version=?", (PROCESSOR,))
    assert len(item["sent"]) == 1
