"""Graph, shared ledger and real Docker result recovery after process exits."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.experiments.study_service import StudyJobService
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace
from test_study_integration import make_study, finish


@pytest.mark.parametrize("boundary,settled,committed", [
    ("after_job_response_saved", False, False),
    ("after_job_settlement", True, False),
    ("after_experiment_commit", True, True),
])
def test_real_exit_after_raw_settlement_or_commit_does_not_repeat_job(tmp_path, boundary, settled, committed):
    repo = make_study(tmp_path, "study_supported")
    child = subprocess.run([sys.executable, str(Path(__file__).with_name("study_recovery_child.py")),
                            str(repo.workspace.root), repo.run_id, boundary], capture_output=True,
                           text=True, encoding="utf-8", timeout=300,
                           env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == 86, child.stdout + child.stderr
    before = ResourceLedger(repo).rows()
    physical = [row for row in before if row["kind"] == "job"]
    assert len(physical) == 1
    operation = physical[0]
    assert operation["response"] is not None and operation["send_count"] == 1
    assert operation["cost_microusd"] == (20 if settled else None)
    assert len(repo.inspect("result")) == int(committed)
    execute_task = repo.task(operation["task_id"])
    old_receipt = repo.receipt(execute_task.task_id)
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    calls, jobs = AsyncCalls(reopened), StudyJobService(reopened)
    backend = jobs._docker(execute_task)
    binding = json.loads(reopened.study_binding(execute_task)["observation"])
    actual = backend.client.inspect_container(binding["job_id"])
    identity = (actual["Id"], actual["State"]["StartedAt"], actual["State"]["FinishedAt"])
    try:
        assert backend.launch_count() == 1
        output = finish(reopened, calls, jobs, resume=True)
        assert not output.get("failures"), output.get("failures")
        assert output["observation"]["stopped"]
        results = reopened.inspect("result")
        assert len(results) == 1 and results[0]["data"]["job_id"] == identity[0]
        assert backend.launch_count() == 1
        actual = backend.client.inspect_container(identity[0])
        assert (actual["Id"], actual["State"]["StartedAt"], actual["State"]["FinishedAt"]) == identity
        assert len(backend.client.containers(all=True, filters={"label": "edara.job_key=" + binding["job_key"]})) == 1
        rows = {row["operation_id"]: row for row in calls.rows()}
        for original in before:
            restored = rows[original["operation_id"]]
            assert restored["send_count"] == original["send_count"] == 1
            assert restored["request"] == original["request"] and restored["response"] == original["response"]
            if original["cost_microusd"] is not None:
                assert restored["cost_microusd"] == original["cost_microusd"]
        assert rows[operation["operation_id"]]["cost_microusd"] == 20
        receipt = reopened.receipt(execute_task.task_id)
        if old_receipt is not None:
            assert receipt == old_receipt
        assert rows[operation["operation_id"]]["consumed_by"] == (receipt.commit_id,)
        summary = ResourceLedger(reopened).summary()
        assert summary["spent_microusd"] == sum(row["cost_microusd"] for row in rows.values())
        assert summary["held_microusd"] == summary["actual_paid_cost_microusd"] == 0
        frozen = calls.rows(), reopened.inspect("result"), reopened.receipt(execute_task.task_id)
        asyncio.run(run(reopened, calls, jobs, resume=True))
        assert frozen == (calls.rows(), reopened.inspect("result"), reopened.receipt(execute_task.task_id))
    finally:
        # Keep original Docker identity and raw run facts available for inspection.
        backend.close()
