"""Explicit branch handoff for a real recorded pre-HTTP wait, without failures."""
import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ConfirmedUnsentRecovery
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.providers import live
from edara.framework.runtime.ownership import own_run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.live_repository import create_live_run
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import dump
from test_live_execution import live_workspace, install_sender, invoke, mock_http_sender
from test_live_policy_runtime import turn
from test_live_profile import PARSER
from test_paused_branch_handoff import checkpoint, facts, assert_original, qualify


def paused_transport(tmp_path, monkeypatch, *, error_type=httpx.ConnectError, policy=False, recovery=False):
    repo, frozen, clock = live_workspace(tmp_path, monkeypatch)
    if recovery:
        frozen = frozen.model_copy(update={"confirmed_unsent_recovery": ConfirmedUnsentRecovery(
            policy="edara.confirmed-unsent-recovery/v1")})
        repo = create_live_run(repo.workspace, "opt-in-transport", frozen, PARSER)
    actual_sender = live.send_raw
    calls = AsyncCalls(repo)
    if policy:
        task, role = repo.root_task(), "policy"
    else:
        offer = next(action for action in repo.legal_actions(repo.observe()) if action.get("work_kind") == "acquire")
        choice = {key: value for key, value in offer.items() if key != "acquisition_scope"}
        choice["reason"] = "Acquire evidence for the public scientific question"
        if grant := offer.get("acquisition_scope"):
            choice["acquisition"] = {"gap_ids": grant["gap_ids"], "method": grant["methods"][0],
                "target_ids": [], "expected_change": "Read the authorized source gap"}
        install_sender(monkeypatch, (json.dumps(choice), "stop", 10))
        turn(repo, calls)
        task = next(task for task in repo.tasks() if task.role != "policy")
        role = "summary"
        monkeypatch.setattr(live, "send_raw", actual_sender)
        clock.advance()
    requests = []

    async def connection_failure(request):
        requests.append(request)
        raise error_type("private transport text is not part of the proof", request=request)

    mock_http_sender(monkeypatch, connection_failure)
    operation = task.task_id + ("/policy/0/0" if policy else "/summary/current")
    with pytest.raises(FrameworkError) as error:
        invoke(calls, operation, task=task, role=role)
    assert error.value.code == ("not_sent" if error_type in {httpx.ConnectError, httpx.ConnectTimeout} else "outcome_unknown")
    checkpoint(repo, task)
    with own_run(repo.root):
        pass
    repo.pause(True)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    return repo, frozen, task, calls, requests, operation, clock


def create_successor(repo, frozen, *, explicit=True, expected=None):
    with repo.workspace.connection() as db:
        campaign = repo._info(db)["campaign_id"]
    return create_live_run(repo.workspace, campaign, frozen, PARSER, predecessor_run_id=repo.run_id,
        handoff_paused_predecessor=explicit, expected_predecessor_eligibility=expected)


@pytest.mark.parametrize("error_type,policy", [(httpx.ConnectError, True), (httpx.ConnectTimeout, False)])
def test_proven_unsent_wait_handoff_preserves_original_branch_and_creates_no_failure(tmp_path, monkeypatch, error_type, policy):
    repo, frozen, task, calls, requests, operation, _ = paused_transport(tmp_path, monkeypatch,
        error_type=error_type, policy=policy)
    original = facts(repo)
    with pytest.raises(FrameworkError):
        qualify(repo)
    with pytest.raises(FrameworkError):
        create_successor(repo, frozen, explicit=False)
    proof = qualify(repo, True)
    assert proof["predecessor_kind"] == "paused_engineering"
    assert proof["proof"]["engineering_failures"] == []
    waits = proof["proof"]["transport_waits"]
    assert len(waits) == 1 and waits[0]["operation_id"] == operation and waits[0]["task_id"] == task.task_id
    assert waits[0]["diagnostic"] == {"rule_version": "edara.connect-before-http/v1",
        "phase": "connect", "exception_class": error_type.__name__}
    before = calls.ledger.row(operation)
    assert before["send_count"] == 1 and before["cost_microusd"] is None and before["reserved_microusd"] == 0
    assert before["response"] is None and "raw_response" not in before
    assert_original(repo, original)
    child = create_successor(repo, frozen, expected=proof)
    assert child.live_config() == frozen and len(requests) == 1 and AsyncCalls(child).rows() == []
    assert_original(repo, original)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "historical"
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (child.run_id,)).fetchone()[0] == "current"
        stored = json.loads(db.execute("SELECT value FROM metadata WHERE key=?", ("paused-branch-predecessor:" + child.run_id,)).fetchone()[0])
        assert stored == proof["proof"]
    with pytest.raises(FrameworkError) as refused:
        ResourceLedger(repo).claim(operation)
    assert refused.value.code == "historical_run" and len(requests) == 1
    with pytest.raises(FrameworkError):
        create_successor(repo, frozen, expected=proof)
    assert_original(repo, original)


def test_bounded_recovery_annotation_retains_the_original_pre_http_proof(tmp_path, monkeypatch):
    repo, frozen, _, calls, requests, operation, _ = paused_transport(tmp_path, monkeypatch, recovery=True)
    original = facts(repo)
    proof = qualify(repo, True)
    diagnostic = proof["proof"]["transport_waits"][0]["diagnostic"]
    assert diagnostic["confirmed_unsent_recovery"]["failed_send_count"] == 1
    assert json.loads(diagnostic["original_diagnostic"])["rule_version"] == "edara.connect-before-http/v1"
    child = create_successor(repo, frozen, expected=proof)
    assert AsyncCalls(child).rows() == [] and len(requests) == 1
    assert calls.ledger.row(operation)["phase"] == "not_sent"
    assert_original(repo, original)


@pytest.mark.parametrize("diagnostic", [
    "ConnectError happened before sending",
    {"rule_version": "edara.connect-before-http/v1", "phase": "write", "exception_class": "ConnectError"},
    {"rule_version": "edara.connect-before-http/v1", "phase": "connect", "exception_class": "WriteTimeout"},
    {"rule_version": "edara.connect-before-http/v1", "phase": "connect", "exception_class": "ConnectError", "inferred": True},
])
def test_unproven_not_sent_diagnostics_cannot_authorize_handoff(tmp_path, monkeypatch, diagnostic):
    repo, frozen, _, _, requests, operation, _ = paused_transport(tmp_path, monkeypatch)
    reason = diagnostic if isinstance(diagnostic, str) else dump(diagnostic)
    # An adversarial persisted diagnostic must not become a transport proof.
    with repo.workspace.transaction() as db:
        db.execute("UPDATE operations SET diagnostic=? WHERE operation_id=?", (reason, operation))
        db.execute("UPDATE attempts SET diagnostic=? WHERE operation_id=?", (reason, operation))
    original = facts(repo)
    with pytest.raises(FrameworkError) as refused:
        qualify(repo, True)
    assert refused.value.code == "research_predecessor_unavailable"
    with pytest.raises(FrameworkError):
        create_successor(repo, frozen)
    assert_original(repo, original)
    assert len(requests) == 1


@pytest.mark.parametrize("changed", ["cancelled_task", "prepared_fingerprint", "attempt_diagnostic", "higher_attempt"])
def test_unsent_wait_requires_current_task_and_exact_request_attempt(tmp_path, monkeypatch, changed):
    repo, frozen, task, _, _, operation, _ = paused_transport(tmp_path, monkeypatch)
    with repo.workspace.transaction() as db:
        if changed == "cancelled_task":
            db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id))
        elif changed == "attempt_diagnostic":
            db.execute("UPDATE attempts SET diagnostic='different diagnostic' WHERE operation_id=?", (operation,))
        elif changed == "higher_attempt":
            db.execute("INSERT INTO attempts VALUES (?,2,'dispatching',NULL)", (operation,))
        else:
            raw = db.execute("SELECT request_ref FROM operations WHERE operation_id=?", (operation,)).fetchone()[0]
            request = repo.blobs.get(ScopedBlob.model_validate_json(raw))
            request["prepared_call"]["request_fingerprint"] = "0" * 64
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(repo.blobs.put(request)), operation))
    original = facts(repo)
    with pytest.raises(FrameworkError):
        qualify(repo, True)
    with pytest.raises(FrameworkError):
        create_successor(repo, frozen)
    assert_original(repo, original)


def test_historical_unsent_operation_is_not_a_current_transport_block(tmp_path, monkeypatch):
    repo, frozen, task, calls, _, _, clock = paused_transport(tmp_path, monkeypatch)
    repo.pause(False)
    clock.advance()
    sent = install_sender(monkeypatch, ('{"kind":"working_summary","notes":"A later completed operation."}', "stop", 10))
    invoke(calls, task.task_id + "/summary/later", task=task, role="summary")
    repo.pause(True)
    original = facts(repo)
    with pytest.raises(FrameworkError):
        qualify(repo, True)
    assert len(sent) == 1
    assert_original(repo, original)


def test_unconfirmed_transport_outcome_keeps_hold_and_cannot_hand_off(tmp_path, monkeypatch):
    repo, frozen, _, calls, requests, operation, _ = paused_transport(tmp_path, monkeypatch, error_type=httpx.ReadTimeout)
    original = facts(repo)
    assert calls.ledger.row(operation)["reserved_microusd"] > 0
    with pytest.raises(FrameworkError):
        qualify(repo, True)
    with pytest.raises(FrameworkError):
        create_successor(repo, frozen)
    assert_original(repo, original)
    assert len(requests) == 1


def test_healthy_ordinary_pause_remains_ineligible(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    with own_run(repo.root):
        pass
    repo.pause(True)
    with pytest.raises(FrameworkError) as refused:
        qualify(repo, True)
    assert refused.value.code == "research_predecessor_unavailable"


def test_transport_proof_change_is_rejected_before_branch_mutation(tmp_path, monkeypatch):
    repo, frozen, _, calls, requests, operation, _ = paused_transport(tmp_path, monkeypatch)
    expected = qualify(repo, True)
    amount = calls.ledger.summary()
    changed = {**json.loads(calls.ledger.row(operation)["diagnostic"]), "exception_class": "ConnectTimeout"}
    with repo.workspace.transaction() as db:
        db.execute("UPDATE operations SET diagnostic=? WHERE operation_id=?", (dump(changed), operation))
        db.execute("UPDATE attempts SET diagnostic=? WHERE operation_id=?", (dump(changed), operation))
    original = facts(repo)
    assert qualify(repo, True) != expected and calls.ledger.summary() == amount
    with pytest.raises(FrameworkError) as refused:
        create_successor(repo, frozen, expected=expected)
    assert refused.value.code == "predecessor_snapshot_changed"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (repo.run_id,)).fetchone()[0] == "current"
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'paused-branch-predecessor:%'").fetchone()[0] == 0
    assert_original(repo, original)
    assert len(requests) == 1
