from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.experiments.bridge import APIBridge, EXPERIMENT_SUBJECT_OUTPUT
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_experiment_effects import db, job


def protocol():
    profile = _profile().model_dump(mode="json")
    return {"commitment_id": "commitment", "unit_ids": ["u1", "u2"], "conditions": ["c1"], "repetitions": 1,
        "unit_inputs": {"u1": {"visible": 1}, "u2": {"visible": 2}}, "nodes": [
            {"node_id": "a", "system": "System {condition}", "user": "Evaluate {unit_id}", "profile": profile, "max_calls": 2},
            {"node_id": "b", "system": "Review", "user": "Use previous result", "profile": profile, "dependencies": ["a"], "max_calls": 2}]}


def test_bridge_real_r2_calls_reuse_raw_and_project_only_same_slot_dependencies(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []
    async def send(prepared, profile):
        identity = db.fetchone("SELECT operation_id FROM execution_operations WHERE json_extract(prepared_json,'$.request_fingerprint')=?", (prepared.request_fingerprint,))["operation_id"]
        operation = OperationService(db.conn).get(identity)
        assert operation["request"]["output_contract"] == EXPERIMENT_SUBJECT_OUTPUT.model_dump(mode="json", by_alias=True)
        assert operation["prepared"] == prepared.model_dump(mode="json")
        assert operation["attempts"][0]["held_microusd"] == prepared.quote.cost_bound_microusd
        assert operation["raw"] is None
        sent.append(prepared)
        return _raw(prepared, content='{"answer":7}')
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live", "experiment_model_profiles": {"v1": _profile().model_dump(mode="json")}}, budget_microusd=100000):
        identity = job(db)
        bridge = APIBridge(db, protocol())
        with pytest.raises(FrameworkError, match="upstream"):
            bridge.invoke("b", job_id=identity, unit_id="u1", condition="c1")
        first = bridge.invoke("a", job_id=identity, unit_id="u1", condition="c1")
        assert bridge.invoke("a", job_id=identity, unit_id="u1", condition="c1") == first
        with pytest.raises(FrameworkError, match="upstream"):
            bridge.invoke("b", job_id=identity, unit_id="u2", condition="c1")
        second = bridge.invoke("b", job_id=identity, unit_id="u1", condition="c1")
        actual = OperationService(db.conn).get(second["operation_id"])
        prompt = json.loads(actual["request"]["user"])
        assert prompt["dependencies"] == {"a": {"answer": 7}} and prompt["unit_material"] == {"visible": 1}
        assert len(sent) == 2
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 2
        with pytest.raises(FrameworkError, match="Undeclared"):
            bridge.invoke("a", job_id=identity, unit_id="u3", condition="c1")


def test_bridge_file_exchange_never_accepts_code_supplied_prompt_or_profile(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []
    async def send(prepared, profile):
        sent.append(1)
        return _raw(prepared, content='{"answer":1}')
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    request = {"node_id": "a", "unit_id": "u1", "condition": "c1", "repetition": 0}
    responses = []
    backend = SimpleNamespace(_request=lambda identity: ({}, SimpleNamespace(commitment_id="commitment", task_kind="experiment")),
        exchange_read=lambda identity: request, exchange_write=lambda identity, result: responses.append(result))
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        identity = job(db)
        bridge = APIBridge(db, protocol())
        bridge.exchange(backend, "effect", job_id=identity)
        bridge.exchange(backend, "effect", job_id=identity)
        assert len(sent) == 1 and len(responses) == 2 and responses[0] == responses[1]
        request["system"] = "arbitrary unreviewed prompt"
        with pytest.raises(FrameworkError, match="declared schedule slot"):
            bridge.exchange(backend, "effect", job_id=identity)
        assert len(sent) == 1


def test_cross_run_bridge_reuses_original_operation_and_adds_consumer_receipt(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []
    async def send(prepared, profile):
        sent.append(1)
        return _raw(prepared, content='{"answer":1}')
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        original = APIBridge(db, protocol()).invoke("a", job_id=job(db, "first"), unit_id="u1", condition="c1")
    original_job = db.fetchone("SELECT job_id FROM execution_operations WHERE operation_id=?", (original["operation_id"],))["job_id"]
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        result = APIBridge(db, protocol()).invoke("a", job_id=job(db, "second"), unit_id="u1", condition="c1")
        assert result == original and len(sent) == 1
    assert db.fetchone("SELECT job_id FROM execution_operations WHERE operation_id=?", (original["operation_id"],))["job_id"] == original_job
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_continuation'")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_bridge_precondition_is_rechecked_in_model_claim_transaction(db, monkeypatch):
    from edara.framework.execution.context import effect_precondition
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    sent = []
    async def send(prepared, profile):
        sent.append(1)
        return _raw(prepared)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    def check():
        assert db.conn.in_transaction
        raise FrameworkError("stale_snapshot", "Plan changed before model dispatch")
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        identity = job(db)
        with effect_precondition(db.conn, check), pytest.raises(FrameworkError, match="Plan changed"):
            APIBridge(db, protocol()).invoke("a", job_id=identity, unit_id="u1", condition="c1")
        assert sent == [] and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 0


def test_fake_bridge_needs_explicit_factory_and_rejects_live_client(db, monkeypatch):
    from edara.framework.p1a.client import LiveModelClient
    async def forbidden(*args, **kwargs):
        raise AssertionError("Mode checks must happen before any send")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", forbidden)
    with execution_scope(db, kind="experiment", config={"mode": "fake"}, budget_microusd=100000):
        identity = job(db)
        with pytest.raises(FrameworkError, match="explicit fixture"):
            APIBridge(db, protocol()).invoke("a", job_id=identity, unit_id="u1", condition="c1")
        factory = lambda database, profile, budget: LiveModelClient(database, profile, budget_microusd=budget)
        with pytest.raises(FrameworkError, match="cannot use a live"):
            APIBridge(db, protocol(), client_factory=factory).invoke("a", job_id=identity, unit_id="u1", condition="c1")
        explicit_fixture = lambda *args: SimpleNamespace(complete_json=lambda *args, **kwargs: {"fixture": True})
        result = APIBridge(db, protocol(), client_factory=explicit_fixture).invoke("a", job_id=identity, unit_id="u1", condition="c1")
        assert result["result"] == {"fixture": True}
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0


@pytest.mark.parametrize("factory_kind", ["plain_json", "wrong_profile", "unrecorded_live_subclass"])
def test_live_bridge_factory_cannot_supply_unbound_results(db, monkeypatch, factory_kind):
    from edara.framework.p1a.client import LiveModelClient
    async def forbidden(*args, **kwargs):
        raise AssertionError("Rejected bridge clients must not send")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", forbidden)
    class UnrecordedClient(LiveModelClient):
        def complete_json(self, *args, **kwargs):
            return {"unrecorded": True}
    def factory(database, profile, budget):
        if factory_kind == "plain_json":
            return SimpleNamespace(complete_json=lambda *args, **kwargs: {"unrecorded": True})
        if factory_kind == "wrong_profile":
            return LiveModelClient(database, profile.model_copy(update={"model": "other-model"}), budget_microusd=budget)
        return UnrecordedClient(database, profile, budget_microusd=budget)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        with pytest.raises(FrameworkError) as error:
            APIBridge(db, protocol(), client_factory=factory).invoke("a", job_id=job(db), unit_id="u1", condition="c1")
        assert error.value.code in {"bridge_live_client_required", "operation_not_processed"}
        # An unrecorded subclass may return after preparation, but cannot pass
        # the saved-raw consumer boundary or create an attempt/charge.
        from edara.framework.execution.store import has_table
        if factory_kind == "unrecorded_live_subclass":
            assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 0
        else:
            assert (not has_table(db.conn, "execution_operations")) or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
            assert not has_table(db.conn, "execution_attempts")
