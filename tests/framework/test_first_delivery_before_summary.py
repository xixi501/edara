"""Native recorded worker wires receive new results before their archival."""
import asyncio
import json

import httpx
from httpx import AsyncClient
import pytest

from edara.framework.context.working_history import save_history
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace, dump
import test_live_execution
import test_native_review_agent
from test_live_provider import config
from test_single_action_agent import worker


def native_fixture(tmp_path, monkeypatch, *, trigger=12, extra_count=9):
    frozen = config()
    models = {role: model.model_copy(update={"capacity_policy": "max_available/v1",
        "capability_checked_on": "2026-10-16", "reasoning_in_output": True,
        "parameters": {}, "max_output_tokens": 70000,
        "context_window": 220000 if role == "reviewer" else 500000})
        for role, model in frozen.models.items()}
    monkeypatch.setattr(test_native_review_agent, "config", lambda: frozen.model_copy(update={"models": models}))
    create = test_live_execution.live_workspace
    monkeypatch.setattr(test_live_execution, "live_workspace", lambda *args, **kwargs:
        create(*args, **{**kwargs, "memory_contract": "edara.research-memory/v1"}))
    # The reused setup Policy fixture emits JSON decisions, rather than memory
    # tool actions. This affects only preparation; the scientific worker below
    # uses the actual enabled memory tools, native graph and delivery gates.
    with monkeypatch.context() as preparation:
        preparation.setattr("edara.framework.storage.research_memory.enabled", lambda _: False)
        repo, task, calls, requests, _ = test_native_review_agent.native_review(tmp_path, monkeypatch,
            extra_count=extra_count)
    with repo.workspace.transaction() as db:
        package = repo._package(db, task)
        # Frozen fixture material is deliberately too large for full endpoint
        # output, while the complete next input and feasible output still fit.
        package = package.model_copy(update={"material_coverage": {
            **(package.material_coverage or {}), "fixture_required_context": "E" * 150000}})
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?", (dump(package), repo.run_id, task.task_id))
        settings = {**json.loads(repo._question(db, task.target_id)["data"]), "summary_trigger": trigger,
                    "summary_keep": 1 if trigger == 2 else 2}
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id=?", (dump(settings), repo.run_id, task.target_id))
    return repo, task, calls, requests


def response(body, actions=None, *, notes=None):
    if notes is not None:
        message = {"role": "assistant", "content": json.dumps({"kind": "working_summary", "notes": notes})}
    else:
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": call["id"], "type": "function",
            "function": {"name": call["name"], "arguments": json.dumps(call["args"])}} for call in actions]}
    value = {"model": body["model"], "choices": [{"finish_reason": "stop" if notes is not None else "tool_calls",
        "message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    return httpx.Response(200, stream=httpx.ByteStream(json.dumps(value).encode()))


def review_action(repo, task):
    return [{"id": "independent-verdict", "name": "ScienceDraft", "args": {"kind": "review",
        "text": "Retain the original condition and independent transfer limitation.", "reviews": [
            {"artifact_id": item["artifact_id"], "verdict": "insufficient", "reason": "Transfer remains unproved.",
             "span_ids": item["required_source_span_ids"]} for item in repo.artifacts(task)]}}]


def install_delivery_sender(monkeypatch, repo, task, *, extra_count=9):
    doc = repo.documents(task)[0]
    extras = doc.spans[-extra_count:]
    original_text = repo.blobs.get(doc.text)
    exact_bodies = {span.span_id: original_text[span.start:span.end] for span in extras}
    prior_note = {"kind": "original_working_note", "text": "Unresolved historical boundary. " * 400}
    history = save_history(repo, task, "message", prior_note)
    wires, summaries = [], []
    client = AsyncClient

    def handler(request):
        assert request.url.host == "models.example.org"
        repo.workspace.clock.advance()
        body = json.loads(request.content)
        if body["messages"][0]["content"].startswith("Summarize working history only"):
            summaries.append(body)
            return response(body, notes="The received original source results leave transfer unresolved; retain all new results.")
        wires.append(body)
        actual = [message for message in body["messages"] if message["role"] == "tool"]
        if len(wires) == 1:
            packet = next(json.loads(message["content"]) for message in body["messages"]
                if message["role"] == "user" and message["content"].startswith('{"artifacts"'))
            assert not {span.span_id for span in extras} & {item["ref"]["span_id"] for item in packet["mandatory_spans"]}
            actions = [{"id": f"new-source-{index}", "name": "read_span", "args": {"span_id": span.span_id}}
                       for index, span in enumerate(extras)]
        elif len(wires) == 2:
            received = {json.loads(item["content"])["ref"]["span_id"]: json.loads(item["content"])["text"]
                        for item in actual if item.get("name") == "read_span" or item["tool_call_id"].startswith("new-source-")}
            assert received == exact_bodies
            assert {span.span_id for span in extras} <= {read.span_id for read in repo.science_reads(task.task_id)}
            actions = [{"id": "reread-exact-history", "name": "read_working_history",
                        "args": {"reference_id": history["reference_id"]}}]
        else:
            assert len(wires) == 3
            reread = next(item for item in actual if item["tool_call_id"] == "reread-exact-history")
            assert json.loads(reread["content"])["content"] == prior_note
            assert prior_note["text"] in reread["content"]
            # Only after wire 2 delivered the original nine results may they
            # be replaced by exact history references in this later request.
            assert not any(item["tool_call_id"].startswith("new-source-") for item in actual)
            actions = review_action(repo, task)
        return response(body, actions)

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs:
        client(**{**kwargs, "transport": httpx.MockTransport(handler)}))
    return wires, summaries


@pytest.mark.parametrize("trigger", [12, 2])
def test_new_source_and_history_readback_reach_actual_worker_wire_before_summary_and_submit(tmp_path, monkeypatch, trigger):
    repo, task, calls, _ = native_fixture(tmp_path, monkeypatch, trigger=trigger)
    wires, summaries = install_delivery_sender(monkeypatch, repo, task)
    before = calls.ledger.summary()["spent_microusd"]
    result = worker(repo, task, calls)
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded" and len(wires) == 3 and summaries
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == len(wires) + len(summaries)
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    first = next(row for row in rows if row["operation_id"].endswith("/worker/0"))
    assert 0 < first["request"]["prepared_call"]["output_limit"] < 70000
    assert calls.ledger.summary()["spent_microusd"] == before + 140 * len(rows)
    reads, saved, budget = repo.science_reads(task.task_id), calls.rows(), calls.ledger.summary()
    assert worker(repo, task, AsyncCalls(repo)) == result and repo.submit(task, result) == receipt
    assert calls.rows() == saved and calls.ledger.summary() == budget and repo.science_reads(task.task_id) == reads
    assert len(wires) == 3


@pytest.mark.parametrize("boundary", ["worker_response", "summary_response", "summary_settlement"])
def test_first_delivery_and_summary_fault_recovery_do_not_repeat_send_reads_or_grants(tmp_path, monkeypatch, boundary):
    repo, task, calls, _ = native_fixture(tmp_path, monkeypatch)
    wires, summaries = install_delivery_sender(monkeypatch, repo, task)
    cut = []
    def crash(at, operation):
        selected = (boundary == "worker_response" and at == "after_response_saved" and operation == task.task_id + "/worker/1"
            or boundary == "summary_response" and at == "after_response_saved" and "/summary/" in operation
            or boundary == "summary_settlement" and at == "after_settlement" and "/summary/" in operation)
        if selected and not cut:
            cut.append(operation)
            raise RuntimeError("saved first-delivery boundary")
    calls.fault = crash
    before = calls.ledger.summary()["spent_microusd"]
    with pytest.raises(RuntimeError, match="first-delivery"):
        worker(repo, task, calls)
    assert len(cut) == 1
    original_reads = repo.science_reads(task.task_id)
    with repo.workspace.connection() as db:
        original_grants = dict(db.execute("SELECT key,value FROM metadata WHERE key LIKE ?",
            (f"working-history:{repo.run_id}:{task.task_id}:%",)))
    reopened = type(repo)(Workspace(repo.workspace.root, clock=repo.workspace.clock), repo.run_id)
    recovered = AsyncCalls(reopened)
    result = worker(reopened, reopened.task(task.task_id), recovered)
    receipt = reopened.submit(reopened.task(task.task_id), result)
    assert receipt.status == "recorded" and len(wires) == 3
    rows = [row for row in recovered.rows() if row["task_id"] == task.task_id]
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140 and row["reserved_microusd"] == 0 for row in rows)
    assert recovered.ledger.summary()["spent_microusd"] == before + 140 * len(rows)
    assert reopened.science_reads(task.task_id) == original_reads
    with reopened.workspace.connection() as db:
        final_grants = dict(db.execute("SELECT key,value FROM metadata WHERE key LIKE ?",
            (f"working-history:{repo.run_id}:{task.task_id}:%",)))
    assert all(final_grants.get(key) == value for key, value in original_grants.items())
    if boundary.startswith("summary"):
        assert final_grants == original_grants  # Already archived before this interrupted summary.
    else:
        assert len(final_grants) > len(original_grants)  # The later first summary legitimately adds references.
    grants = len(final_grants)
    saved = recovered.rows(), recovered.ledger.summary(), grants
    assert worker(reopened, reopened.task(task.task_id), AsyncCalls(reopened)) == result
    with reopened.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE ?", (f"working-history:{repo.run_id}:{task.task_id}:%",)).fetchone()[0] == grants
    assert (recovered.rows(), recovered.ledger.summary(), grants) == saved and len(wires) == 3


def test_no_received_worker_proof_does_not_archive_unseen_history(tmp_path, monkeypatch):
    from test_capacity_pressure_summary import setup, first_request, sender
    repo, task, calls, model, middleware, _ = setup(tmp_path, monkeypatch)
    sent = sender(monkeypatch)
    state = first_request(repo, task, model, source_bytes=400)
    # A summary response cannot substitute for the preceding worker proof.
    with repo.workspace.transaction() as db:
        db.execute("UPDATE operations SET kind='summary' WHERE operation_id=?", (model.operation_prefix + "/0",))
    middleware.trigger = ("messages", 2)
    original = calls.rows()
    assert asyncio.run(middleware.abefore_model(state, None)) is None
    assert calls.rows() == original and len(sent) == 1


def test_argument_error_batch_reaches_worker_before_correction_and_original_source_submission(tmp_path, monkeypatch):
    repo, task, calls, _ = native_fixture(tmp_path, monkeypatch, trigger=2)
    spans = repo.documents(task)[0].spans[-9:]
    wires, summaries, before = [], [], []
    client = AsyncClient
    def handler(request):
        assert request.url.host == "models.example.org"
        repo.workspace.clock.advance()
        body = json.loads(request.content)
        if body["messages"][0]["content"].startswith("Summarize working history only"):
            summaries.append(body)
            return response(body, notes="Retain the unexecuted batch feedback and use valid arguments.")
        wires.append(body)
        tools = [message for message in body["messages"] if message["role"] == "tool"]
        if len(wires) == 1:
            before.append(repo.science_reads(task.task_id))
            actions = [{"id": f"bad-{index}", "name": "read_span",
                "args": {} if index == 0 else {"span_id": span.span_id}} for index, span in enumerate(spans)]
        elif len(wires) == 2:
            errors = [json.loads(item["content"]) for item in tools if item["tool_call_id"].startswith("bad-")]
            assert len(errors) == 9 and all(item["error"] == "invalid_local_read_arguments" for item in errors)
            assert all(not item["batch_executed"] and not item["source_text_delivered"] for item in errors)
            assert repo.science_reads(task.task_id) == before[0]
            actions = [{"id": f"good-{index}", "name": "read_span", "args": {"span_id": span.span_id}}
                       for index, span in enumerate(spans)]
        else:
            assert len(wires) == 3
            actual = [json.loads(item["content"]) for item in tools if item["tool_call_id"].startswith("good-")]
            assert {item["ref"]["span_id"] for item in actual} == {span.span_id for span in spans}
            assert all(item["text"] for item in actual)
            actions = review_action(repo, task)
        return response(body, actions)
    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs:
        client(**{**kwargs, "transport": httpx.MockTransport(handler)}))
    result = worker(repo, task, calls)
    assert repo.submit(task, result).status == "recorded" and len(wires) == 3
    assert summaries
    saved = calls.rows(), calls.ledger.summary(), repo.science_reads(task.task_id)
    assert worker(repo, task, AsyncCalls(repo)) == result
    assert (calls.rows(), calls.ledger.summary(), repo.science_reads(task.task_id)) == saved
