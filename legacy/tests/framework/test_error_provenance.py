"""Execution rejection retains its original failure, raw response and fee."""
from __future__ import annotations

from copy import deepcopy
import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.async_calls import AsyncCalls
from test_single_action_agent import setup_agent, worker


def test_locate_extra_span_id_reports_original_field_error_without_repair_or_side_effect(tmp_path, monkeypatch):
    arguments = {"query": "limitations", "limit": 16, "span_id": "DO_NOT_LOG_ARGUMENT_VALUE"}
    repo, task, _, requests = setup_agent(tmp_path, monkeypatch,
        invalid={"tool": "locate", "arguments": deepcopy(arguments)})
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == "invalid_model_output"
    message = str(failure.value)
    assert "locate" in message and "span_id" in message and "extra_forbidden" in message
    assert "DO_NOT_LOG_ARGUMENT_VALUE" not in message
    original = failure.value.__cause__
    assert isinstance(original, FrameworkError) and original.code == "invalid_model_output"
    assert isinstance(original.__cause__, ValidationError)
    assert original.__cause__.errors(include_input=False)[0]["loc"] == ("span_id",)
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["send_count"] == 1 and row["cost_microusd"] == 140
    assert row["response"]["data"]["tool_calls"][0]["args"] == arguments
    assert "document_id" not in row["response"]["data"]["tool_calls"][0]["args"]
    assert len(requests) == 2  # The Policy and original worker response only.
    repo.report_failure(task.task_id, failure.value.code, message)
    with repo.workspace.connection() as db:
        stored = db.execute("SELECT code,message FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
        assert stored["code"] == "invalid_model_output" and "span_id" in stored["message"]
        assert db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    before = calls.rows()
    with pytest.raises(FrameworkError) as replay:
        worker(repo, task, calls)
    assert replay.value.code == "invalid_model_output" and "extra_forbidden" in str(replay.value)
    assert calls.rows() == before and len(requests) == 2


@pytest.mark.parametrize("invalid,code", [
    ({"tool": "search", "arguments": {"provider": "not-approved", "query": "private"}}, "scope_violation"),
    ({"tool": "shell", "arguments": {}}, "unavailable_capability"),
    ({"tool": "ScienceDraft", "arguments": {"kind": "acquire", "text": "Cannot author review judgments.",
        "reviews": [{"artifact_id": "unread", "verdict": "accepted", "reason": "Unauthorized author approval", "span_ids": ["span"]}]}}, "scope_violation"),
])
def test_scope_capability_and_scientific_role_rejections_keep_their_original_code(tmp_path, monkeypatch, invalid, code):
    repo, task, _, requests = setup_agent(tmp_path, monkeypatch, invalid=deepcopy(invalid))
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == code
    assert len(requests) == 2
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140 and row["send_count"] == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0] == 0
