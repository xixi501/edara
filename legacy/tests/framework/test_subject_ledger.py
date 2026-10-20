"""Real Subject HTTP calls plus shared-ledger recovery after process exit.

These tests isolate transport/accounting with a fixed commitment adapter; full
scientific authorization remains the StudyRepository integration responsibility.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import AccountLimits, AdmissionWait
from edara.framework.experiments.subject_service import SubjectService
from edara.framework.providers.subject import SubjectTransport
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.run_repository import RunRepository, dump
from edara.framework.storage.workspace import Workspace
from offline_guard import allow_fixture_endpoint
from test_subject_transport import FixtureProcess, request


@pytest.fixture
def setup(tmp_path):
    servers = []
    Workspace.create(tmp_path / "workspace")
    workspace = Workspace(tmp_path / "workspace")
    workspace.create_campaign("campaign", 1000)
    workspace.configure_account("fake", AccountLimits())
    repo = workspace.create_run("supported", "campaign")
    task = repo.root_task().model_copy(update={
        "task_id": repo.run_id + ":subject-executor", "parent_task_id": repo.root_task().task_id,
        "role": "experiment", "work_kind": "execute_experiment", "allowed_capabilities": ("subject",)})
    with workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
    repo._commitment_for_task = lambda _db, _task: SimpleNamespace(commitment_id=repo.run_id + ":fixture-commitment")

    def server(mode="normal"):
        value = FixtureProcess(tmp_path / f"http-{len(servers)}", mode)
        servers.append(value)
        return value
    yield repo, task, server
    for item in servers:
        item.close()


def call(repo, task, server, req=None, fault=None):
    req = req or request()
    slot = {key: getattr(req, key) for key in ("item_id", "condition", "repetition", "subject", "round")}
    with allow_fixture_endpoint("127.0.0.1", server.port):
        return asyncio.run(SubjectService(repo, SubjectTransport(server.endpoint), fault=fault).invoke(task, slot, req))


def child(tmp_path, repo, task, server, fault):
    configuration = {"workspace": str(repo.workspace.root), "run_id": repo.run_id, "task_id": task.task_id,
                     "endpoint": server.endpoint, "request": request().model_dump(mode="json"), "fault": fault}
    path = tmp_path / "child.json"
    path.write_text(json.dumps(configuration), encoding="utf-8")
    return subprocess.run([sys.executable, str(Path(__file__).with_name("subject_ledger_child.py")), str(path)],
                          text=True, encoding="utf-8", capture_output=True, timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.parametrize("boundary,initial_cost", [("after_subject_response_saved", None), ("after_subject_settlement", 20)])
def test_process_exit_after_response_or_settlement_reuses_same_response(tmp_path, setup, boundary, initial_cost):
    repo, task, create_server = setup
    server = create_server()
    crashed = child(tmp_path, repo, task, server, boundary)
    assert crashed.returncode == 74, crashed.stderr
    ledger = ResourceLedger(repo)
    before = ledger.rows()
    assert len(before) == 1 and before[0]["send_count"] == 1
    assert before[0]["response"] is not None
    assert before[0]["cost_microusd"] == initial_cost
    assert server.counts() == (1, 1)
    resumed = child(tmp_path, repo, task, server, None)
    assert resumed.returncode == 0, resumed.stderr
    result = json.loads(resumed.stdout)
    assert result["operation_id"] == before[0]["operation_id"]
    replay = call(repo, task, server)
    assert replay == result
    assert server.counts() == (1, 1)
    after = ledger.rows()
    assert len(after) == 1 and after[0]["send_count"] == 1
    assert after[0]["response"] == before[0]["response"]
    assert after[0]["cost_microusd"] == 20 and after[0]["reserved_microusd"] == 0
    assert ledger.summary()["spent_microusd"] == 20
    assert ledger.summary()["actual_paid_cost_microusd"] == 0
    actual_wire = base64.b64decode(after[0]["request"]["wire_base64"])
    assert actual_wire == base64.b64decode(after[0]["response"]["request_base64"])


def test_process_exit_after_claim_is_unknown_and_only_blocks_affected_request(tmp_path, setup):
    repo, task, create_server = setup
    server = create_server()
    assert child(tmp_path, repo, task, server, "after_subject_claim").returncode == 74
    resumed = child(tmp_path, repo, task, server, None)
    assert resumed.returncode == 0 and json.loads(resumed.stdout) == {"error": "outcome_unknown"}
    assert server.counts() == (0, 0)
    unknown = ResourceLedger(repo).rows()[0]
    assert unknown["phase"] == "outcome_unknown" and unknown["send_count"] == 1
    assert unknown["reserved_microusd"] == 60 and unknown["slot_active"]
    second = call(repo, task, server, request(item_id="independent-item"))
    assert second["operation_id"] != unknown["operation_id"]
    assert server.counts() == (1, 1)
    assert ResourceLedger(repo).summary()["spent_microusd"] == 20
    assert ResourceLedger(repo).summary()["held_microusd"] == 60


def test_remote_received_then_disconnected_is_never_resent_even_after_reopen(setup):
    repo, task, create_server = setup
    server = create_server("disconnect")
    with pytest.raises(FrameworkError) as first:
        call(repo, task, server)
    assert first.value.code == "outcome_unknown"
    reopened = RunRepository(Workspace(repo.workspace.root), repo.run_id)
    reopened._commitment_for_task = repo._commitment_for_task
    with pytest.raises(FrameworkError) as second:
        call(reopened, task, server)
    assert second.value.code == "outcome_unknown"
    assert server.counts() == (1, 0)
    row = ResourceLedger(reopened).rows()[0]
    assert row["response"] is None and row["send_count"] == 1
    assert row["reserved_microusd"] == 60 and row["slot_active"]


def test_concurrent_claims_send_only_one_actual_http_request(setup):
    repo, task, create_server = setup
    server = create_server("barrier")
    req = request()
    slot = {key: getattr(req, key) for key in ("item_id", "condition", "repetition", "subject", "round")}
    async def compete():
        first = SubjectService(repo, SubjectTransport(server.endpoint))
        second = SubjectService(repo, SubjectTransport(server.endpoint))
        running = asyncio.create_task(first.invoke(task, slot, req))
        assert await asyncio.to_thread(server.next_event) == {"received": 1}
        with pytest.raises(FrameworkError) as error:
            await second.invoke(task, slot, req)
        assert error.value.code == "outcome_unknown"
        server.release(1)
        return await running
    with allow_fixture_endpoint("127.0.0.1", server.port):
        result = asyncio.run(compete())
    assert result["response"]["metering"]["cost_microusd"] == 20
    assert server.counts() == (1, 1)
    rows = ResourceLedger(repo).rows()
    assert len(rows) == 1 and rows[0]["send_count"] == 1
    assert rows[0]["phase"] == "received" and not rows[0]["slot_active"]


def test_pause_blocks_new_wire_but_allows_saved_response_settlement(tmp_path, setup):
    repo, task, create_server = setup
    server = create_server()
    assert child(tmp_path, repo, task, server, "after_subject_response_saved").returncode == 74
    repo.pause(True)
    result = call(repo, task, server)
    assert result["response"]["metering"]["cost_microusd"] == 20
    with pytest.raises(AdmissionWait):
        call(repo, task, server, request(item_id="not-yet-started"))
    assert server.counts() == (1, 1)
    rows = ResourceLedger(repo).rows()
    assert rows[1]["send_count"] == 0 and rows[1]["reserved_microusd"] == 0


def test_same_identity_changed_prompt_is_rejected_before_second_wire(setup):
    repo, task, create_server = setup
    server = create_server()
    call(repo, task, server)
    with pytest.raises(FrameworkError) as error:
        call(repo, task, server, request(prompt="Altered input under the same stable slot"))
    assert error.value.code == "identity_conflict"
    assert server.counts() == (1, 1)


def test_invalid_response_is_saved_once_and_missing_metering_remains_conservative(setup):
    repo, task, create_server = setup
    server = create_server("malformed")
    for _ in range(2):
        with pytest.raises(FrameworkError) as error:
            call(repo, task, server)
        assert error.value.code == "invalid_subject_response"
    row = ResourceLedger(repo).rows()[0]
    assert row["response"] is not None and row["send_count"] == 1
    assert row["cost_microusd"] is None and row["reserved_microusd"] == 60
    assert not row["slot_active"]
    assert server.counts() == (1, 1)


def test_unauthorized_task_is_rejected_before_wire(setup):
    repo, _task, create_server = setup
    server = create_server()
    with pytest.raises(FrameworkError) as error:
        call(repo, repo.root_task(), server)
    assert error.value.code == "unauthorized"
    assert server.counts() == (0, 0)
    assert ResourceLedger(repo).rows() == []
