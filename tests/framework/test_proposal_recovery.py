"""Real process exits and event barriers at proposal persistence boundaries."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace


def setup_run(tmp_path, name="proposal_supported"):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("proposal", 100000)
    workspace.configure_account("fake")
    return workspace.create_run(name, "proposal")


CRASH_PROCESS = r'''
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
repo = Workspace(sys.argv[2]).run(sys.argv[3])
boundary, kind = sys.argv[4:6]
first_candidate = []
async def exercise():
    hold_second = asyncio.Event()
    async def hook(actual, task_id):
        task = repo.task(task_id)
        if kind == "candidate" and actual == "before_worker" and task.work_kind == "candidate":
            if not first_candidate:
                first_candidate.append(task_id)
            elif task_id != first_candidate[0]:
                await hold_second.wait()
        if actual != boundary:
            return
        if kind == "select":
            decisions = repo.snapshot()["decisions"]
            if decisions and decisions[-1]["draft"]["action"] == "select":
                os._exit(83)
        elif task.work_kind == kind:
            os._exit(83)
    def fault(actual, operation_id):
        if actual == boundary:
            row = next(r for r in calls.rows() if r["operation_id"] == operation_id)
            if repo.task(row["task_id"]).work_kind == kind:
                os._exit(83)
    calls = AsyncCalls(repo, fault=fault)
    await run(repo, calls, hooks=hook)
asyncio.run(exercise())
raise RuntimeError("Requested crash boundary was not reached")
'''


def crash(repo, boundary, kind):
    source = Path(__file__).resolve().parents[2] / "src"
    child = subprocess.run([sys.executable, "-c", CRASH_PROCESS, str(source),
        str(repo.workspace.root), repo.run_id, boundary, kind], capture_output=True, text=True,
        timeout=150, env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"})
    assert child.returncode == 83, child.stdout + child.stderr


@pytest.mark.parametrize("boundary,kind,profile", (
    ("after_response_saved", "candidate", "proposal_supported"),
    ("after_worker_result", "compare_candidates", "proposal_supported"),
    ("after_science_commit", "compare_candidates", "proposal_supported"),
    ("after_policy_decision", "select", "proposal_supported"),
    ("after_science_commit", "revise_candidate", "proposal_candidate_revision"),
    ("after_science_commit", "revise_proposal", "proposal_linked_repair"),
))
def test_exit_and_reopen_preserves_calls_comparison_selection_and_versions(tmp_path, boundary, kind, profile):
    repo = setup_run(tmp_path, profile)
    crash(repo, boundary, kind)
    calls = AsyncCalls(repo)
    before_calls = calls.rows()
    before_versions = repo.inspect("proposal")
    before_receipts = {t.task_id: repo.receipt(t.task_id) for t in repo.tasks() if repo.receipt(t.task_id)}
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    output = asyncio.run(run(reopened, AsyncCalls(reopened), resume=True))
    assert output["observation"]["stopped"]
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert output["observation"]["research"][0]["proposal"]["manifest"]["status"] == "accepted"
    after_calls = {row["operation_id"]: row for row in calls.rows()}
    for original in before_calls:
        after = after_calls[original["operation_id"]]
        assert after["request"] == original["request"]
        assert after["response"] == original["response"]
        assert after["send_count"] == original["send_count"] == 1
        if original["cost_microusd"] is not None:
            assert after["cost_microusd"] == original["cost_microusd"]
    versions = {row["artifact_id"]: row for row in reopened.inspect("proposal")}
    for original in before_versions:
        actual = versions[original["artifact_id"]]
        for field in ("content_hash", "version", "family_id", "data", "task_id"):
            assert actual[field] == original[field]
    assert all(reopened.receipt(task_id) == receipt for task_id, receipt in before_receipts.items())
    assert len(reopened.inspect("selection")) == 1
    assert len(reopened.inspect("revision")) == (1 if kind.startswith("revise_") else 0)
    summary = ResourceLedger(reopened).summary()
    assert summary["spent_microusd"] == sum(row["cost_microusd"] for row in after_calls.values())
    assert summary["held_microusd"] == summary["actual_paid_cost_microusd"] == 0
    frozen = reopened.snapshot()
    asyncio.run(run(reopened, AsyncCalls(reopened), resume=True))
    assert reopened.snapshot() == frozen


def test_unknown_candidate_send_is_not_repeated_and_other_branch_advances(tmp_path):
    repo = setup_run(tmp_path)
    crash(repo, "after_dispatch", "candidate")
    calls = AsyncCalls(repo)
    unknown = next(row for row in calls.rows() if row["phase"] == "dispatching")
    asyncio.run(run(repo, calls, resume=True))
    after = ResourceLedger(repo).row(unknown["operation_id"])
    assert after["phase"] == "outcome_unknown"
    assert after["send_count"] == 1 and after["response"] is None
    assert after["reserved_microusd"] == unknown["reserved_microusd"] > 0
    assert after["slot_active"]
    assert unknown["task_id"] in repo.observe().blocked_task_ids
    candidates = repo.inspect("candidate")
    assert len(candidates) == 1 and candidates[0]["task_id"] != unknown["task_id"]
    assert any(t.work_kind == "check_candidate" and repo.receipt(t.task_id) for t in repo.tasks())
    assert not repo.inspect("selection")
    assert not [a for a in repo.inspect("proposal") if a["kind"] == "manifest"]


def test_first_candidate_is_checked_while_second_is_still_in_flight(tmp_path):
    repo = setup_run(tmp_path)
    calls = AsyncCalls(repo)
    observed = []
    reviewer_sent = []

    async def exercise():
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        allow_second = asyncio.Event()
        candidate_ids = []

        async def fault(boundary, operation_id):
            if boundary != "after_dispatch":
                return
            task_id = ResourceLedger(repo).row(operation_id)["task_id"]
            task = repo.task(task_id)
            if task.work_kind == "check_candidate" and observed and not allow_second.is_set():
                second = [r for r in calls.rows() if r["task_id"] == candidate_ids[1]]
                assert second[0]["phase"] == "dispatching" and second[0]["slot_active"]
                reviewer_sent.append(task_id)
                allow_second.set()
                return
            if task.work_kind != "candidate" or task_id in candidate_ids:
                return
            candidate_ids.append(task_id)
            if len(candidate_ids) == 1:
                first_started.set()
                await second_started.wait()
            else:
                second_started.set()
                await allow_second.wait()

        async def hook(boundary, task_id):
            task = repo.task(task_id)
            if boundary == "before_worker" and task.work_kind == "check_candidate" and not observed:
                assert first_started.is_set() and second_started.is_set()
                assert repo.receipt(candidate_ids[0]) is not None
                assert repo.receipt(candidate_ids[1]) is None
                assert candidate_ids[1] in repo.observe().pending_task_ids
                second = [r for r in calls.rows() if r["task_id"] == candidate_ids[1]]
                assert len(second) == 1
                assert second[0]["phase"] == "dispatching" and second[0]["slot_active"]
                assert second[0]["send_count"] == 1 and second[0]["response"] is None
                observed.append(task.task_id)

        calls.fault = fault
        await asyncio.wait_for(run(repo, calls, hooks=hook), timeout=150)

    asyncio.run(exercise())
    assert observed and reviewer_sent
    tasks = [task for task in repo.tasks() if task.work_kind == "candidate"]
    assert len(tasks) == 2 and tasks[0].package_id != tasks[1].package_id
    assert all(repo.proposal_reads(task.task_id) for task in tasks)
    for task in tasks:
        worker_rows = [r for r in calls.rows() if r["task_id"] == task.task_id]
        assert worker_rows and all(r["request"]["task"]["subject_id"] == task.subject_id for r in worker_rows)


def test_dependency_change_before_next_send_preserves_partial_received_work(tmp_path):
    """Inject an invalidation fact, not a fabricated reviewed scientific finding."""
    repo = setup_run(tmp_path)
    affected = []
    calls = AsyncCalls(repo)

    def fault(boundary, operation_id):
        if boundary != "after_settlement" or affected:
            return
        row = ResourceLedger(repo).row(operation_id)
        task = repo.task(row["task_id"])
        if task.work_kind != "check_candidate":
            return
        affected.append(task)
        with repo.workspace.transaction() as db:
            repo._invalidate(db, task.input_artifact_ids[0], "injected-dependency-change",
                             "Deterministic fault at the next model admission boundary")

    calls.fault = fault
    asyncio.run(run(repo, calls))
    assert affected
    task = affected[0]
    receipt = repo.receipt(task.task_id)
    assert receipt.status == "stale"
    assert repo.blobs.get(receipt.content)["kind"] == "stale_execution"
    assert task.task_id not in repo.observe().blocked_task_ids
    rows = [r for r in calls.rows() if r["task_id"] == task.task_id]
    sent = [r for r in rows if r["send_count"]]
    assert len(sent) == 1 and sent[0]["send_count"] == 1
    assert sent[0]["response"] and sent[0]["cost_microusd"] > 0
    assert sent[0]["consumed_by"] == (receipt.commit_id,)
    assert not [a for a in repo.inspect("proposal") if a["task_id"] == task.task_id and a["kind"] == "assessment"]
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before
