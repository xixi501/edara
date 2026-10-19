"""Complete wire pressure reuses recorded summaries and exact working history."""
import asyncio
import base64
from copy import deepcopy
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, messages_to_dict
from langgraph.graph.message import add_messages

from edara.framework.context.builder import ContextBuilder
from edara.framework.context.middleware import RecordedSummarization, _complete_history_cutoff
from edara.framework.context.recorded import ScienceRecordedModel
from edara.framework.context.working_history import read_working_history
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.science import TaskPackage
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.providers import live
from edara.framework.providers.model_factory import backend_for
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.blobs import canonical
from edara.framework.storage.workspace import dump
from test_maximum_live_capacity import maximum_workspace


TOOL = {"type": "function", "function": {"name": "read_span", "parameters": {
    "type": "object", "properties": {"span_id": {"type": "string"}}, "required": ["span_id"]}}}


def setup(tmp_path, monkeypatch, *, mandatory_bytes=45000):
    repo, _, clock = maximum_workspace(tmp_path, monkeypatch)
    root = repo.root_task()
    task = root.model_copy(update={"task_id": root.task_id + ":capacity-worker", "role": "evidence",
        "parent_task_id": root.task_id, "target_id": "method", "work_kind": "extract",
        "package_id": "capacity-package", "allowed_capabilities": ("read_working_history",)})
    package = TaskPackage(package_id=task.package_id, task_id=task.task_id, run_id=task.run_id,
        target_id="method", question="Keep complete evidence under capacity pressure", question_revision=1,
        evidence_revision=1, obligations=("Preserve the unresolved mechanism boundary",),
        conditions=("Only under condition C",), counterevidence=("The method fails under shift",),
        gaps=(), source_ids=(), document_ids=(), required_span_ids=(), artifact_ids=(),
        material_coverage={"mandatory_fixture_evidence": "E" * mandatory_bytes},
        context_contract="edara.research-memory/v1", mandatory_artifact_ids=(),
        input_token_limit=190000, output_token_limit=70000)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, task.package_id, task.task_id, dump(package)))
        row = db.execute("SELECT data FROM questions WHERE run_id=? AND target_id='method'", (repo.run_id,)).fetchone()
        settings = {**json.loads(row[0]), "memory_contract": "edara.research-memory/v1"}
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id='method'", (dump(settings), repo.run_id))
    calls = AsyncCalls(repo)
    backend = backend_for(repo, task)
    model = ScienceRecordedModel(task=task, calls=calls, backend=backend,
        operation_prefix=task.task_id + "/worker").bind_tools([TOOL])
    middleware = RecordedSummarization(repo, task, calls, model, trigger=("messages", 12), keep=("messages", 4))
    return repo, task, calls, model, middleware, clock


def sender(monkeypatch, *, fail_worker_one=False):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        operation = prepared.capacity_decision["budget_snapshot"]["operation_id"]
        if operation.endswith("/worker/0"):
            message = {"role": "assistant", "content": "Read all nine exact spans.", "tool_calls": [
                {"id": f"read-{index}", "type": "function", "function": {"name": "read_span",
                    "arguments": json.dumps({"span_id": f"span-{index}"})}} for index in range(9)]}
            finish = "tool_calls"
        elif "/summary/" in operation:
            message = {"role": "assistant", "content": json.dumps({"kind": "working_summary",
                "notes": "The shift limitation remains unresolved. Exact receipts can be reread."})}
            finish = "stop"
        else:
            if fail_worker_one:
                raise RuntimeError("fixture request left the transport without a captured response")
            message, finish = {"role": "assistant", "content": '{"result":"saved"}'}, "stop"
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={"content-type": "application/json"},
            body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
            request_fingerprint=prepared.request_fingerprint)
    monkeypatch.setattr(live, "send_raw", send)
    return sent


def messages_for(model, state):
    pending = state["pending_operation_id"]
    return [SystemMessage(content="Keep all scientific material and unresolved findings."),
        HumanMessage(content=canonical(state["prepared_context"]).decode(), id=pending + "/materials"),
        *state["messages"]]


def first_request(repo, task, model):
    context = ContextBuilder(repo).build(task)
    state = {"messages": [HumanMessage(content="Continue from the complete mandatory evidence.", id="initial-question")],
        "prepared_context": context, "call_sequence": 0,
        "pending_operation_id": model.operation_prefix + "/0"}
    response = asyncio.run(model.model_copy(update={"operation_id": state["pending_operation_id"]}).ainvoke(
        messages_for(model, state)))
    messages = [*state["messages"], response, *[ToolMessage(name="read_span", tool_call_id=f"read-{index}", id=f"receipt-{index}",
        content=json.dumps({"ref": {"span_id": f"span-{index}", "text_sha256": "a" * 64},
            "text": f"Exact original body {index} " + "S" * 20000,
            "context": [{"ref": {"span_id": f"neighbor-{index}"}, "text": "Original neighbor"}]}))
        for index in range(9)]]
    return {"messages": messages, "call_sequence": 1,
        "pending_operation_id": model.operation_prefix + "/1",
        "prepared_context_operation_id": model.operation_prefix + "/1", "prepared_context": context}


def test_pressure_below_message_trigger_summarizes_whole_batch_and_preserves_full_output(tmp_path, monkeypatch):
    repo, task, calls, model, middleware, clock = setup(tmp_path, monkeypatch)
    sent = sender(monkeypatch)
    state = first_request(repo, task, model)
    assert len(state["messages"]) == 11 < 12
    package = repo.package(task).model_dump(mode="json")
    before = calls.rows()
    pressure, prepared = middleware._capacity_pressure(state)
    assert pressure and prepared == {} and state["prepared_context"]["package"] == package
    assert calls.rows() == before and len(sent) == 1  # Preview never admits or sends.
    clock.advance()
    result = asyncio.run(middleware.abefore_model(state, None))
    current = {**state, **result, "messages": add_messages(state["messages"], result["messages"])}
    assert len(result["summary_tool_results"]) == 9
    for receipt, original in zip(result["summary_tool_results"], state["messages"][2:]):
        assert read_working_history(repo, task, receipt["reference_id"])["content"] == messages_to_dict([original])[0]
    assert not any(isinstance(message, (AIMessage, ToolMessage)) for message in current["messages"])
    clock.advance()
    final = asyncio.run(model.model_copy(update={"operation_id": state["pending_operation_id"]}).ainvoke(
        messages_for(model, current)))
    assert final.content == '{"result":"saved"}'
    assert len(sent) == 3 and all(request.output_limit == 70000 for request in sent)
    assert sent[-1].input_bound < 80000
    assert calls.ledger.summary()["spent_microusd"] == 420
    assert calls.ledger.summary()["held_microusd"] == 0
    assert repo.package(task).model_dump(mode="json") == package
    assert repo.science_reads(task.task_id) == ()  # Working history cannot create scientific reads.
    rows = calls.rows()
    assert asyncio.run(middleware.abefore_model(state, None)) is None
    assert calls.rows() == rows and len(sent) == 3


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement"])
def test_pressure_summary_restart_before_checkpoint_reuses_response_and_budget(tmp_path, monkeypatch, boundary):
    repo, task, calls, model, middleware, clock = setup(tmp_path, monkeypatch)
    sent = sender(monkeypatch)
    state = first_request(repo, task, model)
    original = deepcopy(state)
    def crash(at, operation):
        if at == boundary and "/summary/" in operation:
            raise RuntimeError("fixture crash before middleware checkpoint")
    middleware.calls = AsyncCalls(repo, fault=crash)
    clock.advance()
    with pytest.raises(RuntimeError, match="before middleware checkpoint"):
        asyncio.run(middleware.abefore_model(state, None))
    middleware.calls = AsyncCalls(repo)
    result = asyncio.run(middleware.abefore_model(state, None))
    rows = calls.rows()
    assert asyncio.run(middleware.abefore_model(state, None))["summary_operation_ids"] == result["summary_operation_ids"]
    assert state == original and calls.rows() == rows
    assert len(sent) == 2 and len(rows) == 2
    assert calls.ledger.summary()["spent_microusd"] == 280
    assert calls.ledger.summary()["held_microusd"] == 0
    assert len(result["summary_tool_results"]) == 9


@pytest.mark.parametrize("unknown", [False, True])
def test_existing_pending_wire_is_not_changed_or_given_a_new_summary(tmp_path, monkeypatch, unknown):
    repo, task, calls, model, middleware, clock = setup(tmp_path, monkeypatch)
    sent = sender(monkeypatch, fail_worker_one=unknown)
    state = first_request(repo, task, model)
    small = {**state, "messages": [HumanMessage(content="Previously prepared exact continuation")],
        "prepared_context": ContextBuilder(repo).build(task)}
    clock.advance()
    try:
        asyncio.run(model.model_copy(update={"operation_id": state["pending_operation_id"]}).ainvoke(messages_for(model, small)))
    except RuntimeError:
        assert unknown
    before, budget = calls.rows(), calls.ledger.summary()
    middleware.trigger = ("messages", 2)  # Even the normal trigger cannot change an existing wire.
    assert asyncio.run(middleware.abefore_model(state, None)) is None
    assert calls.rows() == before and calls.ledger.summary() == budget and len(sent) == 2
    row = calls.ledger.row(state["pending_operation_id"])
    assert row["phase"] == ("outcome_unknown" if unknown else "received")
    if unknown:
        assert row["reserved_microusd"] > 0 and row["send_count"] == 1


def test_mandatory_material_alone_cannot_be_summarized_to_fake_capacity(tmp_path, monkeypatch):
    repo, task, calls, model, middleware, _ = setup(tmp_path, monkeypatch, mandatory_bytes=220000)
    sent = sender(monkeypatch)
    state = {"messages": [HumanMessage(content="Read all mandatory material")], "call_sequence": 0,
        "pending_operation_id": model.operation_prefix + "/0"}
    assert asyncio.run(middleware.abefore_model(state, None)) is None
    state["prepared_context"] = ContextBuilder(repo).build(task)
    with pytest.raises(FrameworkError) as failure:
        asyncio.run(model.model_copy(update={"operation_id": state["pending_operation_id"]}).ainvoke(messages_for(model, state)))
    assert failure.value.code == "context_capacity"
    assert calls.rows() == [] and not sent


def test_pressure_cutoff_keeps_incomplete_parallel_tool_batch_whole():
    initial = HumanMessage(content="Original unfinished work")
    action = AIMessage(content="", tool_calls=[{"id": key, "name": "read_span", "args": {"span_id": key}}
                                             for key in ("one", "two")])
    first = ToolMessage(content="Original first source", tool_call_id="one")
    assert _complete_history_cutoff([initial, action, first]) == 1
    second = ToolMessage(content="Original second source", tool_call_id="two")
    assert _complete_history_cutoff([initial, action, first, second]) == 4


@pytest.mark.parametrize("tamper", ["task", "schema", "system", "profile"])
def test_capacity_template_requires_exact_current_task_profile_and_original_wire(tmp_path, monkeypatch, tamper):
    repo, task, calls, model, middleware, _ = setup(tmp_path, monkeypatch)
    sent = sender(monkeypatch)
    state = first_request(repo, task, model)
    original = model.operation_prefix + "/0"
    if tamper == "profile":
        backend = model.backend.model_copy(update={"model_profile": model.backend.model_profile.model_copy(
            update={"context_window": model.backend.model_profile.context_window + 1})})
        middleware.worker_model = model.model_copy(update={"backend": backend})
    else:
        with repo.workspace.transaction() as db:
            row = db.execute("SELECT request_ref FROM operations WHERE operation_id=?", (original,)).fetchone()
            request = repo.blobs.get(ScopedBlob.model_validate_json(row[0]))
            if tamper == "task":
                request["task"]["goal"] = "A different scientific task"
            elif tamper == "schema":
                request["tools"][0]["function"]["description"] = "Altered tool contract"
            else:
                request["messages"][0]["data"]["content"] = "A different system prompt"
            reference = repo.blobs.put(request)
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(reference), original))
    before = calls.rows()
    with pytest.raises(FrameworkError) as failure:
        middleware._capacity_pressure(state)
    assert failure.value.code == "identity_conflict"
    assert calls.rows() == before and len(sent) == 1


def test_missing_current_mandatory_binding_does_not_claim_an_exact_preview(tmp_path, monkeypatch):
    repo, task, calls, model, middleware, _ = setup(tmp_path, monkeypatch)
    sender(monkeypatch)
    state = first_request(repo, task, model)
    state["prepared_context_operation_id"] = model.operation_prefix + "/0"
    before = calls.rows()
    assert middleware._capacity_pressure(state) == (False, {})
    assert calls.rows() == before
