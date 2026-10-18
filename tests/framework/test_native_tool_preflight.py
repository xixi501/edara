"""Reject new invalid native tool requests without invalidating saved failures."""
import asyncio
import base64
from copy import deepcopy
import json

import pytest
from langchain_core.messages import HumanMessage, messages_from_dict

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import PreparedModelCall, RawModelResponse
from edara.framework.providers import live
from edara.framework.storage.async_calls import AsyncCalls
from test_live_execution import install_sender
from test_maximum_live_capacity import database_state


UNION = {"oneOf": [{"type": "object", "properties": {"action": {"const": "stop"}},
                    "required": ["action"], "additionalProperties": False}]}


def workspace(tmp_path, monkeypatch, maximum, *, protocol="native"):
    import test_live_execution as fixed
    import test_maximum_live_capacity as maximal
    if protocol != "native":
        frozen = fixed.config()
        configured = frozen.model_copy(update={"models": {**frozen.models,
            "policy": frozen.models["policy"].model_copy(update={"tool_protocol": protocol})}})
        monkeypatch.setattr(fixed, "config", lambda: configured)
        monkeypatch.setattr(maximal, "config", lambda: configured)
    creator = maximal.maximum_workspace if maximum else fixed.live_workspace
    return creator(tmp_path, monkeypatch)


def tool(parameters):
    return {"type": "function", "function": {"name": "DecisionDraft", "parameters": parameters}}


def invoke(repo, calls, tools, maximum, identity="native-fixture"):
    profile = repo.live_config().models["policy"]

    async def forbidden_sdk():
        raise AssertionError("Live calls must use the recorded HTTP boundary")

    return asyncio.run(calls.invoke(identity, repo.root_task(),
        [HumanMessage(content="Choose a scoped fixture decision.")], tools, forbidden_sdk,
        model_identity=f"edara-live:{profile.profile_id}:{profile.model}",
        output_limit=None if maximum else profile.parameters["max_tokens"], parameters={}))


@pytest.mark.parametrize("maximum", [False, True], ids=["fixed", "maximum"])
@pytest.mark.parametrize("parameters", [
    {}, UNION, None, [], "object", {"type": "array", "items": {}}, {"type": ["object", "null"]},
], ids=["missing-type", "union-without-root", "null", "list", "string", "array-root", "type-array"])
def test_new_native_invalid_root_fails_before_blob_claim_credentials_or_http(tmp_path, monkeypatch, maximum, parameters):
    repo, config, _ = workspace(tmp_path, monkeypatch, maximum)
    calls = AsyncCalls(repo)
    before = database_state(repo)
    contacted = []
    credential_reads = []
    original_get = live.os.environ.get
    protected = {profile.credential_env for profile in config.models.values()}

    def environment_get(key, *args):
        if key in protected:
            credential_reads.append(key)
            raise AssertionError("Invalid native tools must be rejected before reading credentials")
        return original_get(key, *args)

    async def no_http(*args):
        contacted.append(args)
        raise AssertionError("Invalid native tools reached HTTP dispatch")

    monkeypatch.setattr(live.os.environ, "get", environment_get)
    monkeypatch.setattr(live, "send_raw", no_http)
    with pytest.raises(FrameworkError) as failure:
        invoke(repo, calls, [tool(deepcopy(parameters))], maximum)
    assert failure.value.code == "invalid_model_tool"
    assert not contacted and not credential_reads
    assert calls.rows() == []
    assert calls.ledger.summary()["held_microusd"] == 0
    assert database_state(repo) == before


@pytest.mark.parametrize("maximum", [False, True], ids=["fixed", "maximum"])
def test_native_object_union_and_omitted_no_argument_schema_are_preserved(tmp_path, monkeypatch, maximum):
    repo, _, _ = workspace(tmp_path, monkeypatch, maximum)
    tools = [{"type": "function", "function": {"name": "ping"}},
             tool({"type": "object", **deepcopy(UNION)})]
    original = deepcopy(tools)
    sent = install_sender(monkeypatch, ('{"ok":true}', "stop", 10))
    calls = AsyncCalls(repo)
    assert invoke(repo, calls, tools, maximum).content == '{"ok":true}'
    assert len(sent) == 1 and sent[0].body["tools"] == original and tools == original
    assert "parameters" not in sent[0].body["tools"][0]["function"]
    assert sent[0].body["tools"][1]["function"]["parameters"]["oneOf"] == UNION["oneOf"]
    assert calls.rows()[0]["send_count"] == 1 and calls.rows()[0]["reserved_microusd"] == 0


@pytest.mark.parametrize("maximum", [False, True], ids=["fixed", "maximum"])
def test_single_action_logical_union_is_not_a_native_outgoing_schema(tmp_path, monkeypatch, maximum):
    repo, _, _ = workspace(tmp_path, monkeypatch, maximum, protocol="single_action_json/v1")
    tools = [tool(deepcopy(UNION))]
    sent = install_sender(monkeypatch, ('{"tool":"DecisionDraft","arguments":{"action":"stop"}}', "stop", 10))
    calls = AsyncCalls(repo)
    result = invoke(repo, calls, tools, maximum)
    assert len(sent) == 1 and sent[0].response_protocol == "single_action_json/v1"
    assert "tools" not in sent[0].body
    assert result.tool_calls[0]["name"] == "DecisionDraft" and result.tool_calls[0]["args"] == {"action": "stop"}
    assert calls.rows()[0]["request"]["tools"] == tools


@pytest.mark.parametrize("maximum", [False, True], ids=["fixed", "maximum"])
def test_saved_native_400_remains_verifiable_and_replays_without_new_send_or_fee(tmp_path, monkeypatch, maximum):
    repo, _, _ = workspace(tmp_path, monkeypatch, maximum)
    tools = [tool(deepcopy(UNION))]
    calls = AsyncCalls(repo)
    sent = []
    raw_error = json.dumps({"error": {"message": "Invalid schema for function: parameters root must be object"}}).encode()

    async def old_http(prepared, profile):
        sent.append(prepared)
        return RawModelResponse(status_code=400, headers={"content-type": "application/json"},
            body_base64=base64.b64encode(raw_error).decode(), request_fingerprint=prepared.request_fingerprint)

    monkeypatch.setattr(live, "send_raw", old_http)
    # Only fixture creation disables the new admission check, reproducing a
    # request captured by old code. Verification/replay below use the real guard.
    with monkeypatch.context() as legacy:
        legacy.setattr(live, "validate_native_tools", lambda tools: None)
        with pytest.raises(FrameworkError) as initial:
            invoke(repo, calls, tools, maximum, identity="saved-bad-native")
    assert initial.value.code == "provider_http_error"
    original = calls.ledger.row("saved-bad-native")
    assert original["phase"] == "received_unsettled" and original["cost_microusd"] is None
    assert original["reserved_microusd"] == original["quote"]["cost_bound_microusd"] > 0
    assert original["send_count"] == 1 and len(sent) == 1
    assert base64.b64decode(original["raw_response"]["body_base64"]) == raw_error
    assert original["metering"]["status"] == "unknown"
    profile = repo.live_config().models["policy"]
    request = original["request"]
    prepared = PreparedModelCall.model_validate(request["prepared_call"])
    before = database_state(repo)
    live.verify_prepared_call(profile, prepared,
        messages=messages_from_dict(request["messages"]), tools=request["tools"], parameters={})
    assert database_state(repo) == before
    with pytest.raises(FrameworkError) as replay:
        invoke(repo, calls, tools, maximum, identity="saved-bad-native")
    assert replay.value.code == "provider_http_error"
    assert len(sent) == 1 and calls.ledger.row("saved-bad-native") == original
    assert database_state(repo) == before
    # The historical exception is identity-bound, never a permission to send a
    # new operation carrying the same unsupported outgoing native schema.
    with pytest.raises(FrameworkError) as new_request:
        invoke(repo, calls, tools, maximum, identity="new-bad-native")
    assert new_request.value.code == "invalid_model_tool"
    assert len(sent) == 1 and database_state(repo) == before
