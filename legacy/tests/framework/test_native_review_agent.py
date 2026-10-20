"""GLM native review through create_agent and the recorded live boundary, offline."""
import asyncio
import json

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ParsedSpan
from edara.framework.literature.parser import FixtureParser
from edara.framework.profiles.literature import service
from edara.framework.providers import live
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
import test_live_execution
from test_live_provider import config
from test_science_storage import parsed
from test_single_action_agent import worker


def native_review(tmp_path, monkeypatch, invalid=None, *, extra_count=1, family="glm"):
    frozen = config()
    models = {**frozen.models, "reviewer": frozen.models["reviewer"].model_copy(update={
        "model_family": family, "tool_protocol": "native"})}
    monkeypatch.setattr(test_live_execution, "config", lambda: frozen.model_copy(update={"models": models}))
    pdf = b"%PDF-1.7\nExplicit offline native-review fixture.\n%%EOF"
    source = parsed()
    extra_text = "An additional source note preserves uncertainty about transfer."
    text, spans = source.text, list(source.spans)
    for index in range(extra_count):
        body = extra_text if index == 0 else f"Additional source note {index}: transfer remains unresolved."
        start = len(text) + 2
        text += "\n\n" + body
        spans.append(ParsedSpan(key=f"extra-{index}", page=4 + index, start=start,
            end=start + len(body), origin="fixture"))
    source = source.model_copy(update={"text": text, "spans": tuple(spans)})
    parser = FixtureParser({pdf: source})
    monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **kwargs: parser)
    repo, _, clock = test_live_execution.live_workspace(tmp_path, monkeypatch)
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "explicit-dummy-native-review-fixture")
    requests, review_wires = [], []
    state = {"kind": "acquire", "task": None}
    client = httpx.AsyncClient

    def call(name, args, identity):
        return {"id": identity, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    def handler(request):
        requests.append(request)
        clock.advance()
        if request.url.host == "export.arxiv.org":
            feed = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2601.00001v1</id>'
                '<title>Explicit source fixture</title><summary>A bounded mechanism report.</summary>'
                '<link title="pdf" href="https://arxiv.org/pdf/2601.00001v1" type="application/pdf"/>'
                '</entry></feed>')
            return httpx.Response(200, stream=httpx.ByteStream(feed.encode()))
        if request.url.host == "arxiv.org":
            return httpx.Response(200, stream=httpx.ByteStream(pdf), headers={"content-type": "application/pdf"})
        assert request.url.host == "models.example.org"
        body = json.loads(request.content)
        kind, task = state["kind"], state["task"]
        message = {"role": "assistant", "content": None, "reasoning_content": "retained-native-fixture-reasoning"}
        if not body.get("tools"):
            packet = next(json.loads(m["content"]) for m in body["messages"] if m["role"] == "user"
                          and m["content"].startswith('{"goal"'))
            offer = next(dict(item) for item in packet["legal_actions"] if item.get("work_kind") == kind
                         and (kind != "acquire" or "external_search" in item.get("acquisition_scope", {}).get("methods", ())))
            scope = offer.pop("acquisition_scope", None)
            if scope:
                offer["acquisition"] = {"gap_ids": scope["gap_ids"], "method": "external_search", "target_ids": [],
                    "expected_change": "Acquire the authorized fixture source for subsequent source-bound extraction and review."}
            offer["reason"] = "Inspect the bounded source independently."
            message["content"] = json.dumps(offer)
        elif kind == "acquire":
            draft = {"kind": "acquire", "text": "The authorized fulltext was acquired; its scientific gap still needs extraction and independent review."}
            intent = repo.package(task).acquisition_intent
            if intent:
                draft["gap_results"] = [{"gap_id": identity, "status": "unresolved", "span_ids": [],
                    "explanation": "Acquisition delivered the original document but did not establish the needed scientific fact."}
                    for identity in intent["request"]["gap_ids"]]
            message["tool_calls"] = [call("ScienceDraft", draft, "acquired")]
        elif kind == "extract":
            spans = repo.documents(task)[0].spans
            replies = [m for m in body["messages"] if m["role"] == "tool"]
            if len(replies) < 2:
                message["tool_calls"] = [call("read_span", {"span_id": spans[len(replies)].span_id}, f"author-read-{len(replies)}")]
            else:
                message["tool_calls"] = [call("ScienceDraft", {"kind": "extract", "text": "Separate mechanism and bounded report.",
                    "atoms": [{"key": "a", "mechanism": "Method M uses adaptive selection", "conditions": ["condition C"],
                        "effect": "changes the measured score", "span_ids": [spans[0].span_id]}],
                    "statements": [{"key": "s", "statement": "Measured effect under condition C", "conditions": ["condition C"],
                        "span_ids": [spans[1].span_id]}],
                    "relations": [{"key": "r", "atom_key": "a", "statement_key": "s", "relation": "supports",
                        "reason": "The claimed relationship needs independent source review."}]}, "extracted")]
        else:
            review_wires.append(body)
            assert body["tool_choice"] == "auto" and "parallel_tool_calls" not in body
            assert "response_format" not in body
            assert {t["function"]["name"] for t in body["tools"]} >= {"read_span", "ScienceDraft"}
            assert all("single_action_json/v1" not in m["content"] for m in body["messages"])
            extra = repo.documents(task)[0].spans[-1].span_id
            replies = [m for m in body["messages"] if m["role"] == "tool"]
            if not replies:
                assert extra not in {read.span_id for read in repo.science_reads(task.task_id)}
                action = call("read_span", {"span_id": extra}, "review-read")
                if invalid == "mixed_calls":
                    message["tool_calls"] = [action, call("locate", {}, "review-locate")]
                elif invalid == "illegal_arguments":
                    action["function"]["arguments"] = json.dumps({"span_id": extra, "unapproved_field": True})
                    message["tool_calls"] = [action]
                elif invalid == "simulated_result":
                    message["content"] = json.dumps({"tool": "read_span", "arguments": {"span_id": extra}}) + '\n``RESULT: {"text":"invented"}'
                else:
                    message["tool_calls"] = [action]
            else:
                rejected = [item for item in replies if json.loads(item["content"]).get("error") == "invalid_local_read_arguments"]
                if invalid == "illegal_arguments" and not any(item["tool_call_id"] == "review-read-corrected" for item in replies):
                    assert len(replies) == len(rejected) == 1
                    assert not json.loads(rejected[0]["content"])["batch_executed"]
                    assert extra not in {read.span_id for read in repo.science_reads(task.task_id)}
                    message["tool_calls"] = [call("read_span", {"span_id": extra}, "review-read-corrected")]
                    value = {"model": body["model"], "choices": [{"finish_reason": "tool_calls", "message": message}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
                    return httpx.Response(200, stream=httpx.ByteStream(json.dumps(value).encode()))
                read_id = "review-read-corrected" if invalid == "illegal_arguments" else "review-read"
                reading = next(item for item in replies if item["tool_call_id"] == read_id)
                assert len(replies) == (2 if invalid in {"mixed_calls", "illegal_arguments"} else 1)
                if invalid == "mixed_calls":
                    located = json.loads(next(item["content"] for item in replies if item["tool_call_id"] == "review-locate"))
                    assert located["spans"] and all("text" not in span for span in located["spans"])
                delivered = json.loads(reading["content"])
                assert delivered["ref"]["span_id"] == extra and delivered["text"] == extra_text
                assert extra in {read.span_id for read in repo.science_reads(task.task_id)}
                prior = next(m for m in body["messages"] if m.get("tool_calls"))
                assert prior["tool_calls"][0]["id"] == "review-read"
                assert prior["reasoning_content"] == "retained-native-fixture-reasoning"
                records = repo.artifacts(task)
                message["tool_calls"] = [call("ScienceDraft", {"kind": "review", "text": "Independent review retains a source limitation.",
                    "reviews": [{"artifact_id": record["artifact_id"], "verdict": "insufficient",
                        "reason": "The supplied evidence leaves transfer to other settings unresolved.",
                        "span_ids": record["required_source_span_ids"]} for record in records]}, "review-final")]
        value = {"model": body["model"], "choices": [{"finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
            "message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(value).encode()))

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client(**{**kwargs, "transport": httpx.MockTransport(handler)}))
    calls = AsyncCalls(repo)

    def dispatch(kind, ordinal):
        state["kind"] = kind
        async def choose():
            async def no_hook(*_): pass
            async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
                graph = control_graph(repo, calls, saver, no_hook)
                return await graph.ainvoke({"round_index": ordinal}, {"configurable": {"thread_id": f"{repo.run_id}/setup-policy/{ordinal}"}})
        decision = asyncio.run(choose())["decision"]
        state["task"] = repo.task(decision["task_ids"][0])
        return state["task"]

    acquire = dispatch("acquire", 0)
    async def acquire_source():
        literature = service(repo, calls)
        found = await literature.search(acquire, acquire.task_id + "/search", "arxiv", "3D language field modeling")
        await literature.acquire(acquire, acquire.task_id + "/fetch", found["search_id"], 0)
    asyncio.run(acquire_source())
    repo.submit(acquire, worker(repo, acquire, calls))
    author = dispatch("extract", 1)
    repo.submit(author, worker(repo, author, calls))
    reviewer = dispatch("review", 2)
    return repo, reviewer, calls, requests, review_wires


def test_glm_native_review_reads_real_tool_result_and_preserves_history_and_replay(tmp_path, monkeypatch):
    repo, task, calls, requests, wires = native_review(tmp_path, monkeypatch)
    before_sends = len(requests)
    before_cost = calls.ledger.summary()["spent_microusd"]
    result = worker(repo, task, calls)
    assert {item.verdict for item in result.draft.reviews} == {"insufficient"}
    assert result.read_set == repo.science_reads(task.task_id)
    assert repo.documents(task)[0].spans[-1].span_id in {read.span_id for read in result.read_set}
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded" and len(repo.inspect("review")) == 3
    assert any(gap["original_review_ids"] for gap in repo.inspect("gap"))
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == len(wires) == 2 and len(requests) == before_sends + 2
    assert all(row["raw_response"] and row["send_count"] == 1 and row["cost_microusd"] == 140 for row in rows)
    assert all(row["request"]["prepared_call"]["response_protocol"] == "native" for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == before_cost + 280
    with repo.workspace.connection() as db:
        assert [row[0] for row in db.execute("SELECT name FROM tools WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id))] == ["read_span"]
    stable, sends = calls.rows(), len(requests)
    assert worker(repo, task, AsyncCalls(repo)) == result and repo.submit(task, result) == receipt
    assert calls.rows() == stable and len(requests) == sends


@pytest.mark.parametrize("invalid", ["simulated_result"])
def test_invalid_native_review_preserves_raw_cost_without_tool_effect_or_replay_send(tmp_path, monkeypatch, invalid):
    repo, task, calls, requests, wires = native_review(tmp_path, monkeypatch, invalid=invalid)
    before = len(requests)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code in {"invalid_model_output", "format_repair_ineligible"}
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140 and row["send_count"] == 1
    assert len(requests) == before + 1 and len(wires) == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0] == 0
    assert repo.receipt(task.task_id) is None and not repo.inspect("review")
    extra = repo.documents(task)[0].spans[-1].span_id
    assert extra not in {read.span_id for read in repo.science_reads(task.task_id)}
    stable = calls.rows()
    with pytest.raises(FrameworkError) as replay:
        worker(repo, task, AsyncCalls(repo))
    assert replay.value.code == failure.value.code and calls.rows() == stable and len(requests) == before + 1


@pytest.mark.parametrize("invalid", ["mixed_calls", "illegal_arguments"])
def test_local_native_reads_preserve_scope_and_correct_only_argument_shape(tmp_path, monkeypatch, invalid):
    repo, task, calls, requests, wires = native_review(tmp_path, monkeypatch, invalid=invalid)
    before, spent = len(requests), calls.ledger.summary()["spent_microusd"]
    result = worker(repo, task, calls)
    assert {item.verdict for item in result.draft.reviews} == {"insufficient"}
    assert repo.documents(task)[0].spans[-1].span_id in {read.span_id for read in result.read_set}
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    count = 3 if invalid == "illegal_arguments" else 2
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == len(wires) == count and len(requests) == before + count
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 140
               and row["reserved_microusd"] == 0 and row["consumed_by"] == (receipt.commit_id,) for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == spent + count * 140
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tools WHERE task_id=?", (task.task_id,)).fetchone()[0] == (1 if invalid == "illegal_arguments" else 2)
    first = calls.ledger.row(task.task_id + "/worker/0")["response"]["data"]["tool_calls"]
    if invalid == "illegal_arguments":
        assert first[0]["args"]["unapproved_field"] is True
    else:
        assert [item["name"] for item in first] == ["read_span", "locate"]
    stable = calls.rows(), calls.ledger.summary(), len(requests)
    assert worker(repo, task, AsyncCalls(repo)) == result
    assert repo.submit(task, result) == receipt
    assert (calls.rows(), calls.ledger.summary(), len(requests)) == stable
