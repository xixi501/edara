"""Atomic read admission, original ToolNode execution and unchanged call budgets."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import httpx
from langchain_core.messages import AIMessage
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime.science import validate_batch
from edara.framework.runtime.proposal import validate_batch as proposal_batch
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.run_repository import dump
from edara.framework.providers import live
from test_native_review_agent import native_review
from test_single_action_agent import worker
from test_review_source_coverage import review_fixture
from test_proposal_storage import pending_candidate
from test_science_storage import setup_science, authorize, add_document, parsed, finish, extract, review
from test_source_review_rework import choose, failed_review


def calls_for(spans, prefix="read"):
    return [{"id": f"{prefix}-{index}", "name": "read_span", "args": {"span_id": span.span_id}}
            for index, span in enumerate(spans)]


def tool_rows(repo, task):
    with repo.workspace.connection() as db:
        return [tuple(row) for row in db.execute("SELECT operation_id,name,args FROM tools WHERE run_id=? AND task_id=? ORDER BY operation_id",
            (repo.run_id, task.task_id))]


def tool_limit(repo, task, limit):
    # Freeze a smaller explicit fixture authorization before its first worker call.
    task = task.model_copy(update={"resources": task.resources.model_copy(update={"max_tool_calls": limit})})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    return task


def batch_worker(tmp_path, monkeypatch, *, invalid=None):
    client = httpx.AsyncClient
    repo, task, calls, requests, _ = native_review(tmp_path, monkeypatch, extra_count=10)
    task = tool_limit(repo, task, 9 if invalid == "over_budget" else 10)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, task.target_id)["data"])
        settings["summary_trigger"] = 100  # Inspect the complete native ToolMessage round trip.
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id=?", (dump(settings), repo.run_id, task.target_id))
    spans = repo.documents(task)[0].spans[-10:]
    proposals = calls_for(spans)
    if invalid == "scope": proposals[-1]["args"]["span_id"] = "foreign-run:span"
    wires = []

    def handler(request):
        assert request.url.host == "models.example.org"
        requests.append(request)
        repo.workspace.clock.advance()
        body = json.loads(request.content)
        wires.append(body)
        assert body["tool_choice"] == "auto" and "parallel_tool_calls" not in body
        assert "tools" in body and "response_format" not in body
        results = [message for message in body["messages"] if message["role"] == "tool"]
        if not results:
            output = proposals
        else:
            assert len(results) == 10
            assert {message["tool_call_id"] for message in results} == {call["id"] for call in proposals}
            actual = {read.span_id for read in repo.science_reads(task.task_id)}
            assert {span.span_id for span in spans} <= actual
            assert {json.loads(message["content"])["ref"]["span_id"] for message in results} == {span.span_id for span in spans}
            original = next(message for message in body["messages"] if message.get("tool_calls"))
            assert len(original["tool_calls"]) == 10 and original["reasoning_content"] == "native-batch-fixture"
            output = [{"id": "final-review", "name": "ScienceDraft", "args": {"kind": "review",
                "text": "Independent source review preserves its open limitation.",
                "reviews": [{"artifact_id": item["artifact_id"], "verdict": "insufficient",
                    "reason": "Transfer to other conditions is not established.", "span_ids": item["required_source_span_ids"]}
                    for item in repo.artifacts(task)]}}]
        value = {"model": body["model"], "choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "reasoning_content": "native-batch-fixture",
            "tool_calls": [{"id": call["id"], "type": "function", "function": {
                "name": call["name"], "arguments": json.dumps(call["args"])}} for call in output]}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(value).encode()))

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client(**{**kwargs, "transport": httpx.MockTransport(handler)}))
    return repo, task, calls, requests, wires, spans


@pytest.mark.parametrize("crash", [None, "after_admission", "after_read"])
def test_native_batch_reads_and_replay(tmp_path, monkeypatch, crash):
    repo, task, calls, requests, wires, spans = batch_worker(tmp_path, monkeypatch)
    sends = len(requests)
    extra = {span.span_id for span in spans}
    if crash == "after_admission":
        original, once = repo.record_readonly_batch, []
        def cut(assigned, proposed):
            original(assigned, proposed)
            if not once:
                once.append(True)
                raise RuntimeError("after atomic read admission")
        monkeypatch.setattr(repo, "record_readonly_batch", cut)
    elif crash == "after_read":
        original, once = repo.read_span, []
        def cut(assigned, identity):
            result = original(assigned, identity)
            if identity == spans[0].span_id and not once:
                once.append(True)
                raise RuntimeError("after actual source read")
            return result
        monkeypatch.setattr(repo, "read_span", cut)
    if crash:
        with pytest.raises(RuntimeError, match="after"):
            worker(repo, task, calls)
        assert len(tool_rows(repo, task)) == 10
        delivered = extra & {read.span_id for read in repo.science_reads(task.task_id)}
        assert bool(delivered) == (crash == "after_read")
        assert len(requests) == sends + 1  # Durable original response, no new model retry.
    result = worker(repo, task, AsyncCalls(repo))
    assert extra <= {read.span_id for read in result.read_set}
    assert result.read_set == repo.science_reads(task.task_id)
    assert {item.verdict for item in result.draft.reviews} == {"insufficient"}
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded" and len(tool_rows(repo, task)) == 10
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == len(wires) == 2 and len(requests) == sends + 2
    assert all(row["raw_response"] and row["send_count"] == 1 and row["cost_microusd"] == 140 for row in rows)
    before, readings = calls.rows(), repo.science_reads(task.task_id)
    assert worker(repo, task, AsyncCalls(repo)) == result and repo.submit(task, result) == receipt
    assert calls.rows() == before and repo.science_reads(task.task_id) == readings
    assert len(requests) == sends + 2 and len(tool_rows(repo, task)) == 10


@pytest.mark.parametrize("invalid,code", [("over_budget", "resource_limit"), ("scope", "scope_violation")])
def test_live_batch_rejection_retains_original_fee_and_zero_new_send_replay(tmp_path, monkeypatch, invalid, code):
    repo, task, calls, requests, _, spans = batch_worker(tmp_path, monkeypatch, invalid=invalid)
    sends = len(requests)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == code and not tool_rows(repo, task)
    assert not {span.span_id for span in spans} & {read.span_id for read in repo.science_reads(task.task_id)}
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140 and row["send_count"] == 1
    before = calls.rows()
    with pytest.raises(FrameworkError) as replay:
        worker(repo, task, AsyncCalls(repo))
    assert replay.value.code == code and calls.rows() == before and len(requests) == sends + 1
    assert not repo.inspect("review") and repo.receipt(task.task_id) is None


@pytest.mark.parametrize("invalid,code", [
    ("duplicate_id", "invalid_model_output"), ("blank_id", "invalid_model_output"),
    ("changed_old_id", "identity_conflict"), ("typed_arguments", "invalid_model_output"),
    ("foreign_span", "scope_violation"), ("changed_task", "unauthorized"),
    ("locate", "invalid_model_output"), ("rank_evidence", "invalid_model_output"),
    ("search", "invalid_model_output"), ("acquire", "invalid_model_output"),
    ("mixed_final", "invalid_model_output"), ("multiple_finals", "invalid_model_output"),
    ("single_action", "invalid_model_output"),
])
def test_invalid_batch_has_no_tool_effects(tmp_path, invalid, code):
    repo, task, document = review_fixture(tmp_path)
    proposals = calls_for(document.spans[:2])
    metadata = {}
    if invalid == "duplicate_id": proposals[-1]["id"] = proposals[0]["id"]
    elif invalid == "blank_id": proposals[-1]["id"] = " "
    elif invalid == "changed_old_id":
        repo.record_tool_use(task, task.task_id + "/" + proposals[-1]["id"], "read_span", {"span_id": document.spans[-1].span_id})
    elif invalid == "typed_arguments": proposals[-1]["args"]["document_id"] = document.document_id
    elif invalid == "foreign_span": proposals[-1]["args"]["span_id"] = "another-run:span"
    elif invalid == "changed_task": task = task.model_copy(update={"goal": "Unapproved replacement"})
    elif invalid in {"locate", "rank_evidence", "search", "acquire"}:
        proposals[-1].update(name=invalid, args={})
    elif invalid in {"mixed_final", "multiple_finals"}:
        proposals[-1].update(name="ScienceDraft", args={"kind": "review", "text": "Not a read"})
        if invalid == "multiple_finals": proposals[0].update(name="ScienceDraft", args=proposals[-1]["args"])
    else: metadata["response_protocol"] = "single_action_json/v1"
    before, readings = tool_rows(repo, task), repo.science_reads(task.task_id)
    response = AIMessage(content="", tool_calls=proposals, response_metadata=metadata)
    with pytest.raises(FrameworkError) as failure:
        validate_batch(response, task, repo)
    assert failure.value.code == code
    if invalid == "typed_arguments": assert failure.value.__cause__ is not None
    assert tool_rows(repo, task) == before and repo.science_reads(task.task_id) == readings


def test_atomic_quota_reservation_replay_and_concurrent_batches(tmp_path):
    repo, task, document = review_fixture(tmp_path)
    task = tool_limit(repo, task, 3)
    barrier = Barrier(2)
    def admit(prefix):
        response = AIMessage(content="", tool_calls=calls_for(document.spans[:2], prefix))
        barrier.wait()
        try:
            validate_batch(response, task, repo)
            return response
        except FrameworkError as error:
            assert error.code == "resource_limit"
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [response for response in pool.map(admit, ("one", "two")) if response is not None]
    assert len(winners) == 1 and len(tool_rows(repo, task)) == 2
    validate_batch(winners[0], task, repo)
    assert len(tool_rows(repo, task)) == 2 and repo.science_reads(task.task_id) == ()
    for call in winners[0].tool_calls:
        repo.record_tool_use(task, f"{task.task_id}/{call['id']}", call["name"], call["args"])
    assert len(tool_rows(repo, task)) == 2


def test_read_artifact_batch_obeys_the_actual_consumer_scope(tmp_path):
    repo, task, _, _ = pending_candidate(tmp_path)
    package = repo.package(task)
    allowed, context_only = package.artifact_ids[:2]
    with repo.workspace.transaction() as db:
        value = package.model_dump(mode="json")
        value["artifact_ids"] = [key for key in value["artifact_ids"] if key != context_only]
        value["context_artifact_ids"] = [context_only]
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?", (dump(value), repo.run_id, task.task_id))
    response = AIMessage(content="", tool_calls=[{"id": "first", "name": "read_artifact", "args": {"artifact_id": allowed}},
        {"id": "last", "name": "read_artifact", "args": {"artifact_id": context_only}}])
    before, readings = tool_rows(repo, task), repo.proposal_reads(task.task_id)
    with pytest.raises(FrameworkError) as failure: proposal_batch(response, task, repo)
    assert failure.value.code == "unauthorized"
    assert tool_rows(repo, task) == before and repo.proposal_reads(task.task_id) == readings
    with pytest.raises(FrameworkError): repo.read_artifact(task, context_only)
    response.tool_calls[-1]["args"] = {"artifact_id": allowed}
    proposal_batch(response, task, repo)
    assert len(tool_rows(repo, task)) == len(before) + 2 and repo.proposal_reads(task.task_id) == readings


def test_reserved_original_reads_reduce_source_review_rework_allowance(tmp_path):
    repo = setup_science(tmp_path)
    acquire = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquire, parse=parsed(uncertain=True))
    finish(repo, acquire)
    extract(repo)
    original, draft = review(repo)
    validate_batch(AIMessage(content="", tool_calls=calls_for(document.spans[:2])), original, repo)
    with pytest.raises(FrameworkError) as failure: finish(repo, original, draft)
    assert failure.value.code == "uncertain_source"
    repo.report_failure(original.task_id, failure.value.code, str(failure.value))
    child = choose(repo, "review")
    assert child.resources.max_tool_calls == original.resources.max_tool_calls - 2
    assert len(tool_rows(repo, original)) == 2 and not tool_rows(repo, child)


@pytest.mark.parametrize("cancelled,code", [("child", "cancelled"), ("original", "stale_dependency")])
def test_cancelled_or_stale_review_batch_has_no_effects(tmp_path, cancelled, code):
    repo, original, _, document = failed_review(tmp_path)
    child = choose(repo, "review")
    identity = child.task_id if cancelled == "child" else original.task_id
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (repo.run_id, identity))
    assert repo.task(child.task_id) == child  # Cancellation is not a serialized Task field.
    before, readings = tool_rows(repo, child), repo.science_reads(child.task_id)
    with pytest.raises(FrameworkError) as failure:
        validate_batch(AIMessage(content="", tool_calls=calls_for(document.spans[:2])), child, repo)
    assert failure.value.code == code
    assert tool_rows(repo, child) == before and repo.science_reads(child.task_id) == readings
