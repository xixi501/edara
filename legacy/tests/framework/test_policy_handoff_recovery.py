"""Real Policy graph recovery across the format-to-selection handoff, offline."""
import json

import pytest

from edara.framework.domain.workspace import DecisionDraft
from edara.framework.providers import live
from edara.framework.storage import policy_feedback
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import ProposalRepository
from edara.framework.storage.workspace import Workspace
from test_live_execution import install_sender, live_workspace
from test_live_policy_contract import REASON
from test_live_policy_runtime import turn


class InterruptedHandoff(RuntimeError):
    pass


def _snapshot(repo):
    with repo.workspace.connection() as db:
        attempts = json.loads(db.execute(
            "SELECT data FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone()[0])
        feedback = {row["key"]: json.loads(row["value"]) for row in db.execute(
            "SELECT key,value FROM metadata WHERE key LIKE 'policy-%' ORDER BY key")}
        consumption = [tuple(row) for row in db.execute(
            "SELECT operation_id,owner_id FROM consumption WHERE run_id=? ORDER BY operation_id",
            (repo.run_id,))]
        decisions = [tuple(row) for row in db.execute(
            "SELECT decision_id,data FROM decisions WHERE run_id=?", (repo.run_id,))]
    return attempts, feedback, consumption, decisions


@pytest.mark.parametrize("boundary", [
    "before_feedback", "feedback_bound_before_send", "feedback_response_saved",
])
def test_policy_illegal_handoff_recovers_from_persisted_graph(tmp_path, monkeypatch, boundary):
    # Two is the frozen maximum: the final illegal result must hand off even
    # after the format-attempt allowance is exhausted.
    repo, _, clock = live_workspace(tmp_path, monkeypatch, format_repairs=2, review_loop=True)
    offer = next(a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire")
    legal = {key: value for key, value in offer.items() if key != "acquisition_scope"}
    if grant := offer.get("acquisition_scope"):
        legal["acquisition"] = {"gap_ids": list(grant["gap_ids"]), "method": grant["methods"][0],
            "target_ids": [], "expected_change": "Resolve the authorized source gap."}
    legal["reason"] = REASON
    illegal = {"action": "dispatch", "targets": ["foreign-target"],
               "role": "evidence", "work_kind": "acquire", "reason": REASON}
    original = f"{repo.root_task().task_id}/policy/0/0"
    first = original + "/format-repair"
    second = original + "/format-repair-2"
    correction = second + "/decision-correction"
    expected = {original, first, second, correction}
    sent = install_sender(monkeypatch,
        ("```json\n" + json.dumps(illegal) + "\n```", "stop", 10),
        (json.dumps({key: value for key, value in illegal.items() if key != "reason"}), "stop", 20),
        (json.dumps(illegal), "stop", 20),
        (json.dumps(legal), "stop", 20))
    recorded_send = live.send_raw

    async def advancing_send(prepared, profile):
        clock.advance()
        return await recorded_send(prepared, profile)

    monkeypatch.setattr(live, "send_raw", advancing_send)
    with repo.workspace.connection() as db:
        initial_scopes = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
    initial_budget = AsyncCalls(repo).ledger.summary()["limit_microusd"]
    interrupted = []

    def fault(at, operation_id):
        if boundary == "feedback_response_saved" and at == "after_response_saved" and operation_id == correction:
            interrupted.append(operation_id)
            raise InterruptedHandoff(boundary)

    calls = AsyncCalls(repo, fault=fault)
    with monkeypatch.context() as interruption:
        if boundary == "before_feedback":
            async def before_feedback(*args, **kwargs):
                assert args[1] == second
                assert args[4].code == "illegal_action"
                interrupted.append(args[1])
                raise InterruptedHandoff(boundary)

            interruption.setattr(policy_feedback, "correct", before_feedback)
        elif boundary == "feedback_bound_before_send":
            invoke = calls.invoke

            async def before_send(operation_id, *args, **kwargs):
                if operation_id == correction:
                    interrupted.append(operation_id)
                    raise InterruptedHandoff(boundary)
                return await invoke(operation_id, *args, **kwargs)

            interruption.setattr(calls, "invoke", before_send)
        with pytest.raises(InterruptedHandoff, match=boundary):
            turn(repo, calls)

    assert len(interrupted) == 1
    attempts, feedback, consumption, decisions = _snapshot(repo)
    assert [(item["operation_id"], item["code"]) for item in attempts["attempts"]] == [
        (first, "invalid_model_output"), (second, "illegal_action")]
    assert attempts["max_attempts"] == 2
    assert consumption == decisions == []
    assert not any(key.startswith("policy-shape-history:") for key in feedback)
    if boundary == "before_feedback":
        assert feedback == {}
    else:
        assert len(feedback) == 2
        binding = feedback["policy-correction-operation:" + correction]
        assert binding["operation_id"] == correction and binding["original_operation_id"] == second
        assert binding["error_code"] == "illegal_action"
    before_rows = {row["operation_id"]: row for row in calls.rows()}
    assert set(before_rows) == (expected if boundary == "feedback_response_saved" else expected - {correction})
    for operation_id in (original, first, second):
        assert before_rows[operation_id]["phase"] == "received"
        assert before_rows[operation_id]["send_count"] == 1
        assert before_rows[operation_id]["reserved_microusd"] == 0
    assert calls.ledger.summary()["spent_microusd"] == 500
    if boundary == "feedback_response_saved":
        saved = before_rows[correction]
        assert saved["phase"] == "received_unsettled" and saved["raw_response"]
        assert saved["cost_microusd"] is None and saved["reserved_microusd"] > 0
    else:
        assert calls.ledger.summary()["held_microusd"] == 0
    assert len(sent) == (4 if boundary == "feedback_response_saved" else 3)

    # Reopen the repository and saver, resuming the interrupted node from its
    # persisted checkpoint. No request/response from the first graph is reused
    # as an in-memory return value.
    reopened = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    recovered_calls = AsyncCalls(reopened)
    result = turn(reopened, recovered_calls, resume=True)
    assert result["decision"]["draft"] == DecisionDraft.model_validate(legal).model_dump(mode="json")
    assert result["decision"]["admission_status"] == "admitted"
    assert len(sent) == 4
    final_attempts, final_feedback, consumed, committed = _snapshot(reopened)
    assert final_attempts == attempts
    assert len(final_feedback) == 2
    assert final_feedback["policy-correction-operation:" + correction]["original_operation_id"] == second
    assert sum(key.startswith("policy-selection-correction:") for key in final_feedback) == 1
    assert all(final_feedback[key] == value for key, value in feedback.items())
    assert len(committed) == 1
    assert len(consumed) == 4 and {operation_id for operation_id, _ in consumed} == expected
    assert len({owner for _, owner in consumed}) == 1
    assert {owner for _, owner in consumed} == {committed[0][0]}
    final_rows = {row["operation_id"]: row for row in recovered_calls.rows()}
    assert set(final_rows) == expected
    assert {identity: row["cost_microusd"] for identity, row in final_rows.items()} == {
        original: 140, first: 180, second: 180, correction: 180}
    for row in final_rows.values():
        assert row["phase"] == "received" and row["send_count"] == 1
        assert row["reserved_microusd"] == 0 and not row["slot_active"]
        assert len(row["consumed_by"]) == 1
    for operation_id, before in before_rows.items():
        assert final_rows[operation_id]["request"] == before["request"]
        assert final_rows[operation_id]["raw_response"] == before["raw_response"]
    summary = recovered_calls.ledger.summary()
    assert summary["spent_microusd"] == 680 and summary["held_microusd"] == 0
    assert summary["limit_microusd"] == initial_budget
    with reopened.workspace.connection() as db:
        final_scopes = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
    # Dispatch adds a worker scope, without changing any pre-existing authority.
    assert set(initial_scopes) <= set(final_scopes)
    snapshot = _snapshot(reopened)
    rows_before_replay = recovered_calls.rows()
    replayed = ProposalRepository(Workspace(repo.workspace.root, clock=clock), repo.run_id)
    replay_calls = AsyncCalls(replayed)
    assert turn(replayed, replay_calls, resume=True)["decision"] == result["decision"]
    assert _snapshot(replayed) == snapshot
    assert replay_calls.rows() == rows_before_replay
    assert replay_calls.ledger.summary() == summary and len(sent) == 4
