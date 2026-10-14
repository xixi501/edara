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
from edara.framework.runtime.science import execute_science_worker
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
import test_live_execution
from test_live_policy_runtime import turn
from test_live_provider import config


def setup_agent(tmp_path, monkeypatch, *, invalid=None):
    frozen = config()
    models = {role: profile.model_copy(update={"tool_protocol": PROTOCOL}) if role in {"evidence", "design", "reviewer"}
              else profile for role, profile in frozen.models.items()}
    monkeypatch.setattr(test_live_execution, "config", lambda: frozen.model_copy(update={"models": models}))
    # This transport fixture returns no PDF candidates. Do not require a local
    # parser installation, and fail if an unexpected acquisition reaches it.
    monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **kwargs: SimpleNamespace(
        parse=lambda _: pytest.fail("This empty-search fixture must not parse a document")))
    repo, _, clock = test_live_execution.live_workspace(tmp_path, monkeypatch)
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "explicit-dummy-fixture")
    requests = []
    client = httpx.AsyncClient

    def handler(request):
        requests.append(request)
        clock.advance()
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, stream=httpx.ByteStream(b'<feed xmlns="http://www.w3.org/2005/Atom"/>'))
        assert request.url.host == "models.example.org"
        body = json.loads(request.content)
        try:
            first = json.loads(body["messages"][0]["content"])
        except ValueError:
            first = {}
        if first.get("protocol") != PROTOCOL:
            content = {"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": ["method"],
                       "reason": "The question needs source evidence."}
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
                assert not json.loads(results[-1]["content"])["documents"]
                content = {"tool": "search", "arguments": {"provider": "arxiv", "query": "3D language field modeling"}}
            else:
                assert results[-1]["tool"] == "search" and not json.loads(results[-1]["content"])["candidates"]
                content = {"tool": "ScienceDraft", "arguments": {"kind": "acquire",
                    "text": "The authorized search returned no candidates; the evidence gap remains open."}}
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
