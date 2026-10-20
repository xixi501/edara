"""Native Policy read batches use the original response and serial ToolNode calls."""
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.storage import policy_context
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
from test_live_policy_runtime import turn
from test_policy_memory import setup_policy, audit


def batch_setup(tmp_path, monkeypatch, *, defect=None, summarize=False, unknown_summary=False, include_search=False):
    # Two real, separately scoped problem records are enough for two independent
    # granted reads. No scientific verdict or current task is fabricated.
    repo, clock, _, _ = setup_policy(tmp_path, monkeypatch, cross_run=True, review_loop=True)
    sent, wire_calls, delivered = [], [], []

    def raw(prepared, profile, message, finish):
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    async def sender(prepared, profile):
        clock.advance()
        sent.append(prepared)
        messages = prepared.body["messages"]
        packet = json.loads(next(message["content"] for message in messages if message["role"] == "user"))
        if packet.get("kind") == "quoted_research_memory":
            if unknown_summary:
                raise RuntimeError("Uncertain summary transmission in the second read")
            return raw(prepared, profile, {"role": "assistant", "content": json.dumps({
                "kind": "working_summary", "notes": "A source-bound historical problem, not current scientific acceptance."})}, "stop")
        previous = [message for message in messages if message["role"] == "assistant"]
        if not previous:
            available = packet["memory_directory"]["results"]
            assert len(available) >= 2
            calls = [{"id": f"batch-read-{index}", "type": "function", "function": {
                "name": "read_memory", "arguments": json.dumps({"memory_id": available[index]["memory_id"],
                    **({"summarize": True} if summarize and index == 1 else {})})}} for index in range(2)]
            if include_search:
                calls[0]["function"] = {"name": "search_memory", "arguments": json.dumps({"query": "", "kind": "scientific"})}
            if defect == "mixed":
                calls[1]["function"] = {"name": "DecisionDraft", "arguments": json.dumps({"action": "stop", "reason": "Not admitted together with reads"})}
            elif defect == "unauthorized_name":
                calls[1]["function"]["name"] = "execute_command"
            elif defect == "duplicate_id":
                calls[1]["id"] = calls[0]["id"]
            elif defect == "invalid_arguments":
                calls[1]["function"]["arguments"] = "{}"
            elif defect == "wrong_boolean":
                calls[1]["function"]["arguments"] = json.dumps({"memory_id": available[1]["memory_id"], "summarize": "false"})
            elif defect == "wrong_limit":
                calls[1]["function"] = {"name": "search_memory", "arguments": json.dumps({"limit": "10"})}
            elif defect == "ungranted_reference":
                calls[1]["function"]["arguments"] = json.dumps({"memory_id": "memory-not-granted"})
            wire_calls.extend(calls)
            return raw(prepared, profile, {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls")
        # No model was asked to split the batch. Preserve the one original AI
        # response and complete its two tool results in the original order.
        assert len(previous) == 1
        def original_call(value):
            return value["id"], value["function"]["name"], json.loads(value["function"]["arguments"])
        assert [original_call(call) for call in previous[0]["tool_calls"]] == [original_call(call) for call in wire_calls]
        results = [message for message in messages if message["role"] == "tool"]
        assert [message["tool_call_id"] for message in results] == [call["id"] for call in wire_calls]
        delivered.extend(json.loads(message["content"])["result"] for message in results)
        decision = dict(next(action for action in packet["legal_actions"] if action["action"] == "dispatch"))
        if grant := decision.pop("acquisition_scope", None):
            decision["acquisition"] = {"gap_ids": grant["gap_ids"], "method": grant["methods"][0],
                "target_ids": [], "expected_change": "Address the current permitted evidence gap"}
        decision["reason"] = "Use advisory history and the unchanged current legal menu."
        return raw(prepared, profile, {"role": "assistant", "content": None, "tool_calls": [{
            "id": "final-decision", "type": "function", "function": {
                "name": "DecisionDraft", "arguments": json.dumps(decision)}}]}, "tool_calls")

    monkeypatch.setattr(live, "send_raw", sender)
    return repo, clock, sent, wire_calls, delivered


def tool_receipts(repo):
    return {key: value for key, value in audit(repo)["memory"] if key.startswith("policy-memory-tool:")}


def assert_admitted(repo, calls, *, cost, operations):
    rows = calls.rows()
    assert len(rows) == operations
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == cost
    assert calls.ledger.summary()["held_microusd"] == 0
    state = audit(repo)
    assert {row[1] for row in state["consumed"]} == {row["operation_id"] for row in rows}
    assert len(state["consumed"]) == operations
    assert len(state["tools"]) == len(tool_receipts(repo)) == 2
    assert repo.science_reads(repo.root_task().task_id) == ()


def test_two_native_memory_reads_reach_real_decide_without_model_resplitting(tmp_path, monkeypatch):
    repo, clock, sent, original_calls, delivered = batch_setup(tmp_path, monkeypatch)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2 and len(delivered) == 2 and all(item["advisory"] for item in delivered)
    assert [item["memory_id"] for item in delivered] == [json.loads(call["function"]["arguments"])["memory_id"] for call in original_calls]
    assert_admitted(repo, calls, cost=280, operations=2)
    before = calls.rows(), audit(repo), calls.ledger.summary()
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    assert turn(reopened, recovered, resume=True)["decision"] == result["decision"]
    assert len(sent) == 2 and (recovered.rows(), audit(reopened), recovered.ledger.summary()) == before


def test_batch_restart_reuses_first_saved_tool_result(tmp_path, monkeypatch):
    repo, clock, sent, _, delivered = batch_setup(tmp_path, monkeypatch)
    original, interrupted = policy_context.invoke_tool, []

    async def crash_after_first(*args, **kwargs):
        result = await original(*args, **kwargs)
        if not interrupted:
            interrupted.append(args[4]["id"])
            raise RuntimeError("First batch tool receipt saved")
        return result

    monkeypatch.setattr(policy_context, "invoke_tool", crash_after_first)
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError, match="receipt saved"):
        turn(repo, calls)
    assert len(sent) == 1 and len(tool_receipts(repo)) == 1
    saved = tool_receipts(repo)
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    result = turn(reopened, recovered, resume=True)
    assert result["decision"]["draft"]["action"] == "dispatch" and len(sent) == 2
    assert len(delivered) == 2
    assert all(tool_receipts(reopened)[key] == value for key, value in saved.items())
    assert_admitted(reopened, recovered, cost=280, operations=2)


def test_search_and_granted_read_execute_in_original_batch_order(tmp_path, monkeypatch):
    repo, _, sent, original_calls, delivered = batch_setup(tmp_path, monkeypatch, include_search=True)
    calls = AsyncCalls(repo)
    assert turn(repo, calls)["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2 and delivered[0]["results"]
    assert delivered[1]["memory_id"] == json.loads(original_calls[1]["function"]["arguments"])["memory_id"]
    with repo.workspace.connection() as db:
        assert [row[0] for row in db.execute("SELECT name FROM tools WHERE run_id=? ORDER BY rowid", (repo.run_id,))] == ["search_memory", "read_memory"]
    assert_admitted(repo, calls, cost=280, operations=2)


def test_second_batch_read_summary_recovers_saved_raw_without_resend(tmp_path, monkeypatch):
    repo, clock, sent, _, delivered = batch_setup(tmp_path, monkeypatch, summarize=True)
    def crash(boundary, operation):
        if boundary == "after_response_saved" and "/memory-summary/" in operation:
            raise RuntimeError("Second batch read summary raw saved")
    calls = AsyncCalls(repo, fault=crash)
    with pytest.raises(RuntimeError, match="summary raw saved"):
        turn(repo, calls)
    assert len(sent) == 2 and len(tool_receipts(repo)) == 1
    summary = next(row for row in calls.rows() if row["kind"] == "summary")
    assert summary["raw_response"] and summary["phase"] == "received_unsettled" and summary["reserved_microusd"] > 0
    saved = tool_receipts(repo)
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    result = turn(reopened, recovered, resume=True)
    assert result["decision"]["draft"]["action"] == "dispatch" and len(sent) == 3
    assert delivered[1]["summary"]["status"] == "ready"
    assert all(tool_receipts(reopened)[key] == value for key, value in saved.items())
    assert_admitted(reopened, recovered, cost=420, operations=3)


def test_unknown_second_batch_summary_blocks_without_repeating_saved_first_read(tmp_path, monkeypatch):
    repo, clock, sent, _, _ = batch_setup(tmp_path, monkeypatch, summarize=True, unknown_summary=True)
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError, match="Uncertain summary"):
        turn(repo, calls)
    before = calls.rows(), audit(repo), calls.ledger.summary()
    summary = next(row for row in calls.rows() if row["kind"] == "summary")
    assert summary["phase"] == "outcome_unknown" and summary["send_count"] == 1
    assert summary["reserved_microusd"] > 0 and len(sent) == 2 and len(tool_receipts(repo)) == 1
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    with pytest.raises(FrameworkError) as error:
        turn(reopened, recovered, resume=True)
    assert error.value.code == "outcome_unknown"
    assert len(sent) == 2 and (recovered.rows(), audit(reopened), recovered.ledger.summary()) == before
    assert audit(reopened)["consumed"] == []


@pytest.mark.parametrize("defect,code", [("mixed", "unauthorized"), ("unauthorized_name", "unauthorized"),
                                       ("duplicate_id", "invalid_model_output")])
def test_invalid_batch_names_or_identities_execute_nothing(tmp_path, monkeypatch, defect, code):
    repo, _, sent, _, _ = batch_setup(tmp_path, monkeypatch, defect=defect)
    invoked = []
    original = policy_context.invoke_tool
    async def observe(*args, **kwargs):
        invoked.append(args[4])
        return await original(*args, **kwargs)
    monkeypatch.setattr(policy_context, "invoke_tool", observe)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as error:
        turn(repo, calls)
    assert error.value.code == code
    assert not invoked and not audit(repo)["tools"] and not tool_receipts(repo)
    assert len(sent) == len(calls.rows()) == 1 and calls.ledger.summary()["spent_microusd"] == 140
    assert audit(repo)["consumed"] == []


@pytest.mark.parametrize("defect,error_type", [("invalid_arguments", "missing"), ("wrong_boolean", "bool_type"),
                                               ("wrong_limit", "int_type")])
def test_schema_invalid_batch_member_keeps_existing_audited_tool_feedback(tmp_path, monkeypatch, defect, error_type):
    repo, _, sent, _, delivered = batch_setup(tmp_path, monkeypatch, defect=defect)
    calls = AsyncCalls(repo)
    assert turn(repo, calls)["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2 and delivered[0]["advisory"]
    assert delivered[1]["code"] == "invalid_model_output"
    assert len(delivered[1]["diagnostics"]) == 1
    assert delivered[1]["diagnostics"][0]["type"] == error_type
    assert all(row["kind"] == "model" for row in calls.rows())
    assert_admitted(repo, calls, cost=280, operations=2)


def test_true_memory_scope_error_is_not_hidden_as_tool_argument_feedback(tmp_path, monkeypatch):
    repo, _, sent, _, _ = batch_setup(tmp_path, monkeypatch, defect="ungranted_reference")
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as error:
        turn(repo, calls)
    assert error.value.code == "unauthorized"
    assert len(sent) == 1 and len(tool_receipts(repo)) == 1
    assert audit(repo)["consumed"] == []
