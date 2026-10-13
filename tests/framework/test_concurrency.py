"""Independent graph threads publish partial results and survive real process exit."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.domain.workspace import AccountLimits
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import RunRepository, Workspace


def create_run(tmp_path, profile="concurrent_evidence"):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 100000)
    workspace.configure_account("fake", AccountLimits())
    return workspace.create_run(profile, "campaign")


def policy_observations(calls, task_id):
    observations = []
    for row in calls.rows():
        if row["task_id"] != task_id:
            continue
        for message in row["request"]["messages"]:
            if message["type"] == "human":
                content = json.loads(message["data"]["content"])
                if content.get("role") == "policy":
                    observations.append(content["observation"])
    return observations


def test_policy_processes_first_completion_while_second_worker_is_inflight(tmp_path):
    repo = create_run(tmp_path)
    calls = AsyncCalls(repo)

    async def exercise():
        b_started = asyncio.Event()
        release_b = asyncio.Event()
        witnessed = []

        async def hooks(boundary, task_id):
            if task_id == repo.root_task().task_id:
                if boundary == "after_policy_decision":
                    workers = [task for task in repo.tasks() if task.role == "evidence"]
                    a = next((task for task in workers if task.target_id == "a"), None)
                    b = next((task for task in workers if task.target_id == "b"), None)
                    if a and b and repo.receipt(a.task_id) and not release_b.is_set():
                        assert b_started.is_set()
                        assert repo.receipt(b.task_id) is None
                        observation = policy_observations(calls, task_id)[-1]
                        assert b.task_id in observation["pending_task_ids"]
                        assert any(event["task_id"] == a.task_id for event in observation["events"])
                        witnessed.append((a.task_id, b.task_id))
                        release_b.set()
                return
            task = repo.task(task_id)
            if boundary == "before_worker" and task.role == "evidence":
                if task.target_id == "b":
                    b_started.set()
                    await release_b.wait()
                else:
                    await b_started.wait()

        await asyncio.wait_for(run(repo, calls, hooks=hooks), timeout=30)
        assert witnessed, "Policy waited for both workers instead of processing A"

    asyncio.run(exercise())
    evidence = [task for task in repo.tasks() if task.role == "evidence"]
    assert len(evidence) == 2
    assert all(repo.receipt(task.task_id).status == "recorded" for task in evidence)
    assert all(row["send_count"] == 1 for row in calls.rows())
    summary = ResourceLedger(repo).summary()
    assert summary["spent_microusd"] > 0
    assert summary["actual_paid_cost_microusd"] == 0
    assert summary["held_microusd"] == 0


@pytest.mark.parametrize("profile", (
    "supplement_supported", "supported", "contradicted",
    "supplement_contradicted", "no_progress", "concurrent_contradiction",
))
def test_v2_profiles_terminate_and_terminal_resume_adds_no_calls(tmp_path, profile):
    repo = create_run(tmp_path, profile)
    calls = AsyncCalls(repo)
    asyncio.run(run(repo, calls))
    assert repo.observe().stopped
    before = calls.rows()
    assert before
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before
    assert all(row["send_count"] == 1 for row in before)
    assert ResourceLedger(repo).summary()["actual_paid_cost_microusd"] == 0
    assert all(repo.receipt(task.task_id).review_status == "not_reviewed"
               for task in repo.tasks() if repo.receipt(task.task_id))


_CRASH_PROCESS = r'''
import asyncio, os, socket, sys
sys.path.insert(0, sys.argv[1])
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
def offline(*args, **kwargs):
    raise AssertionError("child attempted network access")
socket.socket.connect = offline
socket.socket.connect_ex = offline
socket.create_connection = offline
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace, RunRepository
repo = RunRepository(Workspace(sys.argv[2]), sys.argv[3])
boundary = sys.argv[4]
async def hooks(actual, task_id):
    task = repo.task(task_id)
    if task.role == "evidence" and task.target_id == "b" and actual == "before_worker":
        await asyncio.Event().wait()
    if task.role == "evidence" and task.target_id == "a" and actual == boundary:
        os._exit(77)
def fault(actual, operation_id):
    if actual == boundary:
        row = next(row for row in calls.rows() if row["operation_id"] == operation_id)
        task = repo.task(row["task_id"])
        if task.role == "evidence" and task.target_id == "a":
            os._exit(77)
calls = AsyncCalls(repo, fault=fault)
asyncio.run(asyncio.wait_for(run(repo, calls, hooks=hooks), timeout=30))
raise RuntimeError("fault boundary was not reached")
'''


@pytest.mark.parametrize("boundary", (
    "after_response_saved", "after_settlement", "after_worker_result", "after_science_commit",
))
def test_real_exit_reuses_completed_a_and_resumes_independent_b(tmp_path, boundary):
    repo = create_run(tmp_path)
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run([sys.executable, "-c", _CRASH_PROCESS, str(source),
        str(repo.workspace.root), repo.run_id, boundary], capture_output=True, text=True,
        timeout=45, env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"})
    assert result.returncode == 77, result.stdout + result.stderr
    before = ResourceLedger(repo).rows()
    a = next(task for task in repo.tasks() if task.role == "evidence" and task.target_id == "a")
    b = next(task for task in repo.tasks() if task.role == "evidence" and task.target_id == "b")
    original_receipt = repo.receipt(a.task_id)
    assert not repo.receipt(b.task_id)
    if boundary == "after_science_commit":
        assert original_receipt is not None
    assert any(row["task_id"] == a.task_id and row["response"] for row in before)
    assert not any(row["task_id"] == b.task_id for row in before)

    reopened = RunRepository(Workspace(repo.workspace.root), repo.run_id)
    calls = AsyncCalls(reopened)
    asyncio.run(run(reopened, calls, resume=True))
    after = {row["operation_id"]: row for row in calls.rows()}
    for row in before:
        assert after[row["operation_id"]]["request"] == row["request"]
        assert after[row["operation_id"]]["response"] == row["response"]
        assert after[row["operation_id"]]["send_count"] == row["send_count"] == 1
    assert reopened.receipt(a.task_id).status == "recorded"
    assert reopened.receipt(b.task_id).status == "recorded"
    if original_receipt:
        assert reopened.receipt(a.task_id) == original_receipt
    assert reopened.observe().stopped
    assert ResourceLedger(reopened).summary()["held_microusd"] == 0


def test_sent_without_response_is_not_retried_and_sibling_continues(tmp_path):
    repo = create_run(tmp_path)
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run([sys.executable, "-c", _CRASH_PROCESS, str(source),
        str(repo.workspace.root), repo.run_id, "after_dispatch"],
        capture_output=True, text=True, timeout=45)
    assert result.returncode == 77, result.stdout + result.stderr
    before = ResourceLedger(repo).rows()
    unknown = next(row for row in before if row["response"] is None and row["send_count"] == 1)
    a = repo.task(unknown["task_id"])
    b = next(task for task in repo.tasks() if task.role == "evidence" and task.target_id == "b")
    reopened = RunRepository(Workspace(repo.workspace.root), repo.run_id)
    calls = AsyncCalls(reopened)
    asyncio.run(run(reopened, calls, resume=True))
    after = next(row for row in calls.rows() if row["operation_id"] == unknown["operation_id"])
    assert after["response"] is None
    assert after["send_count"] == 1
    assert reopened.receipt(a.task_id) is None
    assert reopened.receipt(b.task_id).status == "recorded"
    assert a.task_id in reopened.observe().blocked_task_ids
    assert ResourceLedger(reopened).summary()["held_microusd"] >= unknown["reserved_microusd"]
    repeated = calls.rows()
    asyncio.run(run(reopened, calls, resume=True))
    assert calls.rows() == repeated


def test_pause_prevents_new_calls_until_explicit_resume(tmp_path):
    repo = create_run(tmp_path)
    repo.pause()
    calls = AsyncCalls(repo)
    asyncio.run(run(repo, calls))
    assert calls.rows() == []
    assert repo.observe().paused
    repo.pause(False)
    asyncio.run(run(repo, calls, resume=True))
    assert repo.observe().stopped
    assert calls.rows()


def test_only_one_control_process_can_own_a_run(tmp_path):
    repo = create_run(tmp_path)
    source = Path(__file__).resolve().parents[2] / "src"
    competitor = r'''
import asyncio, os, socket, sys
sys.path.insert(0, sys.argv[1])
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
def offline(*args, **kwargs):
    raise AssertionError("child attempted network access")
socket.socket.connect = offline
socket.socket.connect_ex = offline
socket.create_connection = offline
from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace, RunRepository
repo = RunRepository(Workspace(sys.argv[2]), sys.argv[3])
try:
    asyncio.run(run(repo, AsyncCalls(repo), resume=True))
except FrameworkError as error:
    print(error.code)
    raise SystemExit(0 if error.code == "run_owned" else 2)
raise RuntimeError("a second process acquired this run")
'''

    async def exercise():
        owned = asyncio.Event()
        release = asyncio.Event()

        async def hooks(boundary, task_id):
            if boundary == "before_worker":
                owned.set()
                await release.wait()

        first = asyncio.create_task(run(repo, AsyncCalls(repo), hooks=hooks))
        await asyncio.wait_for(owned.wait(), 15)
        try:
            result = await asyncio.to_thread(subprocess.run,
                [sys.executable, "-c", competitor, str(source), str(repo.workspace.root), repo.run_id],
                capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stdout + result.stderr
            assert result.stdout.strip() == "run_owned"
        finally:
            release.set()
            await asyncio.wait_for(first, 30)

    asyncio.run(exercise())
