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
AUTHORIZATION_SCHEMA_V3 = "edara.agent-model-authorization/v3"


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
    shared_cost = isinstance(value, dict) and value.get('schema_version') == AUTHORIZATION_SCHEMA_V3
    if shared_cost:
        fields.add('quota_policy')
        if value.get('quota_policy') != 'shared_cost_only/v1':
            raise StateStoreError('Model quota policy differs.')
    if isinstance(value, dict) and (value.get("schema_version") == AUTHORIZATION_SCHEMA_V2 or shared_cost and 'services' in value):
        from .decisions import SERVICE, validate_service
        fields.add("services")
        if not isinstance(value.get("services"), dict) or set(value["services"]) != {SERVICE}:
            raise StateStoreError("Auxiliary service authorization differs.")
        validate_service(value["services"][SERVICE])
        if value.get("billing_policy_sha256") is None:
            raise StateStoreError("Decisions requires a priced billing policy.")
    if (not isinstance(value, dict) or set(value) != fields
            or value["schema_version"] not in {AUTHORIZATION_SCHEMA, AUTHORIZATION_SCHEMA_V2, AUTHORIZATION_SCHEMA_V3}):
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
        if (not shared_cost and (policy["request_input_token_bound"] > policy["max_input_tokens"]
                or policy["request_output_token_bound"] > policy["max_output_tokens"])):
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
        if not shared_cost and reserve < policy['request_output_token_bound']:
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


def unknown_input_reservation(view, context, authorization, request=None):
    """Keep the original request's reservation when later capacity is enlarged."""
    if request is not None and request.get('capacity_decision') is not None:
        return request['capacity_decision']['billing_input_token_upper_bound']
    role = context['role']
    if authorization['schema_version'] != AUTHORIZATION_SCHEMA_V3:
        return authorized_models(authorization)[role]['request_input_token_bound']
    from .stage_checkpoints import continuation_refs
    from .model_capacity import COLLECTION, _read_grant, _after
    root = read_task_root(view)
    original = validate_model_authorization(json.loads(view.read_blob(ObjectRef.parse(root['budget_capsule']))))
    cutoff = context['state_ref']['sequence']
    refs = continuation_refs(view, cutoff=cutoff)
    scope = view.state_ref.run_id if not refs else view.continuation_metadata(refs[0][1])['branch_id']
    ref = view.reference(COLLECTION, scope)
    if ref is not None and view.version_sequence(COLLECTION, scope) <= cutoff:
        original = _after(original, _read_grant(view, ref)['profile'])
    return authorized_models(original)[role]['request_input_token_bound']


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
            total["input_tokens"] += unknown_input_reservation(view, context, authorization, request)
            total["output_tokens"] += output_reservation(request)
            total["unknown_usage_calls"] += call["phase"] != "prepared"
        else:
            total["input_tokens"] += usage["input_tokens"]
            total["output_tokens"] += usage["output_tokens"]
    from .checkpoint_recovery import inherited_usage
    for role, delta in inherited_usage(view, 'models').items():
        for key, value in delta.items():
            totals[role][key] += value
    return totals


def effective_request_input_limit(
    view: StateReadView,
    role: str,
    *,
    ceiling: int | None = None,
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
    if authorization['schema_version'] == AUTHORIZATION_SCHEMA_V3:
        available = budget['input_limit']
    return min(available, budget['input_limit'] if ceiling is None else ceiling, budget['input_limit'])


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


def repair_parameters(view, parameters, *, role, feedback=None, attempted_context=None):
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
    from .preparation_delivery import binding as preparation_binding
    if preparation_binding(view, request) is not None:
        return dict(request['parameters'])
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
    # Prospective response delivery passes the actual complete rendered input.
    # Legacy callers retain the saved input used by their original contract.
    if attempted_context is not None:
        if attempted_context['role'] != role or attempted_context['model_identity'] != context['model_identity']:
            raise StateStoreError('Capacity retry changed its model or role.')
        context = attempted_context
    context_tokens = int(context.get('token_count', 0))
    context_ceiling = limits.get('model_context_window',
        limits['request_input_token_bound'] + limits['request_output_token_bound'] + 2048)
    context_ceiling -= context_tokens + limits.get('safety_margin', 512)
    ceiling = min(limits['request_output_token_bound'], max(0, context_ceiling),
        limits['max_output_tokens']-usage[role]['output_tokens'],
        root['hard_budget']['max_output_tokens']-sum(u['output_tokens'] for u in usage.values())-subjects['output_tokens'])
    if authorization['schema_version'] == AUTHORIZATION_SCHEMA_V3:
        ceiling = min(limits['request_output_token_bound'], max(0, context_ceiling))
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
    if receipt['policy']['max_total_tokens'] is not None:
        remaining_tokens = receipt['policy']['max_total_tokens']-receipt['totals']['charged_tokens']-input_bound
        ceiling = min(ceiling,remaining_tokens)
    return dict(parameters,max_tokens=max(default_limit,min(parameters['max_tokens'],ceiling)))


def _maximum_task_remaining(view, role):
    authorization = read_model_authorization(view)
    from .run_control import run_model_cost, subject_budget_usage
    hard = read_task_root(view)['hard_budget']
    cost = max(0, hard['max_cost_microusd'] - run_model_cost(view))
    if authorization['schema_version'] == AUTHORIZATION_SCHEMA_V3:
        return dict(input_tokens=None, output_tokens=None, calls=None, cost_microusd=cost)
    totals = model_budget_usage(view, authorization)
    subjects = subject_budget_usage(view)
    limits = authorization['roles'][role]
    tokens = {field: max(0, min(limits['max_' + field] - totals[role][field],
        hard['max_model_calls' if field == 'calls' else 'max_' + field]
        - subjects[field] - sum(row[field] for row in totals.values())))
        for field in ('input_tokens', 'output_tokens', 'calls')}
    return dict(tokens, cost_microusd=cost)


def _maximum_budget(evidence, *, base_url, model_id, task_remaining):
    from edara.llm.budget import validate_budget_receipt, _policy_price_index
    from .effective_budget import scope_remaining
    receipt = evidence['receipt']
    validate_budget_receipt(receipt)
    policy, used = receipt['policy'], receipt['totals']
    scope = scope_remaining(evidence)
    remaining_cost = max(0, policy['max_cost_microusd'] - used['charged_cost_microusd'])
    if scope is not None:
        remaining_cost = min(remaining_cost, scope)
    remaining_cost = min(remaining_cost, task_remaining['cost_microusd'])
    price = _policy_price_index(policy)[(base_url, model_id)]
    return dict(cost_microusd=remaining_cost,
        total_tokens=None if policy['max_total_tokens'] is None else max(0, policy['max_total_tokens'] - used['charged_tokens']),
        calls=None if policy['max_calls'] is None else max(0, policy['max_calls'] - used['attempted_calls']),
        task=task_remaining, pricing=dict(price))


def plan_request_capacity(transport, context, operation, parameters):
    """One zero-send calculation for preview, journal and actual reservation."""
    from .model_capacity import request_capability, maximum_profile, select_maximum_output, DECISION_SCHEMA
    from .store_v2 import digest
    from edara.llm.budget import _priced_microusd
    from edara.llm.request_wire import ASCII_JSON, encode_request_payload
    view = transport.journal.store.view()
    capability = request_capability(view, context['role'])
    if capability['verification'] != 'endpoint_verified':
        raise ModelBudgetExceeded('maximum_capacity_unverified: this endpoint capability is not confirmed.')
    ledger = transport.ledger
    if ledger is None or not callable(getattr(ledger, 'budget_evidence', None)):
        raise ModelBudgetExceeded('Maximum capacity requires the original campaign budget evidence.')
    evidence = ledger.budget_evidence()
    remaining = _maximum_budget(evidence, base_url=capability['base_url'],
        model_id=capability['identity']['model_id'], task_remaining=_maximum_task_remaining(view, context['role']))
    if any(n is not None and n <= 0 for n in (remaining['calls'], remaining['task']['calls'])):
        raise ModelBudgetExceeded('maximum_capacity_unavailable: no request allowance remains.')
    physical = min(capability['max_output_tokens'],
        capability['model_context_window'] - context['token_count'] - capability['safety_margin'])
    if physical <= 0:
        raise ModelBudgetExceeded('maximum_capacity_unavailable: complete input leaves no output space.')
    client = transport.client
    encoding = getattr(client, 'request_wire_encoding', ASCII_JSON)
    def reservation(amount):
        payload = client._build_payload(context['messages'], max_tokens=amount,
            temperature=parameters['temperature'], json_mode=True,
            request_options_override=parameters['request_options'])
        if payload['max_tokens'] != amount or payload['messages'] != context['messages']:
            raise StateStoreError('Provider construction changed the frozen maximum-capacity request.')
        # A capacity decision binds canonical object order for the whole wire.
        # Journal JSON storage cannot then change its hash between prepare/send.
        wire = encode_request_payload(payload, encoding, canonical_order=True)
        return len(wire) + 1024, __import__('hashlib').sha256(wire).hexdigest()
    def fits(amount):
        inputs, _ = reservation(amount)
        price = remaining['pricing']
        cost = (_priced_microusd(inputs, price['input_microusd_per_million_tokens'])
                + _priced_microusd(amount, price['output_microusd_per_million_tokens']))
        return (cost <= remaining['cost_microusd']
            and (remaining['total_tokens'] is None or inputs + amount <= remaining['total_tokens'])
            and (remaining['task']['input_tokens'] is None or inputs <= remaining['task']['input_tokens'])
            and (remaining['task']['output_tokens'] is None or amount <= remaining['task']['output_tokens']))
    # Wire length changes with the decimal max_tokens field. Find the largest
    # feasible integer using the same serialization and rounded prices as send.
    low, high = 0, physical
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    if low <= 0:
        raise ModelBudgetExceeded('maximum_capacity_unavailable: remaining budget cannot fund the complete request.')
    selected = select_maximum_output(capability, input_count=context['token_count'], budget_output_limit=low)
    amount = selected['max_tokens']
    inputs, wire_sha = reservation(amount)
    price = remaining['pricing']
    # An unconstrained budget is reported independently from the physical cap.
    factors = [name for name in selected['limiting_factors'] if name != 'budget' or low < physical]
    decision = dict(schema_version=DECISION_SCHEMA, operation_id=operation,
        source_state_ref=view.state_ref.as_dict(), profile_sha256=digest(maximum_profile(view)),
        role=context['role'], capability=capability, messages_sha256=digest(context['messages']),
        sources_sha256=digest(dict(source_refs=context['source_refs'], required_ids=context['required_ids'])),
        input_count=context['token_count'], input_algorithm='utf8-bytes-plus-framing/v1',
        input_limit=capability['model_context_window'] - capability['safety_margin'] - amount,
        capture_input_limit=capability['model_context_window'] - capability['safety_margin'] - 1,
        max_tokens=amount, limiting_factors=factors, budget_evidence=evidence, remaining=remaining,
        billing_input_token_upper_bound=inputs, billing_output_token_limit=amount,
        reserved_cost_microusd=_priced_microusd(inputs, price['input_microusd_per_million_tokens'])
            + _priced_microusd(amount, price['output_microusd_per_million_tokens']),
        request_wire_encoding=encoding, wire_sha256=wire_sha,
        timeout_seconds=selected['timeout_seconds'])
    return dict(parameters=dict(parameters, max_tokens=amount), capacity_decision=decision)


def validate_request_capacity_decision(view, request, context):
    """Replay the same selector from its captured authority, without network or ledger I/O."""
    from types import SimpleNamespace
    from .model_capacity import validate_capacity_decision
    from .effective_budget import validate_authority, EVIDENCE_V2
    from .stage_checkpoints import execution_scope, ancestor_scopes
    from .store_v2 import StateRef
    decision = validate_capacity_decision(request['capacity_decision'])
    source = view.at(StateRef.parse(decision['source_state_ref']))
    from .proposal_delivery_admission import response_body, response_progress
    from .output_context import scientific_prompt
    from .proposal_response_protocol import DELIVERY_V3
    body = response_body(scientific_prompt(source, request))
    if body is None or body.get('response_delivery', {}).get('schema_version') != DELIVERY_V3:
        raise StateStoreError('Maximum capacity is only authorized for explicit four-stage scientific requests.')
    progress = response_progress(source, request['operation_id'], body)
    expected_role = 'proposer' if progress['stage'] in {'method', 'plan'} else 'scientific_reviewer'
    if progress != body['response_delivery'] or context['role'] != expected_role:
        raise StateStoreError('Maximum capacity changed its scientific stage or authorized role.')
    evidence = decision['budget_evidence']
    root = read_task_root(source)
    config = json.loads(source.read_blob(ObjectRef.parse(root['config_capsule'])))
    validate_authority(evidence, config)
    if (evidence.get('schema_version') != EVIDENCE_V2
            or evidence.get('scope_id') != execution_scope(source)
            or evidence.get('ancestor_scopes') != ancestor_scopes(source)):
        raise StateStoreError('Maximum capacity lost its original budget scope or ancestors.')
    parameters = request['parameters']
    def payload(messages, *, max_tokens, temperature, json_mode, request_options_override):
        body = dict(model=request['model_identity']['model_id'], messages=messages,
            max_tokens=max_tokens, temperature=temperature, **request_options_override)
        if parameters['response_format_json']:
            body['response_format'] = {'type': 'json_object'}
        return body
    transport = SimpleNamespace(journal=SimpleNamespace(store=SimpleNamespace(view=lambda: source)),
        ledger=SimpleNamespace(budget_evidence=lambda: evidence),
        client=SimpleNamespace(_build_payload=payload, request_wire_encoding=decision['request_wire_encoding']))
    expected = plan_request_capacity(transport, context, request['operation_id'], parameters)
    if (expected['capacity_decision'] != decision or expected['parameters'] != parameters
            or context['token_limit'] != decision['capture_input_limit']
            or context['token_count'] > decision['input_limit']):
        raise StateStoreError('Maximum request capacity does not match its measured input and captured authority.')
    return decision


def validate_model_budget_transition(view: StateReadView, batch: CommitBatch) -> None:
    from .model_capacity import validate_transition
    validate_transition(view, batch)
    cached_usage = None
    def usage(authorization):
        nonlocal cached_usage
        if cached_usage is None:
            from .run_control import subject_budget_usage
            # Every call in this batch is checked against the same frozen view.
            cached_usage = model_budget_usage(view, authorization), subject_budget_usage(view)
        return cached_usage
    for update in batch.updates:
        if update.collection != "model_calls":
            continue
        call = view.read_object(update.value)
        validate_model_call_budget(view, call, _usage=usage)


def validate_model_call_budget(view: StateReadView, call: dict[str, object], *, _usage=None) -> None:
    """Check one prospective call against frozen budgets without writing state."""
    if call['phase'] == 'prepared':
        from .retained_review import awaiting_capacity
        if awaiting_capacity(view):
            raise StateStoreError('Retained Review capacity permits saved responses only; authorize new capacity before a new request.')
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
    decision = None
    if request.get('schema_version') == 'edara.agent-model-request/v4':
        decision = validate_request_capacity_decision(view, request, context)
        if call['phase'] == 'prepared' and decision['source_state_ref'] != view.state_ref.as_dict():
            raise StateStoreError('Maximum capacity must be captured at the request preparation boundary.')
        request_input_limit = decision['billing_input_token_upper_bound']
    else:
        budget = context_budget_for_role(view, context['role'])
        request_input_limit = budget['input_limit']
    if decision is None and (context["token_count"] > request_input_limit
            or output_bound > limits["request_output_token_bound"]
            or context['token_count'] + output_bound + budget['safety_margin'] > budget['model_context_window']):
        raise ModelBudgetExceeded("Model request exceeds its frozen token reservation.")
    if _usage is None:
        totals = model_budget_usage(view, authorization)
        from .run_control import subject_budget_usage
        subjects = subject_budget_usage(view)
    else:
        totals, subjects = _usage(authorization)
    role_total = totals[context["role"]]
    if call["phase"] == "committed" and call["usage"] is not None:
        committed_input_limit = decision['billing_input_token_upper_bound'] if decision else limits["request_input_token_bound"]
        if (call["usage"]["input_tokens"] > committed_input_limit
                or call["usage"]["output_tokens"] > output_bound):
            raise ModelBudgetExceeded("Model response exceeded its request token reservation.")
    reserved = ({"calls": 1, "input_tokens": request_input_limit, "output_tokens": output_bound}
                if call["phase"] == "prepared" else {"calls": 0, "input_tokens": 0, "output_tokens": 0})
    if authorization['schema_version'] == AUTHORIZATION_SCHEMA_V3:
        return
    for field, extra in reserved.items():
        if role_total[field] + extra > limits["max_" + field]:
            raise ModelBudgetExceeded(f"Model role {field} budget is exhausted.")
        global_limit = "max_model_calls" if field == "calls" else "max_" + field
        if subjects[field] + sum(total[field] for total in totals.values()) + extra > root["hard_budget"][global_limit]:
            raise ModelBudgetExceeded(f"Task model {field} budget is exhausted.")
