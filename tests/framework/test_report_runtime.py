"""Real create_agent/checkpointer with report-specific inputs and shared ledger."""
import asyncio
from copy import deepcopy
import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.contracts import FrameworkError, ResourceScope
from edara.framework.runtime.reporting import authorize, execute_report_worker, validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.run_repository import dump
from edara.framework.storage.workspace import Workspace


class ReportView:
    def __init__(self, base, task, package):
        self.base, self.task_value, self.package_value = base, task, package
        with base.workspace.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS test_report_reads (task_id TEXT, key TEXT, PRIMARY KEY(task_id,key))")
            db.execute("CREATE TABLE IF NOT EXISTS test_report_tools (operation_id TEXT PRIMARY KEY, task_id TEXT, name TEXT, arguments TEXT)")

    def task(self, identity):
        return self.base.task(identity)

    def report_package(self, task):
        assert task == self.task_value
        return deepcopy(self.package_value)

    def runtime_settings(self):
        return {"summary_trigger": 4, "summary_keep": 2}

    def record_tool_use(self, task, operation, name, arguments):
        with self.base.workspace.transaction() as db:
            db.execute("INSERT OR IGNORE INTO test_report_tools VALUES (?,?,?,?)", (operation, task.task_id, name, dump(arguments)))

    def read_claim_basis(self, task, key):
        result = next(b for b in self.package_value["snapshot"]["basis"] if b["key"] == key)
        with self.base.workspace.transaction() as db:
            db.execute("INSERT OR IGNORE INTO test_report_reads VALUES (?,?)", (task.task_id, key))
        return deepcopy(result)

    def read_quantity(self, task, key):
        result = self.read_claim_basis(task, key)
        assert result["kind"] == "quantity"
        return result

    def report_reads(self, task_id):
        with self.base.workspace.connection() as db:
            return tuple(row[0] for row in db.execute("SELECT key FROM test_report_reads WHERE task_id=? ORDER BY key", (task_id,)))

    def science_reads(self, task_id):
        return ()

    def proposal_reads(self, task_id):
        return ()


def setup(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("reports", 100000)
    workspace.configure_account("fake")
    base = workspace.create_run("supported", "reports")
    root = base.root_task()
    task = root.model_copy(update={"task_id": root.task_id + "/report", "parent_task_id": root.task_id,
        "target_id": "method", "role": "design", "work_kind": "write_report",
        "allowed_capabilities": ("read_claim_basis", "read_quantity"), "materials": (),
        "resources": ResourceScope(max_model_calls=32, max_tool_calls=32)})
    with workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (base.run_id, task.task_id, dump(task)))
    package = {"snapshot": {"run_id": base.run_id, "snapshot_id": "snapshot", "target_ids": ["method"],
        "manifest_ids": [], "source_version": "fixture", "dependencies": [], "view_fingerprints": {"method": "v1"}, "as_of": "now",
        "scientific_states": {"method": {"status": "open_issues", "experiment_status": "not_run"}},
        "disclosures": [{"key": "unknown", "target_id": "method", "kind": "unknown", "object_ids": ["condition"],
                         "text": "Applicability remains unknown and the original negative result is retained."}],
        "basis": [
            {"key": "source", "kind": "span", "target_id": "method", "object_id": "span", "content_hash": "a" * 64,
             "data": {"text": "Source evidence requires independent samples.", "conditions": ["independent samples"], "review": {"verdict": "accepted"}}},
            {"key": "quantity", "kind": "quantity", "target_id": "method", "object_id": "analysis", "content_hash": "b" * 64,
             "data": {"value": -1, "unit": "squared_error", "verification_status": "verified", "scientific_observation": "negative"}},
            {"key": "stop", "kind": "fact", "target_id": "method", "object_id": "stop", "content_hash": "c" * 64,
             "data": {"text": "The scientific revision allowance is exhausted."}}]}}
    return ReportView(base, task, package), task, AsyncCalls(base)


@pytest.mark.parametrize("window", ["worker", "summary"])
def test_report_real_agent_summary_and_saved_response_recovery(tmp_path, window):
    view, task, calls = setup(tmp_path)
    sends = []
    original = calls.invoke

    async def counted(operation, task, messages, tools, send, **kwargs):
        async def record():
            sends.append(operation)
            return await send()
        return await original(operation, task, messages, tools, record, **kwargs)

    calls.invoke = counted
    crashed = False

    def fault(boundary, operation):
        nonlocal crashed
        selected = operation.endswith("worker/1") if window == "worker" else "/summary/" in operation
        if boundary == "after_response_saved" and selected and not crashed:
            crashed = True
            raise RuntimeError("report-saved-response")

    calls.fault = fault

    async def execute():
        path = str(tmp_path / "checkpoints.sqlite")
        async with AsyncSqliteSaver.from_conn_string(path) as saver:
            with pytest.raises(RuntimeError, match="report-saved-response"):
                await execute_report_worker(task, view, calls, saver)
        reconstructed = ReportView(view.base, task, view.package_value)
        async with AsyncSqliteSaver.from_conn_string(path) as saver:
            result = await execute_report_worker(task, reconstructed, calls, saver)
            assert result.basis_read_keys == ("quantity", "source", "stop")
            assert result.draft.content.disclosure_keys == ("unknown",)
            checkpoint = await saver.aget_tuple({"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"}})
            state = checkpoint.checkpoint["channel_values"]
            assert state["call_sequence"] == 4
            assert state["pending_operation_id"] is None
            assert state["summary_operation_ids"]
            before = calls.rows()
            assert await execute_report_worker(task, reconstructed, calls, saver) == result
            assert calls.rows() == before

    asyncio.run(execute())
    rows = calls.rows()
    assert len(sends) == len(set(sends)) == len(rows)
    assert all(row["send_count"] == 1 and row["cost_microusd"] == 20 for row in rows)
    workers = [row for row in rows if "/summary/" not in row["operation_id"]]
    assert len(workers) == 4
    for row in workers:
        payload = next(json.loads(message["data"]["content"]) for message in row["request"]["messages"]
                       if message["type"] == "human" and '"kind":"report_package"' in message["data"]["content"])
        assert payload["snapshot"]["disclosures"][0]["kind"] == "unknown"
        assert all("data" not in basis for basis in payload["snapshot"]["basis"])
    assert "Source evidence requires independent samples." not in json.dumps(workers[0]["request"])


def test_unknown_report_send_is_not_retried_and_keeps_reservation(tmp_path):
    view, task, calls = setup(tmp_path)

    def fault(boundary, operation):
        if boundary == "after_dispatch":
            raise RuntimeError("disconnected")

    calls.fault = fault

    async def execute():
        path = str(tmp_path / "checkpoints.sqlite")
        async with AsyncSqliteSaver.from_conn_string(path) as saver:
            with pytest.raises(RuntimeError, match="disconnected"):
                await execute_report_worker(task, view, calls, saver)
        calls.fault = None
        async with AsyncSqliteSaver.from_conn_string(path) as saver:
            with pytest.raises(FrameworkError, match="Original request may have been sent"):
                await execute_report_worker(task, view, calls, saver)

    asyncio.run(execute())
    row, = calls.rows()
    assert row["phase"] == "outcome_unknown"
    assert row["send_count"] == 1
    assert row["reserved_microusd"] == 60
    assert view.report_reads(task.task_id) == ()


def test_report_batch_rejects_author_self_approval_and_foreign_basis_before_tools(tmp_path):
    view, task, _ = setup(tmp_path)
    call = {"id": "one", "name": "read_claim_basis", "args": {"key": "source"}}
    with pytest.raises(FrameworkError, match="exactly one"):
        validate_batch(AIMessage(content="", tool_calls=[call, {**call, "id": "two"}]), task, view)
    with pytest.raises(FrameworkError, match="outside"):
        authorize(task, view, "read_claim_basis", {"key": "other-run-secret"})
    with pytest.raises(FrameworkError, match="outside"):
        authorize(task, view, "read_quantity", {"key": "source"})
    forged = {"kind": "review_report", "review": {"report_id": "r", "verdict": "accepted", "items": [],
        "covered_blocks": [], "disclosure_keys": [], "reason": "Self-approved"}}
    with pytest.raises(FrameworkError, match="authorized work"):
        validate_batch(AIMessage(content="", tool_calls=[{"id": "final", "name": "ReportDraft", "args": forged}]), task, view)
    assert view.report_reads(task.task_id) == ()


def test_report_capacity_failure_occurs_before_send_without_truncation(tmp_path):
    view, task, calls = setup(tmp_path)
    view.package_value["input_token_limit"] = 64

    async def execute():
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
            with pytest.raises(FrameworkError, match="no material was trimmed"):
                await execute_report_worker(task, view, calls, saver)
    asyncio.run(execute())
    assert calls.rows() == []
    assert view.package_value["snapshot"]["disclosures"][0]["kind"] == "unknown"


def test_report_format_error_keeps_raw_response_and_does_not_retry(tmp_path, monkeypatch):
    from edara.framework.providers.reporting_fake import ReportFakeModel
    view, task, calls = setup(tmp_path)
    monkeypatch.setattr(ReportFakeModel, "_report_worker", staticmethod(
        lambda messages: ("ReportDraft", {"kind": "write_report", "content": {"title": "Incomplete"}})))

    async def execute():
        path = str(tmp_path / "checkpoints.sqlite")
        for _ in range(2):
            async with AsyncSqliteSaver.from_conn_string(path) as saver:
                with pytest.raises(FrameworkError, match="Report draft violates"):
                    await execute_report_worker(task, view, calls, saver)
    asyncio.run(execute())
    row, = calls.rows()
    assert row["phase"] == "received"
    assert row["send_count"] == 1
    assert row["cost_microusd"] == 20
    assert row["response"]["data"]["tool_calls"][0]["args"]["content"] == {"title": "Incomplete"}


def test_author_and_reviewer_have_separate_threads_messages_and_actual_reads(tmp_path):
    view, task, calls = setup(tmp_path)

    async def execute():
        path = str(tmp_path / "checkpoints.sqlite")
        async with AsyncSqliteSaver.from_conn_string(path) as saver:
            authored = await execute_report_worker(task, view, calls, saver)
            reviewer = task.model_copy(update={"task_id": task.task_id + "/independent", "role": "reviewer", "work_kind": "review_report"})
            with view.base.workspace.transaction() as db:
                db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (task.run_id, reviewer.task_id, dump(reviewer)))
            package = {**view.package_value, "report_id": "submitted-report", "content": authored.draft.content.model_dump(mode="json")}
            independent = ReportView(view.base, reviewer, package)
            assert independent.report_reads(reviewer.task_id) == ()
            checked = await execute_report_worker(reviewer, independent, calls, saver)
            assert checked.draft.review.verdict == "accepted"
            assert checked.basis_read_keys == authored.basis_read_keys
            assert set(checked.call_ids).isdisjoint(authored.call_ids)
            first = next(row for row in calls.rows() if row["operation_id"] == reviewer.task_id + "/worker/0")
            assert all(message["type"] != "tool" for message in first["request"]["messages"])
            assert first["response"]["data"]["tool_calls"][0]["name"] == "read_claim_basis"
            author_checkpoint = await saver.aget_tuple({"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"}})
            reviewer_checkpoint = await saver.aget_tuple({"configurable": {"thread_id": f"{task.run_id}/worker/{reviewer.task_id}"}})
            assert author_checkpoint.checkpoint["id"] != reviewer_checkpoint.checkpoint["id"]
    asyncio.run(execute())
