"""Artifact-result transport boundary, not an artifact-store or submit test.

The result is an explicit fixture ToolMessage. Recorded calls, wire preparation,
summary storage and exact history reads are real; no artifact is fetched or
scientifically accepted here. Live candidate submit coverage is separate.
"""
import asyncio
import hashlib
import json

import pytest
from langchain_core.messages import HumanMessage, ToolMessage, messages_to_dict
from langgraph.graph.message import add_messages

from edara.framework.context.middleware import RecordedSummarization
from edara.framework.context.working_history import read_working_history
from edara.framework.storage.blobs import canonical
from edara.framework.storage.workspace import dump
from test_capacity_pressure_summary import TOOL, first_request, messages_for, sender, setup


ARTIFACT_TOOL = {"type": "function", "function": {"name": "read_artifact", "parameters": {
    "type": "object", "properties": {"artifact_id": {"type": "string"}}, "required": ["artifact_id"]}}}


@pytest.mark.parametrize("trigger", ["normal", "pressure"])
def test_new_artifact_result_is_delivered_whole_before_it_can_be_archived(tmp_path, monkeypatch, trigger):
    repo, task, calls, model, middleware, clock = setup(tmp_path, monkeypatch)
    task = task.model_copy(update={"allowed_capabilities": (*task.allowed_capabilities, "read_span", "read_artifact")})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    model = model.model_copy(update={"task": task}).bind_tools([TOOL, ARTIFACT_TOOL])
    middleware.task, middleware.worker_model = task, model
    # Use the shortest allowed retention without splitting the new batch.
    middleware.keep = ("messages", 1)
    identity = "explicit-transport-artifact"
    sent = sender(monkeypatch, worker_one_actions=[{
        "id": "new-artifact-read", "name": "read_artifact", "args": {"artifact_id": identity}}])
    old = first_request(repo, task, model, source_bytes=10000)
    assert asyncio.run(middleware.abefore_model(old, None)) is None
    clock.advance()
    action = asyncio.run(model.model_copy(update={"operation_id": old["pending_operation_id"]}).ainvoke(messages_for(model, old)))
    assert action.tool_calls[0]["name"] == "read_artifact"

    conditions = ["Calibrated views are available", "The original data distribution is retained"]
    data = {"mechanism": "A bounded mechanism fixture", "conditions": conditions,
        "limitations": ["No unsupported transfer or scientific acceptance is claimed"],
        "complete_detail": "D" * (110000 if trigger == "pressure" else 6000)}
    artifact = {"artifact_id": identity, "kind": "atom", "family_id": "transport-family", "version": 3,
        "conditions": conditions, "current": True, "data": data,
        "content_hash": hashlib.sha256(canonical(data)).hexdigest()}
    result = ToolMessage(content=canonical(artifact).decode(), name="read_artifact",
        tool_call_id="new-artifact-read", id="new-artifact-result")
    state = {**old, "messages": [*old["messages"], action, result], "call_sequence": 2,
        "pending_operation_id": model.operation_prefix + "/2", "prepared_context_operation_id": model.operation_prefix + "/2"}
    assert len(state["messages"]) >= 12
    assert middleware._capacity_pressure(state) == (trigger == "pressure", {})
    clock.advance()
    update = asyncio.run(middleware.abefore_model(state, None))
    assert update["messages"][-2:] == [action, result]
    assert "new-artifact-read" not in {item["tool_call_id"] for item in update["summary_tool_results"]}
    current = {**state, **update, "messages": add_messages(state["messages"], update["messages"])}
    clock.advance()
    asyncio.run(model.model_copy(update={"operation_id": current["pending_operation_id"]}).ainvoke(messages_for(model, current)))
    actual = next(item for item in sent[-1].body["messages"] if item.get("tool_call_id") == "new-artifact-read")
    assert actual["content"] == canonical(artifact).decode()
    delivered = json.loads(actual["content"])
    assert delivered["version"] == 3 and delivered["conditions"] == conditions and delivered["data"] == data

    # This later call may archive the artifact only because the previous normal
    # worker request now proves that its complete tool result was delivered.
    later = {**current, "messages": [*current["messages"], HumanMessage(content="Continue after that delivered result", id="later-input")],
        "call_sequence": 3, "pending_operation_id": model.operation_prefix + "/3",
        "prepared_context_operation_id": model.operation_prefix + "/3"}
    middleware = RecordedSummarization(repo, task, calls, model, summary_backend=middleware.backend,
        trigger=("messages", 2), keep=("messages", 1))
    clock.advance()
    archived = asyncio.run(middleware.abefore_model(later, None))
    receipt = next(item for item in archived["summary_tool_results"] if item["tool_call_id"] == "new-artifact-read")
    exact = read_working_history(repo, task, receipt["reference_id"])["content"]
    assert exact == messages_to_dict([result])[0]
    assert archived["messages"][-1] == later["messages"][-1]
    assert not any(isinstance(item, ToolMessage) and item.tool_call_id == "new-artifact-read" for item in archived["messages"])
    assert repo.science_reads(task.task_id) == ()
    with repo.workspace.connection() as db:
        for table in ("science_artifacts", "proposal_artifacts"):
            assert db.execute("SELECT COUNT(*) FROM " + table + " WHERE run_id=? AND artifact_id=?", (repo.run_id, identity)).fetchone()[0] == 0
