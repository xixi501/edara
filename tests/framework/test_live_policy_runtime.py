"""Actual async graph and live ledger, with offline deterministic wire returns."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
from test_live_execution import install_sender, live_workspace
from test_live_policy_contract import FIRST_OFFERS, MIXED, REASON


async def no_hook(*_):
    pass


def turn(repo, calls, *, resume=False, hook=no_hook):
    async def run():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, calls, saver, hook)
            return await graph.ainvoke(None if resume else {"round_index": 0},
                {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")
    return asyncio.run(run())


def test_first_live_dispatch_uses_exact_wire_contract_and_kernel_admission(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    offer = next(a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire")
    choice = {key: value for key, value in offer.items() if key != "acquisition_scope"}
    if grant := offer.get("acquisition_scope"):
        choice["acquisition"] = {"gap_ids": list(grant["gap_ids"]), "method": grant["methods"][0],
            "target_ids": [], "expected_change": "Resolve the authorized source gap."}
    sent = install_sender(monkeypatch, (json.dumps({**choice, "reason": REASON}), "stop", 10))
    result = turn(repo, AsyncCalls(repo))
    workers = [t for t in repo.tasks() if t.role != "policy"]
    assert len(workers) == 1 and workers[0].target_id == "method" and workers[0].work_kind == "acquire"
    assert workers[0].subject_id is None
    assert workers[0].resources.max_model_calls is None and workers[0].resources.max_tool_calls is None
    assert result["decision"]["admission_status"] == "admitted"
    schema = json.loads(sent[0].body["messages"][0]["content"].split("\nCurrent action output schema: ")[1])
    assert all("assignments" not in branch["properties"] for branch in schema["oneOf"])
    assert len(sent) == 1


def test_valid_shape_with_unauthorized_scope_is_rejected_without_paid_repair(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, (json.dumps({**FIRST_OFFERS[0], "targets": ["foreign-target"], "reason": REASON}), "stop", 10))
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "illegal_action"
    assert len(sent) == 1 and len(repo.tasks()) == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0


def test_failed_real_response_shape_and_changed_scope_stay_failed_after_restart(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    changed = {**MIXED, "assignments": [{**MIXED["assignments"][0], "subject_id": "method"}]}
    sent = install_sender(monkeypatch, (json.dumps(MIXED), "stop", 10), (json.dumps(changed), "stop", 20))
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code in {"scientific_change_in_format_repair", "invalid_model_output"}
    with repo.workspace.connection() as db:
        record = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])
        assert "$.assignments: not allowed" in record["diagnostic"]
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    with pytest.raises(FrameworkError) as replay:
        turn(reopened, AsyncCalls(reopened), resume=True)
    assert replay.value.code == failure.value.code
    assert len(sent) == 2 and len(reopened.tasks()) == 1
    assert calls.ledger.summary()["spent_microusd"] == 320
    assert all(row["send_count"] == 1 for row in calls.rows())


def test_one_explicit_format_correction_binds_original_observation_and_both_fees(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    sent = install_sender(monkeypatch, (json.dumps({"action": "STOP", "reason": REASON}), "stop", 10),
                          (json.dumps({"action": "stop", "reason": REASON}), "stop", 20))
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "stop"
    assert len(sent) == 2 and calls.ledger.summary()["spent_microusd"] == 320
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 2
    before = calls.rows()
    assert turn(repo, calls, resume=True)["decision"] == result["decision"]
    assert calls.rows() == before and len(sent) == 2


def test_second_policy_format_correction_reaches_real_decision(tmp_path, monkeypatch):
    from edara.framework.providers import live
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3)
    sent = install_sender(monkeypatch,
        (json.dumps({"action": "STOP", "reason": REASON}), "stop", 10),
        (json.dumps({"action": "stop"}), "stop", 20),
        (json.dumps({"action": "stop", "reason": REASON}), "stop", 20))
    recorded_send = live.send_raw
    async def advancing_send(prepared, profile):
        clock.advance()
        return await recorded_send(prepared, profile)
    monkeypatch.setattr(live, "send_raw", advancing_send)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "stop"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        attempts = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])["attempts"]
        assert [item["attempt"] for item in attempts] == [1, 2]
        assert attempts[-1]["code"] == "accepted"
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 3
    before = calls.rows()
    assert turn(repo, calls, resume=True)["decision"] == result["decision"]
    assert calls.rows() == before and len(sent) == 3


def test_fenced_json_format_repair_illegal_action_reaches_policy_feedback(tmp_path, monkeypatch):
    from edara.framework.providers import live
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=3, review_loop=True)
    offer = next(a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire")
    choice = {key: value for key, value in offer.items() if key != "acquisition_scope"}
    if grant := offer.get("acquisition_scope"):
        choice["acquisition"] = {"gap_ids": list(grant["gap_ids"]), "method": grant["methods"][0],
            "target_ids": [], "expected_change": "Resolve the authorized source gap."}
    legal = json.dumps({**choice, "reason": REASON})
    fenced = lambda value: "```json\n" + json.dumps(value) + "\n```"
    sent = install_sender(monkeypatch,
        (fenced({"action": "STOP", "reason": REASON}), "stop", 10),
        (fenced({"action": "stop"}), "stop", 20),
        (json.dumps({"action": "dispatch", "targets": ["foreign-target"],
                     "role": "evidence", "work_kind": "acquire", "reason": REASON}), "stop", 20),
        (legal, "stop", 20))
    recorded_send = live.send_raw
    async def advancing_send(prepared, profile):
        clock.advance()
        return await recorded_send(prepared, profile)
    monkeypatch.setattr(live, "send_raw", advancing_send)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 4
    with repo.workspace.connection() as db:
        attempts = json.loads(db.execute("SELECT data FROM format_repairs").fetchone()[0])["attempts"]
        assert [item["code"] for item in attempts] == ["invalid_model_output", "illegal_action"]
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        root_id = repo.root_task().task_id
        original = f"{root_id}/policy/0/0"
        correction = next(row[0] for row in db.execute(
            "SELECT operation_id FROM operations WHERE run_id=? AND operation_id LIKE ?",
            (repo.run_id, "%/decision-correction")))
        expected = {original, *(item["operation_id"] for item in attempts), correction}
        consumed = {row[0] for row in db.execute("SELECT operation_id FROM consumption WHERE run_id=?", (repo.run_id,))}
        assert consumed == expected
        rows = [dict(row) for row in db.execute("SELECT operation_id,send_count,cost,hold FROM operations WHERE run_id=?", (repo.run_id,))]
        assert all(row["send_count"] == 1 for row in rows)
        assert sum(row["cost"] for row in rows) == 680
        assert all(row["hold"] == 0 for row in rows)
    assert calls.ledger.summary()["spent_microusd"] == 680
    before = calls.rows()
    assert turn(repo, calls, resume=True)["decision"] == result["decision"]
    assert calls.rows() == before and len(sent) == 4


_CRASH_CHILD = r'''
import asyncio, base64, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]).parent / "tests" / "framework"))
from offline_guard import install_network_guard
install_network_guard()
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from edara.framework.providers import live
from edara.framework.domain.live import RawModelResponse
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
repo = ProposalRepository(Workspace(sys.argv[2], clock=lambda: 1000.0), sys.argv[3])
boundary = sys.argv[4]
async def sender(prepared, profile):
    with open(repo.root / "offline-sends.jsonl", "a", encoding="utf-8") as output:
        output.write(json.dumps({"request_fingerprint": prepared.request_fingerprint}) + "\n")
        output.flush(); os.fsync(output.fileno())
    body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": '{"action":"stop","reason":"Evidence remains incomplete"}'}}],
        "usage": {"prompt_tokens":100,"completion_tokens":10,"total_tokens":110}}
    return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body).encode()).decode())
live.send_raw = sender
def fault(at, identity):
    if boundary == at: os._exit(79)
async def hook(at, identity):
    if boundary == at: os._exit(79)
async def run():
    async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
        graph = control_graph(repo, AsyncCalls(repo, fault=fault), saver, hook)
        await graph.ainvoke({"round_index":0}, {"configurable":{"thread_id":repo.run_id+"/control"}}, durability="sync")
asyncio.run(run())
'''


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_policy_decision"])
def test_process_exit_reuses_saved_policy_response_and_committed_decision(tmp_path, monkeypatch, boundary):
    repo, _, clock = live_workspace(tmp_path, monkeypatch)
    environment = dict(os.environ)
    for name in ("DEEPSEEK_API_KEY", "AUTODL_API_KEY", "EDARA_TEST_LIVE_KEY"):
        environment.pop(name, None)
    environment["LANGSMITH_TRACING"] = "false"
    environment["LANGCHAIN_TRACING_V2"] = "false"
    source = str(Path(__file__).resolve().parents[2] / "src")
    child = subprocess.run([sys.executable, "-c", _CRASH_CHILD, source,
        str(repo.workspace.root), repo.run_id, boundary], env=environment, capture_output=True, text=True, timeout=60)
    assert child.returncode == 79, child.stderr
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    # Any new attempted send would fail immediately; no recorded answer remains
    # in process memory after os._exit.
    sent = install_sender(monkeypatch)
    calls = AsyncCalls(reopened)
    recovered = turn(reopened, calls, resume=True)
    assert recovered["decision"]["draft"]["action"] == "stop" and sent == []
    assert len((repo.root / "offline-sends.jsonl").read_text().splitlines()) == 1
    assert calls.ledger.summary()["spent_microusd"] == 140
    assert len(calls.rows()) == 1 and calls.rows()[0]["send_count"] == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 1
