from __future__ import annotations

import json
import re
from urllib.parse import urlsplit
from .kernel_contracts import _model_identity
from .research_memory import ROLES
from .store_v2 import CommitBatch, ObjectRef, StateReadView, StateStoreError
from .task_state import read_task_root

AUTHORIZATION_SCHEMA = "edara.agent-model-authorization/v1"
AUTHORIZATION_SCHEMA_V2 = "edara.agent-model-authorization/v2"


def authorized_models(authorization):
    return {**authorization["roles"], **{name: dict(identity=setting["identity"], base_url=setting["base_url"],
        billing_mode="priced", **setting["limits"]) for name, setting in authorization.get("services", {}).items()}}


def output_reservation(request):
    return request["output_token_bound"] if request.get("protocol") == "openrouter_decisions" else request["parameters"]["max_tokens"]



LIMIT_FIELDS = {"max_calls", "max_input_tokens", "max_output_tokens",
                "request_input_token_bound", "request_output_token_bound"}
CONTEXT_LIMIT_FIELDS = {"model_context_window", "output_reserve", "safety_margin", "context_batch_target"}


class ModelBudgetExceeded(StateStoreError):
    """A frozen model reservation cannot fit; callers may durably pause."""


def validate_model_authorization(value: object) -> dict[str, object]:
    fields = {"schema_version", "roles", "billing_policy_sha256"}
    if isinstance(value, dict) and value.get("schema_version") == AUTHORIZATION_SCHEMA_V2:
        from .decisions import SERVICE, validate_service
        fields.add("services")
        if not isinstance(value.get("services"), dict) or set(value["services"]) != {SERVICE}:
            raise StateStoreError("Auxiliary service authorization differs.")
        validate_service(value["services"][SERVICE])
        if value.get("billing_policy_sha256") is None:
            raise StateStoreError("Decisions requires a priced billing policy.")
    if (not isinstance(value, dict) or set(value) != fields
            or value["schema_version"] not in {AUTHORIZATION_SCHEMA, AUTHORIZATION_SCHEMA_V2}):
        raise StateStoreError("Model authorization fields or schema differ.")
    billing_hash = value["billing_policy_sha256"]
    if billing_hash is not None and not re.fullmatch(r"[a-f0-9]{64}", str(billing_hash)):
        raise StateStoreError("Billing policy identity is invalid.")
    roles = value["roles"]
    if not isinstance(roles, dict) or not roles or not set(roles) <= ROLES:
        raise StateStoreError("Model authorization roles are invalid.")
    for role, policy in roles.items():
        if (not isinstance(policy, dict)
                or not {"identity", "base_url", "billing_mode", *LIMIT_FIELDS} <= set(policy)
                or set(policy) - {"identity", "base_url", "billing_mode", *LIMIT_FIELDS, *CONTEXT_LIMIT_FIELDS}):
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
        for field in CONTEXT_LIMIT_FIELDS:
            if field in policy and (type(policy[field]) is not int or policy[field] <= 0):
                raise StateStoreError("Model context limits must be positive integers.")
        window = policy.get("model_context_window", policy["request_input_token_bound"]
                           + policy["request_output_token_bound"] + 2048)
        reserve = policy.get("output_reserve", policy["request_output_token_bound"])
        margin = policy.get("safety_margin", 512)
        if window <= reserve + margin:
            raise StateStoreError("Model context window leaves no input capacity.")
        if reserve < policy['request_output_token_bound']:
            raise StateStoreError('Context output reserve must cover the authorized output bound.')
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
    from .model_capacity import effective_authorization
    return effective_authorization(view, policy)


def _request_context(view: StateReadView, call):
    request = view.read_object(ObjectRef.parse(call["request_ref"]))
    context = view.read_object(ObjectRef.parse(request["context_ref"]))
    return request, context


def model_budget_usage(view: StateReadView, authorization=None):
    authorization = read_model_authorization(view) if authorization is None else authorization
    totals = {role: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "unknown_usage_calls": 0}
              for role in authorized_models(authorization)}
    for _, ref in view.references("model_calls"):
        call = view.read_object(ref)
        request, context = _request_context(view, call)
        role = context["role"]
        if role not in totals:
            raise StateStoreError("Stored call role is outside task authorization.")
        total, limits = totals[role], authorized_models(authorization)[role]
        total["calls"] += 1
        usage = call["usage"]
        if usage is None:
            total["input_tokens"] += limits["request_input_token_bound"]
            total["output_tokens"] += output_reservation(request)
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
    """Remaining authorization, capped by the frozen per-request limit."""
    root = read_task_root(view)
    authorization = read_model_authorization(view, root)
    limits = authorization["roles"].get(role)
    if limits is None:
        raise StateStoreError("Model role is not authorized.")
    totals = model_budget_usage(view, authorization)
    from .run_control import subject_budget_usage
    subjects = subject_budget_usage(view)
    role_remaining = max(
        0,
        int(limits["max_input_tokens"]) - int(totals[role]["input_tokens"]),
    )
    global_remaining = max(
        0,
        int(root["hard_budget"]["max_input_tokens"])
        - sum(int(total["input_tokens"]) for total in totals.values()) - subjects['input_tokens'],
    )
    available = min(role_remaining, global_remaining)
    from .research_memory import build_context_budget
    budget = build_context_budget(
        role=role, model_identity=limits["identity"],
        tokenizer_identity={"algorithm": "utf8-bytes-plus-framing/v1"},
        request_bound=limits["request_input_token_bound"],
        model_context_window=limits.get("model_context_window"),
        output_reserve=limits.get("output_reserve", limits["request_output_token_bound"]),
        safety_margin=limits.get("safety_margin", 512),
    )
    return min(available, ceiling, budget["input_limit"])


def context_budget_for_role(view: StateReadView, role: str) -> dict[str, object]:
    """Return the frozen per-request input budget for one role."""
    from .research_memory import build_context_budget
    authorization = read_model_authorization(view)
    limits = authorized_models(authorization).get(role)
    if role in authorization.get("services", {}):
        return dict(input_limit=limits["request_input_token_bound"], model_context_window=limits["model_context_window"],
                    safety_margin=limits["safety_margin"], output_reserve=limits["output_reserve"])
    if limits is None:
        raise StateStoreError("Model role is not authorized.")
    return build_context_budget(
        role=role, model_identity=limits["identity"],
        tokenizer_identity={"algorithm": "utf8-bytes-plus-framing/v1"},
        request_bound=limits["request_input_token_bound"],
        model_context_window=limits.get("model_context_window"),
        output_reserve=limits.get("output_reserve", limits["request_output_token_bound"]),
        safety_margin=limits.get("safety_margin", 512),
    )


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
    from .run_control import subject_budget_usage
    subjects = subject_budget_usage(view)
    root = read_task_root(view)
    # The request bound is the operator-authorized provider ceiling.  The
    # remaining context window is an independent, smaller ceiling for this
    # particular captured input.
    context_tokens = int(context.get('token_count', 0))
    context_ceiling = limits.get('model_context_window',
        limits['request_input_token_bound'] + limits['request_output_token_bound'] + 2048)
    context_ceiling -= context_tokens + limits.get('safety_margin', 512)
    ceiling = min(limits['request_output_token_bound'], max(0, context_ceiling),
        limits['max_output_tokens']-usage[role]['output_tokens'],
        root['hard_budget']['max_output_tokens']-sum(u['output_tokens'] for u in usage.values())-subjects['output_tokens'])
    desired = max(parameters['max_tokens'],request['parameters']['max_tokens']*2)
    if ceiling > parameters['max_tokens']:
        result['max_tokens'] = min(desired,ceiling)
    return result


def repair_audit(view, parameters, *, role, feedback=None):
    """Return an auditable record for a newly selected capacity repair.

    The model request remains the source of truth for the actual payload. This
    small record explains why its capacity differs from the original request;
    it never authorizes a change to an existing call.
    """
    if feedback is None:
        return None
    call = view.get('model_calls', feedback['call_ids'][-1])
    if call is None:
        return None
    request, context = _request_context(view, call)
    adjusted = dict(parameters)
    if adjusted == request['parameters']:
        adjusted = repair_parameters(view, parameters, role=role, feedback=feedback)
    if adjusted == request['parameters']:
        return None
    authorization = read_model_authorization(view)['roles'][role]
    return {
        'source_call_id': call['call_id'],
        'source_request_parameters': dict(request['parameters']),
        'adjusted_parameters': dict(adjusted),
        'reason': 'provider_confirmed_output_truncation',
        'role': role,
        'model_identity': dict(context['model_identity']),
        'authorization_bound': authorization['request_output_token_bound'],
        'context_window': authorization.get('model_context_window'),
        'safety_margin': authorization.get('safety_margin', 512),
    }


def affordable_parameters(transport, context, operation, parameters, *, default_limit):
    """Cap an optional increase before preparing its immutable request.

    The normal ledger still reserves and settles the actual call. This read only
    computes whether extra output can fit in the remaining budget.
    """
    if parameters['max_tokens'] <= default_limit:
        return parameters
    ledger = getattr(transport,'ledger',None)
    if ledger is None:
        return parameters
    client = transport.client
    receipt = ledger.receipt()
    price = ledger._pricing(client.base_url,client.model)
    from edara.llm.budget import _priced_microusd
    payload = client._build_payload(context['messages'],max_tokens=parameters['max_tokens'],
        temperature=parameters['temperature'],json_mode=True,request_options_override=parameters['request_options'])
    input_bound = max(len(json.dumps(payload,ensure_ascii=True).encode())+1024,
                      client.billing_prompt_token_upper_bound or 0)
    available = (receipt['policy']['max_cost_microusd']-receipt['totals']['charged_cost_microusd']
        -_priced_microusd(input_bound,price['input_microusd_per_million_tokens']))
    rate = price['output_microusd_per_million_tokens']
    ceiling = parameters['max_tokens'] if rate==0 else max(0,available*1000000//rate)
    remaining_tokens = receipt['policy']['max_total_tokens']-receipt['totals']['charged_tokens']-input_bound
    ceiling = min(ceiling,remaining_tokens)
    return dict(parameters,max_tokens=max(default_limit,min(parameters['max_tokens'],ceiling)))


def validate_model_budget_transition(view: StateReadView, batch: CommitBatch) -> None:
    from .model_capacity import validate_transition
    validate_transition(view, batch)
    for update in batch.updates:
        if update.collection != "model_calls":
            continue
        call = view.read_object(update.value)
        validate_model_call_budget(view, call)


def validate_model_call_budget(view: StateReadView, call: dict[str, object]) -> None:
    """Check one prospective call against frozen budgets without writing state."""
    if call["phase"] not in {"prepared", "committed"}:
        # Save actual responses even when usage exceeded its reservation.
        # Their scientific consumption must still satisfy the frozen budget.
        return
    root = read_task_root(view)
    authorization = read_model_authorization(view, root)
    request, context = _request_context(view, call)
    limits = authorized_models(authorization).get(context["role"])
    if limits is None or request["model_identity"] != limits["identity"]:
        raise StateStoreError("Model request differs from its authorized role identity.")
    output_bound = output_reservation(request)
    budget = context_budget_for_role(view, context['role'])
    request_input_limit = budget['input_limit']
    if (context["token_count"] > request_input_limit
            or output_bound > limits["request_output_token_bound"]
            or context['token_count'] + output_bound + budget['safety_margin'] > budget['model_context_window']):
        raise ModelBudgetExceeded("Model request exceeds its frozen token reservation.")
    totals = model_budget_usage(view, authorization)
    from .run_control import subject_budget_usage
    subjects = subject_budget_usage(view)
    role_total = totals[context["role"]]
    if call["phase"] == "committed" and call["usage"] is not None:
        committed_input_limit = limits["request_input_token_bound"]
        if (call["usage"]["input_tokens"] > committed_input_limit
                or call["usage"]["output_tokens"] > output_bound):
            raise ModelBudgetExceeded("Model response exceeded its request token reservation.")
    reserved = ({"calls": 1, "input_tokens": request_input_limit, "output_tokens": output_bound}
                if call["phase"] == "prepared" else {"calls": 0, "input_tokens": 0, "output_tokens": 0})
    for field, extra in reserved.items():
        if role_total[field] + extra > limits["max_" + field]:
            raise ModelBudgetExceeded(f"Model role {field} budget is exhausted.")
        global_limit = "max_model_calls" if field == "calls" else "max_" + field
        if subjects[field] + sum(total[field] for total in totals.values()) + extra > root["hard_budget"][global_limit]:
            raise ModelBudgetExceeded(f"Task model {field} budget is exhausted.")
