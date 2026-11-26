from __future__ import annotations

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context, effect_precondition, execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.bridge import APIBridge
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from tests.framework.test_execution_operations import _raw
from tests.framework.test_experiment_bridge import protocol
from tests.framework.test_experiment_effects import db, job
from tests.framework.test_generic_capacity import generic_profile


def test_maximum_slot_freezes_identity_and_replays_after_reopen_without_requote(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    plan = protocol()
    for node in plan["nodes"]:
        node["profile"] = generic_profile().model_dump(mode="json")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content='{"value":7,"optional":null}')

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=300000):
        result = APIBridge(db, plan).invoke("a", job_id=job(db), unit_id="u1", condition="c1")
    original = OperationService(db.conn).get(result["operation_id"])
    assert original["prepared"]["capacity_decision"]["budget_snapshot"]["operation_id"] == result["operation_id"]
    total = RuntimeService(db.conn).budget("topic")["settled_cost_microusd"]

    def forbid_quote(*args, **kwargs):
        raise AssertionError("An existing slot must reuse its original quote")

    monkeypatch.setattr(LiveModelClient, "prepare_json", forbid_quote)
    monkeypatch.setattr(LiveModelClient, "capacity_snapshot", forbid_quote)
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    reopened = Database(db.path)
    try:
        # Saved output is usable under a smaller execution budget, without a
        # credential lookup, a new allocation, or paying its original quote again.
        with execution_scope(reopened, kind="experiment", config={"mode": "live"}, budget_microusd=1):
            replay = APIBridge(reopened, plan).invoke("a", job_id=job(reopened, "reopened"), unit_id="u1", condition="c1")
        saved = OperationService(reopened.conn).get(result["operation_id"])
        assert replay == result and len(sent) == 1
        assert saved["request"] == original["request"] and saved["raw"] == original["raw"]
        assert len(saved["attempts"]) == 1
        assert RuntimeService(reopened.conn).budget("topic")["settled_cost_microusd"] == total
    finally:
        reopened.close()


def test_unknown_slot_does_not_resend_or_borrow_another_slot_raw(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        if len(sent) == 1:
            return _raw(prepared, content='{"value":1}')
        raise FrameworkError("connection_lost", "Response was lost after send")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        parent = job(db)
        bridge = APIBridge(db, protocol())
        known = bridge.invoke("a", job_id=parent, unit_id="u1", condition="c1")
        for _ in range(2):
            with pytest.raises(FrameworkError) as error:
                APIBridge(db, protocol()).invoke("a", job_id=parent, unit_id="u2", condition="c1")
            assert error.value.code == "outcome_unknown"
        unknown = OperationService(db.conn).get(bridge._operation_id("a", 0, "u2", "c1"))
        assert unknown["raw"] is None and len(unknown["attempts"]) == 1
        assert OperationService(db.conn).get(known["operation_id"])["raw"] is not None
        assert RuntimeService(db.conn).budget("topic")["unknown_hold_microusd"] > 0
        assert len(sent) == 2


def test_captured_subject_survives_interruption_before_processing(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content='{"value":9}')

    capture = OperationService.capture_raw

    def interrupted(self, *args, **kwargs):
        capture(self, *args, **kwargs)
        raise FrameworkError("fixture_interrupted", "Captured before consumer restart")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    monkeypatch.setattr(OperationService, "capture_raw", interrupted)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        bridge = APIBridge(db, protocol())
        with pytest.raises(FrameworkError, match="consumer restart"):
            bridge.invoke("a", job_id=job(db), unit_id="u1", condition="c1")
        identity = bridge._operation_id("a", 0, "u1", "c1")
        original = OperationService(db.conn).get(identity)
        assert original["raw"] is not None and original["processing"] is None
    monkeypatch.setattr(OperationService, "capture_raw", capture)
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    reopened = Database(db.path)
    try:
        with execution_scope(reopened, kind="experiment", config={"mode": "live"}, budget_microusd=1):
            result = APIBridge(reopened, protocol()).invoke("a", job_id=job(reopened, "recovered"), unit_id="u1", condition="c1")
        saved = OperationService(reopened.conn).get(identity)
        assert result["result"] == {"value": 9}
        assert saved["raw"] == original["raw"] and len(sent) == len(saved["attempts"]) == 1
        assert reopened.fetchone(
            "SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_settlement' AND json_extract(result_json,'$.operation_id')=?",
            (identity,),
        )["n"] == 1
    finally:
        reopened.close()


def test_same_run_resume_finishes_blocked_consumer_without_erasing_original_facts(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        context = current_context(db.conn)
        RuntimeService(db.conn).control(context["execution_id"], "pause", expected_control_revision=0,
                                       idempotency_key="fixture-pause")
        return _raw(prepared, content='{"value":9}')

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with pytest.raises(FrameworkError) as error:
        with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000) as execution:
            parent = job(db)
            bridge = APIBridge(db, protocol())
            bridge.invoke("a", job_id=parent, unit_id="u1", condition="c1")
    assert error.value.code in {"runtime_paused", "runtime_control_changed"}
    identity = bridge._operation_id("a", 0, "u1", "c1")
    original = OperationService(db.conn).get(identity)
    child = db.fetchone("SELECT * FROM jobs WHERE job_id=?", (original["job_id"],))
    assert child["status"] == "blocked" and child["error"]
    runtime = RuntimeService(db.conn)
    paused = runtime.get_execution(execution["execution_id"])
    assert paused["status"] == "paused"
    total = runtime.budget("topic")["settled_cost_microusd"]
    runtime.control(execution["execution_id"], "resume", expected_control_revision=paused["control_revision"],
                    idempotency_key="fixture-resume")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    reopened = Database(db.path)
    try:
        with execution_scope(reopened, kind="experiment", execution_id=execution["execution_id"]):
            result = APIBridge(reopened, protocol()).invoke("a", job_id=parent, unit_id="u1", condition="c1")
        current = reopened.fetchone("SELECT * FROM jobs WHERE job_id=?", (original["job_id"],))
        saved = OperationService(reopened.conn).get(identity)
        assert result["result"] == {"value": 9} and current["status"] == "done"
        assert current["error"] == child["error"]
        assert saved["raw"] == original["raw"] and saved["attempts"] == original["attempts"]
        assert len(sent) == 1 and RuntimeService(reopened.conn).budget("topic")["settled_cost_microusd"] == total
    finally:
        reopened.close()


def test_bridge_rechecks_dependencies_before_child_receipt_publication(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    changed = False

    def check():
        assert db.conn.in_transaction
        if changed:
            raise FrameworkError("stale_snapshot", "Dependencies changed while model was responding")

    async def send(prepared, profile):
        nonlocal changed
        changed = True
        return _raw(prepared, content='{"value":9}')

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        bridge = APIBridge(db, protocol())
        with effect_precondition(db.conn, check), pytest.raises(FrameworkError, match="Dependencies changed"):
            bridge.invoke("a", job_id=job(db), unit_id="u1", condition="c1")
        saved = OperationService(db.conn).get(bridge._operation_id("a", 0, "u1", "c1"))
        assert saved["raw"] is not None and len(saved["attempts"]) == 1
        assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (saved["job_id"],))["status"] == "blocked"


def test_bridge_does_not_overwrite_a_different_completed_child_result(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")

    async def send(prepared, profile):
        return _raw(prepared, content='{"value":9}')

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        bridge, parent = APIBridge(db, protocol()), job(db)
        result = bridge.invoke("a", job_id=parent, unit_id="u1", condition="c1")
        saved = OperationService(db.conn).get(result["operation_id"])
        # Simulate a conflicting persisted projection; it must remain visible.
        db.execute("UPDATE jobs SET result='{}' WHERE job_id=?", (saved["job_id"],))
        db.conn.commit()
        with pytest.raises(FrameworkError) as error:
            bridge.invoke("a", job_id=parent, unit_id="u1", condition="c1")
        assert error.value.code == "bridge_receipt_conflict"
        child = db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (saved["job_id"],))
        assert child["status"] == "done" and child["result"] == "{}"
        assert len(OperationService(db.conn).get(result["operation_id"])["attempts"]) == 1


def test_bridge_complete_quote_is_admitted_before_first_send(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")

    async def forbidden(*args, **kwargs):
        raise AssertionError("Insufficient budget cannot send")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", forbidden)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=1):
        bridge = APIBridge(db, protocol())
        with pytest.raises(FrameworkError) as error:
            bridge.invoke("a", job_id=job(db), unit_id="u1", condition="c1")
        assert error.value.code == "budget_exceeded"
        saved = OperationService(db.conn).get(bridge._operation_id("a", 0, "u1", "c1"))
        assert saved["prepared"]["quote"]["cost_bound_microusd"] > 1
        assert saved["attempts"] == [] and saved["raw"] is None
        assert RuntimeService(db.conn).budget("topic")["outstanding_hold_microusd"] == 0


@pytest.mark.parametrize("boundary", ["prepared", "received"])
def test_bridge_pause_keeps_receipts_and_blocks_send_or_publication(db, monkeypatch, boundary):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []

    def pause():
        context = current_context(db.conn)
        RuntimeService(db.conn).control(context["execution_id"], "pause", expected_control_revision=0,
                                       idempotency_key="fixture-pause")

    original = OperationService.prepare

    def prepare(self, *args, **kwargs):
        value = original(self, *args, **kwargs)
        if boundary == "prepared":
            pause()
        return value

    async def send(prepared, profile):
        sent.append(prepared)
        if boundary == "received":
            pause()
        return _raw(prepared, content='{"value":3}')

    monkeypatch.setattr(OperationService, "prepare", prepare)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        bridge = APIBridge(db, protocol())
        with pytest.raises(FrameworkError) as error:
            bridge.invoke("a", job_id=job(db), unit_id="u1", condition="c1")
        assert error.value.code in {"runtime_paused", "runtime_control_changed"}
        saved = OperationService(db.conn).get(bridge._operation_id("a", 0, "u1", "c1"))
        assert len(sent) == len(saved["attempts"]) == (boundary == "received")
        assert (saved["raw"] is not None) == (boundary == "received")
        assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (saved["job_id"],))["status"] != "done"
        if boundary == "received":
            assert OperationService(db.conn).bound_result(saved["operation_id"])["result"] == {"value": 3}
            assert RuntimeService(db.conn).budget("topic")["settled_cost_microusd"] > 0


@pytest.mark.parametrize("change", ["input", "profile"])
def test_existing_slot_rejects_changed_input_or_profile_across_execution(db, monkeypatch, change):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        return _raw(prepared, content='{"value":3}')

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        result = APIBridge(db, protocol()).invoke("a", job_id=job(db), unit_id="u1", condition="c1")
    original = OperationService(db.conn).get(result["operation_id"])
    changed = protocol()
    if change == "input":
        changed["nodes"][0]["user"] = "Different scientific input"
    else:
        changed["nodes"][0]["profile"]["parameters"]["temperature"] = 0.5
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        with pytest.raises(FrameworkError) as error:
            APIBridge(db, changed).invoke("a", job_id=job(db, "changed"), unit_id="u1", condition="c1")
        assert error.value.code == "operation_identity_conflict"
        saved = OperationService(db.conn).get(result["operation_id"])
        assert saved["request"] == original["request"] and saved["raw"] == original["raw"]
        assert len(sent) == len(saved["attempts"]) == 1
