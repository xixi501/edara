"""Explicit new-branch handoff preserves a paused worker's known raw failure."""
import asyncio
import base64
import hashlib
import json
import sqlite3

import pytest
from langchain_core.messages import HumanMessage, messages_to_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.profiles.proposal import profile as proposal_profile
from edara.framework.providers import live
from edara.framework.providers.live import prepare_call, meter_response
from edara.framework.runtime.ownership import own_run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.research_progress import predecessor_eligibility
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace, dump
from test_failed_policy_predecessor import old_facts
from test_live_execution import live_workspace, install_sender, invoke
from test_live_policy_runtime import turn
from test_live_profile import PARSER
from test_live_provider import profile
from test_proposal_storage import proposal_run
from test_science_storage import authorize, add_document, finish, extract


ERROR_BODY = {"error": {"code": "invalid_request", "message":
    "An assistant message with 'tool_calls' must be followed by tool messages responding to each 'tool_call_id'."}}


def raw_400(prepared):
    return RawModelResponse(status_code=400, headers={"content-type": "application/json"},
        body_base64=base64.b64encode(json.dumps(ERROR_BODY).encode()).decode(),
        request_fingerprint=prepared.request_fingerprint)


def checkpoint(repo, task):
    """Preserve a real LangGraph checkpoint, without executing another worker."""
    async def save():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = StateGraph(dict)
            graph.add_node("retain", lambda state: state)
            graph.add_edge(START, "retain")
            graph.add_edge("retain", END)
            await graph.compile(checkpointer=saver).ainvoke({"original_task_id": task.task_id,
                "phase": "pending_original_review"}, {"configurable": {"thread_id": repo.run_id + "/handoff-original"}})
    asyncio.run(save())


def paused_worker(tmp_path):
    repo = proposal_run(tmp_path)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    pending = authorize(repo, "review")
    failed = authorize(repo, "acquire")
    frozen = profile(account_id=failed.account_id, rate_group=failed.rate_group,
        parameters={"max_tokens": 4096}, context_window=500000)
    messages = [HumanMessage(content=dump({"kind": "worker", "task_id": failed.task_id,
        "package": repo.package(failed).model_dump(mode="json")}))]
    prepared = prepare_call(frozen, messages, [])
    prepared = prepared.model_copy(update={"quote": prepared.quote.model_copy(update={"mode": "simulation"})})
    operation = failed.task_id + "/worker/3/format-repair-2"
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, failed, {"messages": messages_to_dict(messages), "tools": [],
        "model_identity": "explicit-offline-worker-fixture", "prepared_call": prepared.model_dump(mode="json")}, prepared.quote)
    assert ledger.claim(operation).status == "granted"
    raw = raw_400(prepared)
    ledger.capture_raw(operation, raw.model_dump(mode="json"))
    ledger.settle_raw(operation, meter_response(raw, frozen))
    with pytest.raises(FrameworkError) as failure:
        live.parse_response(raw, prepared=prepared)
    assert failure.value.code == "provider_http_error"
    repo.report_failure(failed.task_id, failure.value.code, str(failure.value))
    ledger.prepare(pending.task_id + "/pending-original", pending, {"fixture": "prepared but never sent"})
    checkpoint(repo, pending)
    with own_run(repo.root):
        pass
    repo.pause(True)
    row = ledger.row(operation)
    assert row["phase"] == "received_unsettled" and row["send_count"] == 1
    assert row["reserved_microusd"] > 0 and row["cost_microusd"] is None
    assert pending.task_id in repo.observe().pending_task_ids
    return repo, failed, pending, operation


def facts(repo):
    values = old_facts(repo)
    with repo.workspace.connection() as db:
        for table in ("sources", "documents", "science_artifacts", "proposal_artifacts", "packages", "decisions",
                      "science_reads", "proposal_reads", "consumption", "tools"):
            values[table] = [tuple(row) for row in db.execute(f"SELECT * FROM {table} WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
        values["old_metadata"] = {row[0]: row[1] for row in db.execute("SELECT key,value FROM metadata")
                                  if repo.run_id in row[0] or repo.run_id in row[1]}
    values["checkpoint_sha256"] = hashlib.sha256((repo.root / "checkpoints.sqlite").read_bytes()).hexdigest()
    values["blob_hashes"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                            for path in (repo.root / "blobs").iterdir() if path.is_file()}
    values["pending"] = repo.observe().pending_task_ids
    values["ledger"] = ResourceLedger(repo).summary()
    return values


def assert_original(repo, original):
    current = facts(repo)
    # A new proof may refer to the old run. Existing metadata must remain exact.
    assert all(current["old_metadata"].get(key) == value for key, value in original["old_metadata"].items())
    current["old_metadata"] = original["old_metadata"]
    # summary() includes the unchanged campaign totals; a new unsent run costs 0.
    assert current == original


def qualify(repo, explicit=False):
    with repo.workspace.connection() as db:
        problem = repo._goal(db, "method")["problem"]
        return predecessor_eligibility(repo.workspace, db, repo.run_id, campaign_id=repo._info(db)["campaign_id"],
            problem=problem, handoff_paused_predecessor=explicit)


def successor(repo, explicit=False, *, settings=None):
    return create_proposal_run(repo.workspace, "proposal_supported", "proposal", predecessor_run_id=repo.run_id,
        handoff_paused_predecessor=explicit, settings=settings)


def test_paused_worker_requires_explicit_handoff_and_preserves_every_old_fact(tmp_path):
    repo, failed, pending, operation = paused_worker(tmp_path)
    original = facts(repo)
    with pytest.raises(FrameworkError):
        qualify(repo)
    with pytest.raises(FrameworkError):
        successor(repo)
    assert_original(repo, original)
    qualified = qualify(repo, True)
    assert qualified["predecessor_kind"] == "paused_engineering"
    proof = qualified["proof"]
    assert proof["schema_version"] == "edara.paused-branch-handoff/v1"
    assert operation in dump(proof) and pending.task_id in dump(proof) and failed.task_id in dump(proof)
    assert_original(repo, original)
    child = successor(repo, True)
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "historical"
        assert tuple(db.execute("SELECT binding_kind,predecessor_run_id FROM research_run_bindings WHERE run_id=?", (child.run_id,)).fetchone()) == ("current", repo.run_id)
        recorded = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", ("paused-branch-predecessor:" + child.run_id,)).fetchone()[0])
        assert recorded == proof
        assert child._goal(db, "method")["problem"] == repo._goal(db, "method")["problem"]
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
    assert all(task.task_id not in {failed.task_id, pending.task_id} for task in child.tasks())
    assert child.inspect("artifact") == []
    reopened = Workspace(repo.workspace.root).run(child.run_id)
    assert reopened.run_id == child.run_id
    with pytest.raises(FrameworkError):
        successor(repo, True)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2
    with pytest.raises(FrameworkError) as historical:
        repo.pause(False)
    assert historical.value.code == "historical_run"
    with pytest.raises(FrameworkError) as send:
        ResourceLedger(repo).prepare(failed.task_id + "/must-not-send", failed, {"forbidden": "historical"})
    assert send.value.code == "historical_run"
    with pytest.raises(FrameworkError) as pending_send:
        ResourceLedger(repo).claim(pending.task_id + "/pending-original")
    assert pending_send.value.code == "historical_run"
    assert ResourceLedger(repo).claim(operation).status == "received"
    assert_original(repo, original)


@pytest.mark.parametrize("state", ["owner", "slot", "dispatching", "outcome_unknown", "not_paused", "missing_raw", "wrong_fingerprint"])
def test_handoff_refuses_active_or_unproven_transmission(tmp_path, state):
    repo, _, pending, operation = paused_worker(tmp_path)
    if state in {"dispatching", "outcome_unknown"}:
        repo.pause(False)
        ledger = ResourceLedger(repo)
        ledger.prepare(pending.task_id + "/unreturned", pending, {"fixture": "actual unsatisfied claim"})
        assert ledger.claim(pending.task_id + "/unreturned").status == "granted"
        if state == "outcome_unknown":
            ledger.unknown(pending.task_id + "/unreturned", "No raw response was obtained")
        repo.pause(True)
    elif state == "not_paused":
        repo.pause(False)
    elif state != "owner":
        with repo.workspace.transaction() as db:
            if state == "slot":
                db.execute("UPDATE operations SET slot_active=1 WHERE operation_id=?", (operation,))
            elif state == "missing_raw":
                db.execute("DELETE FROM operation_raw_responses WHERE operation_id=?", (operation,))
            else:
                from edara.framework.domain.workspace import ScopedBlob
                reference = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation,)).fetchone()[0]
                raw = repo.blobs.get(ScopedBlob.model_validate_json(reference))
                raw["request_fingerprint"] = "not-the-original-request"
                db.execute("UPDATE operation_raw_responses SET reference=? WHERE operation_id=?", (dump(repo.blobs.put(raw)), operation))
    original = facts(repo)
    if state == "owner":
        with own_run(repo.root), pytest.raises(FrameworkError) as error:
            successor(repo, True)
        assert error.value.code == "run_owned"
    else:
        with pytest.raises(FrameworkError):
            successor(repo, True)
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_handoff_parent_binding_child_and_proof_rollback_together(tmp_path):
    repo, _, _, _ = paused_worker(tmp_path)
    original = facts(repo)
    with repo.workspace.transaction() as db:
        db.execute("CREATE TRIGGER abort_handoff BEFORE INSERT ON research_run_bindings "
                   "WHEN NEW.predecessor_run_id IS NOT NULL BEGIN SELECT RAISE(ABORT,'handoff fixture rollback'); END")
    with pytest.raises(sqlite3.IntegrityError, match="fixture rollback"):
        successor(repo, True)
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "current"
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'paused-branch-predecessor:%'").fetchone()[0] == 0


def test_handoff_does_not_change_problem_identity_or_reset_campaign(tmp_path):
    repo, _, _, _ = paused_worker(tmp_path)
    settings = proposal_profile("proposal_supported")
    settings["problem"] = {**settings["problem"], "question": "A different scientific problem"}
    original = facts(repo)
    with pytest.raises(FrameworkError) as error:
        successor(repo, True, settings=settings)
    assert error.value.code == "research_identity_conflict"
    assert_original(repo, original)


def test_handoff_keeps_memory_reference_and_blind_visibility_without_scientific_import(tmp_path):
    from types import SimpleNamespace
    from edara.framework.storage.research_memory import _origin, _visible, search_memory, read_memory
    repo, failed, _, _ = paused_worker(tmp_path)
    identity = repo.inspect("artifact")[0]["artifact_id"]
    with repo.workspace.connection() as db:
        before, _, _ = _origin(repo, db, "science_artifacts", repo.run_id, identity)
    child = successor(repo, True, settings={**proposal_profile("proposal_supported"), "memory_contract": "edara.research-memory/v1"})
    with child.workspace.connection() as db:
        after, _, _ = _origin(child, db, "science_artifacts", repo.run_id, identity)
        failure, _, _ = _origin(child, db, "failures", repo.run_id, failed.task_id)
    assert after["reference"] == before["reference"]
    assert _visible(SimpleNamespace(challenge_of="blind"), after)
    assert not _visible(SimpleNamespace(challenge_of="blind"), failure)
    directory = asyncio.run(search_memory(child, child.root_task(), kind="scientific", limit=50))
    found = next(item for item in directory["results"] if item["reference"]["object_id"] == identity)
    original = asyncio.run(read_memory(child, child.root_task(), found["memory_id"]))
    assert original["reference"] == before["reference"] and original["advisory"]
    assert original["evidence_eligibility"] == "requires_current_task_adoption_and_review"
    assert child.inspect("artifact") == []


def paused_live_worker(tmp_path, monkeypatch, *, extra_pending=False):
    repo, frozen, clock = live_workspace(tmp_path, monkeypatch)
    offer = next(action for action in repo.legal_actions(repo.observe()) if action.get("work_kind") == "acquire")
    choice = {key: value for key, value in offer.items() if key != "acquisition_scope"}
    choice["reason"] = "Bound offline worker transport fixture"
    if grant := offer.get("acquisition_scope"):
        choice["acquisition"] = {"gap_ids": grant["gap_ids"], "method": grant["methods"][0],
            "target_ids": [], "expected_change": "Read the exact authorized gap evidence"}
    sent = install_sender(monkeypatch, (json.dumps(choice), "stop", 10))
    calls = AsyncCalls(repo)
    turn(repo, calls)
    task = next(task for task in repo.tasks() if task.role != "policy")
    if extra_pending:
        next_offer = next(action for action in repo.legal_actions(repo.observe()) if action.get("work_kind") == "acquire")
        next_choice = {key: value for key, value in next_offer.items() if key != "acquisition_scope"}
        next_choice["reason"] = "Keep an independently authorized pending source task"
        if grant := next_offer.get("acquisition_scope"):
            next_choice["acquisition"] = {"gap_ids": grant["gap_ids"], "method": grant["methods"][0],
                "target_ids": [], "expected_change": "Address the same open gap by its other authorized method"}
        async def pending_sender(prepared, model):
            sent.append(prepared)
            body = {"model": model.model, "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps(next_choice)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
            return RawModelResponse(status_code=200, headers={},
                body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
                request_fingerprint=prepared.request_fingerprint)
        monkeypatch.setattr(live, "send_raw", pending_sender)
        clock.advance()
        async def next_turn():
            from edara.framework.runtime.control import control_graph
            from test_live_policy_runtime import no_hook
            async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
                graph = control_graph(repo, calls, saver, no_hook)
                await graph.ainvoke({"round_index": 1}, {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")
        asyncio.run(next_turn())
        assert len([candidate for candidate in repo.tasks() if candidate.role != "policy"]) == 2
    clock.advance()
    async def error_sender(prepared, model):
        sent.append(prepared)
        return raw_400(prepared)
    monkeypatch.setattr(live, "send_raw", error_sender)
    operation = task.task_id + "/worker/3/format-repair-2"
    with pytest.raises(FrameworkError) as error:
        invoke(calls, operation, task=task, role=task.role)
    assert error.value.code == "provider_http_error"
    repo.report_failure(task.task_id, error.value.code, str(error.value))
    with own_run(repo.root):
        pass
    repo.pause(True)
    return repo, frozen, calls, sent, operation


def test_live_handoff_keeps_shared_generation_spent_and_unknown_hold(tmp_path, monkeypatch):
    from edara.framework.storage.live_repository import create_live_run
    repo, frozen, calls, sent, operation = paused_live_worker(tmp_path, monkeypatch)
    original = facts(repo)
    assert calls.ledger.row(operation)["phase"] == "received_unsettled"
    shared = "campaign:shared-campaign:generation"
    with repo.workspace.connection() as db:
        scope_before = tuple(db.execute("SELECT * FROM scopes WHERE scope_id=?", (shared,)).fetchone())
        amount_before = tuple(db.execute("SELECT COALESCE(SUM(o.cost),0),SUM(o.hold) FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?", (shared,)).fetchone())
    assert amount_before[0] > 0 and amount_before[1] > 0
    with pytest.raises(FrameworkError):
        create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id)
    child = create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
        handoff_paused_predecessor=True)
    assert_original(repo, original)
    assert len(sent) == 2 and AsyncCalls(child).rows() == []
    with repo.workspace.connection() as db:
        assert tuple(db.execute("SELECT * FROM scopes WHERE scope_id=?", (shared,)).fetchone()) == scope_before
        assert tuple(db.execute("SELECT COALESCE(SUM(o.cost),0),SUM(o.hold) FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?", (shared,)).fetchone()) == amount_before
    with pytest.raises(FrameworkError):
        create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
            handoff_paused_predecessor=True)
    assert len(sent) == 2 and AsyncCalls(child).rows() == []
    assert_original(repo, original)


@pytest.mark.parametrize("boundary", ["live_configs", "generation_scope"])
def test_live_handoff_initialization_failure_rolls_back_the_entire_branch(tmp_path, monkeypatch, boundary):
    from edara.framework.storage.live_repository import create_live_run
    repo, frozen, _, sent, _ = paused_live_worker(tmp_path, monkeypatch)
    original = facts(repo)
    table = "live_configs" if boundary == "live_configs" else "scopes"
    condition = "" if boundary == "live_configs" else "WHEN NEW.scope_id LIKE '%:generation' "
    with repo.workspace.transaction() as db:
        scopes = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
        configs = [tuple(row) for row in db.execute("SELECT * FROM live_configs ORDER BY run_id")]
        db.execute(f"CREATE TRIGGER abort_live_handoff BEFORE INSERT ON {table} {condition}"
                   "BEGIN SELECT RAISE(ABORT,'live handoff fixture rollback'); END")
    with pytest.raises(sqlite3.IntegrityError, match="live handoff fixture rollback"):
        create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
            handoff_paused_predecessor=True)
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "current"
        assert [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")] == scopes
        assert [tuple(row) for row in db.execute("SELECT * FROM live_configs ORDER BY run_id")] == configs
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'paused-branch-predecessor:%'").fetchone()[0] == 0
    with repo.workspace.transaction() as db:
        db.execute("DROP TRIGGER abort_live_handoff")
    child = create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
        handoff_paused_predecessor=True)
    assert child.live_config() == frozen
    assert len(sent) == 2 and AsyncCalls(child).rows() == []
    assert_original(repo, original)


@pytest.mark.parametrize("changed", ["failure_message", "pending_cancelled"])
def test_live_handoff_rejects_changed_sealed_eligibility_with_unchanged_fees(tmp_path, monkeypatch, changed):
    from edara.framework.storage.live_repository import create_live_run
    repo, frozen, calls, sent, _ = paused_live_worker(tmp_path, monkeypatch, extra_pending=True)
    expected = qualify(repo, True)
    amount = calls.ledger.summary()
    with repo.workspace.transaction() as db:
        if changed == "failure_message":
            db.execute("UPDATE failures SET message=message||' Additional recorded diagnostic' WHERE run_id=?", (repo.run_id,))
        else:
            pending = expected["proof"]["pending_task_ids"]
            assert len(pending) == 1
            db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (repo.run_id, pending[0]))
    original = facts(repo)
    changed_eligibility = qualify(repo, True)
    assert changed_eligibility["predecessor_kind"] == "paused_engineering"
    assert changed_eligibility != expected and calls.ledger.summary() == amount
    with pytest.raises(FrameworkError) as error:
        create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
            handoff_paused_predecessor=True, expected_predecessor_eligibility=expected)
    assert error.value.code == "predecessor_snapshot_changed"
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "current"
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'paused-branch-predecessor:%'").fetchone()[0] == 0
    assert len(sent) == 3 and calls.ledger.summary() == amount


def test_live_handoff_accepts_exact_sealed_eligibility_atomically(tmp_path, monkeypatch):
    from edara.framework.storage.live_repository import create_live_run
    repo, frozen, _, sent, _ = paused_live_worker(tmp_path, monkeypatch)
    expected = qualify(repo, True)
    original = facts(repo)
    child = create_live_run(repo.workspace, "shared-campaign", frozen, PARSER, predecessor_run_id=repo.run_id,
        handoff_paused_predecessor=True, expected_predecessor_eligibility=expected)
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "historical"
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (child.run_id,)).fetchone()[0] == "current"
        proof = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", ("paused-branch-predecessor:" + child.run_id,)).fetchone()[0])
        assert proof == expected["proof"]
        assert db.execute("SELECT COUNT(*) FROM live_configs WHERE run_id=?", (child.run_id,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM scopes WHERE scope_id IN (?,?)", (child.run_id + ":generation", child.run_id + ":evaluation")).fetchone()[0] == 2
    assert len(sent) == 2 and AsyncCalls(child).rows() == []
