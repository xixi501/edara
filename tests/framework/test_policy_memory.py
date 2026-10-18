"""Policy memory tools, frozen delivery and restart through the real control graph."""
import asyncio
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.memory import MEMORY_CONTRACT
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.live_repository import create_live_run
from edara.framework.storage.policy_context import project_observation
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace, dump
from test_live_execution import live_workspace
from test_live_policy_runtime import turn
from test_live_profile import PARSER


def setup_policy(tmp_path, monkeypatch, *, cross_run=False, transport_error=None, unauthorized=False,
                 protocol="native", review_loop=False, feedback_error=None, feedback_read=False,
                 repeat_defect=False, summarize=False, invalid_tool=None):
    repo, config, clock = live_workspace(tmp_path, monkeypatch, review_loop=review_loop,
        memory_contract=MEMORY_CONTRACT)
    old_run = repo.run_id
    if protocol != "native":
        config = config.model_copy(update={"models": {**config.models,
            "policy": config.models["policy"].model_copy(update={"tool_protocol": protocol})}})
    if cross_run or protocol != "native":
        # A separate campaign avoids manufacturing predecessor completion.
        repo = create_live_run(repo.workspace, "other-campaign", config, PARSER)
    sent, seen = [], []
    failures = []

    async def sender(prepared, profile):
        clock.advance()
        sent.append(prepared)
        messages = prepared.body["messages"]
        step = sum(message["role"] == "assistant" for message in messages)
        stage = step - int(invalid_tool is not None)
        prompt = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        if prompt.get("kind") == "quoted_research_memory":
            body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps({"kind": "working_summary",
                    "notes": "Advisory problem record; this does not establish scientific applicability."})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
            return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        if step == 1 and transport_error and not failures:
            failures.append(True)
            raise transport_error
        if stage < 0:
            name, arguments = invalid_tool
        elif stage == 0:
            name, arguments = "search_memory", {"query": "", "kind": "scientific"}
        elif stage == 1:
            returned = json.loads(messages[-1]["content"])
            if returned.get("type") == "tool_result":
                returned = json.loads(returned["content"])
            result = returned["result"]
            selected = next((item for item in result["results"] if cross_run and
                             item["reference"]["run_id"] == old_run), result["results"][0])
            seen.append(selected)
            name, arguments = "read_memory", {"memory_id": selected["memory_id"]}
            if summarize:
                arguments["summarize"] = True
        else:
            returned = None
            for prior in reversed(messages):
                try:
                    candidate = json.loads(prior.get("content") or "")
                    if candidate.get("type") == "tool_result":
                        candidate = json.loads(candidate["content"])
                    if "memory_receipt" in candidate:
                        returned = candidate
                        break
                except (ValueError, TypeError):
                    continue
            assert returned is not None
            seen.append(returned["result"])
            if unauthorized:
                decision = {"action": "dispatch", "role": "evidence", "work_kind": "acquire",
                            "targets": [old_run + ":not-authorized"], "reason": "Old memory suggests this target."}
            else:
                decision = dict(next((a for a in prompt["legal_actions"] if a["action"] == "stop"),
                                     prompt["legal_actions"][0]))
                if grant := decision.pop("acquisition_scope", None):
                    decision["acquisition"] = {"gap_ids": grant["gap_ids"], "method": grant["methods"][0],
                        "target_ids": [], "expected_change": "Read evidence for the authorized open gap."}
                decision["reason"] = "Select one current action using advisory memory and the supplied exact menu."
            if feedback_error and (step == 2 or repeat_defect and step == 4):
                if feedback_error == "schema":
                    decision["renamed_unknown_field" if step == 4 else "unsupported_field"] = "requires bound structural feedback"
                else:
                    decision["targets"] = ["not-in-current-menu"]
            message = {"role": "assistant", "content": json.dumps(decision)}
            name, arguments = "DecisionDraft", decision
            if feedback_read and step == 3:
                name, arguments = "read_memory", {"memory_id": returned["result"]["memory_id"]}
        if stage < 2:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"memory-call-{step}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        elif feedback_error:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"memory-call-{step}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        if protocol != "native":
            message = {"role": "assistant", "content": json.dumps({"tool": name, "arguments": arguments})}
        body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls" if (stage < 2 or feedback_error) and protocol == "native" else "stop",
                 "message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    monkeypatch.setattr(live, "send_raw", sender)
    return repo, clock, sent, seen


def audit(repo):
    with repo.workspace.connection() as db:
        return {"tools": [tuple(row) for row in db.execute("SELECT * FROM tools WHERE run_id=? ORDER BY operation_id", (repo.run_id,))],
                "consumed": [tuple(row) for row in db.execute("SELECT * FROM consumption WHERE run_id=? ORDER BY operation_id", (repo.run_id,))],
                "memory": [tuple(row) for row in db.execute("SELECT key,value FROM metadata WHERE key LIKE 'policy-memory-%' ORDER BY key")],
                "scopes": [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]}


@pytest.mark.parametrize("protocol", ["native", "single_action_json/v1"])
def test_policy_memory_reads_bind_decision(tmp_path, monkeypatch, protocol):
    repo, clock, sent, seen = setup_policy(tmp_path, monkeypatch, protocol=protocol, review_loop=True)
    calls = AsyncCalls(repo)
    initial_scopes = audit(repo)["scopes"]
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 3 and seen[-1]["advisory"] is True
    original = f"{repo.root_task().task_id}/policy/0"
    expected = {f"{original}/{index}" for index in range(3)}
    rows = calls.rows()
    assert {row["operation_id"] for row in rows} == expected
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and
               row["reserved_microusd"] == 0 for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == 420
    state = audit(repo)
    assert {row[1] for row in state["consumed"]} == expected
    assert len(state["tools"]) == 2 and {row[3] for row in state["tools"]} == {"search_memory", "read_memory"}
    assert set(initial_scopes) <= set(state["scopes"])
    assert repo.science_reads(repo.root_task().task_id) == ()
    root_prompt = json.loads(next(m["content"] for m in sent[0].body["messages"] if m["role"] == "user"))
    assert root_prompt["memory_directory"]["advisory"]
    assert "artifacts" not in root_prompt["observation"]["research"][0]["proposal"]
    assert root_prompt["snapshot"]["run_id"] == repo.run_id
    before = rows, state, calls.ledger.summary()
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert turn(reopened, recovered, resume=True)["decision"] == result["decision"]
    assert (recovered.rows(), audit(reopened), recovered.ledger.summary()) == before
    assert len(sent) == 3


def test_policy_memory_cross_run_reference_does_not_expand_menu(tmp_path, monkeypatch):
    repo, _, sent, seen = setup_policy(tmp_path, monkeypatch, cross_run=True, unauthorized=True)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, AsyncCalls(repo))
    assert failure.value.code == "illegal_action"
    assert len(sent) == 3 and seen[-1]["cross_run"] and seen[-1]["advisory"]
    assert seen[-1]["applicability"] == "not_established_for_current_task"
    assert repo.science_reads(repo.root_task().task_id) == ()
    assert len(repo.tasks()) == 1 and audit(repo)["consumed"] == []


def test_policy_memory_summary_call_shares_current_budget_and_consumption(tmp_path, monkeypatch):
    repo, _, sent, seen = setup_policy(tmp_path, monkeypatch, summarize=True)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "stop" and len(sent) == 4
    assert seen[-1]["summary"]["status"] == "ready" and seen[-1]["advisory"]
    rows = calls.rows()
    assert len(rows) == 4 and sum("/memory-summary/" in row["operation_id"] for row in rows) == 1
    assert {row[1] for row in audit(repo)["consumed"]} == {row["operation_id"] for row in rows}
    assert all(row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == 560


def test_policy_memory_shared_summary_keeps_original_task_fees_and_consumption(tmp_path, monkeypatch):
    from edara.framework.storage.research_memory import search_memory, summarize_memory
    repo, _, sent, seen = setup_policy(tmp_path, monkeypatch, cross_run=True, summarize=True)
    with repo.workspace.connection() as db:
        source_id = db.execute("SELECT run_id FROM runs WHERE run_id!=?", (repo.run_id,)).fetchone()[0]
    source = ProposalRepository(repo.workspace, source_id)
    grant = asyncio.run(search_memory(source, source.root_task(), kind="scientific"))
    identity = next(item["memory_id"] for item in grant["results"] if item["reference"]["run_id"] == source_id)
    source_calls = AsyncCalls(source)
    summary = asyncio.run(summarize_memory(source, source.root_task(), source_calls, identity))
    assert summary["summary"]["status"] == "ready" and len(sent) == 1
    original_rows = source_calls.rows()
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "stop" and len(sent) == 4
    assert seen[-1]["summary"]["operation_run_id"] == source_id
    assert len(calls.rows()) == 3 and calls.ledger.summary()["spent_microusd"] == 420
    assert source_calls.rows() == original_rows and source_calls.ledger.summary()["spent_microusd"] == 140
    assert {row[1] for row in audit(repo)["consumed"]} == {row["operation_id"] for row in calls.rows()}


@pytest.mark.parametrize("protocol", ["native", "single_action_json/v1"])
@pytest.mark.parametrize("feedback_error", ["schema", "illegal_action"])
def test_policy_memory_decision_feedback_retains_snapshot_and_read_chain(tmp_path, monkeypatch, protocol, feedback_error):
    repo, clock, sent, _ = setup_policy(tmp_path, monkeypatch, protocol=protocol,
        review_loop=True, feedback_error=feedback_error)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 4 and calls.ledger.summary()["spent_microusd"] == 560
    prefix = f"{repo.root_task().task_id}/policy/0"
    expected = {f"{prefix}/{index}" for index in range(3)} | {prefix + "/2/decision-correction"}
    assert {row["operation_id"] for row in calls.rows()} == expected
    assert all(row["send_count"] == 1 and row["reserved_microusd"] == 0 for row in calls.rows())
    assert {row[1] for row in audit(repo)["consumed"]} == expected
    with repo.workspace.connection() as db:
        bindings = [tuple(row) for row in db.execute("SELECT key,value FROM metadata WHERE key LIKE 'policy-%' ORDER BY key")]
        assert sum(key.startswith("policy-selection-correction:") for key, _ in bindings) == 1
        assert sum(key.startswith("policy-shape-history:") for key, _ in bindings) == int(feedback_error == "schema")
    before = calls.rows(), audit(repo), calls.ledger.summary()
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert turn(reopened, recovered, resume=True)["decision"] == result["decision"]
    assert (recovered.rows(), audit(reopened), recovered.ledger.summary()) == before and len(sent) == 4


@pytest.mark.parametrize("protocol", ["native", "single_action_json/v1"])
def test_policy_memory_feedback_can_read_again_and_preserves_b_baseline(tmp_path, monkeypatch, protocol):
    repo, clock, sent, _ = setup_policy(tmp_path, monkeypatch, protocol=protocol,
        review_loop=True, feedback_error="schema", feedback_read=True)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch" and len(sent) == 5
    prefix = f"{repo.root_task().task_id}/policy/0"
    expected = {f"{prefix}/{index}" for index in (0, 1, 2, 4)} | {prefix + "/2/decision-correction"}
    assert {row[1] for row in audit(repo)["consumed"]} == expected
    assert len(audit(repo)["tools"]) == 3
    assert calls.ledger.summary()["spent_microusd"] == 700 and calls.ledger.summary()["held_microusd"] == 0
    with repo.workspace.connection() as db:
        history = json.loads(db.execute("SELECT value FROM metadata WHERE key LIKE 'policy-shape-history:%'").fetchone()[0])
    assert len(history["history"]) == 1
    before = calls.rows(), audit(repo), calls.ledger.summary()
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert turn(reopened, recovered, resume=True)["decision"] == result["decision"]
    assert (recovered.rows(), audit(reopened), recovered.ledger.summary()) == before and len(sent) == 5


def test_policy_memory_read_after_feedback_does_not_refresh_defect_progress(tmp_path, monkeypatch):
    repo, _, sent, _ = setup_policy(tmp_path, monkeypatch, review_loop=True,
        feedback_error="schema", feedback_read=True, repeat_defect=True)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, AsyncCalls(repo))
    assert failure.value.code == "policy_no_progress" and len(sent) == 5
    with repo.workspace.connection() as db:
        history = json.loads(db.execute("SELECT value FROM metadata WHERE key LIKE 'policy-shape-history:%'").fetchone()[0])
        assert db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    assert len(history["history"]) == 1 and audit(repo)["consumed"] == []


def test_policy_memory_restarts_saved_tool_step_without_resend(tmp_path, monkeypatch):
    repo, clock, sent, _ = setup_policy(tmp_path, monkeypatch)
    operation = f"{repo.root_task().task_id}/policy/0/1"

    def crash(at, identity):
        if at == "after_response_saved" and identity == operation:
            raise RuntimeError("saved memory step")

    calls = AsyncCalls(repo, fault=crash)
    with pytest.raises(RuntimeError, match="saved memory step"):
        turn(repo, calls)
    assert len(sent) == 2 and calls.ledger.row(operation)["raw_response"]
    assert calls.ledger.row(operation)["reserved_microusd"] > 0
    first = next(row for row in audit(repo)["memory"] if row[0].startswith("policy-memory-tool:"))
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    result = turn(reopened, recovered, resume=True)
    assert result["decision"]["draft"]["action"] == "stop" and len(sent) == 3
    assert all(row["send_count"] == 1 and row["reserved_microusd"] == 0 for row in recovered.rows())
    assert recovered.ledger.summary()["spent_microusd"] == 420
    assert first in audit(reopened)["memory"]
    assert len(audit(reopened)["consumed"]) == 3 and len(audit(reopened)["tools"]) == 2


@pytest.mark.parametrize("code", ["not_sent", "outcome_unknown"])
def test_policy_memory_transport_recovery_preserves_original_rules(tmp_path, monkeypatch, code):
    error = FrameworkError("not_sent", "explicitly unsent") if code == "not_sent" else RuntimeError("unknown transmission")
    repo, clock, sent, _ = setup_policy(tmp_path, monkeypatch, transport_error=error)
    calls = AsyncCalls(repo)
    with pytest.raises(type(error)):
        turn(repo, calls)
    assert len(sent) == 2
    operation = f"{repo.root_task().task_id}/policy/0/1"
    before = calls.ledger.row(operation)
    assert before["send_count"] == 1
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    if code == "outcome_unknown":
        with pytest.raises(FrameworkError) as blocked:
            turn(reopened, recovered, resume=True)
        assert blocked.value.code == "outcome_unknown" and len(sent) == 2
        after = recovered.ledger.row(operation)
        assert after["send_count"] == 1 and after["reserved_microusd"] == before["reserved_microusd"] > 0
        assert recovered.ledger.summary()["spent_microusd"] == 140
    else:
        assert before["reserved_microusd"] == 0
        result = turn(reopened, recovered, resume=True)
        assert result["decision"]["draft"]["action"] == "stop" and len(sent) == 4
        assert recovered.ledger.row(operation)["send_count"] == 2
        assert recovered.ledger.summary()["spent_microusd"] == 420
        assert recovered.ledger.summary()["held_microusd"] == 0


@pytest.mark.parametrize("tool", [("read_memory", {}), ("search_memory", {"limit": 0})])
def test_policy_memory_tool_argument_errors_return_audited_feedback_without_execution(tmp_path, monkeypatch, tool):
    from edara.framework.storage import research_memory
    repo, clock, sent, _ = setup_policy(tmp_path, monkeypatch, invalid_tool=tool)
    searched, read = [], []
    original_search, original_read = research_memory.search_memory, research_memory.read_memory

    async def search(*args, **kwargs):
        searched.append(kwargs)
        return await original_search(*args, **kwargs)

    async def read_one(*args, **kwargs):
        read.append(args[2])
        return await original_read(*args, **kwargs)

    monkeypatch.setattr(research_memory, "search_memory", search)
    monkeypatch.setattr(research_memory, "read_memory", read_one)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "stop" and len(sent) == 4
    assert len(searched) == 2 and len(read) == 1  # Initial directory plus the valid search only.
    with repo.workspace.connection() as db:
        receipts = [json.loads(row[0]) for row in db.execute("SELECT value FROM metadata WHERE key LIKE 'policy-memory-tool:%'")]
    failed = next(receipt for receipt in receipts if receipt.get("status") == "error")
    assert failed["name"] == tool[0] and failed["arguments"] == tool[1]
    assert len(receipts) == 3 and len(audit(repo)["tools"]) == 3
    assert len(audit(repo)["consumed"]) == 4
    assert calls.ledger.summary()["spent_microusd"] == 560 and calls.ledger.summary()["held_microusd"] == 0
    before = calls.rows(), audit(repo)
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert turn(reopened, recovered, resume=True)["decision"] == result["decision"]
    assert (recovered.rows(), audit(reopened)) == before and len(sent) == 4


def test_policy_memory_tool_permission_failure_is_not_structural_feedback(tmp_path, monkeypatch):
    repo, _, sent, _ = setup_policy(tmp_path, monkeypatch,
        invalid_tool=("read_memory", {"memory_id": "memory-not-granted"}))
    with pytest.raises(FrameworkError) as failure:
        turn(repo, AsyncCalls(repo))
    assert failure.value.code == "unauthorized" and len(sent) == 1
    assert audit(repo)["consumed"] == []
    assert not any(key.startswith("policy-memory-tool:") for key, _ in audit(repo)["memory"])


def test_policy_memory_worker_completion_yields_stale_then_fresh_observation(tmp_path, monkeypatch):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from edara.framework.runtime.control import control_graph
    from test_memory_context import prepared_review, execute
    repo, worker, _, _ = prepared_review(tmp_path, monkeypatch)
    calls = AsyncCalls(repo)
    root_id = repo.root_task().task_id
    prior_rounds = [int(row["operation_id"].split("/policy/")[1].split("/")[0])
                    for row in calls.rows() if row["operation_id"].startswith(root_id + "/policy/")]
    ordinal = max(prior_rounds, default=-1) + 1
    completed = []

    async def fault(at, operation_id):
        if at == "after_response_saved" and operation_id.startswith(root_id + f"/policy/{ordinal}/") and not completed:
            result = await asyncio.to_thread(execute, repo, worker, AsyncCalls(repo))
            completed.append(await asyncio.to_thread(repo.submit, worker, result))

    calls.fault = fault

    async def policy_round(index, resume=False):
        async def no_hook(*_):
            pass
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "policy-race.sqlite")) as saver:
            graph = control_graph(repo, calls, saver, no_hook)
            return await graph.ainvoke(None if resume else {"round_index": index},
                {"configurable": {"thread_id": repo.run_id + "/policy-race"}}, durability="sync")

    before_tasks = {task.task_id for task in repo.tasks()}
    stale = asyncio.run(policy_round(ordinal))["decision"]
    assert len(completed) == 1 and completed[0].status == "recorded"
    assert stale["admission_status"] == "stale" and stale["task_ids"] == []
    assert {task.task_id for task in repo.tasks()} == before_tasks
    assert root_id not in repo.observe().blocked_task_ids
    old_rows = {row["operation_id"]: row for row in calls.rows()
                if row["operation_id"].startswith(root_id + f"/policy/{ordinal}/")}
    assert old_rows and all(row["consumed_by"] == (stale["decision_id"],) for row in old_rows.values())
    assert any(event.kind == "control" and event.reference == stale["decision_id"] + ":stale" for event in repo.observe().events)
    calls.fault = None
    fresh = asyncio.run(policy_round(ordinal + 1))["decision"]
    assert fresh["admission_status"] == "admitted" and fresh["observation"] != stale["observation"]
    assert root_id not in repo.observe().blocked_task_ids
    assert {row["operation_id"]: row for row in calls.rows() if row["operation_id"] in old_rows} == old_rows
    before = calls.rows(), audit(repo), calls.ledger.summary()
    assert asyncio.run(policy_round(ordinal + 1, resume=True))["decision"] == fresh
    assert (calls.rows(), audit(repo), calls.ledger.summary()) == before


@pytest.mark.parametrize("changed", ["snapshot", "read_receipt"])
def test_policy_memory_tampered_delivery_cannot_be_admitted(tmp_path, monkeypatch, changed):
    repo, _, sent, _ = setup_policy(tmp_path, monkeypatch)
    original_decide = repo.decide

    def tamper(*args):
        with repo.workspace.transaction() as db:
            key = (f"policy-memory-snapshot:{repo.run_id}:0" if changed == "snapshot" else
                   db.execute("SELECT key FROM metadata WHERE key LIKE 'policy-memory-tool:%' ORDER BY key LIMIT 1").fetchone()[0])
            value = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()[0])
            if changed == "snapshot":
                from edara.framework.domain.workspace import ScopedBlob
                snapshot = repo.blobs.get(ScopedBlob.model_validate(value))
                snapshot["legal_actions"] = []
                value = repo.blobs.put(snapshot).model_dump(mode="json")
            else:
                value["arguments"] = {"query": "changed"}
            db.execute("UPDATE metadata SET value=? WHERE key=?", (dump(value), key))
        return original_decide(*args)

    monkeypatch.setattr(repo, "decide", tamper)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, AsyncCalls(repo))
    assert failure.value.code == {"snapshot": "unbound_observation", "read_receipt": "unbound_context"}[changed]
    assert len(sent) == 3 and audit(repo)["consumed"] == []
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0


def test_policy_projection_excludes_handled_failures_from_active_work(tmp_path, monkeypatch):
    repo, _, _, _ = setup_policy(tmp_path, monkeypatch)
    observation = repo.observe()
    view = json.loads(json.dumps(observation.research[0]))
    view["proposal"]["review_submission_feedback"] = [
        {"original_task_id": "old-failure", "status": "handled", "diagnostic": "historical"},
        {"original_task_id": "current-failure", "status": "available", "diagnostic": "active"}]
    gap_id = next(gap["gap_id"] for gap in view["gaps"] if gap["status"] == "open")
    view["acquisition_outcomes"] = [{"run_id": repo.run_id, "target_id": "method", "task_id": "prior-acquire",
        "intent": {"request": {"gap_ids": [gap_id], "method": "reread", "target_ids": [],
                               "expected_change": "Resolve a current gap"}, "reason": "The current gap needs evidence"},
        "method_fulfilled": False, "explicit_read_span_ids": [], "new_document_ids": [],
        "gap_results": [{"gap_id": gap_id, "status": "unable", "span_ids": [],
                         "explanation": "No verified text available"}],
        "report": "Repeated long author prose", "searches": [], "operations": []}]
    observation = observation.model_copy(update={"blocked_task_ids": ("old-failure", "current-failure"),
                                                "research": (view,)})
    projection = project_observation(observation)
    assert projection["blocked_task_ids"] == ["current-failure"]
    assert [item["original_task_id"] for item in projection["research"][0]["active_feedback"]] == ["current-failure"]
    assert observation.blocked_task_ids == ("old-failure", "current-failure")
    acquired = projection["research"][0]["acquisition_outcomes"][0]
    assert acquired["intent"]["request"] == view["acquisition_outcomes"][0]["intent"]["request"]
    assert acquired["gap_results"] == view["acquisition_outcomes"][0]["gap_results"]
    assert acquired["method_fulfilled"] is False and "report" not in acquired
    assert view["acquisition_outcomes"][0]["report"] == "Repeated long author prose"


def test_policy_projection_keeps_unextracted_material_ids_and_quality_state(tmp_path, monkeypatch):
    repo, _, _, _ = setup_policy(tmp_path, monkeypatch)
    observation = repo.observe()
    view = json.loads(json.dumps(observation.research[0]))
    source = {"source_id": "catalogued-source", "reference_id": "provided-1", "title": "Unparsed source",
              "origin": "user_import", "document_id": None, "parsed": False, "error": "Parser has no reliable text",
              "screening": None, "actual_read_span_ids": [], "extracted_artifact_ids": [],
              "reviewed_artifact_ids": [], "accepted_artifact_ids": []}
    view["material_coverage"] = {"required": True, "sources": [source], "fingerprint": "material-snapshot",
        "progress_fingerprint": "material-progress", "required_reference_ids": ["provided-1"],
        "dimensions": ["mechanism"], "counts": {"sources": 1, "documents": 0}, "rules": "Long fixed review instructions"}
    view["unavailable_review_object_ids"] = ["unreviewable-object"]
    projected = project_observation(observation.model_copy(update={"research": (view,)}))["research"][0]
    assert projected["material_coverage"]["sources"] == [source]
    assert projected["material_coverage"]["fingerprint"] == "material-snapshot"
    assert projected["material_coverage"]["required_reference_ids"] == ["provided-1"]
    assert projected["unavailable_review_object_ids"] == ["unreviewable-object"]
    assert "rules" not in projected["material_coverage"]
