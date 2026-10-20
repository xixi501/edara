"""Recover only nonexistent keys in an already authorized local document."""
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.readonly_tools import missing_span_feedback, rejected_span_message
from test_native_review_agent import native_review
from test_readonly_batches import calls_for, tool_rows, tool_limit
from test_review_source_coverage import review_fixture
from test_single_action_agent import worker


@pytest.mark.parametrize("exhaust_calls", [False, True])
def test_invalid_local_span_batch_returns_errors_then_model_reselects(tmp_path, monkeypatch, exhaust_calls):
    client = httpx.AsyncClient
    repo, task, calls, requests, _ = native_review(tmp_path, monkeypatch, extra_count=2)
    task = tool_limit(repo, task, 2)
    if exhaust_calls:
        from edara.framework.storage.run_repository import dump
        task = task.model_copy(update={"resources": task.resources.model_copy(update={"max_model_calls": 1})})
        with repo.workspace.transaction() as db:
            db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    spans = repo.documents(task)[0].spans[-2:]
    bad = calls_for(spans, "bad")
    bad[-1]["args"]["span_id"] = repo.documents(task)[0].document_id + ":#/texts/not-present"
    good = calls_for(spans, "good")
    before = []
    wires = []
    def handler(request):
        requests.append(request); repo.workspace.clock.advance()
        body = json.loads(request.content); wires.append(body)
        if len(wires) == 1:
            before.append(repo.science_reads(task.task_id))  # MandatoryContext already delivered required sources.
            output = bad
        elif len(wires) == 2:
            errors = [json.loads(message["content"]) for message in body["messages"] if message["role"] == "tool"]
            assert len(errors) == 2 and all(item["batch_executed"] is False for item in errors)
            assert all(item["source_text_delivered"] is False for item in errors)
            assert errors[0]["invalid_spans"][0]["span_id"] == bad[-1]["args"]["span_id"]
            assert repo.science_reads(task.task_id) == before[0] and tool_rows(repo, task) == []
            output = good  # Model chooses its own new exact authorized identities.
        else:
            assert len(wires) == 3
            assert {span.span_id for span in spans} <= {read.span_id for read in repo.science_reads(task.task_id)}
            output = [{"id": "final", "name": "ScienceDraft", "args": {"kind": "review",
                "text": "The source does not establish transfer.", "reviews": [{"artifact_id": item["artifact_id"],
                "verdict": "insufficient", "reason": "Transfer is not established.", "span_ids": item["required_source_span_ids"]}
                for item in repo.artifacts(task)]}}]
        result = {"model":body["model"],"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":None,
            "tool_calls":[{"id":call["id"],"type":"function","function":{"name":call["name"],"arguments":json.dumps(call["args"])}} for call in output]}}],
            "usage":{"prompt_tokens":100,"completion_tokens":10,"total_tokens":110}}
        return httpx.Response(200,stream=httpx.ByteStream(json.dumps(result).encode()))
    monkeypatch.setattr(live.httpx,"AsyncClient",lambda **kwargs:client(**{**kwargs,"transport":httpx.MockTransport(handler)}))
    if exhaust_calls:
        with pytest.raises(FrameworkError) as failure:
            worker(repo, task, calls)
        assert failure.value.code == "resource_limit"
        assert len(wires) == 1 and tool_rows(repo, task) == []
        assert repo.science_reads(task.task_id) == before[0]
        return
    result = worker(repo, task, calls)
    assert {review.verdict for review in result.draft.reviews} == {"insufficient"}
    assert len(tool_rows(repo,task)) == 2
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == 3 and sum(row["cost_microusd"] for row in rows) == 420
    assert rows[0]["response"]["data"]["tool_calls"] == [dict(call, type="tool_call") for call in bad]
    assert worker(repo,task,AsyncCalls(repo)) == result
    assert len(wires) == 3 and calls.rows() == AsyncCalls(repo).rows()


@pytest.mark.parametrize("defect", ["foreign_after_missing", "mixed_tool", "duplicate_id", "bad_shape", "budget", "cancelled", "identity"])
def test_feedback_never_masks_other_rejections(tmp_path, defect):
    repo,task,doc = review_fixture(tmp_path)
    batch = calls_for(doc.spans[:2])
    batch[0]["args"]["span_id"] = doc.document_id + ":not-present"
    if defect == "foreign_after_missing": batch[1]["args"]["span_id"] = "foreign-doc:span"
    elif defect == "mixed_tool": batch[1]["name"] = "search"
    elif defect == "duplicate_id": batch[1]["id"] = batch[0]["id"]
    elif defect == "bad_shape": batch[1]["args"]["extra"] = "invalid"
    elif defect == "budget": task = tool_limit(repo,task,1)
    elif defect == "cancelled":
        with repo.workspace.transaction() as db:
            db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?",(repo.run_id,task.task_id))
    else:
        repo.record_tool_use(task,task.task_id+"/"+batch[1]["id"],"read_span",{"span_id":doc.spans[0].span_id})
    before = tool_rows(repo, task), repo.science_reads(task.task_id)
    response = AIMessage(content="",tool_calls=batch)
    if defect in {"budget","cancelled","identity"}:
        with pytest.raises(FrameworkError) as failure:
            missing_span_feedback(response,task,repo)
        assert failure.value.code == {"budget":"resource_limit","cancelled":"cancelled","identity":"identity_conflict"}[defect]
    else:
        assert missing_span_feedback(response,task,repo) is None
    assert (tool_rows(repo,task),repo.science_reads(task.task_id)) == before


def test_feedback_is_identical_per_call_and_cannot_become_a_successful_read(tmp_path):
    repo,task,doc = review_fixture(tmp_path)
    batch = calls_for(doc.spans[:2]); batch[-1]["args"]["span_id"] = doc.document_id+":not-present"
    response = AIMessage(content="",tool_calls=batch)
    results = [rejected_span_message(SimpleNamespace(state={"messages":[response]},tool_call=call),task,repo) for call in response.tool_calls]
    assert all(message.status == "error" for message in results)
    assert results[0].content == results[1].content
    assert {message.tool_call_id for message in results} == {call["id"] for call in batch}
    assert tool_rows(repo,task) == []
