"""Reuse original paid Policy/audit receipts through actual R2 and Policy state."""
from __future__ import annotations

import json
import sqlite3
import asyncio

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.audit import COMPILER, build_audit_packet, compile_audit
from edara.framework.policy.audit_recovery import PROCESSOR, preview_recovery
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel, audit_system
from edara.framework.policy.science import PolicyScienceService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_recovery import FixtureCrash
from tests.framework.test_research_versions import research


class StrictHistoricalAudit(PolicyModel):
    """Simulate the pre-recovery audit behavior, retaining actual paid receipts."""
    def audit(self, decision, observation, *, job_id=None, intent=None):
        protocol = observation.get("audit_protocol", COMPILER)
        packet = build_audit_packet(decision, observation, protocol=protocol)
        self.last_audit_raw = None
        raw = self.client.complete_json(audit_system(protocol), json.dumps(packet, ensure_ascii=False, sort_keys=True),
                                       job_id=job_id, kind="policy_audit")
        self.last_audit_raw = raw
        return compile_audit(raw, decision, observation, protocol=protocol)


class HistoricalAuditClient(LiveModelClient):
    """Build an actual legacy receipt without today's output contract wrapper."""
    def complete_json(self, system, user, *, job_id, kind):
        from langchain_core.messages import HumanMessage, SystemMessage
        from edara.framework.providers.live import prepare_call, send_raw
        from edara.framework.execution.operations import OperationService
        from edara.framework.execution.store import digest
        operations = OperationService(self.db.conn)
        operations.initialize()
        prepared = prepare_call(self.profile, [SystemMessage(content=system), HumanMessage(content=user)], [], output_limit=4096)
        operation_id = "legacy-" + digest([job_id, kind, system, user])[:24]
        operations.prepare(operation_id, job_id=job_id, kind=kind, profile=self.profile, prepared=prepared,
                           request={"system": system, "user": user, "prepared": prepared.model_dump(mode="json")})
        claim = operations.claim(operation_id)
        try:
            raw = asyncio.run(send_raw(prepared, self.profile))
        except BaseException as error:
            operations.record_failure(operation_id, claim["attempt_number"], error)
            raise
        operations.capture_raw(operation_id, claim["attempt_number"], raw)
        return operations.process_saved(operation_id)["result"]


class NoNewModelCalls:
    def select(self, *args, **kwargs):
        raise AssertionError("Receipt adoption must not purchase or invent another Policy selection")

    def audit(self, *args, **kwargs):
        raise AssertionError("Receipt adoption must not resample the original independent audit")


def run_original(research, monkeypatch, *, fault="null", automatic=False):
    db, _, _ = research
    # Exercise receipt recovery rather than the unrelated capacity boundary.
    # The complete current action catalog exceeds the old 128k byte estimate.
    profile = _profile().model_copy(update={'context_window': 1_000_000})
    monkeypatch.setenv(profile.credential_env, "offline-receipt-fixture")
    sends = []

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        kind = "selection" if "offers" in packet else "audit"
        sends.append(kind)
        if kind == "selection":
            offer = next(o for o in packet["offers"] if o["action"] == "conclude" and o["operation"] == "inconclusive")
            evidence = next(alias for alias, entry in packet["references"].items() if entry["kind"] == "evidence")
            output = {"offer_id": offer["offer_id"], "reason": "Retain uncertainty within the supplied source's stated limits.",
                "research_task": {"scope": "The source observation alone supports no empirical conclusion.",
                    "evidence_refs": [evidence], "limitations": ["No experiment has been executed."],
                    "alternatives": ["A later authorized action may acquire independent source material."],
                    "reopen_conditions": ["New admitted evidence or an explicit revised research question."]}}
        else:
            if fault == "unknown":
                raise FrameworkError("outcome_unknown", "The fixture cannot prove whether the audit request was delivered")
            evidence = next(alias for alias, entry in packet["references"].items() if entry["kind"] == "evidence")
            output = {"verdict": "approve", "risk": "low", "reason": "The bounded conclusion retains the supplied uncertainty.",
                "prerequisites": [{"condition": "admitted_evidence", "reference": evidence}],
                "output_requirements": [], "carried_limits": [], "progress_assessments": [], "required_changes": [],
                "risk_note": None if fault == "null" else "This nonempty note must not be discarded."}
            if fault == "protocol":
                output.pop("risk_note")
                output["protocol"] = packet["protocol"]
        return _raw(prepared, content=json.dumps(output))

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    model = PolicyModel(LiveModelClient(db, profile, budget_microusd=100_000, phase="policy"))
    audit_type = PolicyModel if automatic else StrictHistoricalAudit
    client_type = LiveModelClient if automatic else HistoricalAuditClient
    auditor = audit_type(client_type(db, profile, budget_microusd=100_000, phase="policy_audit"))
    dispatcher = TracingDispatcher(db.path.parent, mode="live")
    loop = PolicyLoop(db.path.parent, model, dispatcher, mode="live", audit_model=auditor,
        budget_microusd=100_000, config={"fixture_model_config": profile.model_dump(mode="json")})
    # This fixture represents a retained pre-isolation failure. Today's loop
    # would isolate and replan it, so reproduce the old propagation boundary
    # while keeping actual native jobs, raw responses and fees intact.
    from edara.framework.policy import failure_recovery
    capture = failure_recovery.capture
    def historical_failure(conn, decision, observation, error, **kwargs):
        if kwargs.get('phase') == 'audit' and not automatic:
            raise error
        return capture(conn, decision, observation, error, **kwargs)
    with monkeypatch.context() as historical_loop:
        historical_loop.setattr(failure_recovery, 'capture', historical_failure)
        result = loop.run()
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    return loop, step, result, sends, dispatcher, profile


def frozen_origin(db, loop, step):
    return {
        "run": dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (loop.run_id,))),
        "step": dict(db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step["step_id"],))),
        "execution": dict(db.fetchone("SELECT * FROM execution_state WHERE execution_id=?", (loop.execution_id,))),
        "jobs": [dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE execution_id=? ORDER BY job_id", (loop.execution_id,))],
        "calls": [dict(r) for r in db.fetchall("SELECT c.* FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.execution_id=? ORDER BY c.call_id", (loop.execution_id,))],
        "raw": [dict(r) for r in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")],
    }


def continuation(db, old, step, profile, *, run_id=None, execution_id=None, dispatcher=None):
    no_models = NoNewModelCalls()
    actual = dispatcher or TracingDispatcher(db.path.parent, mode="live")
    loop = PolicyLoop(db.path.parent, no_models, actual, mode="live", audit_model=no_models,
        budget_microusd=0, run_id=run_id, execution_id=execution_id,
        config={"engineering_predecessor_execution_id": old.execution_id,
                "recover_audit_step": step["step_id"], "fixture_model_config": profile.model_dump(mode="json")})
    return loop, actual


def financial_state(db):
    budget = RuntimeService(db.conn).budget()
    return {key: budget[key] for key in ("limit_microusd", "settled_cost_microusd", "outstanding_hold_microusd", "available_microusd")}


def test_receipt_continuation_is_local_exact_and_preserves_original_failure(research, monkeypatch):
    db, _, _ = research
    old, step, failed, sends, dispatcher, profile = run_original(research, monkeypatch)
    assert failed["status"] == "audit_failed" and dispatcher.dispatched == []
    assert RuntimeService(db.conn).get_execution(old.execution_id)["status"] == "failed"
    before, money = frozen_origin(db, old, step), financial_state(db)
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    preview = preview_recovery(db.conn, step["step_id"])
    assert preview["model_calls_required_for_recovery"] == 0 and preview["existing_continuation"] is None
    assert db.conn.total_changes == changes
    db.conn.execute("PRAGMA query_only=OFF")
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version=?", (PROCESSOR,))["n"] == 0
    monkeypatch.delenv(profile.credential_env)
    new, restored = continuation(db, old, step, profile)
    result = new.run()
    assert result["status"] == "inconclusive", result
    assert [d["action"] for d in restored.dispatched] == ["conclude"]
    assert sends == ["selection", "audit"]
    assert frozen_origin(db, old, step) == before
    assert financial_state(db) == money
    receipt = db.fetchone("SELECT * FROM execution_commands WHERE idempotency_key=?", ("policy-audit-recovery:" + step["step_id"],))
    adopted = json.loads(receipt["result_json"])
    assert adopted["execution_id"] == new.execution_id
    assert adopted["origin_failure"]["step_status"] == "audit_failed"
    recovered = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (new.run_id,)))
    for field in ("decision_json", "offer_json", "selection_json", "observation_json", "audit_raw_json"):
        assert recovered[field] == step[field]
    assert recovered["status"] == "done" and json.loads(recovered["audit_json"])["verdict"] == "approve"
    assert db.fetchone("SELECT COUNT(*) n FROM execution_continuations")["n"] == 2
    processing = dict(db.fetchone("SELECT * FROM execution_processing WHERE processor_version=?", (PROCESSOR,)))
    assert processing["operation_id"] == preview["operation_id"] and processing["raw_id"] == preview["raw_id"]
    assert processing["error_code"] == "extra_null_fields" and "risk_note" in processing["error"]
    assert json.loads(processing["result_json"])["audit"]["compilation"]["representation_recovery"]["removed_fields"] == ["risk_note"]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE execution_processing SET error=NULL WHERE processing_id=?", (processing["processing_id"],))
    db.conn.rollback()
    # A second consumer cannot buy, adopt or dispatch the pending action again.
    duplicate, second_dispatcher = continuation(db, old, step, profile)
    again = duplicate.run()
    assert again["status"] != "inconclusive" and second_dispatcher.dispatched == []
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='policy_audit_recovery'")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 1
    assert sends == ["selection", "audit"] and financial_state(db) == money
    assert frozen_origin(db, old, step) == before


def test_changed_scientific_snapshot_cannot_adopt_the_original_audit(research, monkeypatch):
    db, service, contract = research
    old, step, _, sends, _, _ = run_original(research, monkeypatch)
    before = frozen_origin(db, old, step)
    payload = contract["payload"]
    service.register_contract({"topic": payload["topic"],
        "rq_ids": [q["rq_id"] for q in payload["questions"]],
        "research_questions": [q["question"] for q in payload["questions"]],
        "scope_rq_ids": payload["scope_rq_ids"], "required_rq_ids_by_stage": payload["required_rq_ids_by_stage"],
        "user_constraints": ["A newly specified scope constraint."], "out_of_scope": payload["exclusion"]},
        expected_version=contract["version_id"])
    changes = db.conn.total_changes
    with pytest.raises(FrameworkError) as rejected:
        preview_recovery(db.conn, step["step_id"])
    assert rejected.value.code == "audit_recovery_stale"
    assert db.conn.total_changes == changes and frozen_origin(db, old, step) == before
    assert sends == ["selection", "audit"]


@pytest.mark.parametrize("fault", ["nonempty", "unknown"])
def test_nonempty_or_unknown_audit_cannot_be_recovered_as_empty_representation(research, monkeypatch, fault):
    db, _, _ = research
    old, step, _, sends, _, _ = run_original(research, monkeypatch, fault=fault)
    before, money = frozen_origin(db, old, step), financial_state(db)
    if fault == 'nonempty':
        # Current output processing retains undeclared nonempty content as
        # unconsumed metadata; it is neither erased nor granted authority.
        preview = preview_recovery(db.conn, step['step_id'])
        compilation = preview['audit']['compilation']
        assert 'representation_recovery' not in compilation
        notes = compilation['output_processing']['metadata']['unconsumed_fields']
        assert notes[0]['path'] == ['risk_note']
        assert notes[0]['value'] == 'This nonempty note must not be discarded.'
        assert notes[0]['grants_authority'] is False
    else:
        with pytest.raises(FrameworkError) as rejected:
            preview_recovery(db.conn, step["step_id"])
        assert rejected.value.code == "audit_recovery_ineligible"
    assert frozen_origin(db, old, step) == before and financial_state(db) == money
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version=?", (PROCESSOR,))["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0
    assert sends == ["selection", "audit"]


def test_current_audit_records_the_local_interpretation_without_a_second_call(research, monkeypatch):
    db, _, _ = research
    loop, step, result, sends, dispatcher, _ = run_original(research, monkeypatch, automatic=True)
    assert result["status"] == "inconclusive", result
    assert sends == ["selection", "audit"] and len(dispatcher.dispatched) == 1
    assert json.loads(step["audit_raw_json"])["risk_note"] is None
    audit = json.loads(step["audit_json"])
    receipt = audit["compilation"]["output_processing"]
    record = db.fetchone("SELECT * FROM execution_processing WHERE processing_id=?", (receipt["processing_id"],))
    assert record and record["processor_version"].startswith("structured-output-processing/v1:")
    assert "risk_note" in json.loads(record["result_json"])["original_error"]
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 2
    assert RuntimeService(db.conn).get_execution(loop.execution_id)["status"] == "completed"


@pytest.mark.parametrize("boundary", ["adoption_commit", "action_commit"])
def test_adopted_receipts_resume_after_crash_without_repeating_dispatch(research, monkeypatch, boundary):
    from edara.framework.policy import audit_recovery

    db, _, _ = research
    old, step, _, sends, _, profile = run_original(research, monkeypatch)
    before, money = frozen_origin(db, old, step), financial_state(db)
    new, dispatcher = continuation(db, old, step, profile)
    with monkeypatch.context() as crash:
        if boundary == "adoption_commit":
            original = audit_recovery.adopt_step
            def interrupt(*args, **kwargs):
                original(*args, **kwargs)
                raise FixtureCrash("Receipt adoption committed before the action was dispatched")
            crash.setattr(audit_recovery, "adopt_step", interrupt)
        else:
            original = PolicyScienceService.conclude
            def interrupt(*args, **kwargs):
                original(*args, **kwargs)
                raise FixtureCrash("The adopted action committed before its parent step completed")
            crash.setattr(PolicyScienceService, "conclude", interrupt)
        with pytest.raises(FixtureCrash):
            new.run()
    assert len(dispatcher.dispatched) == (0 if boundary == "adoption_commit" else 1)
    runtime = RuntimeService(db.conn)
    paused = runtime.get_execution(new.execution_id)
    assert paused["status"] == "paused"
    runtime.control(new.execution_id, "resume", expected_control_revision=paused["control_revision"],
        idempotency_key="resume-receipt-" + boundary, reason="Complete only the original adopted receipt and action.")
    resumed, recovered_dispatcher = continuation(db, old, step, profile, run_id=new.run_id, execution_id=new.execution_id)
    result = resumed.run()
    assert result["status"] == "inconclusive", result
    assert len(dispatcher.dispatched) + len(recovered_dispatcher.dispatched) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_continuations")["n"] == 2
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version=?", (PROCESSOR,))["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 1
    assert sends == ["selection", "audit"] and financial_state(db) == money
    assert frozen_origin(db, old, step) == before
