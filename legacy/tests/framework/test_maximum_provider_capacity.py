"""Maximum live capacity is exact, frozen, independently checkable and offline."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
import json

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PreparedModelCall
from edara.framework.providers import live
from test_live_provider import profile


POLICY = "max_available/v1"
ESTIMATOR = "canonical-request-utf8-bytes-plus-1024/v1"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def sha256(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def maximum_profile(**updates):
    values = {"capacity_policy": POLICY, "parameters": {}, "max_output_tokens": 128,
              "context_window": 100000, "context_margin": 32, "capability_checked_on": "2026-10-16",
              "reasoning_in_output": True}
    values.update(updates)
    return profile(**values)


@pytest.mark.parametrize("updates", [{"capability_checked_on": None}, {"capability_checked_on": "yesterday"},
    {"capability_source": "https://[broken"}, {"capability_source": "http://unverified.example.org"},
    {"reasoning_in_output": None}, {"reasoning_in_output": "yes"}])
def test_maximum_needs_dated_endpoint_and_reasoning_accounting(updates):
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(maximum_profile(**updates), [HumanMessage(content="Complete input")], [], capacity_budget=budget())
    assert failure.value.code == "model_not_ready"


def budget(**updates):
    value = {"schema_version": "edara.framework-capacity-budget/v1",
        "operation_id": "fixture/operation", "run_id": "fixture-run", "task_id": "fixture-task",
        "campaign_id": "fixture-campaign", "available_microusd": 1000000,
        "task_calls_remaining": 5,
        "campaign": {"limit_microusd": 1000100, "spent_microusd": 17, "held_microusd": 83},
        "scopes": [{"scope_id": "fixture-generation", "remaining_microusd": 1000000}],
        "task_budget": {"spent_microusd": 17, "held_microusd": 83},
        "provenance": {"retained": ["unknown charges are not zero", "原始预算证据"]}}
    value.update(updates)
    return value


def native_template(model, messages, tools=(), parameters=None):
    # These fixtures deliberately use only system/user inputs, allowing an
    # independent wire oracle without importing the provider's projection code.
    rows = [{"role": "system" if isinstance(message, SystemMessage) else "user",
             "content": message.content} for message in messages]
    body = {"model": model.model, "messages": rows, "stream": False,
            **model.parameters, **(parameters or {})}
    if tools:
        body["tools"] = deepcopy(list(tools))
    return body


def candidate(model, template, output):
    body = {**deepcopy(template), "max_tokens": output}
    wire = canonical(body)
    input_bound = len(wire) + 1024
    price = model.pricing
    input_rate = max(price.input_microusd_per_million, price.cached_input_microusd_per_million or 0)
    cost = (input_bound * input_rate + output * price.output_microusd_per_million + 999999) // 1000000
    return body, wire, input_bound, cost


def feasible_outputs(model, template, available):
    result = []
    for output in range(1, model.max_output_tokens + 1):
        _, _, inputs, cost = candidate(model, template, output)
        if inputs + output + model.context_margin <= model.context_window and cost <= available:
            result.append(output)
    return result


def assert_decision(model, prepared, snapshot):
    decision = prepared.capacity_decision
    assert isinstance(decision, dict)
    assert decision["schema_version"] == "edara.capacity-decision/v1"
    assert decision["policy"] == POLICY
    assert decision["budget_snapshot"] == snapshot
    assert decision["budget_sha256"] == sha256(snapshot)
    assert decision["input_estimator"] == prepared.token_estimator == ESTIMATOR
    assert decision["input_bound"] == prepared.input_bound
    assert decision["output_limit"] == prepared.output_limit == prepared.body["max_tokens"]
    assert decision["wire_sha256"] == hashlib.sha256(base64.b64decode(prepared.wire_base64)).hexdigest()
    assert decision["quote"] == prepared.quote.model_dump(mode="json")
    assert {"capability", "pricing", "constraints", "transport_limits"} <= decision.keys()
    assert decision["timeout_seconds"] == live.request_timeout(model, prepared)


@pytest.mark.parametrize("context_at,budget_at", [
    (None, None), (9, None), (10, None), (99, None),
    (None, 1), (None, 23), (31, 47), (47, 31), (99, 99),
])
def test_maximum_is_the_largest_feasible_integer_in_the_complete_wire(context_at, budget_at):
    model = maximum_profile(parameters={"temperature": 0.25})
    messages = [SystemMessage(content="Keep the complete evidence."), HumanMessage(content="独立容量边界。")]
    template = native_template(model, messages)
    if context_at is not None:
        _, _, inputs, _ = candidate(model, template, context_at)
        model = model.model_copy(update={"context_window": inputs + context_at + model.context_margin})
    available = candidate(model, template, budget_at)[3] if budget_at is not None else 1000000
    snapshot = budget(available_microusd=available)
    expected = feasible_outputs(model, template, available)
    assert expected
    prepared = live.prepare_call(model, messages, [], capacity_budget=snapshot)
    body, wire, inputs, cost = candidate(model, template, max(expected))
    assert prepared.output_limit == max(expected)
    assert prepared.body == body and base64.b64decode(prepared.wire_base64) == wire
    assert prepared.input_bound == inputs
    assert prepared.quote.cost_bound_microusd == cost
    assert prepared.quote.token_bound == inputs + max(expected)
    assert_decision(model, prepared, snapshot)
    assert live.verify_prepared_call(model, prepared, messages=messages, tools=[]) is None


def test_quote_uses_the_larger_input_rate_and_integer_rounding():
    prices = profile().pricing.model_copy(update={"input_microusd_per_million": 7,
        "cached_input_microusd_per_million": 11, "output_microusd_per_million": 1000000})
    model = maximum_profile(pricing=prices)
    messages = [HumanMessage(content="Round the complete input quote upward.")]
    template = native_template(model, messages)
    snapshot = budget(available_microusd=candidate(model, template, 37)[3])
    prepared = live.prepare_call(model, messages, [], capacity_budget=snapshot)
    assert prepared.output_limit == max(feasible_outputs(model, template, snapshot["available_microusd"])) == 37
    assert prepared.quote.cost_bound_microusd == candidate(model, template, 37)[3]


@pytest.mark.parametrize("constraint", ["context", "budget"])
def test_one_output_token_is_allowed_without_an_artificial_floor(constraint):
    model = maximum_profile()
    messages = [HumanMessage(content="One token remains feasible.")]
    template = native_template(model, messages)
    _, _, inputs, cost = candidate(model, template, 1)
    snapshot = budget()
    if constraint == "context":
        model = model.model_copy(update={"context_window": inputs + 1 + model.context_margin})
    else:
        snapshot["available_microusd"] = cost
    prepared = live.prepare_call(model, messages, [], capacity_budget=snapshot)
    assert prepared.output_limit == 1


@pytest.mark.parametrize("constraint,code", [("context", "context_capacity"), ("budget", "budget_exhausted")])
def test_no_positive_output_is_rejected_before_any_transport(constraint, code, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("An infeasible capacity decision must not construct an HTTP client")
    monkeypatch.setattr(live.httpx, "AsyncClient", forbidden)
    model = maximum_profile()
    messages = [HumanMessage(content="No positive output fits.")]
    _, _, inputs, _ = candidate(model, native_template(model, messages), 1)
    snapshot = budget(available_microusd=0 if constraint == "budget" else 1000000)
    if constraint == "context":
        model = model.model_copy(update={"context_window": inputs + model.context_margin})
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(model, messages, [], capacity_budget=snapshot)
    assert failure.value.code == code


def test_zero_money_does_not_forbid_a_verified_zero_price_request():
    prices = profile().pricing.model_copy(update={"input_microusd_per_million": 0,
        "cached_input_microusd_per_million": 0, "output_microusd_per_million": 0})
    model = maximum_profile(pricing=prices, max_output_tokens=1)
    prepared = live.prepare_call(model, [HumanMessage(content="Explicit free price.")], [],
                                capacity_budget=budget(available_microusd=0))
    assert prepared.output_limit == 1 and prepared.quote.cost_bound_microusd == 0


@pytest.mark.parametrize("changes,code", [
    ({"schema_version": "unknown"}, "invalid_capacity_budget"),
    ({"operation_id": ""}, "invalid_capacity_budget"),
    ({"run_id": None}, "invalid_capacity_budget"),
    ({"task_id": 1}, "invalid_capacity_budget"),
    ({"campaign_id": ""}, "invalid_capacity_budget"),
    ({"available_microusd": -1}, "invalid_capacity_budget"),
    ({"available_microusd": True}, "invalid_capacity_budget"),
    ({"available_microusd": 1.0}, "invalid_capacity_budget"),
    ({"task_calls_remaining": True}, "invalid_capacity_budget"),
    ({"task_calls_remaining": 1.0}, "invalid_capacity_budget"),
    ({"task_calls_remaining": 0}, "resource_limit"),
    ({"task_calls_remaining": -1}, "resource_limit"),
])
def test_budget_identity_and_integer_allowances_are_not_coerced(changes, code):
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(maximum_profile(), [HumanMessage(content="Frozen grant.")], [],
                          capacity_budget=budget(**changes))
    assert failure.value.code == code


def test_missing_budget_cannot_fall_back_to_an_unfunded_maximum():
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(maximum_profile(), [HumanMessage(content="No grant.")], [])
    assert failure.value.code == "invalid_capacity_budget"


@pytest.mark.parametrize("updates", [{"capability_verified": False}, {"capability_basis": "upstream_documented"},
                                    {"context_window": None}, {"max_output_tokens": None}])
def test_maximum_requires_verified_endpoint_capacity(updates):
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(maximum_profile(**updates), [HumanMessage(content="Capacity must be known.")], [],
                          capacity_budget=budget())
    assert failure.value.code == "model_not_ready"


def test_authorized_upstream_capacity_is_bound_and_not_endpoint_verified():
    model = maximum_profile(capability_basis="upstream_documented_authorized",
        capability_authorization="Operator explicitly authorized official upstream rules on 2026-10-16.")
    prepared = live.prepare_call(model, [HumanMessage(content="Full reviewer input")], [], capacity_budget=budget())
    assert prepared.output_limit == model.max_output_tokens
    assert prepared.capacity_decision["capability"]["capability_basis"] == "upstream_documented_authorized"
    assert prepared.capacity_decision["capability"]["capability_authorization"] == model.capability_authorization
    live.verify_prepared_call(model, prepared)
    with pytest.raises(FrameworkError) as changed:
        live.verify_prepared_call(model.model_copy(update={"capability_authorization": "Changed authorization"}), prepared)
    assert changed.value.code == "identity_conflict"
    from types import SimpleNamespace
    from edara.framework.profiles.live import _model_missing
    missing, previews = _model_missing(SimpleNamespace(models={"reviewer": model},
        generation_limit_microusd=24000000, evaluation_limit_microusd=6000000))
    assert missing == [] and previews["reviewer"]["status"] == "ready"
    assert previews["reviewer"]["endpoint_capabilities_verified"] is False


@pytest.mark.parametrize("authorization", [None, "", "   "])
def test_upstream_basis_without_explicit_authorization_still_cannot_send(authorization):
    model = maximum_profile(capability_basis="upstream_documented_authorized", capability_authorization=authorization)
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(model, [HumanMessage(content="Full input")], [], capacity_budget=budget())
    assert failure.value.code == "model_not_ready"


@pytest.mark.parametrize("source", ["profile", "parameters", "output_limit"])
def test_maximum_rejects_even_a_feasible_explicit_output_override(source):
    model, options = maximum_profile(), {"capacity_budget": budget()}
    if source == "profile":
        model = model.model_copy(update={"parameters": {"max_tokens": 1}})
    elif source == "parameters":
        options["parameters"] = {"max_tokens": 1}
    else:
        options["output_limit"] = 1
    with pytest.raises(FrameworkError) as failure:
        live.prepare_call(model, [HumanMessage(content="No local ceiling.")], [], **options)
    assert failure.value.code == "capacity_override"


@pytest.mark.parametrize("protocol", ["native", "single_action_json/v1"])
def test_chinese_tools_and_protocol_wrapper_all_count_in_the_final_wire(protocol):
    model = maximum_profile(tool_protocol=protocol)
    messages = [SystemMessage(content="完整保留来源、条件与限制。"), HumanMessage(content="中文原文证据：" + "来源条件。" * 60)]
    tools = [{"type": "function", "function": {"name": "read_span", "description": "读取原始段落，不删减。",
        "parameters": {"type": "object", "properties": {"span_id": {"type": "string"}},
                       "required": ["span_id"], "additionalProperties": False}}}]
    snapshot = budget(available_microusd=1000000)
    prepared = live.prepare_call(model, messages, tools, capacity_budget=snapshot)
    wire = base64.b64decode(prepared.wire_base64)
    assert wire == canonical(prepared.body)
    assert prepared.input_bound == len(wire) + 1024
    assert messages[1].content.encode("utf-8") in wire
    if protocol == "native":
        assert prepared.body == candidate(model, native_template(model, messages, tools), prepared.output_limit)[0]
    else:
        assert "tools" not in prepared.body
        assert prepared.body["messages"][1:] == native_template(model, messages)["messages"]
        wrapper = json.loads(prepared.body["messages"][0]["content"])
        assert wrapper["protocol"] == protocol
        assert wrapper["tools"] == [{"name": "read_span", "description": tools[0]["function"]["description"]}]
        branch = wrapper["output_contract"]["oneOf"][0]["properties"]
        assert branch["tool"] == {"const": "read_span"}
        assert branch["arguments"] == tools[0]["function"]["parameters"]
    template = {key: value for key, value in prepared.body.items() if key != "max_tokens"}
    limit = candidate(model, template, 19)[2] + 19 + model.context_margin
    narrow = model.model_copy(update={"context_window": limit})
    bounded = live.prepare_call(narrow, messages, tools, capacity_budget=snapshot)
    assert bounded.output_limit == max(feasible_outputs(narrow, template, snapshot["available_microusd"])) == 19
    assert live.verify_prepared_call(narrow, bounded, messages=messages, tools=tools) is None


def test_fixed_mode_serialization_wire_and_fingerprint_remain_unchanged():
    model = profile(timeout_seconds=37)
    messages = [SystemMessage(content="Original fixed contract."), HumanMessage(content="不可重写旧请求。")]
    prepared = live.prepare_call(model, messages, [], output_limit=17)
    body, wire, inputs, cost = candidate(model, native_template(model, messages), 17)
    profile_json = model.model_dump(mode="json")
    assert "capacity_policy" not in profile_json and "capacity_policy" not in json.loads(model.model_dump_json())
    assert "capacity_decision" not in prepared.model_dump(mode="json")
    assert "capacity_decision" not in json.loads(prepared.model_dump_json())
    expected = {"profile_id": model.profile_id, "account_id": model.account_id, "rate_group": model.rate_group,
        "endpoint": "https://models.example.org/v1/chat/completions", "credential_env": model.credential_env,
        "body": body, "wire_base64": base64.b64encode(wire).decode("ascii"),
        "quote": {"pricing_version": model.pricing.version, "mode": "live", "cost_bound_microusd": cost,
                  "token_bound": inputs + 17},
        "input_bound": inputs, "output_limit": 17, "token_estimator": ESTIMATOR, "response_protocol": "native"}
    expected["request_fingerprint"] = sha256({"profile": profile_json, "endpoint": expected["endpoint"],
        "wire_sha256": hashlib.sha256(wire).hexdigest(), "token_estimator": ESTIMATOR, "response_protocol": "native"})
    assert prepared.model_dump(mode="json") == expected
    assert ModelProfile.model_validate(profile_json) == model
    assert PreparedModelCall.model_validate(expected) == prepared
    assert live.request_timeout(model, prepared) == 37
    assert live.verify_prepared_call(model, prepared, messages=messages, tools=[]) is None


def test_budget_snapshot_is_detached_and_replay_needs_no_current_balance():
    model, snapshot = maximum_profile(), budget()
    frozen = deepcopy(snapshot)
    prepared = live.prepare_call(model, [HumanMessage(content="Original budget evidence.")], [], capacity_budget=snapshot)
    snapshot["available_microusd"] = 0
    snapshot["task_calls_remaining"] = 0
    snapshot["scopes"][0]["remaining_microusd"] = 0
    assert_decision(model, prepared, frozen)
    restored = PreparedModelCall.model_validate_json(prepared.model_dump_json())
    assert live.verify_prepared_call(model, restored) is None


@pytest.mark.parametrize("tamper", ["budget", "rehash_budget", "constraints", "timeout", "wire", "quote",
                                    "input_bound", "output_limit", "missing_decision", "fingerprint"])
def test_prepared_verifier_rejects_capacity_evidence_tampering(tamper):
    model = maximum_profile()
    prepared = live.prepare_call(model, [HumanMessage(content="Immutable decision.")], [], capacity_budget=budget())
    decision = deepcopy(prepared.capacity_decision)
    changes = {}
    if tamper in {"budget", "rehash_budget"}:
        decision["budget_snapshot"]["provenance"]["retained"].append("different original grant")
        if tamper == "rehash_budget":
            decision["budget_sha256"] = sha256(decision["budget_snapshot"])
    elif tamper == "constraints":
        decision["constraints"] = {"tampered": True}
    elif tamper == "timeout":
        decision["timeout_seconds"] += 1
    elif tamper == "wire":
        body = deepcopy(prepared.body)
        body["messages"][0]["content"] = "Replaced original scientific input."
        changes.update(body=body, wire_base64=base64.b64encode(canonical(body)).decode("ascii"))
    elif tamper == "quote":
        changes["quote"] = prepared.quote.model_copy(update={"cost_bound_microusd": prepared.quote.cost_bound_microusd + 1})
    elif tamper == "input_bound":
        changes["input_bound"] = prepared.input_bound + 1
    elif tamper == "output_limit":
        changes["output_limit"] = prepared.output_limit - 1
    elif tamper == "fingerprint":
        changes["request_fingerprint"] = "0" * 64
    changes["capacity_decision"] = None if tamper == "missing_decision" else decision
    with pytest.raises(FrameworkError) as failure:
        live.verify_prepared_call(model, prepared.model_copy(update=changes))
    assert failure.value.code == "identity_conflict"


@pytest.mark.parametrize("change", ["messages", "tools", "parameters", "profile", "pricing"])
def test_verifier_binds_logical_projection_and_frozen_model(change):
    model = maximum_profile(parameters={"temperature": 0.25})
    messages, tools = [HumanMessage(content="Original logical input.")], []
    prepared = live.prepare_call(model, messages, tools, capacity_budget=budget())
    options = {"messages": messages, "tools": tools}
    if change == "messages":
        options["messages"] = [HumanMessage(content="Unrelated logical input.")]
    elif change == "tools":
        options["tools"] = [{"type": "function", "function": {"name": "unexpected_tool", "parameters": {"type": "object"}}}]
    elif change == "parameters":
        options["parameters"] = {"temperature": 0.75}
    elif change == "profile":
        model = model.model_copy(update={"model": "different-provider-model"})
    else:
        model = model.model_copy(update={"pricing": model.pricing.model_copy(update={"output_microusd_per_million": 4000001})})
    with pytest.raises(FrameworkError) as failure:
        live.verify_prepared_call(model, prepared, **options)
    assert failure.value.code == "identity_conflict"


@pytest.mark.parametrize("output,expected", [(1, 900), (65536, 900), (65537, 1800), (262144, 3600), (262145, 4500)])
def test_maximum_timeout_scales_without_the_old_3600_second_ceiling(output, expected):
    model = maximum_profile(max_output_tokens=output, context_window=1000000, timeout_seconds=37)
    prepared = live.prepare_call(model, [HumanMessage(content="Maximum output window.")], [],
                                capacity_budget=budget(available_microusd=10**12))
    assert prepared.output_limit == output
    assert live.request_timeout(model, prepared) == expected
    assert prepared.capacity_decision["timeout_seconds"] == expected


def test_mock_sender_uses_the_bound_large_timeout_and_exact_wire(monkeypatch):
    model = maximum_profile(max_output_tokens=262145, context_window=1000000, timeout_seconds=37)
    prepared = live.prepare_call(model, [HumanMessage(content="One offline transport fixture.")], [],
                                capacity_budget=budget(available_microusd=10**12))
    requests, options = [], []
    actual_client = httpx.AsyncClient
    def handler(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b'{}'), headers={"content-type": "application/json"})
    def client(**kwargs):
        options.append(kwargs.copy())
        return actual_client(**{**kwargs, "transport": httpx.MockTransport(handler)})
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "dummy-capacity-test-key")
    monkeypatch.setattr(live.httpx, "AsyncClient", client)
    captured = asyncio.run(live.send_raw(prepared, model))
    assert len(requests) == len(options) == 1
    assert requests[0].content == base64.b64decode(prepared.wire_base64)
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    timeout = options[0]["timeout"]
    assert (timeout.read if isinstance(timeout, httpx.Timeout) else timeout) == 4500
    assert requests[0].extensions["timeout"]["read"] == 4500
    assert captured.request_fingerprint == prepared.request_fingerprint
    assert "dummy-capacity-test-key" not in captured.model_dump_json()
