"""Native protocol responses use the same durable resource authority as models."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace
from test_science_storage import authorize, setup_science


CHILD = r'''
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.async_calls import AsyncCalls
repo = Workspace(Path(sys.argv[2])).run(sys.argv[3])
task = repo.task(sys.argv[4])
operation, boundary, marker = sys.argv[5:8]
def fault(actual, identity):
    if actual == boundary:
        os._exit(79)
async def send():
    with open(marker, "a", encoding="utf-8") as stream:
        stream.write("sent\n")
    return {"payload": {"provider": "crossref", "query": "method M condition C", "raw": {"message": {"items": []}}}, "simulation_cost_microusd": 20}
calls = AsyncCalls(repo, fault=fault)
response = asyncio.run(calls.raw(operation, task, {"provider": "crossref", "query": "method M condition C"}, send, kind="search"))
repo.record_search(task, operation, ())
if boundary == "after_source_commit":
    os._exit(79)
raise RuntimeError("fault not reached")
'''


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_settlement", "after_source_commit"])
def test_raw_response_and_source_commit_survive_process_exit_without_resend(tmp_path, boundary):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    operation = task.task_id + "/search-response"
    marker = tmp_path / "provider-sends.txt"
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run([sys.executable, "-c", CHILD, str(source), str(repo.workspace.root), repo.run_id,
        task.task_id, operation, boundary, str(marker)], capture_output=True, text=True, timeout=60,
        env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"})
    assert result.returncode == 79, result.stdout + result.stderr
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    calls = AsyncCalls(reopened)

    async def never_send():
        raise AssertionError("A saved service response was sent twice")

    response = asyncio.run(calls.raw(operation, reopened.task(task.task_id),
        {"provider": "crossref", "query": "method M condition C"}, never_send, kind="search"))
    assert response["simulation_cost_microusd"] == 20
    original = reopened.record_search(task, operation, ())
    assert reopened.record_search(task, operation, ()) == original
    row = ResourceLedger(reopened).row(operation)
    assert row["send_count"] == 1 and row["cost_microusd"] == 20
    assert row["reserved_microusd"] == 0 and row["slot_active"] is False
    assert row["consumed_by"] == (original["search_id"],)
    assert marker.read_text().splitlines() == ["sent"]
    assert len(reopened.searches(task)) == 1


def test_unknown_protocol_request_retains_budget_and_slot_but_other_task_can_progress(tmp_path):
    repo = setup_science(tmp_path)
    a, b = authorize(repo, "acquire"), authorize(repo, "acquire")
    sends = []

    async def send():
        sends.append("a")
        return {"payload": {"provider": "crossref", "query": "method M condition C", "raw": {"message": {"items": []}}}, "simulation_cost_microusd": 20}

    def crash(boundary, operation):
        if boundary == "after_dispatch":
            raise RuntimeError("response not durable")

    request = {"provider": "crossref", "query": "method M condition C"}
    operation = a.task_id + "/unknown"
    with pytest.raises(RuntimeError, match="not durable"):
        asyncio.run(AsyncCalls(repo, fault=crash).raw(operation, a, request, send, kind="search"))
    reopened = AsyncCalls(Workspace(repo.workspace.root).run(repo.run_id))
    with pytest.raises(FrameworkError, match="no automatic resend"):
        asyncio.run(reopened.raw(operation, a, request, send, kind="search"))
    assert sends == ["a"]
    row = reopened.ledger.row(operation)
    assert row["phase"] == "outcome_unknown" and row["reserved_microusd"] == 60
    assert row["slot_active"] and row["cost_microusd"] is None
    asyncio.run(reopened.raw(b.task_id + "/other", b, request, send, kind="search"))
    assert sends == ["a", "a"]
    assert reopened.ledger.row(operation)["reserved_microusd"] == 60


def test_malformed_response_is_retained_and_billed_without_hidden_retry(tmp_path):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    calls = AsyncCalls(repo)
    sends = []

    async def send():
        sends.append(1)
        return {"unexpected_protocol_field": "saved bytes", "simulation_cost_microusd": 20}

    for _ in range(2):
        with pytest.raises(FrameworkError, match="lacks its raw payload"):
            asyncio.run(calls.raw(task.task_id + "/malformed", task, {}, send, kind="decisions"))
    row = calls.ledger.row(task.task_id + "/malformed")
    assert row["response"]["unexpected_protocol_field"] == "saved bytes"
    assert row["cost_microusd"] == 20 and row["send_count"] == 1
    assert sends == [1]


@pytest.mark.parametrize("kind", ["summary", "decisions"])
def test_auxiliary_model_calls_cannot_bypass_task_call_limit(tmp_path, kind):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    ledger = ResourceLedger(repo)
    for index in range(task.resources.max_model_calls):
        identity = task.task_id + f"/{kind}/{index}"
        ledger.prepare(identity, task, {"fixture": index}, kind=kind)
        assert ledger.claim(identity).status == "granted"
        ledger.receive(identity, {"payload": {"fixture": index}, "simulation_cost_microusd": 20}, 20)
    identity = task.task_id + "/one-too-many"
    ledger.prepare(identity, task, {"fixture": "extra"}, kind=kind)
    with pytest.raises(FrameworkError, match="allowance"):
        ledger.claim(identity)
    assert ledger.row(identity)["send_count"] == 0
