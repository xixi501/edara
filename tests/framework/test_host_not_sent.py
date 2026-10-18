"""Confirmed unsent calls require explicit resume across real process boundaries."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace


async def suspended_run(repo, mode):
    calls = AsyncCalls(repo)
    original_invoke, original_observe = calls.invoke, repo.observe
    b_started, release_b = asyncio.Event(), asyncio.Event()
    failed = []
    loop = asyncio.get_running_loop()

    def candidates():
        return [task for task in repo.tasks() if task.work_kind == "candidate"]

    async def invoke(operation, task, messages, tools, send, **options):
        async def controlled_send():
            pair = candidates()
            if task.work_kind == "candidate":
                assert len(pair) == 2
                if task.task_id == pair[1].task_id and not release_b.is_set():
                    b_started.set()
                    await release_b.wait()
                elif mode == "worker" and task.task_id == pair[0].task_id and not failed:
                    await b_started.wait()
                    failed.append(operation)
                    raise FrameworkError("not_sent", "Confirmed fixture connection failure before HTTP")
            elif mode == "policy" and task.role == "policy" and pair and not failed:
                assessed_a = any(item.work_kind == "check_candidate" and item.subject_id == pair[0].subject_id
                                 and repo.receipt(item.task_id) for item in repo.tasks())
                if assessed_a:
                    assert b_started.is_set() and repo.receipt(pair[1].task_id) is None
                    # The old prepared observation permits wait. B's later
                    # completion makes that choice stale, without changing it.
                    payload = next(json.loads(message.content) for message in messages
                                   if isinstance(message.content, str) and '"legal_actions"' in message.content)
                    # A completed first assessment may still require its
                    # independent challenge. Inject only once A has no legal
                    # dispatch left and the saved decision really is wait.
                    if not any(action["action"] == "dispatch" for action in payload["legal_actions"]):
                        assert any(action["action"] == "wait" for action in payload["legal_actions"])
                        failed.append(operation)
                        raise FrameworkError("not_sent", "Confirmed fixture connection failure before HTTP")
            return await send()
        return await original_invoke(operation, task, messages, tools, controlled_send, **options)

    def observe():
        observation = original_observe()
        # Host observation occurs after it handles the failed future/control
        # node. Then B finishes and clears ordinary resource waits/epochs.
        if failed and calls.ledger.row(failed[0])["phase"] == "not_sent":
            loop.call_soon_threadsafe(release_b.set)
        return observation

    calls.invoke, repo.observe = invoke, observe
    output = await asyncio.wait_for(run(repo, calls), timeout=90)
    assert len(failed) == 1
    row = calls.ledger.row(failed[0])
    assert row["phase"] == "not_sent" and row["send_count"] == 1
    assert row["reserved_microusd"] == 0 and not row["slot_active"] and row["cost_microusd"] is None
    assert not output["observation"]["stopped"] and not output["observation"]["blocked_task_ids"]
    assert output["resource_waits"][row["task_id"]]["code"] == "not_sent"
    assert output["resource_waits"][row["task_id"]]["resume_required"]
    a, b = candidates()
    assert repo.receipt(b.task_id).status == "recorded"
    if mode == "worker":
        assert repo.receipt(a.task_id) is None
        assert a.task_id in output["observation"]["pending_task_ids"]
    else:
        policy_calls = [item for item in calls.rows() if item["task_id"] == repo.root_task().task_id]
        assert policy_calls[-1]["operation_id"] == failed[0]
        assert any(event["task_id"] == b.task_id for event in output["observation"]["events"])
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    return {"operation_id": failed[0], "task_id": row["task_id"], "b_task_id": b.task_id}


CHILD = r'''
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.storage.workspace import Workspace
from test_host_not_sent import suspended_run
repo = Workspace(sys.argv[2]).run(sys.argv[3])
result = asyncio.run(suspended_run(repo, sys.argv[4]))
print(json.dumps(result), flush=True)
os._exit(87)
'''


@pytest.mark.parametrize("mode", ["worker", "policy"])
def test_not_sent_stays_suspended_when_sibling_completes_and_resumes_exact_request(tmp_path, mode):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 100000)
    workspace.configure_account("fake")
    repo = workspace.create_run("proposal_supported", "campaign")
    source = Path(__file__).resolve().parents[2] / "src"
    child = subprocess.run([sys.executable, "-c", CHILD, str(source), str(workspace.root), repo.run_id, mode],
        capture_output=True, text=True, timeout=110,
        env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"})
    assert child.returncode == 87, child.stdout + child.stderr
    suspended = json.loads(child.stdout.strip().splitlines()[-1])
    reopened = Workspace(workspace.root).run(repo.run_id)
    calls = AsyncCalls(reopened)
    before = {row["operation_id"]: row for row in calls.rows()}
    original = before[suspended["operation_id"]]
    b_receipt = reopened.receipt(suspended["b_task_id"])
    with pytest.raises(FrameworkError) as accidental_restart:
        asyncio.run(run(reopened, calls))
    assert accidental_restart.value.code == "existing_checkpoint"
    assert {row["operation_id"]: row for row in calls.rows()} == before

    output = asyncio.run(run(reopened, calls, resume=True))
    after = {row["operation_id"]: row for row in calls.rows()}
    continued = after[suspended["operation_id"]]
    assert continued["operation_id"] == original["operation_id"]
    assert continued["task_id"] == original["task_id"] and continued["request"] == original["request"]
    assert continued["send_count"] == 2 and continued["cost_microusd"] == 20
    assert [attempt["phase"] for attempt in continued["attempts"]] == ["not_sent", "received"]
    assert reopened.receipt(suspended["b_task_id"]) == b_receipt
    for identity, row in before.items():
        if identity != suspended["operation_id"]:
            assert after[identity]["request"] == row["request"]
            assert after[identity]["send_count"] == row["send_count"] == 1
            assert after[identity]["cost_microusd"] == row["cost_microusd"]
    assert output["observation"]["stopped"] and not output["observation"]["blocked_task_ids"]
    if mode == "policy":
        owner, = continued["consumed_by"]
        decision = next(item for item in output["decisions"] if item["decision_id"] == owner)
        assert decision["draft"]["action"] == "wait" and decision["admission_status"] == "stale"
        old_payload = next(json.loads(message["data"]["content"]) for message in original["request"]["messages"]
                           if message["type"] == "human")
        assert decision["observation"] == old_payload["observation"]
    assert not reopened.inspect("revision")
    with reopened.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    terminal = calls.rows()
    asyncio.run(run(reopened, calls, resume=True))
    assert calls.rows() == terminal
