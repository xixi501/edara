"""Production scheduling has control/budget boundaries, not numbered windows."""
from __future__ import annotations

import json

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService, RuntimeControlError
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import PROTOCOL
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.science_models import MandatePolicy
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher, decision_for
from tests.framework.test_research_versions import research


def _old_run(db, policy=None):
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    execution = runtime.submit({"kind": "policy"}, idempotency_key="historical-policy",
        source="system", actor="fixture", budget_microusd=100_000,
        config={"mode": "fake", "policy_protocol": PROTOCOL, "max_steps": 10, "auto_continue": False})
    loop = PolicyLoop(db.path.parent, policy, TracingDispatcher(db.path.parent, mode="fake"),
        mode="fake", run_id="policy-historical", execution_id=execution["execution_id"], audit_model=policy)
    loop._record_run()
    return loop, runtime, execution


def _historical_step(db, run_id, number, *, stale=False):
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
        "observation_json,action,decision_json,status,error,cost_microusd,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,0,'historical')",
        (f"old-step-{number}", run_id, number, f"step:{number}", "historical", "{}", "inspect",
         "{}" if stale else '{"action":"inspect"}', "stale" if stale else "done", "original failure" if stale else None))
    db.conn.commit()


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_numbering_can_cross_one_hundred_and_still_obeys_user_control(research, control):
    db, _, _ = research
    loop, runtime, execution = _old_run(db)
    try:
        with execution_scope(loop.db, kind="policy", execution_id=execution["execution_id"]):
            schedule = loop._step_numbers()
            for number in range(105):
                assert next(schedule) == number
                _historical_step(loop.db, loop.run_id, number, stale=number == 1)
            state = runtime.get_execution(execution["execution_id"])
            runtime.control(execution["execution_id"], control, expected_control_revision=state["control_revision"],
                idempotency_key="explicit-user-control", reason="The user ends the offline numbering exercise.")
            with pytest.raises(RuntimeControlError):
                next(schedule)
        assert not db.fetchone("SELECT 1 FROM calls")
        assert not db.fetchone("SELECT 1 FROM policy_checkpoints")
        assert runtime.get_execution(execution["execution_id"])["config"] == execution["config"]
    finally:
        loop.db.close()


def test_old_checkpoint_does_not_require_a_tenth_decision(research):
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"])
    policy = ObservingPolicy(lambda view: decision_for(view, "request_user_input", parameters={
        "status": "needs_resources", "question": "Which authorized dataset should resolve the open sampling question?",
        "independent_work_remaining": False}))
    loop, runtime, execution = _old_run(db, policy)
    for number in range(10):
        _historical_step(db, loop.run_id, number, stale=number == 1)
    checkpoint = {"window_id": "old-window", "execution_id": execution["execution_id"],
                  "completed_steps": 9, "decisions": 10, "next_step": 10, "output_waiting_steps": 0}
    db.execute("INSERT INTO policy_checkpoints VALUES(?,?,?,'historical')",
               ("old-checkpoint", loop.run_id, json.dumps(checkpoint)))
    db.execute("INSERT INTO policy_science_execution_windows VALUES(?,?,NULL,?,'historical')",
               ("old-window", execution["execution_id"], json.dumps({"step_limit": 10, "mandate_version": mandate["version_id"]})))
    db.conn.commit()
    originals = [dict(x) for x in db.fetchall("SELECT * FROM policy_steps ORDER BY step")]
    money = runtime.budget()
    result = loop.run()
    assert result["status"] == "needs_resources", result
    assert len(policy.observations) == 1 and not policy.audited  # A user resource question needs no paid action audit.
    assert db.fetchone("SELECT step FROM policy_steps WHERE step=10")["step"] == 10
    assert [dict(x) for x in db.fetchall("SELECT * FROM policy_steps WHERE step<10 ORDER BY step")] == originals
    assert json.loads(db.fetchone("SELECT receipt_json FROM policy_checkpoints")["receipt_json"]) == checkpoint
    assert db.fetchone("SELECT COUNT(*) n FROM policy_checkpoints")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_execution_windows")["n"] == 1
    assert runtime.budget() == money
    assert runtime.get_execution(execution["execution_id"])["config"] == execution["config"]


def test_unfunded_execution_stops_before_buying_another_decision(research):
    db, _, _ = research
    class NoPurchase:
        def select(self, *args, **kwargs):
            raise AssertionError("An unfunded execution cannot buy a Policy decision")
    loop = PolicyLoop(db.path.parent, NoPurchase(), None, mode="fake", budget_microusd=0)
    result = loop.run()
    assert result["status"] == "paused_budget", result
    assert not db.fetchone("SELECT 1 FROM calls")
    assert not db.fetchone("SELECT 1 FROM policy_steps")


def test_new_mandate_has_no_window_count_and_old_metadata_does_not_change_science():
    from edara.framework.policy.research_observation import scientific_binding
    assert "execution_window_steps" not in MandatePolicy().model_dump(mode="json")
    assert "execution_window_steps" not in MandatePolicy(execution_window_steps=10).model_dump(mode="json")
    assert scientific_binding({"mandate": {"version_id": "m1", "execution_window_steps": 10}}) == scientific_binding({"mandate": {"version_id": "m1"}})
