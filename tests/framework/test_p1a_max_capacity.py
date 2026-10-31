from __future__ import annotations

import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.providers.capacity import BUDGET_SCHEMA
from tests.framework.test_execution_operations import _job
from tests.framework.test_p1a_live_ledger import _profile


FIXTURE_OUTPUT = OutputContract(role="fixture", schema={"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}, semantic_validator="fixture/v1")

def maximum_profile(**changes):
    return _profile().model_copy(update={
        "capacity_policy": "max_available/v1", "context_window": 100_000,
        "max_output_tokens": 16_384, "capability_source": "https://example.invalid/capabilities",
        "capability_checked_on": "2026-10-23", "reasoning_in_output": False,
        "pricing": _profile().pricing.model_copy(update={
            "input_microusd_per_million": 1_000_000, "output_microusd_per_million": 1_000_000}),
        **changes})


def snapshot(available=50_000):
    return {"schema_version": BUDGET_SCHEMA, "operation_id": "explicit-preview",
            "run_id": "preview-run", "task_id": "preview-task", "campaign_id": "topic",
            "available_microusd": available, "task_calls_remaining": None}


@pytest.fixture
def db(tmp_path):
    value = Database(tmp_path / "research.db")
    yield value
    value.close()


class Body(httpx.AsyncByteStream):
    def __init__(self, value):
        self.value = value

    async def __aiter__(self):
        yield self.value


def install_transport(monkeypatch, *, unknown=False):
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        if unknown:
            raise httpx.ReadError("Fixture lost the response after sending", request=request)
        body = {"model": "deepseek-flash", "choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": '{"answer":"fixture"}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}}
        return httpx.Response(200, stream=Body(json.dumps(body).encode()))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.httpx.AsyncHTTPTransport",
                        lambda **kwargs: httpx.MockTransport(handle))
    return sent


@pytest.mark.parametrize("updates,available,binding", [
    ({}, 50_000, "endpoint"), ({"context_window": 8000}, 50_000, "context"), ({}, 3000, "budget")])
def test_maximum_capacity_reaches_actual_endpoint_context_or_budget_bound(db, monkeypatch, updates, available, binding):
    sent = install_transport(monkeypatch)
    profile = maximum_profile(**updates)
    client = LiveModelClient(db, profile, budget_microusd=available)
    with execution_scope(db, kind="fixture", budget_microusd=available,
                         config={"model": profile.model_dump(mode="json")}):
        _job(db, "actual-job")
        assert client.complete_json("system", "user", job_id="actual-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        saved = OperationService(db.conn).get(client.last_call_id)
        prepared = saved["prepared"]
        decision = prepared["capacity_decision"]
        assert binding in decision["constraints"]["binding"]
        assert len(sent) == 1 and sent[0]["max_tokens"] == prepared["output_limit"]
        assert prepared["quote"]["cost_bound_microusd"] <= available
        if binding == "endpoint":
            assert prepared["output_limit"] == profile.max_output_tokens
        assert decision["budget_snapshot"]["operation_id"] == client.last_call_id
        assert decision["budget_snapshot"]["task_id"] == "actual-job"
        assert decision["budget_snapshot"]["task_calls_remaining"] is None


@pytest.mark.parametrize("topic,run,action,expected", [
    (2500, 5000, 4000, 2500), (5000, 2500, 4000, 2500), (5000, 4000, 2500, 2500)])
def test_snapshot_uses_minimum_of_three_real_scopes_without_writing(db, topic, run, action, expected):
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    runtime.open_budget(topic, idempotency_key="open-fixture", actor="fixture")
    client = LiveModelClient(db, maximum_profile(), budget_microusd=999_999)
    with execution_scope(db, kind="fixture", budget_microusd=run) as execution:
        _job(db, "action-job")
        with job_scope(db, "action-job", budget_microusd=action):
            changes = db.conn.total_changes
            prepared = client.prepare_json("system", "user")
            budget = prepared.capacity_decision["budget_snapshot"]
            assert db.conn.total_changes == changes
            assert budget["available_microusd"] == expected
            assert budget["run_id"] == execution["execution_id"] and budget["task_id"] == "action-job"
            assert len(budget["scopes"]) == 3
            assert prepared.quote.cost_bound_microusd <= expected


def test_maximum_preflight_requires_explicit_snapshot_or_real_bound_job(db):
    client = LiveModelClient(db, maximum_profile(), budget_microusd=50_000)
    before = db.conn.total_changes
    with pytest.raises(FrameworkError) as missing:
        client.prepare_json("system", "user")
    assert missing.value.code == "capacity_budget_required"
    prepared = client.prepare_json("system", "user", capacity_budget=snapshot())
    assert prepared.output_limit == 16_384 and db.conn.total_changes == before
    with execution_scope(db, kind="fixture", budget_microusd=50_000):
        _job(db, "unbound-job")
        changes = db.conn.total_changes
        with pytest.raises(FrameworkError) as unbound:
            client.prepare_json("system", "user", job_id="unbound-job")
        assert unbound.value.code == "capacity_budget_required" and db.conn.total_changes == changes


def test_maximum_profile_rejects_fixed_override_and_preserves_fixed_legacy_mode(db):
    with pytest.raises(FrameworkError) as failure:
        LiveModelClient(db, maximum_profile(parameters={"max_tokens": 4096}), budget_microusd=50_000)
    assert failure.value.code == "capacity_override"
    fixed = LiveModelClient(db, _profile(), budget_microusd=50_000)
    assert fixed.prepare_json("system", "user").output_limit == 4096
    with pytest.raises(FrameworkError) as failure:
        fixed.prepare_json("system", "user", capacity_budget=snapshot())
    assert failure.value.code == "invalid_capacity_budget"


@pytest.mark.parametrize("unknown", [False, True])
def test_saved_operation_reuses_original_capacity_after_balance_change_and_restart(db, monkeypatch, unknown):
    sent = install_transport(monkeypatch, unknown=unknown)
    profile = maximum_profile()
    client = LiveModelClient(db, profile, budget_microusd=3000)
    runtime = RuntimeService(db.conn)
    # Replay the historical no-resend authority explicitly. New executions
    # enable bounded transport retries, whose retained holds can exhaust this
    # deliberately tiny budget before a second send.
    frozen = {"model": profile.model_dump(mode="json"),
              "recovery_policy": {"model_transport": {"enabled": False}}}
    with execution_scope(db, kind="fixture", budget_microusd=3000, config=frozen) as execution:
        _job(db, "original-job")
        if unknown:
            with pytest.raises(FrameworkError) as failure:
                client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert failure.value.code == "outcome_unknown"
        else:
            assert client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        identity = client.last_call_id
        original = OperationService(db.conn).get(identity)
        for scope in ("topic", "run:" + execution["execution_id"], original["action_scope_id"]):
            runtime.grant(scope, 20_000, idempotency_key="grant:" + scope, actor="fixture", reason="Explicit test authorization")
        # Any preparation after the first dispatch is a regression: a saved
        # operation already owns its exact capacity decision and wire bytes.
        monkeypatch.setattr(client, "prepare_json", lambda *args, **kwargs: pytest.fail("Saved capacity was recomputed"))
        if unknown:
            with pytest.raises(FrameworkError) as failure:
                client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert failure.value.code == "outcome_unknown"
        else:
            assert client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        assert len(sent) == 1
    reopened = Database(db.path)
    try:
        resumed = LiveModelClient(reopened, profile, budget_microusd=100)
        monkeypatch.setattr(resumed, "prepare_json", lambda *args, **kwargs: pytest.fail("Restart recomputed capacity"))
        with execution_scope(reopened, kind="continuation", budget_microusd=100, config=frozen):
            _job(reopened, "consumer-job")
            if unknown:
                with pytest.raises(FrameworkError) as failure:
                    resumed.resume_operation(identity, job_id="consumer-job")
                assert failure.value.code == "outcome_unknown"
            else:
                assert resumed.resume_operation(identity, job_id="consumer-job") == {"answer": "fixture"}
            after = OperationService(reopened.conn).get(identity)
            assert after["prepared"] == original["prepared"] and after["request"] == original["request"]
            assert after["job_id"] == "original-job" and len(after["attempts"]) == 1
            assert reopened.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1
            assert len(sent) == 1
    finally:
        reopened.close()


def test_existing_operation_cannot_change_logical_messages_or_profile(db, monkeypatch):
    sent = install_transport(monkeypatch)
    profile = maximum_profile()
    with execution_scope(db, kind="fixture", budget_microusd=50_000):
        _job(db, "original-job")
        client = LiveModelClient(db, profile, budget_microusd=50_000)
        client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
        for changed, prompt in [(client, "changed"), (LiveModelClient(db, maximum_profile(profile_id="changed"), budget_microusd=50_000), "user")]:
            with pytest.raises(FrameworkError) as failure:
                changed.complete_json("system", prompt, job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert failure.value.code == "operation_identity_conflict"
        assert len(sent) == 1
