"""One source-bound lossless representation resolution for output regeneration."""
from copy import deepcopy
import json

from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .context_encoding import capsule_body, render_wire_body
from .context_structured_encoding import WIRE_ENCODING
from .research_memory import ContextBudgetExceeded, validate_context_capsule

SCHEMA = 'edara.agent-context-management/v6'
TRANSFORM = 'edara.context-regeneration-encoding/v1'
TRANSFORM_V2 = 'edara.context-regeneration-encoding/v2'
CAPABILITY = 'context.reencode'
REF_FIELDS = ('prepared_ref', 'output_plan_ref', 'output_resolution_ref', 'source_call_ref',
              'source_request_ref', 'source_response_ref', 'source_context_ref', 'implementation_ref')


class Unavailable(Exception):
    pass


def enabled(view):
    from .resume_state import current, CONTINUATION_CONTRACT
    row = current(view)
    return (row is not None and row.get('continuation_contract') == CONTINUATION_CONTRACT
            and 'agent/context_regeneration_encoding.py' in row['package_sources'])


def reencode(snapshot, *, state_ref, input_limit, transform=TRANSFORM):
    """Old transforms retain text; v2 decodes the verified outer JSON once."""
    from .research_context import request_token_upper_bound
    body = capsule_body(snapshot)
    if transform == TRANSFORM_V2:
        if not isinstance(body.get('query'), str):
            raise StateStoreError('Prospective regeneration requires the saved outer JSON string.')
        body = dict(body, query=json.loads(body['query']))
        if not isinstance(body['query'], dict) or set(body['query']) != {'original_request', 'output_instruction'}:
            raise StateStoreError('Prospective regeneration changed the original wrapper.')
    elif transform != TRANSFORM:
        raise StateStoreError('Unknown regeneration representation transform.')
    wire, referenced = render_wire_body(body, encoding=WIRE_ENCODING)
    value = deepcopy(snapshot)
    value.update(schema_version='edara.agent-context-capsule/v5', state_ref=state_ref.as_dict(),
        wire_encoding=WIRE_ENCODING,
        query_encoding='references' if referenced else 'json' if isinstance(body['query'], dict) else 'text',
        token_limit=input_limit, retrieval_token_limit=input_limit)
    value['messages'][1]['content'] = wire
    value['token_count'] = request_token_upper_bound(value['messages'])
    retrieval = {key: body[key] for key in ('source_columns', 'sources')}
    value['retrieval_token_count'] = request_token_upper_bound([
        dict(role='user', content=render_wire_body(retrieval, encoding=WIRE_ENCODING)[0])])
    if max(value['token_count'], value['retrieval_token_count']) > input_limit:
        if transform == TRANSFORM_V2:
            from .research_memory import response_capacity_diagnostic
            value['token_limit'] = max(value['token_count'], value['retrieval_token_count'], input_limit)
            value['retrieval_token_limit'] = max(value['retrieval_token_count'], input_limit)
            value['capsule_sha256'] = digest({k: v for k, v in value.items() if k != 'capsule_sha256'})
            captured = validate_context_capsule(value)
            raise ContextBudgetExceeded('Complete regeneration still exceeds its frozen input bound.', management=dict(
                snapshot=captured, capacity_diagnostic=response_capacity_diagnostic(captured, input_limit)))
        raise ContextBudgetExceeded('Complete regeneration still exceeds its frozen input bound.')
    value['capsule_sha256'] = digest({k: v for k, v in value.items() if k != 'capsule_sha256'})
    validate_context_capsule(value)
    from .contracts import canonical_json_bytes
    if canonical_json_bytes(capsule_body(value)) != canonical_json_bytes(body):
        raise StateStoreError('Regeneration encoding changed complete decoded content.')
    return value


def source(view, plan_ref, *, unresolved=True, transform=None):
    from .context_management import pending_plans
    from .context_wire_policy import effective
    from .model_budget_state import context_budget_for_role
    from .output_context import plans_for, INSTRUCTION
    from .contracts import canonical_json_bytes
    from .review_cycle import dependency_refs
    if not enabled(view):
        raise Unavailable('Implementation is not explicitly bound.')
    plan = view.read_object(plan_ref)
    from .proposal_response_protocol import recovery_enabled, REQUEST_REPRESENTATION
    from .proposal_delivery_admission import response_body
    prospective = recovery_enabled(view) and response_body(plan['prompt']) is not None
    transform = transform or (TRANSFORM_V2 if prospective else TRANSFORM)
    if transform == TRANSFORM_V2 and not prospective:
        raise Unavailable('Structured regeneration requires the explicit response delivery binding.')
    if (plan['cause'] != 'input_capacity' or ':output:' not in plan['operation_id']
            or not isinstance(plan.get('snapshot'), dict)):
        raise Unavailable('Only a captured output-regeneration input plan is supported.')
    if unresolved and ([ref for _, ref, _ in pending_plans(view)] != [plan_ref]
                       or view.reference('context_resolutions', plan_ref.sha256) is not None):
        raise Unavailable('One unresolved regeneration input plan is required.')
    if any(view.read_object(ref)['operation_id'] == plan['operation_id']
           for _, ref in view.references('model_requests')):
        raise Unavailable('An existing regeneration request cannot be replaced.')
    prepared_ref = ObjectRef.parse(plan['prepared_ref'])
    prepared = view.read_object(prepared_ref)
    call = prepared['invocation']
    if (view.reference('skill_invocations', call['invocation_id']) != prepared_ref
            or view.reference('plan_nodes', call['plan_node_id']) != ObjectRef.parse(prepared['node_ref'])
            or view.get('executions', call['invocation_id']) is not None):
        raise Unavailable('The original prepared invocation is no longer current.')
    try:
        dependencies = dependency_refs(view, call['plan_node_id'])
    except StateStoreError:
        raise Unavailable('The original recursive dependencies are no longer verified.') from None
    original, output_sha = plan['operation_id'].rsplit(':output:', 1)
    out_ref = view.reference('context_plans', output_sha)
    resolution_ref = view.reference('context_resolutions', output_sha)
    if out_ref is None or resolution_ref is None:
        raise Unavailable('Regeneration lacks its Policy output-management resolution.')
    out = view.read_object(out_ref)
    resolution = view.read_object(resolution_ref)
    if (out['cause'] != 'output_truncated' or out['operation_id'] != original
            or out['prepared_ref'] != plan['prepared_ref'] or out['prompt'] != plan['prompt']
            or out['system'] != plan['system'] or out['budget'] != plan['budget']
            or resolution.get('mode') != 'output_compact' or resolution.get('status') != 'completed'
            or resolution['plan_ref'] != out_ref.as_dict() or resolution['call_id'] != out['call_id']
            or len(plans_for(view, original)) > 3):
        raise Unavailable('The original output regeneration authorization differs.')
    source_call = view.get('model_calls', out['call_id'])
    if (source_call is None or source_call['phase'] != 'committed'
            or source_call['response_ref'] is None):
        raise Unavailable('The original truncated response must remain committed.')
    request = view.read_object(ObjectRef.parse(source_call['request_ref']))
    original_context = view.read_object(ObjectRef.parse(request['context_ref']))
    if (request['operation_id'].split(':output:', 1)[0] != original
            or original_context != out['snapshot']
            or original_context.get('wire_encoding') != WIRE_ENCODING
            or effective(view, call) != WIRE_ENCODING or effective(view) != WIRE_ENCODING
            or context_budget_for_role(view, plan['role']) != plan['budget']):
        raise Unavailable('The original encoding, identity or frozen budget is not authorized.')
    first = min(plans_for(view, original), key=lambda item: item[1]['state_ref']['sequence'])[1]
    original_body = capsule_body(first['snapshot'])
    parsed = response_body(first['prompt'])
    if parsed is not None:
        original_body = dict(original_body, query=parsed)
    expected = canonical_json_bytes(dict(original_request=original_body,
                                         output_instruction=INSTRUCTION)).decode().strip()
    body = capsule_body(plan['snapshot'])
    if (not isinstance(body['query'], str) or body['query'] != expected
            or plan['snapshot']['messages'][0]['content'] != plan['system']
            or plan['snapshot']['role'] != plan['role']
            or plan['snapshot']['model_identity'] != plan['budget']['model_identity']):
        raise Unavailable('Regeneration must retain its complete original query string and sources.')
    captured = reencode(plan['snapshot'], state_ref=view.state_ref, input_limit=plan['budget']['input_limit'], transform=transform)
    binding = dict(prepared_ref=plan['prepared_ref'], output_plan_ref=out_ref.as_dict(),
        output_resolution_ref=resolution_ref.as_dict(),
        source_call_ref=view.reference('model_calls', out['call_id']).as_dict(),
        source_request_ref=source_call['request_ref'], source_response_ref=source_call['response_ref'],
        source_context_ref=request['context_ref'],
        implementation_ref=view.reference('resume_implementation', 'current').as_dict(),
        dependency_refs=dependencies, decoded_sha256=digest(body), template_capsule_sha256=captured['capsule_sha256'])
    if transform == TRANSFORM_V2:
        binding.update(request_representation=REQUEST_REPRESENTATION,
            encoded_decoded_sha256=digest(capsule_body(captured)))
    return plan, binding, captured


def available(view, plan_ref):
    try:
        source(view, plan_ref)
        return True
    except (Unavailable, ContextBudgetExceeded):
        return False


def record(view, plan_ref):
    _, binding, _ = source(view, plan_ref)
    return dict(schema_version=SCHEMA, transform=TRANSFORM_V2 if 'request_representation' in binding else TRANSFORM,
        mode='reencode', status='completed',
        state_ref=view.state_ref.as_dict(), plan_ref=plan_ref.as_dict(), call_id=None, binding=binding)


def validate(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'transform', 'mode', 'status', 'state_ref', 'plan_ref', 'call_id', 'binding'}
            or value['schema_version'] != SCHEMA or value['transform'] not in {TRANSFORM, TRANSFORM_V2}
            or value['mode'] != 'reencode' or value['status'] != 'completed' or value['call_id'] is not None):
        raise StateStoreError('Regeneration encoding resolution contract differs.')
    StateRef.parse(value['state_ref']); ObjectRef.parse(value['plan_ref'])
    b = value['binding']
    extra = {'request_representation', 'encoded_decoded_sha256'} if value['transform'] == TRANSFORM_V2 else set()
    if not isinstance(b, dict) or set(b) != set(REF_FIELDS) | {'dependency_refs', 'decoded_sha256', 'template_capsule_sha256'} | extra:
        raise StateStoreError('Regeneration encoding source bindings differ.')
    if extra:
        from .proposal_response_protocol import REQUEST_REPRESENTATION
        if b['request_representation'] != REQUEST_REPRESENTATION:
            raise StateStoreError('Regeneration encoding request representation differs.')
    for key in REF_FIELDS:
        ObjectRef.parse(b[key])
    if not isinstance(b['dependency_refs'], dict):
        raise StateStoreError('Regeneration encoding dependencies are missing.')
    for ref in b['dependency_refs'].values():
        ObjectRef.parse(ref)
    for key in ('decoded_sha256', 'template_capsule_sha256', *(('encoded_decoded_sha256',) if extra else ())):
        if not isinstance(b[key], str) or len(b[key]) != 64 or any(c not in '0123456789abcdef' for c in b[key]):
            raise StateStoreError('Regeneration encoding digest is invalid.')
    return value


def execute(loop, turn, plan_ref):
    view = loop.store.view()
    row = record(view, plan_ref)
    ref = loop.store.put_object('context_management', row)
    return loop.store.commit(view.state_ref, CommitBatch((
        StateUpdate('context_management', ref.sha256, ref),
        StateUpdate('context_resolutions', plan_ref.sha256, ref),
        StateUpdate('turn_outcomes', turn['turn_id'], ref)), audit_refs=(plan_ref,), reason='context_reencoded'))


def validate_transition(view, batch, row):
    validate(row)
    ref = ObjectRef.parse(row['plan_ref'])
    if row != record(view, ref):
        raise StateStoreError('Regeneration encoding differs from its exact original sources.')
    updates = [u for u in batch.updates if u.collection != 'run_summaries']
    results = [u for u in updates if u.collection == 'context_management']
    outcomes = [u for u in updates if u.collection == 'turn_outcomes']
    resolutions = [u for u in updates if u.collection == 'context_resolutions']
    if (len(updates) != 3 or len(results) != 1 or len(outcomes) != 1 or len(resolutions) != 1
            or results[0].key != digest(row) or view.read_object(results[0].value) != row
            or outcomes[0].value != results[0].value or resolutions[0].value != results[0].value
            or resolutions[0].key != ref.sha256):
        raise StateStoreError('Regeneration encoding needs one atomic zero-call Policy resolution.')
    turn = view.get('turn_decisions', outcomes[0].key)
    if (turn is None or turn['selected_action']['action_type'] != 'context_management'
            or turn['selected_action']['capability_id'] != CAPABILITY
            or turn['selected_action']['plan_node_id'] != view.read_object(ObjectRef.parse(row['binding']['prepared_ref']))['invocation']['plan_node_id']):
        raise StateStoreError('Regeneration encoding lacks its selected Policy action.')


def context(view, operation, *, system, prompt):
    for key, ref in view.references('context_plans'):
        plan = view.read_object(ref)
        resolution = view.get('context_resolutions', key)
        if plan['operation_id'] != operation or not resolution or resolution.get('schema_version') != SCHEMA:
            continue
        row = validate(resolution)
        fixed = view.at(StateRef.parse(row['state_ref']))
        if row != record(fixed, ref):
            raise StateStoreError('Regeneration encoding resolution lost its historical binding.')
        try:
            _, binding, captured = source(view, ref, unresolved=False, transform=row['transform'])
        except (Unavailable, ContextBudgetExceeded) as error:
            raise StateStoreError(str(error)) from error
        if (plan['system'] != system or plan['prompt'] != prompt
                or {k: v for k, v in binding.items() if k != 'template_capsule_sha256'} !=
                   {k: v for k, v in row['binding'].items() if k != 'template_capsule_sha256'}):
            raise StateStoreError('Regeneration encoding changed invocation, dependencies or source authority.')
        return captured
    return None


def validate_request(view, request, captured):
    operation = request['operation_id']
    from .output_context import scientific_prompt
    if ':output:' not in operation:
        return False
    fixed = view.at(StateRef.parse(captured['state_ref']))
    expected = context(fixed, operation, system=captured['messages'][0]['content'],
                       prompt=scientific_prompt(fixed, request))
    if expected is None:
        return False
    if expected != captured:
        raise StateStoreError('Regeneration request differs from its bound complete reencoding.')
    return True


CODEC = ObjectCodec('context_management', SCHEMA, validate)
