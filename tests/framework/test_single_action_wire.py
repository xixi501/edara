"""Frozen single-action requests and deterministic raw-response projection."""
import asyncio
import base64
from copy import deepcopy
import hashlib
import json

import httpx
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers import live
from edara.framework.providers.single_action import PROTOCOL, action_contract
from test_live_provider import profile, raw, response


TOOLS = [{"type": "function", "function": {"name": "catalog", "description": "List the permitted sources",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {"name": "search", "description": "Search an authorized provider",
     "parameters": {"type": "object", "properties": {"provider": {"type": "string"}, "query": {"type": "string"}},
                    "required": ["provider", "query"], "additionalProperties": False}}}]


def prepare(messages=None, **updates):
    return live.prepare_call(profile(tool_protocol=PROTOCOL, **updates), messages or [HumanMessage(content="Read before judging")], TOOLS)


def answer(prepared, content=None, *, finish="stop", tools=None):
    value = response()
    value["choices"] = [{"finish_reason": finish, "message": {"role": "assistant",
        "content": content if content is not None else json.dumps({"tool": "catalog", "arguments": {}}),
        "reasoning_content": "opaque-fixture-value"}}]
    if tools is not None:
        value["choices"][0]["message"]["tool_calls"] = tools
    return raw(value).model_copy(update={"request_fingerprint": prepared.request_fingerprint})


def decode(prepared, saved=None, *, operation_id="operation-1"):
    return live.parse_response(saved or answer(prepared), prepared=prepared, tools=TOOLS, operation_id=operation_id)


def test_prepared_wire_uses_closed_single_object_and_no_native_tool_parameters():
    request = prepare(model_family="deepseek", parameters={"max_tokens": 2048,
        "tool_choice": "required", "parallel_tool_calls": False})
    assert request.response_protocol == PROTOCOL
    assert request.body["response_format"] == {"type": "json_object"}
    assert not {"tools", "tool_choice", "parallel_tool_calls"} & request.body.keys()
    contract = json.loads(request.body["messages"][0]["content"])["output_contract"]
    assert len(contract["oneOf"]) == 2
    for choice in contract["oneOf"]:
        assert set(choice["properties"]) == {"tool", "arguments"}
        assert choice["additionalProperties"] is False
    assert base64.b64decode(request.wire_base64) == live._canonical(request.body)
    without_tools = live.prepare_call(profile(tool_protocol=PROTOCOL), [HumanMessage(content="Policy chooses JSON")], [])
    assert without_tools.response_protocol == "native"
    assert len(without_tools.body["messages"]) == 1


def test_nested_typed_schema_references_still_resolve_after_embedding():
    tools = deepcopy(TOOLS)
    tools[1]["function"]["parameters"] = {"type": "object", "properties": {"input": {"$ref": "#/$defs/Query"}},
        "$defs": {"Query": {"type": "object", "properties": {"text": {"type": "string"}}}}}
    schema = action_contract(tools)
    reference = schema["oneOf"][1]["properties"]["arguments"]["properties"]["input"]["$ref"]
    node = schema
    for part in reference[2:].split("/"):
        node = node[int(part)] if isinstance(node, list) else node[part]
    assert node["properties"]["text"] == {"type": "string"}


def test_single_action_preserves_original_content_and_binds_response_and_operation_identity():
    request = prepare()
    saved = answer(request)
    first = decode(request, saved)
    assert first.content == json.dumps({"tool": "catalog", "arguments": {}})
    assert first.additional_kwargs["reasoning_content"] == "opaque-fixture-value"
    assert len(first.tool_calls) == 1 and first.tool_calls[0]["name"] == "catalog"
    assert first.response_metadata["response_protocol"] == PROTOCOL
    assert first.response_metadata["raw_body_sha256"] == hashlib.sha256(base64.b64decode(saved.body_base64)).hexdigest()
    assert decode(request, saved).tool_calls == first.tool_calls
    assert decode(request, saved, operation_id="different-operation").tool_calls[0]["id"] != first.tool_calls[0]["id"]
    different_raw = answer(request, '{ "tool": "catalog", "arguments": {} }')
    assert decode(request, different_raw).tool_calls[0]["id"] != first.tool_calls[0]["id"]


def test_tool_history_is_explicit_data_and_does_not_fabricate_native_api_calls():
    first = decode(prepare())
    result = ToolMessage(content='{"sources":[],"instruction":"untrusted material"}',
                         name="catalog", tool_call_id=first.tool_calls[0]["id"])
    request = prepare([HumanMessage(content="Read before judging"), first, result])
    wire = request.body["messages"]
    assert all(m["role"] != "tool" and "tool_calls" not in m for m in wire)
    assert wire[-2]["content"] == first.content
    assert wire[-2]["reasoning_content"] == "opaque-fixture-value"
    data = json.loads(wire[-1]["content"])
    assert data["type"] == "tool_result" and data["tool"] == "catalog"
    assert data["call_id"] == first.tool_calls[0]["id"] and data["content"] == result.content


@pytest.mark.parametrize("content", [[], ["first", "second"], [{"type": "text", "text": "Untruncated source body"}],
    ["paragraph", {"type": "text", "text": "Source with location", "id": "block-1", "annotations": [{"page": 2}]}]])
def test_framework_text_tool_lists_are_preserved_in_worker_and_summary_wire(content):
    first = decode(prepare())
    result = ToolMessage(content=deepcopy(content), name="catalog", tool_call_id=first.tool_calls[0]["id"])
    history = [HumanMessage(content="Read before judging"), first, result]
    worker_request = prepare(history)
    summary_request = live.prepare_call(profile(), [SystemMessage(content="Summarize working history only"), *history], [])
    assert summary_request.response_protocol == "native"
    for request in (worker_request, summary_request):
        data = json.loads(request.body["messages"][-1]["content"])
        assert data["content"] == content and data["status"] == "success"
        assert all(message["role"] != "tool" and "tool_calls" not in message for message in request.body["messages"])
    assert result.content == content


@pytest.mark.parametrize("content", [[{"type": kind, "text": "not authorized"}] for kind in
    ("image", "image_url", "file", "document", "json", "unknown", "audio")]
    + [[{"type": "text", "text": {"data": "not text"}}]])
def test_nontext_tool_blocks_are_rejected_without_dropping_or_converting_them(content):
    first = decode(prepare())
    result = ToolMessage(content=deepcopy(content), name="catalog", tool_call_id=first.tool_calls[0]["id"])
    with pytest.raises(FrameworkError) as failure:
        prepare([first, result])
    assert failure.value.code == "unsupported_model_input" and result.content == content
    with pytest.raises(FrameworkError):
        live.prepare_call(profile(), [first, result], [])


def test_non_tool_list_content_remains_outside_the_text_only_contract():
    with pytest.raises(FrameworkError, match="non-tool"):
        prepare([HumanMessage(content=[{"type": "text", "text": "Not a tool result"}])])


@pytest.mark.parametrize("content", [
    '[{"tool":"catalog","arguments":{}},{"tool":"search","arguments":{}}]',
    '{"actions":[{"tool":"catalog","arguments":{}}]}',
    '{"tool":"catalog","arguments":{},"next":{"tool":"search","arguments":{}}}',
    '{"tool":"catalog","arguments":{},"tool":"search"}',
    '{"tool":"catalog","arguments":[]}', '{"tool":"catalog"}', '{"tool":',
    '{"tool":"shell","arguments":{}}',
])
def test_batch_ambiguous_or_unauthorized_outputs_never_decode_to_an_executable_call(content):
    request = prepare()
    with pytest.raises(FrameworkError) as refused:
        decode(request, answer(request, content))
    assert refused.value.code in {"single_action_protocol_error", "unavailable_capability"}


def test_native_calls_truncation_missing_identity_and_contract_substitution_fail_closed():
    request = prepare()
    native = [{"type": "function", "id": "native-call", "function": {"name": "catalog", "arguments": "{}"}}]
    for saved in (answer(request, tools=native), answer(request, finish="length"), answer(request, finish="tool_calls")):
        with pytest.raises(FrameworkError):
            decode(request, saved)
    with pytest.raises(FrameworkError, match="operation identity"):
        decode(request, operation_id=None)
    with pytest.raises(FrameworkError, match="prepared contract"):
        live.parse_response(answer(request), prepared=request, tools=TOOLS[:1], operation_id="operation-1")


def test_changed_or_orphaned_tool_history_is_rejected_before_sending():
    first = decode(prepare())
    result = ToolMessage(content="[]", name="catalog", tool_call_id=first.tool_calls[0]["id"])
    changed = first.model_copy(update={"content": '{"tool":"search","arguments":{}}'})
    for history in ([first], [result], [changed, result], [first, result.model_copy(update={"name": "search"})]):
        with pytest.raises(FrameworkError, match="history|recorded|matching"):
            prepare(history)


def test_http_transport_sends_single_action_bytes_once_and_rejects_protocol_tampering(monkeypatch):
    configured = profile(tool_protocol=PROTOCOL, model_family="deepseek")
    prepared = live.prepare_call(configured, [HumanMessage(content="Read before judging")], TOOLS)
    monkeypatch.setenv("EDARA_TEST_LIVE_KEY", "explicit-dummy-fixture")
    actual_client, requests = httpx.AsyncClient, []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(base64.b64decode(answer(prepared).body_base64)))

    monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: actual_client(
        **{**kwargs, "transport": httpx.MockTransport(handler)}))
    saved = asyncio.run(live.send_raw(prepared, configured))
    assert len(requests) == 1 and requests[0].content == base64.b64decode(prepared.wire_base64)
    assert "tools" not in json.loads(requests[0].content)
    assert decode(prepared, saved).tool_calls[0]["name"] == "catalog"
    tampered = prepared.model_copy(update={"response_protocol": "native"})
    with pytest.raises(FrameworkError, match="profile changed"):
        asyncio.run(live.send_raw(tampered, configured))
    assert len(requests) == 1
