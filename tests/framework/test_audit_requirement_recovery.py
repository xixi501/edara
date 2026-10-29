"""A saved audit's delivery obligations survive interpretation without re-review."""
from __future__ import annotations

import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, now, rows
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import audit_requirement_recovery as recovery
from edara.framework.policy.audit import V5_COMPILER, build_audit_packet
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.model import PolicyModel, audit_system
from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.offers import offers_from_view, offer_to_decision, reference_catalog
from edara.framework.policy.requirements import initialize, missing, record, verified_source
from edara.framework.research.models import TRANSITIONS
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_research_loop import decision_for, selection_for
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def _parents(research, kind, action):
    db, service, contract = research
    if kind == "idea" and action == "author_artifact":
        return None
    idea = service.create_version(idea_request(contract))
    if action == "review_version":
        return idea
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    if kind == "method":
        return idea
    method = service.create_version({"artifact_id": "method-parent", "kind": "method", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [idea["version_id"]],
        "payload": {"title": "A prospective paired comparison", "steps": ["Compare matched observation units."],
                    "validation": ["A null contrast would falsify the prediction."], "required_evidence": ["e1"]},
        "idempotency_key": "method-parent", "reason": "Prepare the exact independently reviewed parent.",
        "execution_context": {"source": "test", "actor": "parent-author"}})
    approve(db, service, method)
    return method


def _raw_audit(observation, kind):
    aliases = reference_catalog(observation)
    evidence = [key for key, value in aliases.items() if value["kind"] == "evidence"]
    problem = next(key for key, value in aliases.items() if value["kind"] == "problem")
    due = {"idea": "before_method", "method": "before_proposal", "proposal": "before_plan_design"}[kind]
    return {"verdict": "approve", "risk": "medium", "reason": "Authorize the delegated draft subject to every listed obligation.",
        "prerequisites": [{"condition": "admitted_evidence", "reference": key} for key in evidence],
        "output_requirements": [{"text": text, "target_ref": "action_output", "deadline": "action_completion"}
            for text in ("State the admitted observations and their limitations in the draft.",
                         "Define the measured constructs and the comparison benchmark separately.",
                         "Keep a null contrast and alternative explanations as possible outcomes.")]
            + [{"text": "Keep the draft prospective and state its scope exclusions.", "target_ref": "action_output", "deadline": due}],
        "carried_limits": [
            {"text": "Resolve the stated transfer question before the next design stage.", "target_ref": problem, "deadline": "before_method"},
            {"text": "Retain source-specific limitations in any later synthesis.", "target_ref": problem, "deadline": "before_synthesis"},
            {"text": "Verify the measurement bridge before making an empirical claim.", "target_ref": "action_output", "deadline": "before_execution"},
            {"text": "Disclose unresolved external validity in later writing.", "target_ref": "action_output", "deadline": "before_writing"}],
        "required_changes": ["Cite observations for the constructs actually measured.", "Make the prospective comparison budget explicit."],
        "progress_assessments": []}


@pytest.fixture
def capture(research, monkeypatch):
    db, service, contract = research
    ensure_schema(db)
    with db.transaction() as conn:
        for number in range(3, 8):
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "SELECT ?,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at FROM evidence WHERE evidence_id='e1'",
                ("e" + str(number),))
    response, sent = {}, []
    profile = _profile()
    async def send(prepared, configured):
        sent.append(prepared)
        if response["transport"] == "unknown":
            raise FrameworkError("outcome_unknown", "The original audit delivery is unknown")
        raw = _raw(prepared, content=canonical(response["raw"]), model=configured.model)
        if response["transport"] == "length":
            body = json.loads(base64.b64decode(raw.body_base64))
            body["choices"][0]["finish_reason"] = "length"
            raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
        return raw
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="policy", budget_microusd=200_000,
                         config={"profile": profile.model_dump(mode="json")}) as context:
        def make(*, kind="idea", action="author_artifact", defect=None, transport="received"):
            parent = _parents(research, kind, action)
            observation = view(research)
            common = {"artifact_kind": kind, "evidence_refs": ["e" + str(i) for i in range(1, 8)],
                      "problem_ids": [observation["problems"][0]["problem_id"]]}
            if action == "review_version":
                choice = decision_for(observation, action, target=parent)
            elif kind == "idea":
                choice = decision_for(observation, action, **common, parameters={"motivation": {
                    "claim": "The observations motivate a prospective comparison.", "reason": "The transfer remains unresolved.", "rq_ids": ["rq-1"]}})
            else:
                choice = decision_for(observation, action, parent_versions=[parent["version_id"]], **common)
            offers = offers_from_view(observation)
            selected = selection_for([offer.model_dump(mode="json") for offer in offers], choice)
            decision = offer_to_decision(next(offer for offer in offers if offer.offer_id == selected.offer_id), selected).model_dump(mode="json")
            raw = _raw_audit(observation, kind)
            if defect == "foreign_target":
                raw["output_requirements"][0]["target_ref"] = "foreign_target"
            elif defect == "carried_completion":
                raw["carried_limits"][2]["deadline"] = "action_completion"
            elif defect == "missing_field":
                raw["output_requirements"][1].pop("text")
            elif defect == "nonempty_extra":
                raw["nonempty_requirement"] = "Another obligation that must not disappear."
            response.update(raw=raw, transport=transport)
            packet = build_audit_packet(decision, observation, protocol=V5_COMPILER)
            payload = {"policy_run_id": "run-old", "step_id": "step-old", "decision": decision,
                       "observation": observation, "audit_protocol": V5_COMPILER}
            db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,budget_microusd,"
                "config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("run-old", str(db.path.parent), "live", profile.model, profile.model, 1, 200_000,
                 "fixture-config", "waiting", now(), context["execution_id"]))
            db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("audit-old", "execution", "policy_audit", "policy_audit", "running", canonical(payload), now()))
            db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,"
                "observation_json,status,error,created_at,audit_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("step-old", "run-old", 0, "step:0", digest(observation), action, canonical(decision), canonical(observation),
                 "audit_blocked", "Original deadline contract failure", now(), "audit-old"))
            db.conn.commit()
            client = LiveModelClient(db, profile, budget_microusd=200_000, phase="audit")
            with pytest.raises(FrameworkError):
                client.complete_json(audit_system(V5_COMPILER), json.dumps(packet, ensure_ascii=False, sort_keys=True),
                                     job_id="audit-old", kind="policy_audit")
            db.execute("UPDATE jobs SET status='blocked',error='Original deadline contract failure' WHERE job_id='audit-old'")
            db.execute("UPDATE policy_steps SET audit_raw_json=? WHERE step_id='step-old'",
                       (canonical(raw) if transport != "unknown" else None,))
            db.conn.commit()
            return {"db": db, "service": service, "contract": contract, "decision": decision, "observation": observation,
                    "operation_id": client.last_call_id, "profile": profile, "raw": deepcopy(raw), "sent": sent, "context": context}
        yield make


def _facts(db):
    return {table: rows(db.conn, "SELECT * FROM " + table + " ORDER BY rowid") for table in (
        "calls", "execution_operations", "execution_raw_responses", "execution_attempts", "execution_settlements",
        "jobs", "policy_steps", "policy_runs")}


def _resume_audit(item):
    db = item["db"]
    model = PolicyModel(LiveModelClient(db, item["profile"], budget_microusd=0, phase="audit"))
    audit = model.audit(PolicyDecision.model_validate(item["decision"]),
                        {**item["observation"], "audit_protocol": V5_COMPILER}, job_id="audit-old")
    db.execute("UPDATE jobs SET status='done',result=?,error=NULL WHERE job_id='audit-old'", (audit.model_dump_json(),))
    db.execute("UPDATE policy_steps SET status='audited',audit_json=?,error=NULL WHERE step_id='step-old'", (audit.model_dump_json(),))
    db.conn.commit()
    return audit


def test_cli_ui_and_reconciliation_share_delivery_recovery(capture):
    from edara.framework.policy.cli import _parser, _output_recovery
    from edara.framework.policy.audit_recovery import apply_output_recovery
    from edara.framework.ui.execution_api import output_recovery_view
    item = capture()
    db, identity = item["db"], item["operation_id"]
    operation = OperationService(db.conn).get(identity)
    changes = db.conn.total_changes
    args = _parser().parse_args(["output-recovery-preview", "--workspace", str(db.path.parent), "--operation", identity])
    cli = _output_recovery(args)
    ui = output_recovery_view(db.conn, operation)
    assert cli == ui and cli["recovery_kind"] == "artifact_delivery_requirements"
    assert db.conn.total_changes == changes and len(item["sent"]) == 1
    command = {"operation_id": identity, "expected_request_hash": operation["request_hash"],
               "evidence": {"kind": "saved_raw", "raw_id": operation["raw"]["raw_id"]}, "processing": "structured_output"}
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               ("reconcile", "execution", "operation_reconciliation", "execution_recovery", "running", canonical(command), now()))
    db.conn.commit()
    RuntimeService(db.conn).bind_job("reconcile", item["context"]["execution_id"])
    receipt = apply_output_recovery(db.conn, identity, job_id="reconcile")
    assert receipt["existing_processing"] and not receipt["publication_allowed"]
    assert len(_resume_audit(item).output_requirements) == 4 and len(item["sent"]) == 1


def test_replay_preserves_all_conditions_without_model_call(capture, monkeypatch):
    item = capture()
    db, op = item["db"], item["operation_id"]
    before, money = _facts(db), RuntimeService(db.conn).budget()
    failed = rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'")
    monkeypatch.delenv(item["profile"].credential_env)
    first = recovery.apply_recovery(db.conn, op, job_id="audit-old")
    assert recovery.apply_recovery(db.conn, op, job_id="audit-old") == first
    assert _facts(db) == before and RuntimeService(db.conn).budget() == money
    assert rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'") == failed
    assert OperationService(db.conn).saved_result(op)["result"] == item["raw"]
    audit = _resume_audit(item)
    assert audit.model_dump(mode="json") == first["audit"]
    assert len(audit.output_requirements) == 4 and len(audit.carried_limits) == 4 and len(audit.prerequisites) == 7
    assert list(audit.required_changes) == item["raw"]["required_changes"]
    for group in ("output_requirements", "carried_limits"):
        assert [condition["text"] for condition in getattr(audit, group)] == [condition["text"] for condition in item["raw"][group]]
    for condition in audit.output_requirements[:3]:
        assert condition["delivery_deadline"] == "action_completion" and condition["required_by"] == "idea_to_method"
    assert verified_source(db.conn, job_id="audit-old", step_id="step-old", readonly=True)[1] == first["audit"]
    assert rows(db.conn, "SELECT * FROM execution_processing WHERE status='invalid'") == failed
    assert len(item["sent"]) == 1 and first["scientific_requirements_fulfilled"] is False and first["publication_allowed"] is False


@pytest.mark.parametrize("kind", ["idea", "method", "proposal"])
def test_preview_is_readonly_and_binds_the_actual_artifact_gate(capture, kind):
    item = capture(kind=kind)
    db, before = item["db"], _facts(item["db"])
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        preview = recovery.preview_recovery(db.conn, item["operation_id"])
        assert recovery.verified_audit(db.conn, item["operation_id"], decision=item["decision"], observation=item["observation"]) is None
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert preview["status"] == "ready" and preview["source_protocol"] == V5_COMPILER
    assert all(v["required_by"] == TRANSITIONS[kind] and v["delivery_deadline"] == "action_completion"
               for v in preview["audit"]["output_requirements"][:3])
    assert preview["model_calls_required_for_recovery"] == 0 and _facts(db) == before and len(item["sent"]) == 1


def test_recovered_requirements_bind_to_r1_and_missing_delivery_prevents_eligibility(capture):
    item = capture()
    db, service = item["db"], item["service"]
    recovery.apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    audit = _resume_audit(item)
    version = service.create_version(idea_request(item["contract"]))
    assert approve(db, service, version)["qualification"] == "eligible"
    initialize(db.conn)
    dispatcher = Dispatcher(db.path.parent)
    dispatcher.set_execution_context({"source": "test", "policy_step_id": "step-old"},
        PolicyDecision.model_validate(item["decision"]), audit.model_dump(mode="json"))
    assert len(dispatcher.requirements) == 6  # Four artifact outputs, two future artifact limits.
    record(db.conn, dispatcher.requirements, artifact_id=version["artifact_id"], kind="idea", job_id="audit-old", step_id="step-old")
    assert len(missing(db.conn, version)) == 6
    assert service.eligibility(version["version_id"])["qualification"] == "stale"
    assert service.get_version(version["version_id"])["requirements"] == []
    assert len(item["sent"]) == 1


@pytest.mark.parametrize("defect", ["foreign_target", "carried_completion", "missing_field", "nonempty_extra", "review_action"])
def test_other_invalid_audit_content_cannot_use_delivery_recovery(capture, defect):
    item = capture(action="review_version" if defect == "review_action" else "author_artifact", defect=defect)
    db, before = item["db"], _facts(item["db"])
    changes = db.conn.total_changes
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(db.conn, item["operation_id"])
    with pytest.raises(FrameworkError):
        recovery.apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    assert db.conn.total_changes == changes and _facts(db) == before and len(item["sent"]) == 1


@pytest.mark.parametrize("part", ["raw", "raw_hash", "request"])
def test_changed_original_receipt_projection_blocks_recovery(capture, monkeypatch, part):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    before = _facts(db)
    original = OperationService.get
    def corrupted(service, identity):
        value = original(service, identity)
        if identity != operation or value is None:
            return value
        value = deepcopy(value)
        if part == "raw":
            raw = json.loads(value["raw"]["raw_json"])
            raw["status_code"] = 201
            value["raw"]["raw_json"] = canonical(raw)
        elif part == "raw_hash":
            value["raw"]["raw_hash"] = "0" * 64
        else:
            value["request"]["user"] = "{}"
        return value
    monkeypatch.setattr(OperationService, "get", corrupted)
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(db.conn, operation)
    assert _facts(db) == before and len(item["sent"]) == 1


@pytest.mark.parametrize("part", ["original_error", "processing", "command"])
def test_saved_interpretation_reverifies_original_error_and_command(capture, monkeypatch, part):
    item = capture()
    db, operation = item["db"], item["operation_id"]
    recovery.apply_recovery(db.conn, operation, job_id="audit-old")
    before, changes = _facts(db), db.conn.total_changes
    if part == "original_error":
        original = recovery.rows
        def corrupted_rows(conn, sql, args=()):
            values = original(conn, sql, args)
            if "processor_version,error_code,error FROM execution_processing" in sql:
                values = [{**value, "error": "Changed historical diagnostic"} for value in values]
            return values
        monkeypatch.setattr(recovery, "rows", corrupted_rows)
    elif part == "processing":
        original = recovery.row
        def corrupted_row(conn, sql, args=()):
            value = original(conn, sql, args)
            if value and value.get("processor_version") == recovery.PROCESSOR:
                result = json.loads(value["result_json"])
                result["audit"]["output_requirements"] = []
                return {**value, "result_json": canonical(result)}
            return value
        monkeypatch.setattr(recovery, "row", corrupted_row)
    else:
        original = RuntimeService._command
        def corrupted_command(service, key, request):
            value = original(service, key, request)
            return {**value, "publication_allowed": True} if key.startswith("artifact-audit-recovery:") and value else value
        monkeypatch.setattr(RuntimeService, "_command", corrupted_command)
    with pytest.raises(FrameworkError):
        recovery.verified_audit(db.conn, operation, decision=item["decision"], observation=item["observation"], job_id="audit-old")
    assert _facts(db) == before and db.conn.total_changes == changes and len(item["sent"]) == 1


@pytest.mark.parametrize("transport", ["unknown", "length"])
def test_unknown_or_incomplete_audit_is_never_replayed_or_resent(capture, transport):
    item = capture(transport=transport)
    db, before = item["db"], _facts(item["db"])
    with pytest.raises(FrameworkError):
        recovery.preview_recovery(db.conn, item["operation_id"])
    with pytest.raises(FrameworkError):
        recovery.apply_recovery(db.conn, item["operation_id"], job_id="audit-old")
    assert _facts(db) == before and len(item["sent"]) == 1


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_control_fence_prevents_new_interpretation(capture, control):
    item = capture()
    RuntimeService(item["db"].conn).control(item["context"]["execution_id"], control,
        expected_control_revision=0, idempotency_key=control, reason="Fixture user control")
    with pytest.raises(FrameworkError):
        recovery.apply_recovery(item["db"].conn, item["operation_id"], job_id="audit-old")
    assert not rows(item["db"].conn, "SELECT 1 FROM execution_processing WHERE processor_version=?", (recovery.PROCESSOR,))
    assert len(item["sent"]) == 1


def test_changed_consumer_input_cannot_claim_the_old_audit(capture):
    item = capture()
    recovery.apply_recovery(item["db"].conn, item["operation_id"], job_id="audit-old")
    changed = deepcopy(item["decision"])
    changed["reason"] = "A different substantive proposal."
    with pytest.raises(FrameworkError):
        recovery.verified_audit(item["db"].conn, item["operation_id"], decision=changed,
                                observation=item["observation"], job_id="audit-old")
    assert len(item["sent"]) == 1
