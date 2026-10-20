"""An engineering-only Policy stop retains the exact failed worker checkpoint."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json
import sqlite3

import aiosqlite
import pytest
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.runtime import host
from edara.framework.runtime.control import control_graph
from edara.framework.runtime.ownership import own_run
from edara.framework.runtime.task_graph import task_graph
from edara.framework.storage import execution_maintenance as maintenance
from edara.framework.storage.resources import release_leaked_slot
from live_candidate_fixture import LiveCandidateFixture, wire_messages
from edara.framework.providers.science_fake import visible
from test_execution_maintenance import specification


DEADLINE = "Provider request deadline elapsed before a complete raw response was captured; no automatic resend"


def _raw(prepared, profile, content):
    body = {"model": profile.model, "choices": [{"finish_reason": "stop",
        "message": {"role": "assistant", "content": json.dumps(content)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    return RawModelResponse(status_code=200, headers={},
        body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
        request_fingerprint=prepared.request_fingerprint)


async def _graph(fixture, *, task=None, resume=False, hook=None):
    """Use the host's persisted thread identities for both graphs."""
    async def no_hook(*_):
        pass
    serde = JsonPlusSerializer(allowed_msgpack_modules=[
        ("edara.framework.domain.science", "ScienceDraft"),
        ("edara.framework.domain.proposal", "ProposalDraft")])
    async with aiosqlite.connect(fixture.repo.root / "checkpoints.sqlite") as connection:
        saver = AsyncSqliteSaver(connection, serde=serde)
        if task is None:
            graph = control_graph(fixture.repo, fixture.calls, saver, hook or no_hook)
            config = {"configurable": {"thread_id": fixture.repo.run_id + "/control"}}
            initial = None if resume else {"round_index": fixture.last_policy_round}
        else:
            graph = task_graph(task, fixture.repo, fixture.calls, None, saver, no_hook)
            config = {"configurable": {"thread_id": fixture.repo.run_id + "/task/" + task.task_id}}
            checkpoint = await graph.aget_state(config)
            initial = None if checkpoint.values or checkpoint.next else {"task_id": task.task_id}
        return await graph.ainvoke(initial, config, durability="sync")


def _execute(fixture, task):
    return asyncio.run(_graph(fixture, task=task))


def _finish_remaining_acquisition(fixture, monkeypatch):
    """Consume the other real menu methods with honest unable outcomes."""
    async def send(prepared, profile):
        fixture.clock.advance()
        fixture.sent.append(prepared)
        if not prepared.body.get("tools"):
            packet = next(json.loads(row["content"]) for row in prepared.body["messages"]
                if row["role"] == "user")
            value = deepcopy(next(action for action in packet["legal_actions"]
                if action.get("work_kind") == "acquire"))
            scope = value.pop("acquisition_scope")
            value.update(reason="Inspect the remaining authorized local method.", acquisition={
                "gap_ids": scope["gap_ids"], "method": scope["methods"][0], "target_ids": [],
                "expected_change": "Find whether this local method supplies further usable evidence."})
            return _raw(prepared, profile, value)
        _, context, _ = visible(wire_messages(prepared.body["messages"]))
        package = context["package"]
        value = {"kind": "acquire", "text": "This method supplied no additional evidence; extraction remains outstanding.",
            "gap_results": [{"gap_id": key, "status": "unable", "span_ids": [],
                "explanation": "No additional reliable evidence was produced by this local method."}
                for key in package["acquisition_intent"]["request"]["gap_ids"]]}
        body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [{"id": "local-outcome-" + str(len(fixture.sent)),
                "type": "function", "function": {"name": "ScienceDraft", "arguments": json.dumps(value)}}]}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())
    with monkeypatch.context() as local:
        local.setattr("edara.framework.providers.live.send_raw", send)
        for _ in range(3):
            fixture.execute(fixture.dispatch("acquire"))


def _stopped_summary(tmp_path, monkeypatch, *, diagnostic=DEADLINE, exhaust_acquisition=True):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    monkeypatch.setattr(fixture, "_graph", lambda **kwargs: _graph(fixture, **kwargs))
    fixture.execute(fixture.dispatch("acquire"))
    if exhaust_acquisition:
        _finish_remaining_acquisition(fixture, monkeypatch)
    task = fixture.dispatch("extract")
    original_settings = fixture.repo.runtime_settings
    monkeypatch.setattr(fixture.repo, "runtime_settings", lambda: {
        **original_settings(), "summary_trigger": 3, "summary_keep": 2})
    original_send, failed = fixture.send, []

    async def send(prepared, profile):
        if not prepared.body.get("tools") and prepared.body["messages"][0]["content"].startswith("Summarize working history"):
            operation_id = next(row["operation_id"] for row in fixture.calls.rows()
                if row["phase"] == "dispatching" and row["kind"] == "summary")
            fixture.clock.advance()
            fixture.sent.append(prepared)
            if not failed:
                failed.append(operation_id)
                raise FrameworkError("outcome_unknown", diagnostic)
            return _raw(prepared, profile, {"kind": "working_summary",
                "notes": "The actual source receipts remain necessary; no review has accepted these claims."})
        if fixture.policy_kind == "stop" and not prepared.body.get("tools"):
            fixture.clock.advance()
            fixture.sent.append(prepared)
            return _raw(prepared, profile, {"action": "stop",
                "reason": "The unresolved extract summary blocks the only remaining source range."})
        return await original_send(prepared, profile)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with pytest.raises(FrameworkError, match="complete raw response|unavailable after dispatch") as error:
        _execute(fixture, task)
    fixture.repo.report_failure(task.task_id, error.value.code, str(error.value))
    operation_id = failed[0]
    with fixture.repo.workspace.connection() as db:
        account = db.execute("SELECT account_id FROM operations WHERE operation_id=?", (operation_id,)).fetchone()[0]
    release_leaked_slot(fixture.repo.workspace, account_id=account, operation_id=operation_id,
        reason="The isolated fake summary sender exited; preserve its uncertain reservation.")
    observation = fixture.repo.observe()
    assert observation.pending_task_ids == ()
    actions = fixture.repo.legal_actions(observation)
    if not exhaust_acquisition:
        assert all(action["action"] != "stop" for action in actions)
        fixture.repo.pause(True)
        with own_run(fixture.repo.root):
            pass
        with fixture.repo.workspace.connection() as db:
            decision = json.loads(db.execute("SELECT data FROM decisions WHERE run_id=? ORDER BY round_index DESC LIMIT 1",
                (fixture.repo.run_id,)).fetchone()[0])
        return fixture, task, operation_id, decision
    assert actions == [{"action": "stop"}]
    fixture.policy_kind = "stop"
    with fixture.repo.workspace.connection() as db:
        fixture.last_policy_round = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0]
    result = asyncio.run(fixture._graph())
    decision = result["decision"]
    assert decision["admission_status"] == "admitted" and decision["draft"]["action"] == "stop"
    fixture.repo.pause(True)
    with own_run(fixture.repo.root):
        pass
    return fixture, task, operation_id, decision


def _spec(fixture, operation_id, decision):
    value = specification(fixture.repo)
    value.update(unknown_operations=[operation_id], legacy_deadline_operations=[operation_id],
        enable_model_recovery=True, engineering_stop={"decision_id": decision["decision_id"],
            "decision_sha256": maintenance.sha(decision)})
    return value


def test_exact_stopped_summary_recovers_original_checkpoint_and_keeps_money(tmp_path, monkeypatch):
    fixture, task, operation_id, decision = _stopped_summary(tmp_path, monkeypatch)
    row = deepcopy(fixture.calls.ledger.row(operation_id))
    assert fixture.repo.observe().stopped and fixture.repo.observe().paused
    assert fixture.repo.receipt(task.task_id) is None
    original_tasks = fixture.repo.tasks()
    received = {item["operation_id"]: deepcopy(item) for item in fixture.calls.rows()
        if item["phase"] == "received"}
    with fixture.repo.workspace.connection() as db:
        protected = {table: [tuple(value) for value in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("tasks", "decisions", "failures", "operations", "attempts", "consumption", "scopes")}
    checkpoint_sha256 = hashlib.sha256((fixture.repo.root / "checkpoints.sqlite").read_bytes()).hexdigest()
    plan = maintenance.preview(fixture.repo, _spec(fixture, operation_id, decision))
    receipt = maintenance.apply(fixture.repo, plan)
    assert receipt["plan"]["engineering_stop"]["original_decision"] == decision
    assert receipt["plan"]["engineering_stop"]["original_stop_reason"] == decision["draft"]["reason"]
    assert maintenance.apply(fixture.repo, plan) == receipt
    assert fixture.repo.observe().paused and not fixture.repo.observe().stopped
    assert fixture.repo.observe().pending_task_ids == (task.task_id,)
    assert hashlib.sha256((fixture.repo.root / "checkpoints.sqlite").read_bytes()).hexdigest() == checkpoint_sha256
    with fixture.repo.workspace.connection() as db:
        for table, before in protected.items():
            assert [tuple(value) for value in db.execute(f"SELECT * FROM {table} ORDER BY rowid")] == before
    fixture.clock.advance()
    fixture.repo.pause(False)
    async def pause_after_commit(boundary, task_id):
        if boundary == "after_science_commit" and task_id == task.task_id:
            await asyncio.to_thread(fixture.repo.pause, True)
    resumed = asyncio.run(host.run(fixture.repo, fixture.calls, resume=True, hooks=pause_after_commit))
    assert resumed["observation"]["paused"] and not resumed["observation"]["stopped"]
    assert fixture.repo.receipt(task.task_id).status == "recorded"
    assert fixture.repo.tasks() == original_tasks
    now = fixture.calls.ledger.row(operation_id)
    assert now["phase"] == "received" and now["send_count"] == 2
    assert now["request"] == row["request"] and now["attempts"][0] == row["attempts"][0]
    assert now["reserved_microusd"] == row["reserved_microusd"] > 0
    assert now["cost_microusd"] == 140 and now["uncertain_attempts"][0]["status"] == "billing_uncertain"
    for identity, before in received.items():
        after = fixture.calls.ledger.row(identity)
        assert after["send_count"] == before["send_count"] and after["cost_microusd"] == before["cost_microusd"]
        assert after["request"] == before["request"] and after.get("raw_response") == before.get("raw_response")
    before = fixture.calls.rows()
    fixture.reopen()
    _execute(fixture, task)
    assert fixture.calls.rows() == before and maintenance.apply(fixture.repo, plan) == receipt
    fixture.repo.pause(True)
    with pytest.raises(FrameworkError):
        maintenance.preview(fixture.repo, _spec(fixture, operation_id, decision))
    assert fixture.calls.rows() == before


@pytest.mark.parametrize("defect", ["no_stop_permission", "no_deadline_permission", "wrong_decision",
    "wrong_hash", "stop_reason", "not_admitted", "no_causal_event", "scientific_failure",
    "missing_checkpoint", "cancelled_task", "retained_hold_exhausts_budget", "wire_content", "logical_messages"])
def test_stop_recovery_rejects_unbound_or_scientific_endings(tmp_path, monkeypatch, defect):
    fixture, task, operation_id, decision = _stopped_summary(tmp_path, monkeypatch)
    spec = _spec(fixture, operation_id, decision)
    if defect == "no_stop_permission":
        spec.pop("engineering_stop")
    elif defect == "no_deadline_permission":
        spec.pop("legacy_deadline_operations")
    elif defect == "wrong_decision":
        spec["engineering_stop"]["decision_id"] = decision["decision_id"] + ":other"
    elif defect == "wrong_hash":
        spec["engineering_stop"]["decision_sha256"] = "0" * 64
    elif defect in {"not_admitted", "no_causal_event"}:
        decision = deepcopy(decision)
        if defect == "not_admitted":
            decision["admission_status"] = "stale"
        else:
            decision["observation"]["events"] = []
        with fixture.repo.workspace.transaction() as db:
            db.execute("UPDATE decisions SET data=? WHERE decision_id=?", (json.dumps(decision), decision["decision_id"]))
        spec["engineering_stop"]["decision_sha256"] = maintenance.sha(decision)
    elif defect == "missing_checkpoint":
        with sqlite3.connect(fixture.repo.root / "checkpoints.sqlite") as db:
            db.execute("DELETE FROM checkpoints WHERE thread_id=?", (fixture.repo.run_id + "/task/" + task.task_id,))
    elif defect in {"wire_content", "logical_messages"}:
        with fixture.repo.workspace.transaction() as db:
            stored = fixture.repo._operation(db, operation_id)
            request = fixture.repo.blobs.get(ScopedBlob.model_validate_json(stored["request_ref"]))
            if defect == "wire_content":
                request["prepared_call"]["body"]["messages"][0]["content"] = "A different wire request"
            else:
                request["messages"][0]["data"]["content"] = "A different logical summary request"
            reference = fixture.repo.blobs.put(request)
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (reference.model_dump_json(), operation_id))
    else:
        with fixture.repo.workspace.transaction() as db:
            if defect == "stop_reason":
                db.execute("UPDATE runs SET stop_reason='Different scientific stopping conclusion' WHERE run_id=?", (fixture.repo.run_id,))
            elif defect == "scientific_failure":
                db.execute("UPDATE failures SET code='uncertain_source',message='The cited source is unreliable' WHERE task_id=?", (task.task_id,))
            elif defect == "cancelled_task":
                db.execute("UPDATE tasks SET cancelled=1 WHERE task_id=?", (task.task_id,))
            else:
                summary = fixture.calls.ledger.summary()
                db.execute("UPDATE campaigns SET limit_microusd=? WHERE campaign_id=?",
                    (summary["spent_microusd"] + summary["held_microusd"], fixture.repo._info(db)["campaign_id"]))
    before, sent = deepcopy(fixture.calls.rows()), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(fixture.repo, spec)
    assert fixture.repo.observe().stopped and fixture.repo.observe().paused
    assert fixture.calls.rows() == before and len(fixture.sent) == sent


def test_independent_work_cannot_be_mislabeled_as_an_engineering_stop(tmp_path, monkeypatch):
    fixture, _, operation_id, decision = _stopped_summary(tmp_path, monkeypatch, exhaust_acquisition=False)
    before = fixture.calls.rows()
    with pytest.raises(FrameworkError, match="exact final decision"):
        maintenance.preview(fixture.repo, _spec(fixture, operation_id, decision))
    assert fixture.calls.rows() == before and not fixture.repo.observe().stopped


@pytest.mark.parametrize("change", ["ledger_fact", "checkpoint", "original_attempt"])
def test_preview_cannot_reopen_after_its_exact_proof_changes(tmp_path, monkeypatch, change):
    fixture, _, operation_id, decision = _stopped_summary(tmp_path, monkeypatch)
    plan = maintenance.preview(fixture.repo, _spec(fixture, operation_id, decision))
    if change == "checkpoint":
        with sqlite3.connect(fixture.repo.root / "checkpoints.sqlite") as db:
            db.execute("CREATE TABLE changed_after_preview(value)")
    else:
        with fixture.repo.workspace.transaction() as db:
            if change == "ledger_fact":
                db.execute("INSERT INTO metadata VALUES ('post-preview-fact','1')")
            else:
                db.execute("UPDATE attempts SET diagnostic='Changed original transport evidence' WHERE operation_id=?", (operation_id,))
    before = fixture.calls.rows()
    with pytest.raises(FrameworkError):
        maintenance.apply(fixture.repo, plan)
    assert fixture.calls.rows() == before and fixture.repo.observe().stopped
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT 1 FROM metadata WHERE key=?", (maintenance.PREFIX + "receipt:" + plan["preview_id"],)).fetchone() is None


def test_late_original_summary_is_captured_not_authorized_for_replacement(tmp_path, monkeypatch):
    fixture, _, operation_id, decision = _stopped_summary(tmp_path, monkeypatch)
    prepared = next(request for request in fixture.sent if request.request_fingerprint ==
        fixture.calls.ledger.row(operation_id)["request"]["prepared_call"]["request_fingerprint"])
    profile = fixture.repo.live_config().models["summary"]
    original = _raw(prepared, profile, {"kind": "working_summary", "notes": "The original response arrived intact."})
    fixture.calls.ledger.capture_raw(operation_id, original.model_dump(mode="json"))
    before, count = fixture.calls.rows(), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(fixture.repo, _spec(fixture, operation_id, decision))
    assert fixture.calls.rows() == before and len(fixture.sent) == count
