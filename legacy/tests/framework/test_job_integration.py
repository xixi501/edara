"""Real workspace, budget ledger and graph recovery around external job facts."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.domain.contracts import FrameworkError, InjectedCrash
from edara.framework.domain.workspace import AccountLimits, DecisionDraft, ExperimentSpec
from edara.framework.experiments.service import JobService
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import RunRepository, Workspace


class Clock:
    def __init__(self, now=1000):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def create_run(tmp_path):
    clock = Clock()
    workspace = Workspace.create(tmp_path / "workspace", clock=clock)
    workspace.create_campaign("campaign", 100000)
    workspace.configure_account("fake", AccountLimits())
    return workspace.create_run("long_job", "campaign"), clock


def reopen(repo, clock):
    return RunRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)


def authorize_experiment(repo):
    async def stop(boundary, task_id):
        if boundary == "after_policy_decision" and any(t.role == "experiment" for t in repo.tasks()):
            raise InjectedCrash("experiment authorized, no job submitted")

    with pytest.raises(InjectedCrash, match="experiment authorized"):
        asyncio.run(run(repo, AsyncCalls(repo), JobService(repo), hooks=stop))
    task, = (t for t in repo.tasks() if t.role == "experiment")
    assert repo.job_binding(task.task_id) is None
    return task


def specification(task):
    return ExperimentSpec(experiment_id=f"{task.task_id}/experiment", run_id=task.run_id,
                          task_id=task.task_id, dependencies=task.materials)


def crash_at(expected):
    def fault(boundary):
        if boundary == expected:
            raise InjectedCrash(expected)
    return fault


def cancel_authorization(repo, task):
    root = repo.root_task()
    observation = repo.observe()
    index = len(repo.snapshot()["decisions"])
    draft = DecisionDraft(action="cancel", cancel_task_ids=(task.task_id,),
                          reason="Cancel this authorized synthetic experiment.")
    message = HumanMessage(content=json.dumps({"role": "policy", "goal": root.goal,
        "round_index": index, "observation": observation.model_dump(mode="json"),
        "legal_actions": repo.legal_actions(observation)}))
    operation_id = f"{root.task_id}/cancel-fixture/{index}"

    async def send():
        return AIMessage(content=draft.model_dump_json(),
                         response_metadata={"simulation_cost_microusd": 20})

    asyncio.run(AsyncCalls(repo).invoke(operation_id, root, [message], [], send))
    repo.decide(index, draft, observation, operation_id)
    assert repo.is_cancelled(task.task_id)


def assert_job_settled_once(repo, task, jobs, receipt):
    operation_id = f"{task.task_id}/job"
    row = ResourceLedger(repo).row(operation_id)
    assert row["send_count"] == 1
    assert row["reserved_microusd"] == 0
    assert row["cost_microusd"] == 20
    assert not row["slot_active"]
    assert row["consumed_by"] == (receipt.commit_id,)
    assert row["response"]["result"]["scientific_acceptance"] is False
    before = ResourceLedger(repo).summary()
    assert jobs.collect(task) == receipt
    assert ResourceLedger(repo).row(operation_id) == row
    assert ResourceLedger(repo).summary() == before
    assert before["spent_microusd"] > 0
    assert before["held_microusd"] == 0
    assert before["actual_paid_cost_microusd"] == 0
    assert jobs.backend.launch_count() == 1
    assert sum(r["task_id"] == task.task_id for r in repo.snapshot()["receipts"]) == 1


def test_long_job_waits_without_worker_or_model_slot_then_resumes_once(tmp_path):
    repo, clock = create_run(tmp_path)
    jobs = JobService(repo)

    async def until_external_wait():
        output = await run(repo, AsyncCalls(repo), jobs)
        active_workers = [future for future in asyncio.all_tasks()
            if future is not asyncio.current_task() and not future.done()
            and any(name in future.get_coro().__qualname__ for name in ("execute", "invoke_task"))]
        assert not active_workers
        return output

    waiting = asyncio.run(until_external_wait())
    task, = (t for t in repo.tasks() if t.role == "experiment")
    job, = waiting["observation"]["jobs"]
    assert job["status"] == "running"
    assert task.task_id in waiting["observation"]["pending_task_ids"]
    execution = waiting["execution"][f"{repo.run_id}/task/{task.task_id}"]
    assert any(item["interrupts"] for item in execution["tasks"])
    assert all(not row["slot_active"] for row in waiting["calls"] if row["kind"] == "model")
    assert ResourceLedger(repo).row(f"{task.task_id}/job")["reserved_microusd"] == 60

    clock.advance(61)
    repo = reopen(repo, clock)
    jobs = JobService(repo)
    completed = asyncio.run(run(repo, AsyncCalls(repo), jobs, resume=True))
    assert completed["observation"]["stopped"]
    assert completed["scientific_acceptance"] is False
    assert completed["observation"]["jobs"][0]["job_id"] == job["job_id"]
    assert_job_settled_once(repo, task, jobs, repo.receipt(task.task_id))
    before = AsyncCalls(repo).rows()
    asyncio.run(run(repo, AsyncCalls(repo), jobs, resume=True))
    assert AsyncCalls(repo).rows() == before


_CRASH_AFTER_START = r'''
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
from edara.framework.runtime.host import run
from edara.framework.experiments.service import JobService
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import RunRepository, Workspace
repo = RunRepository(Workspace(Path(sys.argv[2]), clock=lambda: 1000), sys.argv[3])
def fault(boundary):
    if boundary == "after_job_submit":
        os._exit(43)
asyncio.run(run(repo, AsyncCalls(repo), JobService(repo, fault=fault)))
raise AssertionError("The subprocess did not reach the requested crash window")
'''


def test_real_exit_after_backend_start_before_local_binding_does_not_restart_job(tmp_path):
    repo, clock = create_run(tmp_path)
    result = subprocess.run([sys.executable, "-c", _CRASH_AFTER_START,
        str(Path(__file__).resolve().parents[2] / "src"), str(repo.workspace.root), repo.run_id],
        capture_output=True, text=True, timeout=60, env=os.environ.copy())
    assert result.returncode == 43, result.stdout + result.stderr
    repo = reopen(repo, clock)
    task, = (t for t in repo.tasks() if t.role == "experiment")
    assert repo.job_binding(task.task_id) is None
    ledger = ResourceLedger(repo)
    assert ledger.row(f"{task.task_id}/job")["reserved_microusd"] == 60
    jobs = JobService(repo)
    original = jobs.status(task)
    assert original.status == "running"
    assert repo.job_binding(task.task_id)["observation"]["job_id"] == original.job_id
    clock.advance(61)
    asyncio.run(run(repo, AsyncCalls(repo), jobs, resume=True))
    assert_job_settled_once(repo, task, jobs, repo.receipt(task.task_id))


@pytest.mark.parametrize("boundary", ["after_job_collected", "after_job_settled"])
def test_collection_crash_preserves_raw_result_and_charges_once(tmp_path, boundary):
    repo, clock = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo)
    started = jobs.submit(task, specification(task))
    clock.advance(61)
    jobs.fault = crash_at(boundary)
    with pytest.raises(InjectedCrash, match=boundary):
        jobs.collect(task)
    assert repo.receipt(task.task_id) is None
    assert jobs.backend.collect(started.job_id).status == "succeeded"
    repo = reopen(repo, clock)
    jobs = JobService(repo)
    receipt = jobs.collect(task)
    assert receipt.status == "recorded"
    assert receipt.review_status == "not_reviewed"
    assert_job_settled_once(repo, task, jobs, receipt)


@pytest.mark.parametrize("state", ["paused", "cancelled"])
def test_restricted_run_recovers_existing_unbound_job_and_cancels_it(tmp_path, state):
    repo, clock = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo, fault=crash_at("after_job_submit"))
    with pytest.raises(InjectedCrash):
        jobs.submit(task, specification(task))
    if state == "paused":
        repo.pause()
    else:
        cancel_authorization(repo, task)
    repo = reopen(repo, clock)
    jobs = JobService(repo)
    assert jobs.status(task).status == "running"
    assert jobs.backend.launch_count() == 1
    cancelled = jobs.cancel(task)
    assert cancelled.status == "cancelled"
    assert_job_settled_once(repo, task, jobs, repo.receipt(task.task_id))
    second = repo.workspace.create_run("long_job", "campaign")
    other_task = authorize_experiment(second)
    assert JobService(second).submit(other_task, specification(other_task)).status == "running"
    assert jobs.backend.launch_count() == 2


def test_changed_experiment_dependency_preserves_result_cost_and_stale_receipt(tmp_path):
    repo, clock = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo)
    jobs.submit(task, specification(task))
    repo.put_material(task.materials[0].source_id, "contradicted", "Revised experiment premise.")
    clock.advance(61)
    receipt = jobs.collect(task)
    assert receipt.status == "stale"
    assert receipt.dependencies == task.materials
    assert repo.blobs.get(receipt.content)["status"] == "succeeded"
    assert_job_settled_once(repo, task, jobs, receipt)


def test_foreign_material_operation_and_job_cannot_cross_run_boundary(tmp_path):
    repo, clock = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo)
    jobs.submit(task, specification(task))
    other = repo.workspace.create_run("long_job", "campaign")
    before = ResourceLedger(repo).rows()
    forbidden = (
        lambda: JobService(other).status(task),
        lambda: ResourceLedger(other).row(f"{task.task_id}/job"),
        lambda: other.blobs.get(task.materials[0].content),
        lambda: jobs.submit(task, specification(task).model_copy(update={"dependencies": other.root_task().materials})),
    )
    for operation in forbidden:
        with pytest.raises(FrameworkError):
            operation()
    assert ResourceLedger(repo).rows() == before
    assert ResourceLedger(other).rows() == []
    assert jobs.backend.launch_count() == 1


def test_incomplete_dependency_snapshot_is_rejected_before_backend_start(tmp_path):
    repo, _ = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo)
    before = ResourceLedger(repo).rows()
    with pytest.raises(FrameworkError):
        jobs.submit(task, specification(task).model_copy(update={"dependencies": ()}))
    assert jobs.backend.launch_count() == 0
    assert ResourceLedger(repo).rows() == before


def test_terminal_job_observation_cannot_rewrite_result_or_cost(tmp_path):
    repo, clock = create_run(tmp_path)
    task = authorize_experiment(repo)
    jobs = JobService(repo)
    jobs.submit(task, specification(task))
    clock.advance(61)
    jobs.collect(task)
    terminal = jobs.status(task)
    for change in ({"result": {"fabricated": True}}, {"cost_microusd": 0}):
        with pytest.raises(FrameworkError):
            repo.update_job(task, terminal.model_copy(update=change))
    assert jobs.status(task) == terminal
