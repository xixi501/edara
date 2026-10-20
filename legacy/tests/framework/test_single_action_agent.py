"""Real create_agent + typed tools + live ledger, offline HTTP protocol fixtures."""
import asyncio
import json
from types import SimpleNamespace

import aiosqlite
import httpx
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers import live
from edara.framework.providers.single_action import PROTOCOL
from edara.framework.literature.parser import FixtureParser
from edara.framework.runtime.science import execute_science_worker
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
import test_live_execution
from test_live_policy_runtime import turn
from test_live_provider import config


def setup_agent(tmp_path, monkeypatch, *, invalid=None, source=False, summarize=False, repair=False, fetch_failure=False,
                bound_acquisition=False):
    frozen = config()
    if fetch_failure:
        # Exercise the real size-bound transport with a small explicit fixture
        # grant; the production 32 MiB grant is never modified.
        frozen = frozen.model_copy(update={"retrieval": frozen.retrieval.model_copy(update={"max_pdf_bytes": 32})})
        preview = test_live_execution.preview
        monkeypatch.setattr(test_live_execution, "preview", lambda *args, **kwargs: preview(
            *args, **kwargs, retrieval=frozen.retrieval))
    models = {role: profile.model_copy(update={"tool_protocol": PROTOCOL}) if role in {"evidence", "design", "reviewer"}
              else profile for role, profile in frozen.models.items()}
    monkeypatch.setattr(test_live_execution, "config", lambda: frozen.model_copy(update={"models": models}))
    # This transport fixture returns no PDF candidates. Do not require a local
    # parser installation, and fail if an unexpected acquisition reaches it.
    pdf = b"%PDF-1.7\nExplicit offline parsed-text fixture.\n%%EOF"
    parser = FixtureParser({pdf: "Reported mechanism.\n\nOnly the declared source condition is supported.\n\nOther conditions remain unknown."})
    monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **kwargs: parser if source else SimpleNamespace(
        parse=lambda _: pytest.fail("This empty-search fixture must not parse a document")))
    repo, _, clock = test_live_execution.live_workspace(tmp_path, monkeypatch)
    if summarize:
        with repo.workspace.transaction() as db:
            saved = json.loads(db.execute("SELECT data FROM questions WHERE run_id=?", (repo.run_id,)).fetchone()[0])
            saved.update(summary_trigger=4, summary_keep=2)
            db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(saved), repo.run_id))
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "explicit-dummy-fixture")
    requests = []
    client = httpx.AsyncClient

    def handler(request):
        requests.append(request)
        clock.advance()
        if request.url.host == "export.arxiv.org":
            feed = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2601.00001v1</id>'
                    '<title>Explicit source fixture</title><summary>A bounded mechanism report.</summary>'
                    '<link title="pdf" href="https://arxiv.org/pdf/2601.00001v1" type="application/pdf"/>'
                    '</entry></feed>') if source else '<feed xmlns="http://www.w3.org/2005/Atom"/>'
            return httpx.Response(200, stream=httpx.ByteStream(feed.encode()))
        if request.url.host == "arxiv.org":
            return httpx.Response(200, stream=httpx.ByteStream(pdf), headers={"content-type": "application/pdf"})
        assert request.url.host == "models.example.org"
        body = json.loads(request.content)
        try:
            first = json.loads(body["messages"][0]["content"])
        except ValueError:
            first = {}
        if body["messages"][0]["content"].startswith("Summarize working history only"):
            assert "tools" not in body and all("tool_calls" not in m and m["role"] != "tool" for m in body["messages"])
            assert [m["role"] for m in body["messages"]] == ["system", "user"]
            assert json.loads(body["messages"][1]["content"])["kind"] == "quoted_working_history"
            content = {"kind": "working_summary", "notes": "Continue from recorded tool results; preserve unresolved work."}
        elif first.get("protocol") != PROTOCOL:
            content = {"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": ["method"],
                       "reason": "The question needs source evidence."}
            if bound_acquisition:
                packet = next(json.loads(message["content"]) for message in body["messages"]
                    if message["role"] == "user" and json.loads(message["content"]).get("role") == "policy")
                offer = next(action for action in packet["legal_actions"] if action.get("work_kind") == "acquire")
                content["acquisition"] = {"gap_ids": offer["acquisition_scope"]["gap_ids"], "method": "external_search",
                    "target_ids": [], "expected_change": "Obtain source evidence for the assigned gap."}
        else:
            assert not {"tools", "tool_choice", "parallel_tool_calls"} & body.keys()
            results = []
            for message in body["messages"]:
                assert message["role"] != "tool" and "tool_calls" not in message
                try:
                    value = json.loads(message["content"])
                except ValueError:
                    continue
                if isinstance(value, dict) and value.get("type") == "tool_result":
                    results.append(value)
            if not results:
                content = invalid if invalid is not None else {"tool": "catalog", "arguments": {}}
            elif results[-1]["tool"] == "catalog":
                catalog = json.loads(results[-1]["content"])
                assert not catalog["documents"]
                if fetch_failure and catalog["searches"]:
                    content = {"tool": "ScienceDraft", "arguments": {"kind": "acquire", "conclusion": "unknown",
                        "text": "Fulltext is unavailable (response_size_limit); no document spans were found. The scientific question remains unresolved."}}
                else:
                    content = {"tool": "search", "arguments": {"provider": "arxiv", "query": "3D language field modeling"}}
            else:
                last = results[-1]
                data = json.loads(last["content"]) if isinstance(last["content"], str) and last["content"].startswith("{") else last["content"]
                if source and last["tool"] == "search":
                    assert data["candidates"]
                    content = {"tool": "acquire", "arguments": {"search_id": data["search_id"], "candidate_index": 0}}
                elif source and last["tool"] == "acquire":
                    if fetch_failure:
                        assert data["status"] == "fetch_failed" and data["detail"] == "response_size_limit"
                        content = {"tool": "locate", "arguments": {"query": ""}}
                    else:
                        assert data["status"] == "parsed"
                        assert data["span_count"] and "spans" not in data
                        content = {"tool": "locate", "arguments": {"query": ""}}
                elif source and last["tool"] == "locate":
                    assert last["status"] == "success"
                    if fetch_failure:
                        assert data["spans"] == [] and data["total"] == 0
                        content = {"tool": "catalog", "arguments": {}}
                    else:
                        content = {"tool": "read_span", "arguments": {"span_id": data["spans"][0]["span_id"]}}
                else:
                    correcting = body["messages"][-1]["content"].startswith("One explicit format correction")
                    assert correcting or last["tool"] == ("read_span" if source else "search")
                    content = {"tool": "ScienceDraft", "arguments": {
                        "kind": "ACQUIRE" if repair and not correcting else "acquire",
                        "text": "The source remains bounded; the evidence gap remains open." if source else
                            "The authorized search returned no candidates; the evidence gap remains open."}}
        value = {"model": body["model"], "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(content), "reasoning_content": "opaque-protocol-fixture"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(value).encode()))

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client(
        **{**kwargs, "transport": httpx.MockTransport(handler)}))
    turn(repo, AsyncCalls(repo))
    task = next(task for task in repo.tasks() if task.work_kind == "acquire")
    return repo, task, clock, requests


def worker(repo, task, calls):
    async def run():
        async with aiosqlite.connect(repo.root / "checkpoints.sqlite") as connection:
            saver = AsyncSqliteSaver(connection, serde=JsonPlusSerializer(
                allowed_msgpack_modules=[("edara.framework.domain.science", "ScienceDraft")]))
            return await execute_science_worker(task, repo, calls, saver)
    return asyncio.run(run())


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_settlement"])
def test_typed_tool_loop_uses_separate_responses_and_replays_original_raw_call(tmp_path, monkeypatch, boundary):
    repo, task, clock, requests = setup_agent(tmp_path, monkeypatch)
    calls = AsyncCalls(repo)
    if boundary:
        def crash(at, identity):
            if at == boundary and identity == task.task_id + "/worker/1":
                raise RuntimeError("exit after durable capture")
        calls.fault = crash
        with pytest.raises(RuntimeError, match="durable capture"):
            worker(repo, task, calls)
        captured = calls.ledger.row(task.task_id + "/worker/1")
        assert captured["raw_response"] and captured["send_count"] == 1
        # Catalog executed before the cut; search did not execute yet.
        with repo.workspace.connection() as db:
            assert [r[0] for r in db.execute("SELECT name FROM tools WHERE task_id=? ORDER BY rowid", (task.task_id,))] == ["catalog"]
        repo = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
        task = repo.task(task.task_id)
        calls = AsyncCalls(repo)
    result = worker(repo, task, calls)
    assert result.draft.kind == "acquire" and result.draft.conclusion == "unknown"
    assert "gap remains open" in result.draft.text
    rows = calls.rows()
    worker_calls = [row for row in rows if row["task_id"] == task.task_id and row["kind"] == "model"]
    assert len(worker_calls) == 3 and all(row["send_count"] == 1 for row in worker_calls)
    assert [row["response"]["data"]["tool_calls"][0]["name"] for row in worker_calls] == ["catalog", "search", "ScienceDraft"]
    assert all(row["raw_response"] and row["cost_microusd"] == 140 for row in worker_calls)
    assert all(len(row["response"]["data"]["tool_calls"]) == 1 for row in worker_calls)
    assert len(requests) == 5  # Policy + three worker sends + one arXiv GET.
    assert len(repo.searches(task)) == 1 and repo.searches(task)[0]["status"] == "empty"
    with repo.workspace.connection() as db:
        assert [r[0] for r in db.execute("SELECT name FROM tools WHERE task_id=? ORDER BY rowid", (task.task_id,))] == ["catalog", "search"]
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    before = calls.rows()
    assert worker(repo, task, calls) == result
    assert repo.submit(task, result) == receipt
    assert calls.rows() == before and len(requests) == 5
    assert calls.ledger.summary()["spent_microusd"] == 560


@pytest.mark.parametrize("invalid,code", [
    ([{"tool": "catalog", "arguments": {}}, {"tool": "search", "arguments": {}}], "single_action_protocol_error"),
    ({"tool": "search", "arguments": {"provider": "private-source", "query": "question"}}, "scope_violation"),
    ({"tool": "shell", "arguments": {}}, "unavailable_capability"),
])
def test_batch_and_capability_failures_preserve_raw_fee_without_tool_side_effects(tmp_path, monkeypatch, invalid, code):
    repo, task, _, requests = setup_agent(tmp_path, monkeypatch, invalid=invalid)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == code
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140 and row["send_count"] == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM tools WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
    assert len(requests) == 2  # Policy + rejected worker response; no search HTTP.
    with pytest.raises(FrameworkError) as replay:
        worker(repo, task, AsyncCalls(repo))
    assert replay.value.code == code and len(requests) == 2


def test_forced_summary_preserves_single_action_pairs_reads_fees_and_call_ordinals(tmp_path, monkeypatch):
    repo, task, _, requests = setup_agent(tmp_path, monkeypatch, source=True, summarize=True)
    reads_during_summary = []

    def audit(boundary, identity):
        if boundary == "after_response_saved" and "/summary/" in identity:
            reads_during_summary.append(tuple(repo.science_reads(task.task_id)))

    calls = AsyncCalls(repo, fault=audit)
    result = worker(repo, task, calls)
    rows = calls.rows()
    models = [row for row in rows if row["task_id"] == task.task_id and row["kind"] == "model"]
    summaries = [row for row in rows if row["kind"] == "summary"]
    assert [row["operation_id"] for row in models] == [task.task_id + f"/worker/{index}" for index in range(6)]
    assert [row["response"]["data"]["tool_calls"][0]["name"] for row in models] == ["catalog", "search", "acquire", "locate", "read_span", "ScienceDraft"]
    assert summaries and any(reads_during_summary)
    assert result.read_set and tuple(repo.science_reads(task.task_id)) == result.read_set
    assert all({read.span_id for read in reads} <= {read.span_id for read in result.read_set} for reads in reads_during_summary)
    for row in summaries:
        prepared = row["request"]["prepared_call"]
        assert prepared["response_protocol"] == "native" and "tools" not in prepared["body"]
        assert all(m["role"] != "tool" and "tool_calls" not in m for m in prepared["body"]["messages"])
        assert row["raw_response"] and row["send_count"] == 1 and row["cost_microusd"] == 140
    last_wire = models[-1]["request"]["prepared_call"]["body"]["messages"]
    assert any("working_memory" in message["content"] for message in last_wire)
    assert all(row["send_count"] == 1 for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == 140 * (1 + len(models) + len(summaries))
    receipt = repo.submit(task, result)
    before_reads, before_rows, before_http = repo.science_reads(task.task_id), calls.rows(), len(requests)
    assert worker(repo, task, calls) == result and repo.submit(task, result) == receipt
    assert calls.rows() == before_rows and len(requests) == before_http and repo.science_reads(task.task_id) == before_reads


@pytest.mark.parametrize("boundary", [None, "after_response_saved", "after_settlement"])
def test_single_action_draft_correction_keeps_original_protocol_and_consumes_both_responses(tmp_path, monkeypatch, boundary):
    repo, task, clock, requests = setup_agent(tmp_path, monkeypatch, repair=True)
    calls = AsyncCalls(repo)
    if boundary:
        def crash(at, identity):
            if at == boundary and identity.endswith("/format-repair"):
                raise RuntimeError("correction response saved")
        calls.fault = crash
        with pytest.raises(RuntimeError, match="correction response saved"):
            worker(repo, task, calls)
        repo = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
        task, calls = repo.task(task.task_id), AsyncCalls(repo)
    result = worker(repo, task, calls)
    original_id, repaired_id = task.task_id + "/worker/2", task.task_id + "/worker/2/format-repair"
    original, repaired = calls.ledger.row(original_id), calls.ledger.row(repaired_id)
    assert original["response"]["data"]["tool_calls"][0]["args"]["kind"] == "ACQUIRE"
    assert repaired["response"]["data"]["tool_calls"][0]["args"]["kind"] == "acquire"
    assert all(row["request"]["prepared_call"]["response_protocol"] == PROTOCOL for row in (original, repaired))
    assert all(row["raw_response"] and row["send_count"] == 1 and row["cost_microusd"] == 140 for row in (original, repaired))
    correction_wire = repaired["request"]["prepared_call"]["body"]
    assert "tools" not in correction_wire and all("tool_calls" not in message and message["role"] != "tool" for message in correction_wire["messages"])
    assert original["response"]["data"]["content"] in [message["content"] for message in correction_wire["messages"]]
    assert any("Validation failed before tool execution" in message["content"] for message in correction_wire["messages"])
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    with repo.workspace.connection() as db:
        consumed = {row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE run_id=?", (repo.run_id,))}
        assert {original_id, repaired_id} <= consumed
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 1
    before = calls.rows()
    assert worker(repo, task, calls) == result and repo.submit(task, result) == receipt
    assert calls.rows() == before and len(requests) == 6
    assert calls.ledger.summary()["spent_microusd"] == 700


@pytest.mark.parametrize("boundary", [None, "after_response_saved"])
def test_empty_locate_result_survives_summary_and_recovery_without_erasing_fetch_failure(tmp_path, monkeypatch, boundary):
    repo, task, clock, requests = setup_agent(tmp_path, monkeypatch, source=True, fetch_failure=True, summarize=True)
    calls = AsyncCalls(repo)
    if boundary:
        def crash(at, identity):
            # This request actually contains ToolMessage.content == [] and has
            # already received its response, before the next catalog executes.
            if at == boundary and identity == task.task_id + "/worker/4":
                raise RuntimeError("empty tool-result response saved")
        calls.fault = crash
        with pytest.raises(RuntimeError, match="empty tool-result response saved"):
            worker(repo, task, calls)
        repo = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
        task, calls = repo.task(task.task_id), AsyncCalls(repo)
    result = worker(repo, task, calls)
    rows = calls.rows()
    models = [row for row in rows if row["task_id"] == task.task_id and row["kind"] == "model"]
    summaries = [row for row in rows if row["kind"] == "summary"]
    assert [row["response"]["data"]["tool_calls"][0]["name"] for row in models] == ["catalog", "search", "acquire", "locate", "catalog", "ScienceDraft"]
    delivered_empty = {"model": False, "summary": False}
    retained_failure = False
    for row in [*models, *summaries]:
        for message in row["request"]["prepared_call"]["body"]["messages"]:
            assert message["role"] != "tool" and "tool_calls" not in message
            try:
                data = json.loads(message["content"])
            except ValueError:
                continue
            results = [data] if isinstance(data, dict) and data.get("type") == "tool_result" else []
            if isinstance(data, dict) and data.get("kind") == "quoted_working_history":
                results.extend({"tool": item["data"]["name"], "content": item["data"]["content"],
                                "status": item["data"]["status"]}
                               for item in data["messages"] if item["type"] == "tool")
            for data in results:
                if data["tool"] == "locate":
                    location_page = json.loads(data["content"]) if isinstance(data["content"], str) else data["content"]
                    assert location_page["spans"] == [] and location_page["total"] == 0 and data["status"] == "success"
                    delivered_empty[row["kind"]] = True
                if data["tool"] == "acquire":
                    failure = json.loads(data["content"])
                    assert failure["status"] == "fetch_failed" and failure["detail"] == "response_size_limit"
                    retained_failure = True
    assert all(delivered_empty.values()) and retained_failure
    fetch = next(row for row in rows if row["kind"] == "fetch")
    assert fetch["response"]["payload"]["error"] == "response_size_limit"
    assert result.draft.conclusion == "unknown" and "unresolved" in result.draft.text
    assert not result.read_set and not repo.documents(task)
    assert all(row["send_count"] == 1 for row in rows)
    assert len([request for request in requests if request.url.host == "export.arxiv.org"]) == 1
    assert len([request for request in requests if request.url.host == "arxiv.org"]) == 1
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    before_rows, before_count = calls.rows(), len(requests)
    assert worker(repo, task, calls) == result and repo.submit(task, result) == receipt
    assert calls.rows() == before_rows and len(requests) == before_count
