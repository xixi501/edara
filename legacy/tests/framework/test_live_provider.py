"""Frozen live wire/usage behavior, using only explicit dummy credentials and mocks."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse, LiveRunConfig
from edara.framework.providers import live
from edara.framework.providers.model_factory import backend_for, LiveModelDescriptor, worker_instructions


def profile(**updates):
    return ModelProfile(profile_id="fixture-model", account_id="fixture-account", base_url="https://models.example.org/v1",
        model="fixture-model-v1", credential_env="EDARA_TEST_LIVE_KEY", context_window=100000,
        max_output_tokens=8192, context_margin=1024, capability_source="https://models.example.org/frozen-capability",
        capability_verified=True, pricing=PriceProfile(version="explicit-fixture-price/v1",
            input_microusd_per_million=1000000, output_microusd_per_million=4000000,
            cached_input_microusd_per_million=500000, source_url="https://models.example.org/pricing",
            checked_on="2026-10-15", verified=True),
        parameters={"max_tokens": 2048}, model_family="fixture").model_copy(update=updates)


def raw(value, status=200):
    body = value if isinstance(value, bytes) else json.dumps(value).encode()
    return RawModelResponse(status_code=status, headers={"content-type": "application/json"},
        body_base64=base64.b64encode(body).decode(), request_fingerprint="frozen-request")


def response(**updates):
    value = {"model": "fixture-model-v1", "id": "provider-receipt", "choices": [{"finish_reason": "stop",
        "message": {"role": "assistant", "content": '{"result":"saved"}'}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110,
                  "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 60,
                  "completion_tokens_details": {"reasoning_tokens": 7}}}
    value.update(updates)
    return value


def test_preparation_binds_complete_wire_model_parameters_and_upper_quote():
    p = profile()
    prepared = live.prepare_call(p, [SystemMessage(content="Use authorized material."), HumanMessage(content="Question")], [], output_limit=1000)
    wire = base64.b64decode(prepared.wire_base64)
    assert json.loads(wire) == prepared.body
    assert prepared.body["max_tokens"] == 1000 and prepared.body["stream"] is False
    assert prepared.quote.mode == "live" and prepared.quote.pricing_version == p.pricing.version
    assert prepared.quote.token_bound == prepared.input_bound + 1000
    assert prepared.quote.cost_bound_microusd == prepared.input_bound + 4000
    assert prepared.token_estimator == "canonical-request-utf8-bytes-plus-1024/v1"
    assert "EDARA_TEST_LIVE_KEY" not in wire.decode() and "Authorization" not in wire.decode()
    changed = live.prepare_call(p, [HumanMessage(content="Different actual input")], [], output_limit=1000)
    assert changed.request_fingerprint != prepared.request_fingerprint


def test_interrupted_body_preserves_provider_id_partial_bytes_without_secrets(monkeypatch):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'\n{"id":"provider-original"'
            raise httpx.ReadError('connection interrupted')
    original=httpx.AsyncClient
    monkeypatch.setenv('EDARA_TEST_LIVE_KEY','dummy-credential')
    monkeypatch.setattr(live.httpx,'AsyncClient',lambda **kw:original(**{**kw,'transport':httpx.MockTransport(
        lambda request:httpx.Response(200,headers={'x-request-id':'request-original','set-cookie':'private-cookie'},stream=Interrupted()))}))
    prepared=live.prepare_call(profile(),[HumanMessage(content='Bound source request')],[])
    with pytest.raises(FrameworkError) as failure:asyncio.run(live.send_raw(prepared,profile()))
    evidence=failure.value.transfer_evidence
    assert failure.value.code=='outcome_unknown' and evidence['headers']['x-request-id']=='request-original'
    assert 'set-cookie' not in evidence['headers'] and 'dummy-credential' not in json.dumps(evidence)
    assert base64.b64decode(evidence['partial_response_base64'])==b'\n{"id":"provider-original"'
    assert evidence['request_fingerprint']==prepared.request_fingerprint and evidence['http_status']==200


@pytest.mark.parametrize("updates", [{"capability_verified": False}, {"context_window": None}, {"max_output_tokens": None}])
def test_unverified_capacity_cannot_use_a_fabricated_output_fallback(updates):
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(profile(**updates), [HumanMessage(content="Question")], [])
    assert failure.value.code == "model_not_ready"


def test_capacity_prices_and_output_allocations_fail_before_credentials_or_network(monkeypatch):
    with pytest.raises(FrameworkError, match="context"):
        live.prepare_call(profile(context_window=2000), [HumanMessage(content="x" * 1000)], [], output_limit=1000)
    with pytest.raises(FrameworkError) as missing:
        live.prepare_call(profile(parameters={}), [HumanMessage(content="Question")], [])
    assert missing.value.code == "model_capacity"
    with pytest.raises(FrameworkError) as price:
        live.prepare_call(profile(pricing=profile().pricing.model_copy(update={"verified": False})), [HumanMessage(content="Question")], [])
    assert price.value.code == "model_not_ready"
    with pytest.raises(FrameworkError) as secret:
        live.prepare_call(profile(parameters={"api_key": "forbidden", "max_tokens": 1}), [HumanMessage(content="Question")], [])
    assert secret.value.code == "unsupported_model_parameter"


def test_reasoning_and_tool_history_are_preserved_in_actual_next_wire():
    tool = {"type": "function", "function": {"name": "read_span", "parameters": {"type": "object"}}}
    first = response(choices=[{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
        "reasoning_content": "Provider's retained tool reasoning.", "tool_calls": [{"id": "read-1", "type": "function",
            "function": {"name": "read_span", "arguments": '{"span_id":"span-1"}'}}]}}])
    parsed = live.parse_response(raw(first))
    next_call = live.prepare_call(profile(), [HumanMessage(content="Read the evidence"), parsed,
        ToolMessage(content="Exact original paragraph", tool_call_id="read-1")], [tool])
    assistant = next_call.body["messages"][1]
    assert assistant["reasoning_content"] == "Provider's retained tool reasoning."
    assert assistant["tool_calls"][0]["id"] == "read-1"
    assert next_call.body["messages"][2]["tool_call_id"] == "read-1"
    assert parsed.response_metadata["finish_reason"] == "tool_calls"


def test_metering_is_independent_of_format_failure_and_counts_reasoning_once():
    invalid = response(choices=[{"finish_reason": "length", "message": {"role": "assistant", "content": "{partial"}}])
    result = live.meter_response(raw(invalid), profile())
    assert result.status == "metered" and result.cost_microusd == 120
    assert result.output_tokens == 10
    with pytest.raises(FrameworkError) as truncated:
        live.parse_response(raw(invalid))
    assert truncated.value.code == "model_output_truncated"


@pytest.mark.parametrize("change", [
    {"usage": None}, {"usage": {"prompt_tokens": 100}},
    {"usage": {"prompt_tokens": True, "completion_tokens": 10}},
    {"usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 120}},
    {"usage": {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 101}},
    {"usage": {"prompt_tokens": 100, "completion_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 11}}},
    {"model": "different-priced-model"},
])
def test_incomplete_or_inconsistent_metering_remains_unknown(change):
    meter = live.meter_response(raw(response(**change)), profile())
    assert meter.status == "unknown" and meter.cost_microusd is None


def test_invalid_json_and_invalid_arguments_are_retained_as_explicit_failures():
    malformed = raw(b'{"choices":')
    assert live.meter_response(malformed, profile()).status == "unknown"
    with pytest.raises(FrameworkError):
        live.parse_response(malformed)
    duplicate = raw(b'{"model":"a","model":"b"}')
    with pytest.raises(FrameworkError):
        live.parse_response(duplicate)
    value = response(choices=[{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": "",
        "tool_calls": [{"id": "bad-argument", "type": "function", "function": {"name": "read_span", "arguments": "{broken"}}]}}])
    parsed = live.parse_response(raw(value))
    assert parsed.invalid_tool_calls[0]["args"] == "{broken"
    assert live.meter_response(raw(value), profile()).status == "metered"


def test_deepseek_native_parameters_cannot_force_a_tool_in_thinking_mode():
    p = profile(model_family="deepseek", parameters={"max_tokens": 2048, "reasoning_effort": "low"})
    for choice in ("required", {"type": "function", "function": {"name": "read_span"}}):
        with pytest.raises(FrameworkError):
            live.prepare_call(p, [HumanMessage(content="Question")], [], parameters={"tool_choice": choice})
    request = live.prepare_call(p, [HumanMessage(content="Question")], [], parameters={"tool_choice": "auto"})
    assert request.body["reasoning_effort"] == "low" and request.body["tool_choice"] == "auto"


def test_sender_uses_exact_wire_without_retry_or_ambient_proxy(monkeypatch):
    p = profile()
    prepared = live.prepare_call(p, [HumanMessage(content="Public fixture input")], [])
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "dummy-fixture-value")
    requests, options = [], []
    real_client = httpx.AsyncClient
    def handler(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b'{broken response'), headers={"content-type": "application/json", "set-cookie": "private-cookie"})
    def client(**kwargs):
        options.append(kwargs)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(**kwargs)
    monkeypatch.setattr(live.httpx, "AsyncClient", client)
    captured = asyncio.run(live.send_raw(prepared, p))
    assert len(requests) == 1
    assert requests[0].content == base64.b64decode(prepared.wire_base64)
    assert requests[0].headers["authorization"] == "Bearer dummy-fixture-value"
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    assert base64.b64decode(captured.body_base64) == b'{broken response'
    assert "set-cookie" not in captured.headers
    assert "dummy-fixture-value" not in captured.model_dump_json()


@pytest.mark.parametrize("error_type,code", [
    (httpx.ConnectError, "not_sent"), (httpx.ConnectTimeout, "not_sent"),
    (httpx.WriteError, "outcome_unknown"), (httpx.WriteTimeout, "outcome_unknown"),
    (httpx.ReadError, "outcome_unknown"), (httpx.ReadTimeout, "outcome_unknown"),
    (httpx.LocalProtocolError, "outcome_unknown"), (httpx.RemoteProtocolError, "outcome_unknown"),
])
def test_sender_classifies_only_connect_failures_without_retry_or_private_diagnostics(monkeypatch, error_type, code):
    p = profile()
    prepared = live.prepare_call(p, [HumanMessage(content="Question")], [])
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "dummy-fixture-value")
    actual_client, calls = httpx.AsyncClient, []
    def handler(request):
        calls.append(request)
        raise error_type("private-error-text https://private.invalid/fixture dummy-fixture-value", request=request)
    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: actual_client(
        **{**kwargs, "transport": httpx.MockTransport(handler)}))
    with pytest.raises(FrameworkError) as failure:
        asyncio.run(live.send_raw(prepared, p))
    assert failure.value.code == code and len(calls) == 1
    assert all(value not in str(failure.value) for value in (
        "private-error-text", "https://", "dummy-fixture-value"))
    if code == "not_sent":
        assert json.loads(str(failure.value)) == {"rule_version": "edara.connect-before-http/v1",
            "phase": "connect", "exception_class": error_type.__name__}
        assert failure.value.__suppress_context__


def config():
    roles = {key: profile(profile_id=key, model_family="family-b" if key == "judge_b" else "fixture")
             for key in ("policy", "evidence", "design", "reviewer", "summary", "judge_a", "judge_b")}
    return LiveRunConfig(case_id="public-case", public_case={}, public_case_sha256="0"*64, seed_sources=(), models=roles)


def test_factory_uses_explicit_role_and_summary_without_constructing_a_sender():
    repo = SimpleNamespace(live_config=config)
    task = SimpleNamespace(role="reviewer", work_kind="review_proposal")
    reviewer, summary = backend_for(repo, task), backend_for(repo, task, purpose="summary")
    assert reviewer.model_profile.profile_id == "reviewer" and summary.model_profile.profile_id == "summary"
    with pytest.raises(FrameworkError) as unrecorded:
        asyncio.run(reviewer.ainvoke([HumanMessage(content="Never send directly")]))
    assert unrecorded.value.code == "unrecorded_live_call"
    assert "fourteen" in worker_instructions(task)
    assert "fixture" not in worker_instructions(task)


def test_fake_factory_keeps_existing_backend_selection():
    task = SimpleNamespace(role="policy")
    assert "proposal-fake" in backend_for(SimpleNamespace(proposal=True), task)._llm_type
    assert "study-fake" in backend_for(SimpleNamespace(study=True, proposal=True), task)._llm_type
    assert "science-fake" in backend_for(SimpleNamespace(scientific=True), task)._llm_type
    assert "working-memory-fake" in backend_for(SimpleNamespace(), task, purpose="summary")._llm_type
