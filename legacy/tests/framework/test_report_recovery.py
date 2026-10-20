"""Actual process exits preserve report responses, submissions and cumulative cost."""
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
from test_report_storage import copy_seed, report_seed


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_science_commit"])
def test_real_report_exit_restores_original_response_identity_and_commit_once(report_seed, tmp_path, boundary):
    repo, author, calls = copy_seed(report_seed, tmp_path / "workspace")
    child = subprocess.run([sys.executable, str(Path(__file__).with_name("report_recovery_child.py")),
                            str(repo.workspace.root), repo.run_id, boundary], capture_output=True,
        text=True, encoding="utf-8", timeout=180,
        env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == 87, child.stdout + child.stderr
    before = calls.rows()
    original = next(row for row in reversed(before) if row["task_id"] == author.task_id
        and any(call["name"] == "ReportDraft" for call in (row["response"] or {}).get("data", {}).get("tool_calls", ())))
    assert original["send_count"] == 1
    assert original["cost_microusd"] == (None if boundary == "after_response_saved" else 20)
    receipt_before = repo.receipt(author.task_id)
    assert (receipt_before is None) == (boundary == "after_response_saved")
    assert len(repo.inspect("report")) == (0 if receipt_before is None else 1)
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    resumed = AsyncCalls(reopened)
    output = asyncio.run(run(reopened, resumed, resume=True))
    assert not output["failures"], output["failures"]
    assert output["observation"]["stopped"]
    reports, reviews = reopened.inspect("report"), reopened.inspect("report_review")
    assert len(reports) == len(reviews) == 1
    assert reports[0]["task_id"] == author.task_id
    assert reviews[0]["draft"]["review"]["verdict"] == "accepted"
    after = {row["operation_id"]: row for row in resumed.rows()}
    for prior in before:
        actual = after[prior["operation_id"]]
        assert actual["request"] == prior["request"] and actual["response"] == prior["response"]
        assert actual["send_count"] == prior["send_count"] == 1
        if prior["cost_microusd"] is not None:
            assert actual["cost_microusd"] == prior["cost_microusd"]
    receipt = reopened.receipt(author.task_id)
    assert after[original["operation_id"]]["cost_microusd"] == 20
    assert after[original["operation_id"]]["consumed_by"] == (receipt.commit_id,)
    if receipt_before:
        assert receipt == receipt_before
    summary = ResourceLedger(reopened).summary()
    assert summary["spent_microusd"] == sum(row["cost_microusd"] for row in after.values())
    assert summary["held_microusd"] == summary["actual_paid_cost_microusd"] == 0
    frozen = resumed.rows(), reports, reviews, reopened.inspect("report_snapshot")
    asyncio.run(run(reopened, resumed, resume=True))
    assert frozen == (resumed.rows(), reopened.inspect("report"), reopened.inspect("report_review"), reopened.inspect("report_snapshot"))
