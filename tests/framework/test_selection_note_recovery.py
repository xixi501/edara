from __future__ import annotations

from copy import deepcopy
import json

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.policy.action_contract import CONCLUSION_NOTE_ALIASES
from edara.framework.policy.audit_recovery import preview_output_recovery, apply_output_recovery
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import PROTOCOL, offers_from_view
from edara.framework.policy.selection_packet import selection_packet
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offers import view
from tests.framework.test_policy_research_loop import decision_for, selection_for
from tests.framework.test_research_versions import research, idea_request


def simple_contract(*, aliases=True, declared=False):
    properties = {"reopen_conditions": {"type": "array", "items": {"type": "string"}}}
    if declared:
        properties["reopen_conditions_note"] = {"type": "string"}
    return OutputContract(role="fixture", semantic_validator="fixture/v1", schema={"type": "object",
        "properties": {"research_task": {"type": "object", "properties": properties,
            "required": ["reopen_conditions"], "additionalProperties": False}}, "required": ["research_task"],
        "additionalProperties": False}, list_note_aliases=CONCLUSION_NOTE_ALIASES if aliases else {})


def test_declared_note_is_preserved_verbatim_without_overwriting_conditions():
    raw = {"research_task": {"reopen_conditions": ["Keep the original condition."],
                             "reopen_conditions_note": "  新条件：保留标点；不要改写。\n"}}
    original = deepcopy(raw)
    decoded = decode_output(raw, simple_contract())
    assert raw == original
    assert decoded["payload"]["research_task"]["reopen_conditions"] == [*raw["research_task"]["reopen_conditions"], raw["research_task"]["reopen_conditions_note"]]
    assert decoded["changes"][0]["rule"] == "list_note_append"
    assert decode_output(raw, simple_contract(declared=True))["payload"] == raw
    with pytest.raises(OutputIssue):
        decode_output(raw, simple_contract(aliases=False))


@pytest.mark.parametrize("fault", ["unknown", "object_note", "missing_list"])
def test_note_rule_does_not_erase_unknown_or_invent_a_destination(fault):
    raw = {"research_task": {"reopen_conditions": ["An existing condition"], "reopen_conditions_note": "A preserved note"}}
    if fault == "unknown":
        raw["research_task"]["another_requirement"] = "This must not be discarded"
    elif fault == "object_note":
        raw["research_task"]["reopen_conditions_note"] = {"scientific_claim": "Do not coerce this to text"}
    else:
        raw["research_task"].pop("reopen_conditions")
    with pytest.raises(OutputIssue):
        decode_output(raw, simple_contract())


def test_saved_selection_note_recovers_without_rebuy_or_conclusion(research, monkeypatch):
    db, service, topic = research
    ensure_schema(db)
    observation = json.loads(canonical(view(research)))  # Match the real saved Policy observation before enumerating Offers.
    offers = offers_from_view(observation)
    choice = decision_for(observation, "conclude", parameters={"status": "inconclusive", "scope": "Only the unresolved design question.",
        "unresolved": ["The supplied observation does not settle the design."], "reopen_conditions": ["New admissible observations resolve the question."],
        "alternatives": ["Additional readings remain a possible next action."]})
    selection = selection_for([item.model_dump(mode="json") for item in offers], choice).model_dump(mode="json")
    selection["research_task"]["reopen_conditions_note"] = "A preserved annotation about reopening the design question."
    expected = deepcopy(selection)
    expected["research_task"]["reopen_conditions"].append(expected["research_task"].pop("reopen_conditions_note"))
    user = json.dumps(selection_packet(offers, observation), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    frozen = contract_for_call("policy_selection", user).model_copy(update={"list_note_aliases": {}})
    sent = []
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    async def send(prepared, configured):
        sent.append(prepared)
        return _raw(prepared, content=canonical(selection), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="policy", budget_microusd=200_000,
                         config={"profile": profile.model_dump(mode="json"), "mode": "fake", "policy_protocol": PROTOCOL}) as execution:
        job = start_job(db, kind="policy", phase="policy", payload={"policy_run_id": "note-run", "step_id": "note-step",
                        "observation": observation, "repair_error": None})
        db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("note-run", str(db.path.parent), "live", "fixture", 0, 200_000, "fixture", "running", now(), execution["execution_id"]))
        db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,observation_json,action,decision_json,status,decision_job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("note-step", "note-run", 0, "step:0", digest(observation), canonical(observation), "decide", "{}", "decision_blocked", job, now()))
        db.conn.commit()
        client = LiveModelClient(db, profile, budget_microusd=200_000)
        # Recreate the historical failure before explanatory projection existed;
        # today's local processor can already preserve this annotation for free.
        monkeypatch.setattr('edara.framework.execution.output_projection.recover_projection', lambda *args: None)
        with pytest.raises(OutputIssue):
            client.complete_json("Choose the original action", user, job_id=job, kind="policy_selection", output_contract=frozen)
        op = OperationService(db.conn).get(client.last_call_id)
        raw_before = deepcopy(op["raw"])
        failures = [dict(x) for x in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (op["operation_id"],))]
        money = RuntimeService(db.conn).budget()
        changes = db.conn.total_changes
        preview = preview_output_recovery(db.conn, op["operation_id"])
        assert preview["status"] == "ready" and preview["recovery_kind"] == "selection_list_note", preview.get("contract_recovery_error")
        assert not preview["publication_allowed"] and db.conn.total_changes == changes
        consumer = start_job(db, kind="operation_reconciliation", phase="execution_recovery", payload={
            "operation_id": op["operation_id"], "expected_request_hash": op["request_hash"], "evidence": {"kind": "saved_raw", "raw_id": op["raw"]["raw_id"]}})
        receipt = apply_output_recovery(db.conn, op["operation_id"], job_id=consumer)
        assert apply_output_recovery(db.conn, op["operation_id"], job_id=consumer) == receipt
        actual = PolicyModel(client).select([item.model_dump(mode="json") for item in offers], observation, job_id=job)
        assert actual.model_dump(mode="json") == expected and len(sent) == 1
        assert RuntimeService(db.conn).budget() == money
        assert OperationService(db.conn).get(op["operation_id"])["raw"] == raw_before
        assert [dict(x) for x in db.fetchall("SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid'", (op["operation_id"],))] == failures
        assert not db.fetchone("SELECT 1 FROM policy_science_conclusions")
        assert not db.fetchone("SELECT 1 FROM calls WHERE kind='policy_audit'")
        # A newly available scientific object changes the reason for stopping.
        # The normalized old selection remains readable, but must not be audited
        # or published as though it observed this new research state.
        service.create_version(idea_request(topic))
        from tests.framework.policy_test_control import ControlledPolicyLoop
        from edara.framework.policy.dispatch import Dispatcher
        from edara.framework.execution.service import RuntimeControlError
        class NoOldConclusionAudit:
            def audit(self, *args, **kwargs):
                raise AssertionError("A stale conclusion must be reobserved before buying an audit")
        loop = ControlledPolicyLoop(db.path.parent, PolicyModel(client), Dispatcher(db.path.parent, mode="fake"),
            mode="fake", run_id="note-run", max_steps=1, audit_model=NoOldConclusionAudit())
        with pytest.raises(RuntimeControlError):
            loop.run()
        assert db.fetchone("SELECT status FROM policy_steps WHERE step_id='note-step'")["status"] == "stale"
        assert len(sent) == 1 and not db.fetchone("SELECT 1 FROM policy_science_conclusions")
