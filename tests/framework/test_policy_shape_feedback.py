"""Production Policy structural feedback, fake provider only.

The tests drive the real control graph and recorded ledger. No route monkeypatch
is used; only live.send_raw is replaced by deterministic local answers.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.policy_output import PolicyOutputContract
from edara.framework.domain.workspace import AdmissionWait, DecisionDraft
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.policy_feedback import (
    correct,
    find_b_baseline,
    shape_history_key,
)
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
from test_live_execution import install_sender, invoke, live_workspace
from test_live_policy_contract import FIRST_OFFERS, REASON, observation
from test_live_policy_runtime import turn


def acquire_choice(repo):
    offer = next(action for action in repo.legal_actions(repo.observe())
                 if action.get("work_kind") == "acquire")
    choice = {key: value for key, value in offer.items() if key != "acquisition_scope"}
    if grant := offer.get("acquisition_scope"):
        choice["acquisition"] = {"gap_ids": list(grant["gap_ids"]), "method": grant["methods"][0],
                                 "target_ids": [], "expected_change": "Resolve the authorized source gap."}
    return choice


def space_sends(monkeypatch, clock):
    from edara.framework.providers import live
    sender = live.send_raw

    async def spaced(prepared, profile):
        reply = await sender(prepared, profile)
        clock.advance()
        return reply

    monkeypatch.setattr(live, "send_raw", spaced)


def shape_history_rows(repo):
    with repo.workspace.connection() as db:
        row = db.execute(
            "SELECT value FROM metadata WHERE key LIKE 'policy-shape-history:%'").fetchone()
    return json.loads(row[0])["history"] if row else []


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
answers = json.loads(Path(sys.argv[4]).read_text(encoding="utf-8"))
state = {"i": 0}
class Clock:
    def __init__(self):
        self.value = 1000.0
    def __call__(self):
        return self.value
    def advance(self):
        self.value += 61
clock = Clock()
repo = ProposalRepository(Workspace(sys.argv[2], clock=clock), sys.argv[3])
async def sender(prepared, profile):
    content = answers[state["i"]]
    state["i"] += 1
    body = {"model": profile.model,
            "choices": [{"finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    reply = RawModelResponse(status_code=200, headers={},
        request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body).encode()).decode())
    clock.advance()
    return reply
live.send_raw = sender
def fault(at, identity):
    if at == "after_response_saved" and identity.endswith(
            "/decision-correction/decision-correction"):
        os._exit(79)
async def no_hook(*_):
    pass
async def run():
    async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
        graph = control_graph(repo, AsyncCalls(repo, fault=fault), saver, no_hook)
        await graph.ainvoke({"round_index": 0},
            {"configurable": {"thread_id": repo.run_id + "/control"}}, durability="sync")
asyncio.run(run())
'''


def test_shape_error_gets_bound_feedback_and_replays_without_send(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          (json.dumps(valid), "stop", 20))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2
    assert calls.ledger.summary()["spent_microusd"] == 320
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM operations WHERE kind='model'").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0
    body = sent[-1].body
    assert "policy_selection_feedback" in json.dumps(body)
    assert "target_ids" in json.dumps(body)
    assert not body.get("tools")
    before = calls.rows()
    replay = turn(repo, calls, resume=True)
    assert replay["decision"] == result["decision"]
    assert calls.rows() == before and len(sent) == 2


def test_renamed_unknown_field_does_not_refresh(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid_one = {**choice, "reason": REASON, "target_ids": ["method"]}
    invalid_two = {**choice, "reason": REASON, "targetIds": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid_one), "stop", 10),
                          (json.dumps(invalid_two), "stop", 20),
                          (json.dumps(valid), "stop", 30))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "policy_no_progress"
    assert len(sent) == 2
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-correction-operation:%'").fetchone()[0] == 1
    assert len(shape_history_rows(repo)) == 1


def test_partial_reduction_continues(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid_one = {**choice, "reason": REASON, "target_ids": ["method"], "extra_note": "x"}
    invalid_two = {**choice, "reason": REASON, "targetIds": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid_one), "stop", 10),
                          (json.dumps(invalid_two), "stop", 20),
                          (json.dumps(valid), "stop", 30))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 3
    assert len(shape_history_rows(repo)) == 2


def test_masked_duplicate_targets_is_progress(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid_one = {**choice, "reason": REASON, "targets": ["method", "method"],
                   "target_ids": ["method"]}
    invalid_two = {**choice, "reason": REASON, "targets": ["method", "method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid_one), "stop", 10),
                          (json.dumps(invalid_two), "stop", 20),
                          (json.dumps(valid), "stop", 30))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 3
    history = shape_history_rows(repo)
    assert len(history) == 2
    assert ["duplicate", "$.targets"] in history[0]["signature"]["defects"]


def test_missing_action_can_be_repaired(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid_one = {key: value for key, value in choice.items()
                   if key not in {"action", "reason"}} | {"target_ids": ["method"]}
    invalid_two = {key: value for key, value in choice.items() if key != "reason"}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid_one), "stop", 10),
                          (json.dumps(invalid_two), "stop", 20),
                          (json.dumps(valid), "stop", 30))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 3
    history = shape_history_rows(repo)
    assert history[0]["signature"]["action"] is None
    assert history[1]["signature"]["action"] == "dispatch"


def test_cross_path_same_defect_does_not_refresh(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    first_b = {**choice, "reason": REASON, "target_ids": ["method"]}
    illegal = {**choice, "targets": ["foreign-target"], "reason": REASON}
    second_b = {**choice, "reason": REASON, "targetIds": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(first_b), "stop", 10),
                          (json.dumps(illegal), "stop", 20),
                          (json.dumps(second_b), "stop", 30),
                          (json.dumps(valid), "stop", 40))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "policy_no_progress"
    assert len(sent) == 3
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    assert len(shape_history_rows(repo)) == 1


def test_cross_path_reduced_defect_continues(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    first_b = {**choice, "reason": REASON, "target_ids": ["method"], "extra_note": "x"}
    illegal = {**choice, "targets": ["foreign-target"], "reason": REASON}
    second_b = {**choice, "reason": REASON, "targetIds": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(first_b), "stop", 10),
                          (json.dumps(illegal), "stop", 20),
                          (json.dumps(second_b), "stop", 30),
                          (json.dumps(valid), "stop", 40))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 4
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 4
    assert len(shape_history_rows(repo)) == 2


def test_broken_binding_is_rejected(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, review_loop=True)
    history = [{"operation_id": "root", "content_fingerprint": "x",
                "signature": {"action": "dispatch", "extra": {}, "defects": []}}]
    with repo.workspace.connection() as db:
        assert find_b_baseline(db, repo, [], "anything") is None
        with pytest.raises(FrameworkError) as failure:
            find_b_baseline(db, repo, history, "orphan")
        assert failure.value.code == "identity_conflict"
    with repo.workspace.transaction() as db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                   ("policy-correction-operation:child",
                    json.dumps({"original_operation_id": "root"})))
        assert find_b_baseline(db, repo, history, "child")["operation_id"] == "root"
        db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)",
                   (repo.run_id, repo.root_task().task_id, "format-op", "root", "{}"))
        assert find_b_baseline(db, repo, history, "format-op")["operation_id"] == "root"
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                   ("policy-correction-operation:cycle-a",
                    json.dumps({"original_operation_id": "cycle-b"})))
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                   ("policy-correction-operation:cycle-b",
                    json.dumps({"original_operation_id": "cycle-a"})))
        with pytest.raises(FrameworkError) as cycle:
            find_b_baseline(db, repo, history, "cycle-a")
        assert cycle.value.code == "identity_conflict"


def test_type_errors_get_diagnosis_not_exception(tmp_path, monkeypatch):
    assignment = {"target_id": "method", "subject_id": "subject-a", "role": "design",
                  "work_kind": "candidate", "input_ids": ["anchor-1"]}
    assignment_contract = PolicyOutputContract(
        [{"action": "dispatch", "assignments": [assignment]}], observation())
    subject_list = {"action": "dispatch", "reason": REASON,
                    "assignments": [{**assignment, "subject_id": ["candidate-a"]}]}
    signature = assignment_contract.structural_defects(subject_list)
    assert any(kind == "invalid" and path.endswith("subject_id")
               for kind, path in (tuple(item) for item in signature["defects"]))
    list_action = {"action": ["dispatch"], "reason": REASON}
    signature = PolicyOutputContract([{"action": "stop"}], observation()).structural_defects(list_action)
    assert signature["defects"]
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "action": ["dispatch"], "reason": REASON}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          (json.dumps(valid), "stop", 20))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2


def test_after_b_malformed_correction_cannot_use_format_repair(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          ('{"action":', "stop", 20))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "format_repair_ineligible"
    assert len(sent) == 2
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0


def test_subprocess_multi_round_recovery_reuses_saved_responses(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    answers = [
        json.dumps({**choice, "reason": REASON, "target_ids": ["method"], "extra_note": "x"}),
        json.dumps({**choice, "reason": REASON, "targetIds": ["method"]}),
        json.dumps({**choice, "reason": REASON}),
    ]
    answers_path = repo.root / "answers.json"
    answers_path.write_text(json.dumps(answers), encoding="utf-8")
    environment = dict(os.environ)
    for name in ("DEEPSEEK_API_KEY", "AUTODL_API_KEY", "EDARA_TEST_LIVE_KEY"):
        environment.pop(name, None)
    environment["LANGSMITH_TRACING"] = "false"
    environment["LANGCHAIN_TRACING_V2"] = "false"
    source = str(Path(__file__).resolve().parents[2] / "src")
    child = subprocess.run(
        [sys.executable, "-c", _CRASH_CHILD, source, str(repo.workspace.root), repo.run_id,
         str(answers_path)],
        env=environment, capture_output=True, text=True, timeout=120)
    assert child.returncode == 79, child.stderr
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    sent = install_sender(monkeypatch)
    calls = AsyncCalls(reopened)
    recovered = turn(reopened, calls, resume=True)
    assert recovered["decision"]["draft"]["action"] == "dispatch"
    assert sent == []
    assert len(calls.rows()) == 3
    with reopened.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0


def test_not_sent_correction_is_not_retried_in_same_turn(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          FrameworkError("not_sent", "connect failed before dispatch"))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "not_sent"
    assert len(sent) == 2
    correction = repo.run_id + ":policy/policy/0/0/decision-correction"
    with repo.workspace.connection() as db:
        row = db.execute("SELECT phase FROM operations WHERE operation_id=?",
                         (correction,)).fetchone()
        assert row is not None and row[0] == "not_sent"
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    assert len(shape_history_rows(repo)) == 1


def test_not_sent_correction_explicit_recovery_sends_only_correction(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          FrameworkError("not_sent", "connect failed before dispatch"))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls)
    assert failure.value.code == "not_sent"
    assert len(sent) == 2
    root = repo.root_task().task_id
    original = root + "/policy/0/0"
    correction = original + "/decision-correction"
    with repo.workspace.connection() as db:
        original_row = db.execute(
            "SELECT phase, send_count, cost FROM operations WHERE operation_id=?",
            (original,)).fetchone()
        correction_row = db.execute(
            "SELECT phase, send_count, cost, hold FROM operations WHERE operation_id=?",
            (correction,)).fetchone()
        assert tuple(original_row) == ("received", 1, 140)
        assert correction_row is not None and correction_row[0] == "not_sent"
        assert correction_row[1] == 1 and correction_row[2] is None
        assert calls.ledger.summary()["spent_microusd"] == 140
        assert calls.ledger.summary()["held_microusd"] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-shape-history:%'").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-selection-correction:%'").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-correction-operation:%'").fetchone()[0] == 1

    clock.advance()
    recovered_sent = install_sender(monkeypatch, (json.dumps(valid), "stop", 20))
    recovered = turn(repo, calls, resume=True)
    assert recovered["decision"]["draft"]["action"] == "dispatch"
    assert len(recovered_sent) == 1
    body = json.dumps(recovered_sent[0].body)
    assert "policy_selection_feedback" in body
    assert "target_ids" in body
    with repo.workspace.connection() as db:
        original_row = db.execute(
            "SELECT phase, send_count, cost FROM operations WHERE operation_id=?",
            (original,)).fetchone()
        correction_row = db.execute(
            "SELECT phase, send_count, cost, hold FROM operations WHERE operation_id=?",
            (correction,)).fetchone()
        assert tuple(original_row) == ("received", 1, 140)
        assert correction_row is not None and correction_row[0] == "received"
        assert correction_row[1] == 2 and correction_row[2] == 180 and correction_row[3] == 0
        assert calls.ledger.summary()["spent_microusd"] == 320
        assert calls.ledger.summary()["held_microusd"] == 0
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 2
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-shape-history:%'").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM metadata WHERE key LIKE 'policy-correction-operation:%'").fetchone()[0] == 1

    before = calls.rows()
    replay = turn(repo, calls, resume=True)
    assert replay["decision"] == recovered["decision"]
    assert len(recovered_sent) == 1
    assert calls.rows() == before
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM consumption").fetchone()[0] == 2


def test_unknown_correction_is_not_resent(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          RuntimeError("socket closed after dispatch"))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    with pytest.raises(RuntimeError):
        turn(repo, calls)
    assert len(sent) == 2
    correction = repo.run_id + ":policy/policy/0/0/decision-correction"
    with repo.workspace.connection() as db:
        row = db.execute("SELECT phase FROM operations WHERE operation_id=?",
                         (correction,)).fetchone()
        assert row is not None and row[0] == "outcome_unknown"
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    blocked = install_sender(monkeypatch)
    with pytest.raises(FrameworkError) as failure:
        turn(repo, calls, resume=True)
    assert failure.value.code == "outcome_unknown"
    assert blocked == []
    assert len(shape_history_rows(repo)) == 1


def test_correction_shares_original_task_and_budget_scope(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    valid = {**choice, "reason": REASON}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          (json.dumps(valid), "stop", 20))
    space_sends(monkeypatch, clock)
    calls = AsyncCalls(repo)
    turn(repo, calls)
    rows = calls.rows()
    assert len(rows) == 2
    root = repo.root_task()
    assert {row["task_id"] for row in rows} == {root.task_id}
    assert root.resources.max_model_calls is None
    assert root.resources.max_tool_calls is None
    with repo.workspace.connection() as db:
        operations = db.execute(
            "SELECT operation_id, task_id, campaign_id FROM operations WHERE kind='model'").fetchall()
        assert len(operations) == 2
        assert {row[1] for row in operations} == {root.task_id}
        assert len({row[2] for row in operations}) == 1
        scopes = db.execute(
            "SELECT operation_id, scope_id FROM operation_scopes WHERE operation_id IN (?,?)",
            (rows[0]["operation_id"], rows[1]["operation_id"])).fetchall()
        by_operation = {}
        for operation_id, scope_id in scopes:
            by_operation.setdefault(operation_id, set()).add(scope_id)
        assert by_operation.get(rows[0]["operation_id"], set()) == (
            by_operation.get(rows[1]["operation_id"], set()))


def test_correction_respects_task_budget_boundary(tmp_path, monkeypatch):
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    choice = acquire_choice(repo)
    invalid = {**choice, "reason": REASON, "target_ids": ["method"]}
    sent = install_sender(monkeypatch, (json.dumps(invalid), "stop", 10),
                          (json.dumps({**choice, "reason": REASON}), "stop", 20))
    from edara.framework.providers import live
    sender = live.send_raw

    async def budgeted(prepared, profile):
        reply = await sender(prepared, profile)
        clock.advance()
        if len(sent) == 1:
            scope_id = repo.root_task().budget_scope_id
            with repo.workspace.transaction() as db:
                db.execute("UPDATE scopes SET limit_microusd=1 WHERE scope_id=?", (scope_id,))
        return reply

    monkeypatch.setattr(live, "send_raw", budgeted)
    calls = AsyncCalls(repo)
    with pytest.raises(AdmissionWait):
        turn(repo, calls)
    assert len(sent) == 1
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM format_repairs").fetchone()[0] == 0
    assert len(shape_history_rows(repo)) == 1


def test_shape_history_identity_conflict_is_rejected(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch, review_loop=True)
    messages = [HumanMessage(content="The explicit public research question")]
    sent = install_sender(monkeypatch, ('{"action":"stop","reason":"Insufficient evidence"}',
                                        "stop", 10))
    calls = AsyncCalls(repo)
    invoke(calls, "original", messages=messages)
    model = repo.live_config().models["policy"]
    model_identity = f"edara-live:{model.profile_id}:{model.model}"
    signature = {"action": "stop", "extra": {}, "defects": [["missing", "$.reason"]]}
    key = shape_history_key(repo, messages)
    with repo.workspace.transaction() as db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                   (key, json.dumps({"schema_version": "edara.policy-shape-history/v1",
                                     "history": [{"operation_id": "original",
                                                  "content_fingerprint": "different",
                                                  "signature": signature}]})))
    with pytest.raises(FrameworkError) as failure:
        asyncio.run(correct(calls, "original", repo.root_task(), messages,
            FrameworkError("invalid_model_output", "structural error"),
            model_identity=model_identity, shape_signature=signature))
    assert failure.value.code == "identity_conflict"
    assert len(sent) == 1


def test_structural_diagnosis_matches_decision_validator_on_corpus():
    contract = PolicyOutputContract(FIRST_OFFERS, observation())
    base = {**FIRST_OFFERS[0], "reason": REASON}
    invalid = [
        {**base, "action": ["dispatch"]},
        {**base, "action": 7},
        {**base, "targets": "method"},
        {**base, "targets": [["method"]]},
        {**base, "role": {"x": 1}},
        {**base, "assignments": "x"},
        {**base, "assignments": [None]},
        {**base, "reason": ["x"]},
        {**base, "cancel_task_ids": "x"},
        {**base, "resolve_gap_ids": [["x"]]},
    ]
    for value in invalid:
        with pytest.raises(ValidationError):
            DecisionDraft.model_validate(value)
        assert contract.structural_defects(value)["defects"]
    DecisionDraft.model_validate(base)
    assert not contract.structural_defects(base)["defects"]
