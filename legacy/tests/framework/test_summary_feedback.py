"""Bounded derived-note feedback uses the real ledger and worker submission path."""
import asyncio
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from edara.framework.context.middleware import RecordedSummarization, WorkingMemoryFakeModel
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.workspace import AdmissionWait
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from test_context_science import RepositoryView, setup
from test_summary_contract import history, working_memory, VALID_SUMMARY


MALFORMED = '{"kind":"working_summary","notes":"Keep the unresolved condition."},"}'


class Replies:
    _llm_type = "working-summary-feedback-fixture"

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    async def ainvoke(self, messages):
        self.requests.append(deepcopy(messages))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, AIMessage):
            return answer.model_copy(deep=True)
        return AIMessage(content=answer, response_metadata={"simulation_cost_microusd": 20})


def fixture(tmp_path, *answers, repairs=5, fault=None):
    repo, task = setup(tmp_path)
    view = RepositoryView(task)
    view.live_config = lambda: SimpleNamespace(max_format_repairs_per_task=repairs)
    calls, backend = AsyncCalls(repo, fault=fault), Replies(*answers)
    middleware = RecordedSummarization(view, task, calls, WorkingMemoryFakeModel(),
        summary_backend=backend, trigger=("messages", 2), keep=("messages", 1))
    # This unit fixture tests summary feedback after delivery, not worker delivery.
    middleware._delivered_history_cutoff = lambda state, previous: len(state["messages"])
    messages, receipts = history()
    state = {"messages": messages, "pending_operation_id": task.task_id + "/worker/1"}
    return repo, task, calls, backend, middleware, state, receipts


def run(middleware, state):
    return asyncio.run(middleware.abefore_model(state, None))


def test_malformed_summary_feedback_preserves_receipts_and_replays_all_operations(tmp_path):
    repo, _, calls, backend, middleware, state, receipts = fixture(tmp_path, MALFORMED, VALID_SUMMARY)
    original = deepcopy(state)
    update = run(middleware, state)
    rows = calls.rows()
    assert len(rows) == len(backend.requests) == 2 and state == original
    assert update["summary_operation_ids"] == [row["operation_id"] for row in rows]
    assert rows[1]["operation_id"] == rows[0]["operation_id"] + "/summary-correction/1"
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 20 for row in rows)
    assert rows[0]["response"]["data"]["content"] == MALFORMED
    assert update["summary_tool_results"] == working_memory(update)["tool_results"] == receipts
    assert working_memory(update)["notes"] == json.loads(VALID_SUMMARY)["notes"]
    assert [type(message) for message in backend.requests[1]] == [SystemMessage, HumanMessage, HumanMessage]
    feedback = json.loads(backend.requests[1][-1].content)
    assert feedback["failed_response"]["data"]["content"] == MALFORMED
    assert feedback["failed_operation_id"] == rows[0]["operation_id"]
    assert backend.requests[1][:2] == backend.requests[0]
    assert run(middleware, state) == update and calls.rows() == rows and len(backend.requests) == 2
    assert calls.ledger.summary()["spent_microusd"] == 40 and calls.ledger.summary()["held_microusd"] == 0
    with repo.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM tools").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM format_repairs").fetchone()[0] == 0


def test_multiple_summary_defects_never_execute_model_tool_proposals(tmp_path):
    tool_reply = AIMessage(content=VALID_SUMMARY, tool_calls=[{
        "id": "invented", "name": "read_span", "args": {"span_id": "private"}}],
        response_metadata={"simulation_cost_microusd": 20})
    repo, _, calls, backend, middleware, state, receipts = fixture(tmp_path,
        MALFORMED, '{"kind":"wrong","notes":"text"}', tool_reply, VALID_SUMMARY)
    update = run(middleware, state)
    assert len(update["summary_operation_ids"]) == len(backend.requests) == 4
    assert update["summary_tool_results"] == receipts
    assert calls.ledger.summary()["spent_microusd"] == 80
    assert all(len(messages) == 3 for messages in backend.requests[1:])
    with repo.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM tools").fetchone()[0] == 0


def test_frozen_bound_exhaustion_preserves_every_response_and_replay_cost(tmp_path):
    _, _, calls, backend, middleware, state, _ = fixture(tmp_path, *([MALFORMED] * 6))
    original = deepcopy(state)
    for _ in range(2):
        with pytest.raises(FrameworkError) as error:
            run(middleware, state)
        assert error.value.code == "invalid_summary"
    assert state == original and len(backend.requests) == 6
    assert len(calls.rows()) == 6 and calls.ledger.summary()["spent_microusd"] == 120
    assert all(row["response"]["data"]["content"] == MALFORMED and row["send_count"] == 1 for row in calls.rows())


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement"])
def test_summary_correction_capture_recovers_without_another_send(tmp_path, boundary):
    def crash(at, operation):
        if at == boundary and operation.endswith("/summary-correction/1"):
            raise RuntimeError("summary correction crash")
    repo, _, calls, backend, middleware, state, _ = fixture(tmp_path, MALFORMED, VALID_SUMMARY, fault=crash)
    with pytest.raises(RuntimeError, match="correction crash"):
        run(middleware, state)
    saved = calls.rows()
    assert len(saved) == 2 and saved[1]["response"]
    middleware.calls = AsyncCalls(repo)
    update = run(middleware, state)
    assert len(update["summary_operation_ids"]) == 2 and len(backend.requests) == 2
    assert middleware.calls.ledger.summary()["spent_microusd"] == 40
    assert all(row["send_count"] == 1 and row["reserved_microusd"] == 0 for row in middleware.calls.rows())


@pytest.mark.parametrize("code", ["not_sent", "outcome_unknown"])
def test_summary_correction_transport_state_is_not_replaced_by_another_operation(tmp_path, code):
    _, _, calls, backend, middleware, state, _ = fixture(tmp_path,
        MALFORMED, FrameworkError(code, "explicit fixture transport state"), VALID_SUMMARY)
    with pytest.raises(FrameworkError) as error:
        run(middleware, state)
    assert error.value.code == code and len(calls.rows()) == 2
    before = calls.rows()
    if code == "not_sent":
        assert before[1]["reserved_microusd"] == 0
        update = run(middleware, state)
        assert len(update["summary_operation_ids"]) == 2 and len(backend.requests) == 3
        assert backend.requests[1] == backend.requests[2]
        assert calls.rows()[1]["send_count"] == 2
        assert calls.ledger.summary()["spent_microusd"] == 40
    else:
        held = calls.ledger.summary()["held_microusd"]
        assert held > 0
        with pytest.raises(FrameworkError) as replay:
            run(middleware, state)
        assert replay.value.code == "outcome_unknown" and len(backend.requests) == 2
        assert len(calls.rows()) == 2 and calls.rows()[1]["send_count"] == 1
        assert calls.ledger.summary()["held_microusd"] == held
        assert calls.ledger.summary()["spent_microusd"] == 20


def test_summary_feedback_respects_existing_budget_admission(tmp_path):
    repo, task, calls, backend, middleware, state, _ = fixture(tmp_path, MALFORMED, VALID_SUMMARY)
    # The original conservative fake quote is 60; leave exactly 60 to allow
    # the original, whose settled cost 20 makes the next same quote inadmissible.
    with repo.workspace.transaction() as db:
        db.execute("UPDATE scopes SET limit_microusd=60 WHERE scope_id=?", (task.budget_scope_id,))
    with pytest.raises(AdmissionWait):
        run(middleware, state)
    assert len(backend.requests) == 1 and calls.ledger.summary()["spent_microusd"] == 20
    assert calls.ledger.summary()["held_microusd"] == 0
    assert [row["send_count"] for row in calls.rows()] == [1, 0]


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "not_sent", "outcome_unknown"])
def test_live_worker_summary_feedback_submit_consumption_and_recovery(tmp_path, monkeypatch, boundary):
    from edara.framework import context as context_module
    from live_candidate_fixture import LiveCandidateFixture
    original_middleware = context_module.science_middleware

    def review_summary(*args, **kwargs):
        if args[1].work_kind == "review":
            kwargs.update(summary_trigger=("messages", 2), summary_keep=("messages", 1))
        return original_middleware(*args, **kwargs)

    monkeypatch.setattr(context_module, "science_middleware", review_summary)
    fx = LiveCandidateFixture(tmp_path, monkeypatch)
    for kind in ("acquire", "extract"):
        fx.execute(fx.dispatch(kind))
    reviewer = fx.dispatch("review")
    original_sender = live.send_raw
    sent, first_read, interrupted = [], [], []

    def raw(prepared, profile, message, finish="stop"):
        value = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
                 "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(value).encode()).decode())

    async def sender(prepared, profile):
        if profile.profile_id == "summary":
            messages = prepared.body["messages"]
            is_correction = len(messages) == 3
            assert [m["role"] for m in messages] == (["system", "user", "user"] if is_correction else ["system", "user"])
            assert "tools" not in prepared.body and all("tool_calls" not in m for m in messages)
            sent.append(prepared)
            if is_correction and boundary in {"not_sent", "outcome_unknown"} and not interrupted:
                interrupted.append(prepared.request_fingerprint)
                raise FrameworkError(boundary, "Explicit offline summary-correction transport state")
            content = MALFORMED if len(sent) == 1 else VALID_SUMMARY
            fx.clock.advance()
            return raw(prepared, profile, {"role": "assistant", "content": content})
        if profile.profile_id == "reviewer" and not first_read:
            packet = next(json.loads(m["content"]) for m in prepared.body["messages"]
                if m["role"] == "user" and json.loads(m["content"]).get("kind") == "task_package")
            first_read.append(prepared)
            fx.clock.advance()
            return raw(prepared, profile, {"role": "assistant", "content": None, "tool_calls": [{
                "id": "summary-evidence-read", "type": "function", "function": {"name": "read_span",
                "arguments": json.dumps({"span_id": packet["package"]["required_span_ids"][0]})}}]}, "tool_calls")
        return await original_sender(prepared, profile)

    monkeypatch.setattr(live, "send_raw", sender)
    before = fx.calls.ledger.summary()["spent_microusd"]

    def crash(at, operation):
        if boundary == at and operation.endswith("/summary-correction/1") and not interrupted:
            interrupted.append(operation)
            raise RuntimeError("after saved correction")

    fx.calls.fault = crash
    if boundary:
        with pytest.raises((RuntimeError, FrameworkError)):
            fx.execute(reviewer)
        existing = [row for row in fx.calls.rows() if row["task_id"] == reviewer.task_id]
        assert len(existing) == 3 and len(first_read) == 1
        correction = existing[-1]
        assert correction["operation_id"].endswith("/summary-correction/1")
        fx.reopen()
        if boundary == "outcome_unknown":
            held = fx.calls.ledger.summary()["held_microusd"]
            assert held > 0
            with pytest.raises(FrameworkError) as replay:
                fx.execute(reviewer)
            assert replay.value.code == "outcome_unknown"
            assert len(sent) == 2 and len(first_read) == 1
            assert fx.calls.ledger.summary()["held_microusd"] == held
            assert fx.calls.ledger.summary()["spent_microusd"] - before == 280
            assert fx.repo.receipt(reviewer.task_id) is None
            return
    fx.execute(reviewer)
    assert fx.repo.receipt(reviewer.task_id).status == "recorded"
    rows = [row for row in fx.calls.rows() if row["task_id"] == reviewer.task_id]
    summaries = [row for row in rows if row["kind"] == "summary"]
    assert len(rows) == 8 and len(summaries) == 4
    assert all(row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    correction = next(row for row in summaries if "/summary-correction/" in row["operation_id"])
    assert correction["send_count"] == (2 if boundary == "not_sent" else 1)
    assert all(row["send_count"] == 1 for row in rows if row != correction)
    assert all(len(row["consumed_by"]) == 1 for row in rows)
    assert fx.calls.ledger.summary()["spent_microusd"] - before == 1120
    sent_before = len(sent)
    fx.reopen()
    fx.execute(reviewer)
    assert len(sent) == sent_before and len(first_read) == 1
    assert [row for row in fx.calls.rows() if row["task_id"] == reviewer.task_id] == rows
