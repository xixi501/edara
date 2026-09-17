from __future__ import annotations

import json
import re
from urllib.parse import urlsplit
from .kernel_contracts import _model_identity
from .research_memory import ROLES
from .store_v2 import CommitBatch, ObjectRef, StateReadView, StateStoreError
from .task_state import read_task_root

AUTHORIZATION_SCHEMA = "edara.agent-model-authorization/v1"


LIMIT_FIELDS = {"max_calls", "max_input_tokens", "max_output_tokens",
                "request_input_token_bound", "request_output_token_bound"}


class ModelBudgetExceeded(StateStoreError):
    """A frozen model reservation cannot fit; callers may durably pause."""


def validate_model_authorization(value: object) -> dict[str, object]:
    if (not isinstance(value, dict) or set(value) != {"schema_version", "roles", "billing_policy_sha256"}
            or value["schema_version"] != AUTHORIZATION_SCHEMA):
        raise StateStoreError("Model authorization fields or schema differ.")
    billing_hash = value["billing_policy_sha256"]
    if billing_hash is not None and not re.fullmatch(r"[a-f0-9]{64}", str(billing_hash)):
        raise StateStoreError("Billing policy identity is invalid.")
    roles = value["roles"]
    if not isinstance(roles, dict) or not roles or not set(roles) <= ROLES:
        raise StateStoreError("Model authorization roles are invalid.")
    for role, policy in roles.items():
        if not isinstance(policy, dict) or set(policy) != {"identity", "base_url", "billing_mode", *LIMIT_FIELDS}:
            raise StateStoreError("Model role limits are incomplete.")
        _model_identity(policy["identity"], f"{role} model identity")
        if not isinstance(policy["base_url"], str):
            raise StateStoreError("Model endpoint must be explicit.")
        endpoint = urlsplit(policy["base_url"])
        if (endpoint.scheme not in {"http", "https"} or not endpoint.netloc or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or policy["base_url"] != policy["base_url"].strip().rstrip("/")):
            raise StateStoreError("Model endpoint contains invalid or credential-bearing components.")
        if policy["billing_mode"] not in {"priced", "unpriced_authorized"}:
            raise StateStoreError("Model billing authorization is invalid.")
        if policy["billing_mode"] == "priced" and billing_hash is None:
            raise StateStoreError("Priced model role lacks its frozen billing policy.")
        if any(type(policy[field]) is not int or policy[field] <= 0 for field in LIMIT_FIELDS):
            raise StateStoreError("Model role limits must be positive integers.")
        if (policy["request_input_token_bound"] > policy["max_input_tokens"]
                or policy["request_output_token_bound"] > policy["max_output_tokens"]):
            raise StateStoreError("Model request reservation exceeds its role ceiling.")
    reviewer = roles.get("scientific_reviewer")
    if reviewer:
        reviewer_identity = reviewer["identity"]
        for role in ("policy", "proposer"):
            other = roles.get(role)
            if other and all(other["identity"][key] == reviewer_identity[key]
                             for key in ("model_id", "provider_endpoint_id")):
                raise StateStoreError("Scientific reviewer must be independent of research generators.")
    return value


def read_model_authorization(view: StateReadView, root=None):
    root = read_task_root(view) if root is None else root
    try:
        value = json.loads(view.read_blob(ObjectRef.parse(root["budget_capsule"])))
    except (ValueError, UnicodeError) as error:
        raise StateStoreError("Native model authorization capsule is not JSON.") from error
    policy = validate_model_authorization(value)
    if "policy" in policy["roles"] and policy["roles"]["policy"]["identity"] != root["policy_identity"]:
        raise StateStoreError("Policy role identity differs from TaskRoot.")
    return policy


def _request_context(view: StateReadView, call):
    request = view.read_object(ObjectRef.parse(call["request_ref"]))
    context = view.read_object(ObjectRef.parse(request["context_ref"]))
    return request, context


def model_budget_usage(view: StateReadView, authorization=None):
    authorization = read_model_authorization(view) if authorization is None else authorization
    totals = {role: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "unknown_usage_calls": 0}
              for role in authorization["roles"]}
    for _, ref in view.references("model_calls"):
        call = view.read_object(ref)
        request, context = _request_context(view, call)
        role = context["role"]
        if role not in totals:
            raise StateStoreError("Stored call role is outside task authorization.")
        total, limits = totals[role], authorization["roles"][role]
        total["calls"] += 1
        usage = call["usage"]
        if usage is None:
            total["input_tokens"] += limits["request_input_token_bound"]
            total["output_tokens"] += request["parameters"]["max_tokens"]
            total["unknown_usage_calls"] += call["phase"] != "prepared"
        else:
            total["input_tokens"] += usage["input_tokens"]
            total["output_tokens"] += usage["output_tokens"]
    return totals


def effective_request_input_limit(
    view: StateReadView,
    role: str,
    *,
    ceiling: int = 1_000_000,
) -> int:
    """Maximum request input already covered by the role's remaining budget."""
    root = read_task_root(view)
    authorization = read_model_authorization(view, root)
    limits = authorization["roles"].get(role)
    if limits is None:
        raise StateStoreError("Model role is not authorized.")
    totals = model_budget_usage(view, authorization)
    role_remaining = max(
        0,
        int(limits["max_input_tokens"]) - int(totals[role]["input_tokens"]),
    )
    global_remaining = max(
        0,
        int(root["hard_budget"]["max_input_tokens"])
        - sum(int(total["input_tokens"]) for total in totals.values()),
    )
    available = min(role_remaining, global_remaining)
    configured = int(limits["request_input_token_bound"])
    return min(max(configured, available), ceiling)


def repair_parameters(view, parameters, *, role, feedback=None):
    """Increase only a new, selected repair of a confirmed truncated response.

    The saved feedback and original request explain the adjustment; each new
    request persists its actual limit. Existing operations never call this.
    The frozen per-request bound is the operator-verified provider ceiling.
    """
    result = dict(parameters)
    if feedback is None:
        return result
    call = view.get('model_calls',feedback['call_ids'][-1])
    if call is None or call['phase'] not in {'received','committed'}:
        return result
    request, context = _request_context(view,call)
    if context['role'] != role:
        return result
    from .model_transport import read_provider_delivery
    raw,_ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
    if raw['choices'][0].get('finish_reason') != 'length':
        return result
    authorization = read_model_authorization(view)
    limits = authorization['roles'][role]
    usage = model_budget_usage(view,authorization)
    root = read_task_root(view)
    ceiling = min(limits['request_output_token_bound'],
        limits['max_output_tokens']-usage[role]['output_tokens'],
        root['hard_budget']['max_output_tokens']-sum(u['output_tokens'] for u in usage.values()))
    desired = max(parameters['max_tokens'],request['parameters']['max_tokens']*2)
    if ceiling > parameters['max_tokens']:
        result['max_tokens'] = min(desired,ceiling)
    return result


def affordable_parameters(transport, context, operation, parameters, *, default_limit):
    """Cap an optional increase before preparing its immutable request.

    The normal ledger still reserves and settles the actual call. This read only
    computes whether extra output can fit without consuming protected followups.
    """
    if parameters['max_tokens'] <= default_limit:
        return parameters
    ledger = getattr(transport,'ledger',None)
    if ledger is None:
        return parameters
    client = transport.client
    if hasattr(ledger,'protect_native_followup'):
        ledger.protect_native_followup(transport.journal.store,dict(operation_id=operation))
    receipt = ledger.receipt()
    price = ledger._pricing(client.base_url,client.model)
    from edara.llm.budget import _priced_microusd
    payload = client._build_payload(context['messages'],max_tokens=parameters['max_tokens'],
        temperature=parameters['temperature'],json_mode=True,request_options_override=parameters['request_options'])
    input_bound = max(len(json.dumps(payload,ensure_ascii=True).encode())+1024,
                      client.billing_prompt_token_upper_bound or 0)
    available = (receipt['policy']['max_cost_microusd']-receipt['totals']['charged_cost_microusd']
        -getattr(ledger,'_future_call_minimum',0)
        -_priced_microusd(input_bound,price['input_microusd_per_million_tokens']))
    rate = price['output_microusd_per_million_tokens']
    ceiling = parameters['max_tokens'] if rate==0 else max(0,available*1000000//rate)
    remaining_tokens = receipt['policy']['max_total_tokens']-receipt['totals']['charged_tokens']-input_bound
    ceiling = min(ceiling,remaining_tokens)
    return dict(parameters,max_tokens=max(default_limit,min(parameters['max_tokens'],ceiling)))


def validate_model_budget_transition(view: StateReadView, batch: CommitBatch) -> None:
    for update in batch.updates:
        if update.collection != "model_calls":
            continue
        call = view.read_object(update.value)
        if call["phase"] not in {"prepared", "committed"}:
            # Save actual responses even when usage exceeded its reservation.
            # Their scientific consumption must still satisfy the frozen budget.
            continue
        root = read_task_root(view)
        authorization = read_model_authorization(view, root)
        request, context = _request_context(view, call)
        limits = authorization["roles"].get(context["role"])
        if limits is None or request["model_identity"] != limits["identity"]:
            raise StateStoreError("Model request differs from its authorized role identity.")
        output_bound = request["parameters"]["max_tokens"]
        request_input_limit = limits["request_input_token_bound"]
        if context["token_count"] > request_input_limit:
            request_input_limit = effective_request_input_limit(view, context["role"])
        if (context["token_count"] > request_input_limit
                or output_bound > limits["request_output_token_bound"]):
            raise ModelBudgetExceeded("Model request exceeds its frozen token reservation.")
        totals = model_budget_usage(view, authorization)
        role_total = totals[context["role"]]
        if call["phase"] == "committed" and call["usage"] is not None:
            committed_input_limit = limits["request_input_token_bound"]
            if call["usage"]["input_tokens"] > committed_input_limit:
                committed_input_limit = effective_request_input_limit(view, context["role"])
            if (call["usage"]["input_tokens"] > committed_input_limit
                    or call["usage"]["output_tokens"] > output_bound):
                raise ModelBudgetExceeded("Model response exceeded its request token reservation.")
        reserved = ({"calls": 1, "input_tokens": request_input_limit, "output_tokens": output_bound}
                    if call["phase"] == "prepared" else {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        for field, extra in reserved.items():
            if role_total[field] + extra > limits["max_" + field]:
                raise ModelBudgetExceeded(f"Model role {field} budget is exhausted.")
            global_limit = "max_model_calls" if field == "calls" else "max_" + field
            if sum(total[field] for total in totals.values()) + extra > root["hard_budget"][global_limit]:
                raise ModelBudgetExceeded(f"Task model {field} budget is exhausted.")
