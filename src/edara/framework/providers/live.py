"""Prepared Chat Completions wire protocol without a ledger or hidden retries."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import socket
from urllib.parse import urlsplit

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile, PreparedModelCall, RawModelResponse, Metering
from .capacity import MAXIMUM_POLICIES, UNCOUNTED_POLICY, CEILING_ESTIMATOR
from .registry import get_provider_registry


PARAMETERS = frozenset({"max_tokens", "max_completion_tokens", "temperature", "top_p", "reasoning_effort", "thinking",
                        "response_format", "tool_choice", "parallel_tool_calls", "stop"})
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_NON_STREAMING_READ_TIMEOUT_SECONDS = 480.0
ESTIMATOR = "canonical-request-utf8-bytes-plus-1024/v1"
_MAX_COMPLETION_TOKENS_RE = re.compile(r"^(?:o[134](?:$|[-.])|gpt-5(?:$|[-.]))", re.IGNORECASE)


def output_token_param_name(profile_or_model: ModelProfile | str) -> str:
    """Return the wire output-token parameter name for ``profile_or_model``.

    OpenAI o1/o3/o4 and GPT-5 endpoints require ``max_completion_tokens`` and
    reject ``max_tokens``; all other OpenAI-compatible endpoints use ``max_tokens``.
    """
    model = profile_or_model.model if isinstance(profile_or_model, ModelProfile) else str(profile_or_model or "")
    leaf = model.strip().split("/")[-1]
    return "max_completion_tokens" if _MAX_COMPLETION_TOKENS_RE.match(leaf) else "max_tokens"


def omits_custom_temperature(profile_or_model: ModelProfile | str) -> bool:
    """OpenAI o-series and GPT-5 models reject custom temperature values (!= 1)."""
    return output_token_param_name(profile_or_model) == "max_completion_tokens"


def tcp_keepalive_socket_options(
    *, idle_seconds: int = 60, interval_seconds: int = 15, count: int = 4
) -> list[tuple[int, int, int]]:
    """Enable OS TCP keepalives so silently dropped proxy sockets fail promptly."""
    options: list[tuple[int, int, int]] = []
    if hasattr(socket, "SO_KEEPALIVE"):
        options.append((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1))
    if hasattr(socket, "IPPROTO_TCP"):
        for attr, value in (("TCP_KEEPIDLE", idle_seconds), ("TCP_KEEPINTVL", interval_seconds), ("TCP_KEEPCNT", count)):
            opt = getattr(socket, attr, None)
            if opt is not None:
                options.append((socket.IPPROTO_TCP, opt, value))
    return options


def transport_timeout(
    read_seconds: float, *, max_read_seconds: float | None = MAX_NON_STREAMING_READ_TIMEOUT_SECONDS
) -> httpx.Timeout:
    """Bound connect/write/pool waits separately from long model generation reads."""
    read = float(read_seconds) if max_read_seconds is None else min(float(read_seconds), max_read_seconds)
    return httpx.Timeout(
        read,
        connect=min(read, 30.0),
        write=min(read, 60.0),
        pool=min(read, 30.0),
    )


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _json(raw):
    def reject(value):
        raise ValueError("Nonfinite JSON is not a provider protocol value")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON object field")
            result[key] = value
        return result
    return json.loads(raw, parse_constant=reject, object_pairs_hook=unique)


def _endpoint(base_url):
    value = urlsplit(base_url)
    if (value.scheme != "https" or not value.hostname or value.username or value.password
            or value.query or value.fragment or value.port not in {None, 443}):
        raise FrameworkError("invalid_provider", "An explicit HTTPS model endpoint without credentials is required")
    if value.hostname.lower() in {"localhost", "localhost.localdomain"}:
        raise FrameworkError("invalid_provider", "Live model configuration cannot target a loopback hostname")
    import ipaddress
    try:
        address = ipaddress.ip_address(value.hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise FrameworkError("invalid_provider", "Live model endpoint cannot be a private address")
    return base_url.rstrip("/") + "/chat/completions"


def _messages(messages):
    result = []
    for message in messages:
        if not isinstance(message.content, str):
            raise FrameworkError("unsupported_model_input", "Live Proposal uses explicit text and tool messages only")
        if isinstance(message, SystemMessage):
            value = {"role": "system", "content": message.content}
        elif isinstance(message, HumanMessage):
            value = {"role": "user", "content": message.content}
        elif isinstance(message, ToolMessage):
            value = {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
        elif isinstance(message, AIMessage):
            if message.invalid_tool_calls:
                raise FrameworkError("invalid_model_history", "An invalid tool response cannot be silently repaired in message history")
            value = {"role": "assistant", "content": message.content}
            if message.tool_calls:
                value["tool_calls"] = [{"id": call["id"], "type": "function", "function": {
                    "name": call["name"], "arguments": _canonical(call["args"]).decode("utf-8")}}
                    for call in message.tool_calls]
            reasoning = message.additional_kwargs.get("reasoning_content")
            if reasoning is not None:
                if not isinstance(reasoning, str):
                    raise FrameworkError("invalid_model_history", "Provider reasoning history must retain its original string")
                value["reasoning_content"] = reasoning
        else:
            raise FrameworkError("unsupported_model_input", "Unsupported message type at the recorded model boundary")
        result.append(value)
    if not result:
        raise FrameworkError("invalid_model_input", "A model request requires messages")
    return result


def _ready(profile):
    if (not profile.capability_verified or profile.context_window is None or profile.max_output_tokens is None
            or not profile.capability_source or not profile.pricing.verified):
        raise FrameworkError("model_not_ready", "Declared capability basis and frozen pricing require explicit verified evidence")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", profile.credential_env):
        raise FrameworkError("invalid_provider", "Credential reference must name one explicit environment variable")


def _fingerprint(profile, endpoint, wire, protocol, capacity_decision=None):
    value = {"profile": profile.model_dump(mode="json"), "endpoint": endpoint,
        "wire_sha256": hashlib.sha256(wire).hexdigest(), "token_estimator": CEILING_ESTIMATOR if profile.capacity_policy == UNCOUNTED_POLICY else ESTIMATOR,
        "response_protocol": protocol}
    if capacity_decision is not None:
        value["capacity_decision"] = capacity_decision
    return hashlib.sha256(_canonical(value)).hexdigest()


def validate_native_tools(tools):
    """Check the minimum native function envelope before a new paid admission.

    Historical request reconstruction deliberately does not call this guard.
    Missing parameters denotes a no-argument function; a declared schema must
    identify its object root without changing its alternatives or constraints.
    """
    if not isinstance(tools, list):
        raise FrameworkError("invalid_model_tool", "Native tools must be a list of function definitions")
    for index, tool in enumerate(tools):
        function = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(function, dict) or tool.get("type") != "function":
            raise FrameworkError("invalid_model_tool", f"tools[{index}] must be a function definition")
        if "parameters" not in function:
            continue
        schema = function["parameters"]
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise FrameworkError("invalid_model_tool",
                f"tools[{index}].function.parameters must declare top-level type object")


def upscale_output_limit(
    profile: ModelProfile | dict,
    current_limit: int | None = None,
    *,
    factor: int = 2,
    min_step: int = 2048,
) -> int | None:
    """Compute a bounded upscaled output token limit for fixed-capacity profiles.

    Returns ``None`` for maximum-capacity profiles (which forbid ``max_tokens``
    overrides) or when ``current_limit`` is already at the usable ceiling.
    """
    profile = ModelProfile.model_validate(profile)
    if profile.capacity_policy in MAXIMUM_POLICIES or profile.max_output_tokens is None:
        return None
    token_param = output_token_param_name(profile)
    raw_base = profile.parameters.get(token_param, profile.parameters.get("max_tokens", 4096))
    base = current_limit if type(current_limit) is int and current_limit > 0 else int(raw_base)
    ceiling = int(profile.max_output_tokens)
    if profile.context_window is not None:
        ceiling = min(ceiling, max(1, int(profile.context_window) - int(profile.context_margin) - 1024))
    upscaled = min(ceiling, max(base * factor, base + min_step))
    return upscaled if upscaled > base else None


def prepare_call(profile: ModelProfile, messages, tools, *, output_limit=None, parameters=None, capacity_budget=None):
    """Prepare fixed legacy allocation or maximum capacity using a caller snapshot.

    Maximum mode requires ``edara.framework-capacity-budget/v1`` and forbids
    caller max_tokens/output_limit overrides. It never reads the ledger itself.
    Existing operation replay must reuse the saved decision's budget snapshot.
    """
    profile = ModelProfile.model_validate(profile)
    _ready(profile)
    if profile.capacity_policy not in {None, *MAXIMUM_POLICIES}:
        raise FrameworkError("unsupported_capacity_policy", "Unknown frozen capacity policy")
    maximum = profile.capacity_policy in MAXIMUM_POLICIES
    estimator = CEILING_ESTIMATOR if profile.capacity_policy == UNCOUNTED_POLICY else ESTIMATOR
    endpoint = _endpoint(profile.base_url)
    options = dict(profile.parameters)
    options.update(parameters or {})
    if set(options) - PARAMETERS:
        raise FrameworkError("unsupported_model_parameter", "Model parameters contain unsupported or transport-owned fields")
    token_param = output_token_param_name(profile)
    if omits_custom_temperature(profile) and options.get("temperature") not in {None, 1, 1.0}:
        options.pop("temperature", None)
    if maximum:
        if output_limit is not None or "max_tokens" in options or "max_completion_tokens" in options:
            raise FrameworkError("capacity_override", "Maximum capacity does not accept a fixed output_limit or max_tokens")
    else:
        if capacity_budget is not None:
            raise FrameworkError("invalid_capacity_budget", "A budget snapshot requires the explicit maximum-capacity policy")
        limit = (
            output_limit
            if output_limit is not None
            else options.get(token_param, options.get("max_tokens", options.get("max_completion_tokens")))
        )
        if type(limit) is not int or not 1 <= limit <= profile.max_output_tokens:
            raise FrameworkError("model_capacity", "An explicit output allocation must fit the verified endpoint maximum")
        options.pop("max_tokens", None)
        options.pop("max_completion_tokens", None)
        options[token_param] = limit
    converted = list(tools)
    if converted and any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in converted):
        raise FrameworkError("unsupported_model_tool", "Only typed function tools may cross this model boundary")
    if len({tool["function"]["name"] for tool in converted}) != len(converted):
        raise FrameworkError("invalid_model_tool", "Tool names must be unique")
    protocol = profile.tool_protocol if converted else "native"
    if protocol == "single_action_json/v1":
        from .single_action import project_messages
        # These framework binding options are represented by the explicit
        # single-action contract, never claimed as supported HTTP parameters.
        options.pop("tool_choice", None)
        options.pop("parallel_tool_calls", None)
        options["response_format"] = {"type": "json_object"}
        wire_messages = project_messages(messages, converted)
    elif any(isinstance(message, AIMessage) and message.response_metadata.get("response_protocol") == "single_action_json/v1"
             for message in messages):
        from .single_action import project_messages
        # Summarization consumes worker history but returns ordinary text. Its
        # lack of output tools must not turn derived calls into native history.
        wire_messages = project_messages(messages, converted, include_contract=False)
    else:
        wire_messages = _messages(messages)
    if protocol == "native" and profile.model_family.casefold() == "deepseek":
        thinking = options.get("thinking", {}).get("type", "enabled") != "disabled"
        if options.get("reasoning_effort") == "none":
            thinking = False
        choice = options.get("tool_choice", "auto")
        if thinking and (not isinstance(choice, str) or choice not in {"auto", "none"}):
            raise FrameworkError("unsupported_model_parameter", "DeepSeek thinking mode cannot force a tool choice")
        if "parallel_tool_calls" in options:
            raise FrameworkError("unsupported_model_parameter", "This frozen DeepSeek protocol does not declare parallel_tool_calls")
    body = {"model": profile.model, "messages": wire_messages, "stream": False, **options}
    if converted and protocol == "native":
        body["tools"] = converted
    from .capacity import plan_maximum, quote_for
    decision = None
    if maximum:
        body, wire, input_bound, quote, decision = plan_maximum(profile, body, capacity_budget,
            estimator=estimator, max_response_bytes=MAX_RESPONSE_BYTES, token_param=token_param)
        limit = decision["output_limit"]
    else:
        wire = _canonical(body)
        input_bound = len(wire) + 1024
        if input_bound + limit + profile.context_margin > profile.context_window:
            raise FrameworkError("context_capacity", "Conservative wire-byte input estimate plus output allocation exceeds the configured context; actual provider token count is unknown; split without dropping mandatory material")
        quote = quote_for(profile, input_bound, limit)
    fingerprint = _fingerprint(profile, endpoint, wire, protocol, decision)
    return PreparedModelCall(profile_id=profile.profile_id, account_id=profile.account_id,
        rate_group=profile.rate_group, endpoint=endpoint, credential_env=profile.credential_env,
        body=body, wire_base64=base64.b64encode(wire).decode("ascii"),
        quote=quote, request_fingerprint=fingerprint,
        input_bound=input_bound, output_limit=limit, token_estimator=estimator, response_protocol=protocol,
        capacity_decision=decision)


def verify_prepared_call(profile: ModelProfile, prepared: PreparedModelCall, *, messages=None, tools=None, parameters=None):
    """Verify immutable wire, allocation and quote without today's budget state.

    Maximum decisions are recomputed solely from their saved budget_snapshot.
    If messages/tools are supplied, verify their complete protocol projection as
    well. Omitted parameters retain the options already bound in the wire;
    supplied parameters must reproduce it exactly. This never sends or writes.
    """
    from .capacity import plan_maximum, quote_for
    try:
        profile = ModelProfile.model_validate(profile)
        prepared = PreparedModelCall.model_validate(prepared)
        _ready(profile)
        body = prepared.body
        if (body.get("model") != profile.model or body.get("stream") is not False
                or not isinstance(body.get("messages"), list) or not body["messages"]
                or set(body) - ({"model", "messages", "stream", "tools"} | PARAMETERS)):
            raise ValueError("Invalid prepared wire structure")
        protocol = prepared.response_protocol
        if protocol not in {"native", profile.tool_protocol} or (body.get("tools") and profile.tool_protocol != "native"):
            raise ValueError("Prepared protocol differs from the frozen profile")
        decision = None
        estimator = CEILING_ESTIMATOR if profile.capacity_policy == UNCOUNTED_POLICY else ESTIMATOR
        token_param = output_token_param_name(profile)
        if profile.capacity_policy in MAXIMUM_POLICIES:
            saved = prepared.capacity_decision
            if not isinstance(saved, dict):
                raise ValueError("Maximum decision missing")
            body, wire, inputs, quote, decision = plan_maximum(profile,
                {key: value for key, value in body.items() if key not in {"max_tokens", "max_completion_tokens"}},
                saved["budget_snapshot"],
                estimator=estimator, max_response_bytes=MAX_RESPONSE_BYTES, token_param=token_param)
            output = decision["output_limit"]
        elif profile.capacity_policy is None:
            if prepared.capacity_decision is not None:
                raise ValueError("Fixed request contains a maximum decision")
            output = body.get(token_param)
            if type(output) is not int or not 1 <= output <= profile.max_output_tokens:
                raise ValueError("Invalid fixed output allocation")
            wire = _canonical(body)
            inputs = len(wire) + 1024
            if inputs + output + profile.context_margin > profile.context_window:
                raise ValueError("Fixed request exceeds its frozen context")
            quote = quote_for(profile, inputs, output)
        else:
            raise ValueError("Unsupported frozen capacity policy")
        endpoint = _endpoint(profile.base_url)
        expected = PreparedModelCall(profile_id=profile.profile_id, account_id=profile.account_id,
            rate_group=profile.rate_group, endpoint=endpoint, credential_env=profile.credential_env,
            body=body, wire_base64=base64.b64encode(wire).decode("ascii"), quote=quote,
            request_fingerprint=_fingerprint(profile, endpoint, wire, protocol, decision),
            input_bound=inputs, output_limit=output, token_estimator=estimator,
            response_protocol=protocol, capacity_decision=decision)
        if _canonical(prepared.model_dump(mode="json")) != _canonical(expected.model_dump(mode="json")):
            raise ValueError("Prepared request or decision changed")
        if (messages is None) != (tools is None) or (messages is None and parameters is not None):
            raise ValueError("Logical verification requires both messages and tools")
        if messages is not None:
            options = ({key: value for key, value in body.items() if key in PARAMETERS and key not in {"max_tokens", "max_completion_tokens"}}
                       if parameters is None else parameters)
            logical = prepare_call(profile, messages, tools, parameters=options,
                output_limit=output if decision is None else None,
                capacity_budget=decision["budget_snapshot"] if decision is not None else None)
            if _canonical(logical.model_dump(mode="json")) != _canonical(expected.model_dump(mode="json")):
                raise ValueError("Prepared request differs from its complete logical inputs")
    except (FrameworkError, ValueError, TypeError, KeyError, OverflowError) as error:
        raise FrameworkError("identity_conflict", "Prepared model call differs from its frozen wire, profile or capacity decision") from error


def request_timeout(profile: ModelProfile, prepared: PreparedModelCall) -> float:
    """Use the saved maximum decision's timeout, never a fixed-profile ceiling.

    Full stored-request verification belongs to verify_prepared_call and is also
    performed by send_raw before credentials or transport are accessed.
    """
    if profile.capacity_policy is None and prepared.capacity_decision is None:
        return profile.timeout_seconds
    from .capacity import maximum_timeout
    decision = prepared.capacity_decision
    expected = maximum_timeout(prepared.output_limit)
    if (profile.capacity_policy not in MAXIMUM_POLICIES or not isinstance(decision, dict)
            or decision.get("policy") != profile.capacity_policy
            or decision.get("output_limit") != prepared.output_limit or decision.get("timeout_seconds") != expected):
        raise FrameworkError("identity_conflict", "Request timeout differs from its saved maximum-capacity decision")
    return expected


async def send_raw(
    prepared: PreparedModelCall,
    profile: ModelProfile,
    *,
    client: httpx.AsyncClient | None = None,
    skip_verify: bool = False,
):
    """The caller has already durably claimed the operation before this method."""
    _ready(profile)
    try:
        if not skip_verify:
            verify_prepared_call(profile, prepared)
        timeout = request_timeout(profile, prepared)
    except FrameworkError as error:
        raise FrameworkError("not_sent", "Prepared model call differs from its frozen request binding") from error
    wire = base64.b64decode(prepared.wire_base64, validate=True)
    from .credentials import resolve_credential
    credential = resolve_credential(profile.credential_env)
    if not credential:
        raise FrameworkError("not_sent", "The explicitly referenced model credential is unavailable")
    timeout_obj = transport_timeout(timeout)
    chunks, length, status, headers = [], 0, None, {}
    transport_closed, complete_raw, exchange_error = False, None, None
    def transfer_evidence(error):
        partial=b''.join(chunks)
        return {'request_fingerprint':prepared.request_fingerprint,'phase':'body' if status is not None else 'response_headers',
            'http_status':status,'headers':headers,'error_type':type(error).__name__,
            'partial_response_base64':base64.b64encode(partial).decode('ascii'),
            'received_bytes':len(partial),'received_sha256':hashlib.sha256(partial).hexdigest(),
            'transport_closed':transport_closed,'response_complete':complete_raw is not None}
    owns_client = False
    if client is None:
        client = get_provider_registry().get_client(
            timeout=timeout_obj,
            socket_options=tcp_keepalive_socket_options(),
            transport_factory=httpx.AsyncHTTPTransport,
            client_factory=httpx.AsyncClient,
        )
    try:
        try:
            async with client.stream("POST", prepared.endpoint, content=wire,
                    headers={"Authorization": "Bearer " + credential, "Content-Type": "application/json", "Accept": "application/json", "Accept-Encoding": "identity"},
                    timeout=timeout_obj) as response:
                status=response.status_code
                headers={key:value for key,value in response.headers.items() if key.casefold() not in {'authorization','proxy-authorization','cookie','set-cookie'}}
                async for chunk in response.aiter_raw():
                    length += len(chunk)
                    if length > MAX_RESPONSE_BYTES:
                        raise FrameworkError("outcome_unknown", "Model response exceeded the explicit raw capture bound")
                    chunks.append(chunk)
                complete_raw = RawModelResponse(status_code=response.status_code,
                    headers={key: value for key, value in response.headers.items()
                             if key.casefold() not in {"authorization", "proxy-authorization", "cookie", "set-cookie"}},
                    body_base64=base64.b64encode(b"".join(chunks)).decode("ascii"),
                    request_fingerprint=prepared.request_fingerprint)
                return complete_raw
        except BaseException as error:
            exchange_error = error
            raise
        finally:
            # A deadline cannot certify closure until the stream/transport has drained.
            # Keep partial bytes even when cancellation happened before headers.
            if owns_client:
                await client.aclose()
            transport_closed = True
    except asyncio.CancelledError as error:
        if complete_raw is not None:
            error.complete_raw_response = complete_raw
        if transport_closed or complete_raw is not None:
            error.transfer_evidence = transfer_evidence(error)
        raise
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        if complete_raw is not None:
            error.complete_raw_response = complete_raw
            error.transfer_evidence = transfer_evidence(error)
            raise
        if error is not exchange_error or status is not None:
            # A cleanup failure with this class does not prove HTTP was unsent.
            failure = FrameworkError("outcome_unknown", "Model response unavailable after dispatch: " + type(error).__name__)
            failure.transfer_evidence = transfer_evidence(error)
            raise failure from error
        # This fresh stock transport has no proxy, redirect or connection retry.
        # Its TCP/TLS connection must finish before HTTP headers/body are sent.
        diagnostic = {"rule_version": "edara.connect-before-http/v1", "phase": "connect",
                      "exception_class": type(error).__name__}
        raise FrameworkError("not_sent", _canonical(diagnostic).decode("utf-8")) from None
    except httpx.HTTPError as error:
        failure=FrameworkError("outcome_unknown", "Model response unavailable after dispatch: " + type(error).__name__)
        if complete_raw is not None:
            failure.complete_raw_response = complete_raw
        failure.transfer_evidence=transfer_evidence(error)
        raise failure from error
    except BaseException as error:
        if complete_raw is not None:
            error.complete_raw_response = complete_raw
            error.transfer_evidence = transfer_evidence(error)
        raise


_ORIGINAL_SEND_RAW = send_raw


def _body(raw):
    try:
        value = _json(base64.b64decode(raw.body_base64, validate=True))
    except (ValueError, UnicodeError, TypeError) as error:
        raise FrameworkError("invalid_model_output", "Saved provider response is not an unambiguous JSON object") from error
    if not isinstance(value, dict):
        raise FrameworkError("invalid_model_output", "Saved provider response must be a JSON object")
    return value


def _provider_context_rejection(value):
    """Recognize only provider error envelopes, never assistant/user content."""
    error = value.get("error") if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    message = error.get("message")
    explicit = isinstance(code, str) and code.casefold() in {
        "context_length_exceeded", "context_window_exceeded", "model_context_window_exceeded"}
    # DeepSeek may return invalid_request_error with this explicit context
    # diagnostic. Status 400/413 alone does not establish a context rejection.
    diagnostic = isinstance(message, str) and bool(re.match(
        r"^(?:This model's |The model's )?maximum context length (?:is|of) [0-9,]+ tokens\b.*\b(?:requested|exceed(?:ed|s)?)\b",
        message, flags=re.IGNORECASE | re.DOTALL))
    if explicit or diagnostic:
        return f"{code or 'context limit'}: {message or 'Provider explicitly rejected the request context'}"
    return None


def parse_response(raw: RawModelResponse, *, prepared: PreparedModelCall | None = None,
                   tools: list[dict] | None = None, operation_id: str | None = None):
    if prepared is not None and raw.request_fingerprint != prepared.request_fingerprint:
        raise FrameworkError("identity_conflict", "Response differs from its prepared request identity")
    if not 200 <= raw.status_code < 300:
        if raw.status_code in {400, 413, 422}:
            try:
                context_error = _provider_context_rejection(_body(raw))
            except FrameworkError:
                context_error = None
            if context_error:
                raise FrameworkError("model_context_exceeded", f"Saved provider HTTP {raw.status_code} context rejection: {context_error}")
        raise FrameworkError("provider_http_error", f"Saved model response has HTTP status {raw.status_code}")
    value = _body(raw)
    context_error = _provider_context_rejection(value)
    if context_error:
        raise FrameworkError("model_context_exceeded", "Saved provider context rejection: " + context_error)
    choices = value.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise FrameworkError("invalid_model_output", "Exactly one saved model choice is required")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise FrameworkError("invalid_model_output", "Provider choice lacks its assistant message")
    finish = choice.get("finish_reason")
    if finish == "model_context_window_exceeded":
        raise FrameworkError("model_context_exceeded", "Provider explicitly reported model_context_window_exceeded in the saved response")
    if not isinstance(choice.get("message"), dict):
        raise FrameworkError("invalid_model_output", "Provider choice lacks its assistant message")
    if finish == "length":
        raise FrameworkError("model_output_truncated", "Provider explicitly truncated this saved response")
    if finish not in {"stop", "tool_calls"}:
        raise FrameworkError("invalid_model_output", "Provider did not complete a final response or tool call")
    message = choice["message"]
    if message.get("role") != "assistant" or not isinstance(message.get("content") or "", str):
        raise FrameworkError("invalid_model_output", "Provider returned an unsupported assistant message")
    calls, invalid = [], []
    for call in message.get("tool_calls") or ():
        if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
            raise FrameworkError("invalid_model_output", "Provider returned a malformed function call")
        function = call["function"]
        if not isinstance(call.get("id"), str) or not call["id"] or not isinstance(function.get("name"), str) or not function["name"]:
            raise FrameworkError("invalid_model_output", "Provider tool calls need exact identities and names")
        arguments = function.get("arguments")
        if not isinstance(arguments, str):
            raise FrameworkError("invalid_model_output", "Provider tool arguments must retain their raw JSON string")
        try:
            parsed = _json(arguments)
            if not isinstance(parsed, dict):
                raise ValueError("Tool arguments must be an object")
        except (ValueError, TypeError):
            invalid.append({"name": function["name"], "args": arguments, "id": call["id"], "error": "Invalid saved JSON arguments"})
        else:
            calls.append({"name": function["name"], "args": parsed, "id": call["id"], "type": "tool_call"})
    extra = {}
    if message.get("reasoning_content") is not None:
        if not isinstance(message["reasoning_content"], str):
            raise FrameworkError("invalid_model_output", "Provider reasoning content must be text")
        extra["reasoning_content"] = message["reasoning_content"]
    response = AIMessage(content=message.get("content") or "", tool_calls=calls, invalid_tool_calls=invalid,
        additional_kwargs=extra, response_metadata={"model": value.get("model"), "finish_reason": finish,
            "provider_response_id": value.get("id"), "request_fingerprint": raw.request_fingerprint})
    if prepared is not None and prepared.response_protocol == "single_action_json/v1":
        from .single_action import decode, instruction
        if not tools:
            raise FrameworkError("invalid_model_tool", "Single-action decoding requires the original typed tool schemas")
        if prepared.body.get("messages", [])[:1] != [instruction(tools)]:
            raise FrameworkError("identity_conflict", "Single-action tool schemas differ from the actually prepared contract")
        return decode(response, tools=tools, operation_id=operation_id,
            raw_body_sha256=hashlib.sha256(base64.b64decode(raw.body_base64, validate=True)).hexdigest())
    return response


def meter_response(raw: RawModelResponse, profile: ModelProfile):
    unknown = lambda reason: Metering(status="unknown", pricing_version=profile.pricing.version, diagnostic=reason)
    try:
        value = _body(raw)
    except FrameworkError:
        return unknown("invalid_raw_json")
    if not 200 <= raw.status_code < 300:
        return unknown("http_error_without_confirmed_metering")
    if not isinstance(value.get("model"), str) or value["model"].casefold() != profile.model.casefold():
        return unknown("response_model_does_not_match_frozen_identity")
    usage = value.get("usage")
    if not isinstance(usage, dict):
        return unknown("missing_usage")
    inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if any(type(number) is not int or number < 0 for number in (inputs, outputs)):
        return unknown("incomplete_usage")
    if usage.get("total_tokens", inputs + outputs) != inputs + outputs:
        return unknown("inconsistent_total_tokens")
    details = usage.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        return unknown("invalid_cached_usage")
    cached = usage.get("prompt_cache_hit_tokens", details.get("cached_tokens", 0))
    if type(cached) is not int or not 0 <= cached <= inputs:
        return unknown("invalid_cached_usage")
    if "cached_tokens" in details and details["cached_tokens"] != cached:
        return unknown("inconsistent_cached_usage")
    if "prompt_cache_miss_tokens" in usage and usage["prompt_cache_miss_tokens"] != inputs - cached:
        return unknown("inconsistent_cache_split")
    completion_details = usage.get("completion_tokens_details") or {}
    if not isinstance(completion_details, dict):
        return unknown("invalid_reasoning_usage")
    reasoning = completion_details.get("reasoning_tokens", 0)
    if type(reasoning) is not int or not 0 <= reasoning <= outputs:
        return unknown("inconsistent_reasoning_usage")
    price = profile.pricing
    cache_rate = price.cached_input_microusd_per_million
    # An unspecified cache discount is conservatively priced as ordinary input.
    cost = ((inputs - cached) * price.input_microusd_per_million +
            cached * (price.input_microusd_per_million if cache_rate is None else cache_rate) +
            outputs * price.output_microusd_per_million + 999999) // 1000000
    return Metering(status="metered", input_tokens=inputs, output_tokens=outputs, cached_input_tokens=cached,
                    cost_microusd=cost, pricing_version=price.version)
