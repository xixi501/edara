"""Generic capacity admission through the actual prepared-wire and R2 boundary."""
from __future__ import annotations

import json

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.providers.live import prepare_call, verify_prepared_call
from tests.framework.test_execution_operations import _job
from tests.framework.test_p1a_max_capacity import FIXTURE_OUTPUT, install_transport, maximum_profile, snapshot


def generic_profile(**changes):
    return maximum_profile(capacity_policy="max_available/v2", **changes)


@pytest.mark.parametrize("model", ["other-text-model", "future-reasoning-model"])
def test_unrecognized_model_needs_no_tokenizer_and_bytes_do_not_reject_or_reduce_output(model):
    profile = generic_profile(model=model, model_family="other", base_url="https://models.example.org/v1")
    short = [SystemMessage(content="Complete instructions"), HumanMessage(content="short")]
    long = [short[0], HumanMessage(content="中文 JSON 引用文字 " * 20_000)]
    tools = [{"type": "function", "function": {"name": "read", "parameters": {
        "type": "object", "properties": {"reference": {"type": "string"}}, "required": ["reference"]}}}]
    a = prepare_call(profile, short, tools, capacity_budget=snapshot(200_000))
    b = prepare_call(profile, long, tools, capacity_budget=snapshot(200_000))
    assert len(json.dumps(b.body, ensure_ascii=False).encode()) > profile.context_window
    assert a.output_limit == b.output_limit == profile.max_output_tokens
    assert a.input_bound == b.input_bound == profile.context_window
    assert a.quote == b.quote
    assert b.body["messages"][1]["content"] == long[1].content and b.body["tools"] == tools
    assert b.capacity_decision["context_preflight"]["status"] == "unverified"
    assert b.capacity_decision["context_preflight"]["input_tokens"] is None
    assert b.token_estimator == "declared-input-ceiling/v1"
    verify_prepared_call(profile, b, messages=long, tools=tools)


def test_budget_uses_complete_declared_input_ceiling_and_greatest_affordable_output():
    profile = generic_profile()
    prepared = prepare_call(profile, [HumanMessage(content="short")], [], capacity_budget=snapshot(103_000))
    assert prepared.input_bound == 100_000 and prepared.output_limit == 3000
    assert prepared.quote.cost_bound_microusd == 103_000
    assert prepared.capacity_decision["constraints"]["binding"] == ["budget"]
    assert prepared.capacity_decision["constraints"]["next_quote_microusd"] == 103_001
    for available in (0, 100_000):
        with pytest.raises(FrameworkError) as failure:
            prepare_call(profile, [HumanMessage(content="short")], [], capacity_budget=snapshot(available))
        assert failure.value.code == "budget_exhausted"


@pytest.mark.parametrize("changes", [
    {"capability_verified": False}, {"capability_source": "invented"},
    {"capability_checked_on": None}, {"capability_basis": "upstream_documented"},
    {"capability_basis": "upstream_documented_authorized", "capability_authorization": None},
    {"reasoning_in_output": False, "parameters": {"thinking": {"type": "enabled"}}},
    *[{"reasoning_in_output": False, "parameters": {"thinking": {"type": "disabled"}, "reasoning_effort": effort}}
      for effort in ("low", "high", "max")],
])
def test_missing_capability_or_billing_basis_cannot_use_a_caller_invented_ceiling(changes):
    with pytest.raises(FrameworkError) as failure:
        prepare_call(generic_profile(**changes), [HumanMessage(content="short")], [], capacity_budget=snapshot(200_000))
    assert failure.value.code == "model_not_ready"


def test_authorized_upstream_is_recorded_as_authorized_not_endpoint_verified():
    profile = generic_profile(capability_basis="upstream_documented_authorized", capability_authorization="Recorded scope authorization")
    value = prepare_call(profile, [HumanMessage(content="short")], [], capacity_budget=snapshot(200_000))
    assert value.capacity_decision["input_budget_basis"]["basis"] == "upstream_documented_authorized"
    assert value.capacity_decision["capability"]["capability_authorization"] == "Recorded scope authorization"
    with pytest.raises(FrameworkError) as failure:
        bad = profile.model_copy(update={"pricing": profile.pricing.model_copy(update={"verified": False})})
        prepare_call(bad, [HumanMessage(content="short")], [], capacity_budget=snapshot(200_000))
    assert failure.value.code == "model_not_ready"


def test_frozen_old_byte_request_and_new_ceiling_request_cannot_be_reinterpreted():
    old, new = maximum_profile(), generic_profile()
    messages = [HumanMessage(content="same logical input")]
    a = prepare_call(old, messages, [], capacity_budget=snapshot(200_000))
    b = prepare_call(new, messages, [], capacity_budget=snapshot(200_000))
    assert a.token_estimator == "canonical-request-utf8-bytes-plus-1024/v1"
    assert a.capacity_decision["schema_version"] == "edara.capacity-decision/v1"
    assert "context_preflight" not in a.capacity_decision
    verify_prepared_call(old, a, messages=messages, tools=[])
    verify_prepared_call(new, b, messages=messages, tools=[])
    for profile, request in [(old, b), (new, a), (new, b.model_copy(update={"input_bound": 1}))]:
        with pytest.raises(FrameworkError) as failure:
            verify_prepared_call(profile, request)
        assert failure.value.code == "identity_conflict"


@pytest.mark.parametrize("unknown", [False, True])
def test_new_capacity_restart_reuses_raw_or_holds_unknown_without_repurchase(tmp_path, monkeypatch, unknown):
    db = Database(tmp_path / "research.db")
    sent = install_transport(monkeypatch, unknown=unknown)
    profile = generic_profile()
    client = LiveModelClient(db, profile, budget_microusd=120_000)
    frozen = {"model": profile.model_dump(mode="json")}
    with execution_scope(db, kind="fixture", budget_microusd=120_000, config=frozen):
        _job(db, "original-job")
        if unknown:
            with pytest.raises(FrameworkError) as failure:
                client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            # Pure-model recovery is now allowed, but the original unknown
            # hold leaves insufficient budget for another attempt.
            assert failure.value.code == "budget_exceeded"
        else:
            assert client.complete_json("system", "user", job_id="original-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        identity = client.last_call_id
        original = OperationService(db.conn).get(identity)
    db.close()
    db = Database(tmp_path / "research.db")
    try:
        consumer = LiveModelClient(db, profile, budget_microusd=100)
        monkeypatch.setattr(consumer, "prepare_json", lambda *a, **k: pytest.fail("Repriced original request"))
        with execution_scope(db, kind="continuation", budget_microusd=100, config=frozen):
            _job(db, "consumer-job")
            if unknown:
                with pytest.raises(FrameworkError) as failure:
                    consumer.resume_operation(identity, job_id="consumer-job")
                assert failure.value.code == "budget_exceeded"
                assert RuntimeService(db.conn).budget("topic")["outstanding_hold_microusd"] == original["prepared"]["quote"]["cost_bound_microusd"]
            else:
                assert consumer.resume_operation(identity, job_id="consumer-job") == {"answer": "fixture"}
                assert RuntimeService(db.conn).budget("topic")["settled_cost_microusd"] == 20
            assert OperationService(db.conn).get(identity)["prepared"] == original["prepared"]
            assert len(sent) == 1
    finally:
        db.close()


def test_last_budget_is_reserved_before_send_and_cannot_be_shared(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    sent = install_transport(monkeypatch, unknown=True)
    profile = generic_profile()
    client = LiveModelClient(db, profile, budget_microusd=120_000)
    try:
        with execution_scope(db, kind="fixture", budget_microusd=120_000):
            _job(db, "first-job")
            with pytest.raises(FrameworkError) as first:
                client.complete_json("system", "one", job_id="first-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert first.value.code == "budget_exceeded"
            held = RuntimeService(db.conn).budget("topic")["outstanding_hold_microusd"]
            assert held == 116_384
            _job(db, "second-job")
            with pytest.raises(FrameworkError) as second:
                client.complete_json("system", "two", job_id="second-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert second.value.code == "budget_exhausted"
            assert len(sent) == 1
            assert RuntimeService(db.conn).budget("topic")["outstanding_hold_microusd"] == held
    finally:
        db.close()
