"""Freeze a complete paid atomic delivery segment before its first send."""
from copy import deepcopy
import json

from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, CommitBatch, StateUpdate, digest
from .work_successor import PROFILE

SCHEMA = 'edara.proposal-delivery-budget/v1'
COLLECTION = 'proposal_delivery_budgets'


def facts(view, request):
    from .output_context import scientific_prompt
    from .proposal_delivery_admission import _strategy, _progress
    if ':model:proposer:' not in request['operation_id']:
        return None
    prompt = scientific_prompt(view, request)
    if _strategy(prompt) != PROFILE:
        return None
    progress = _progress(prompt)
    binding = dict(profile=PROFILE, work_bindings=progress['work_bindings'])
    from .model_budget_state import read_model_authorization
    from .work_continuation import _config
    from edara.llm.budget import _priced_microusd
    role = read_model_authorization(view)['roles']['proposer']
    if request['model_identity'] != role['identity']:
        raise StateStoreError('Delivery budget requires its originally authorized Proposer.')
    price = next(p for p in _config(view)['billing_policy']['pricing']
        if p['base_url'] == role['base_url'] and p['model'] == role['identity']['model_id'])
    bound = role['request_input_token_bound']
    output = request['parameters']['max_tokens']
    unit = (_priced_microusd(bound, price['input_microusd_per_million_tokens'])
            + _priced_microusd(output, price['output_microusd_per_million_tokens']))
    # Two formal deliveries, at most one transfer replacement across both.
    return dict(segment_id='delivery-' + digest(binding), binding=binding,
        input_bound=bound, parameters=deepcopy(request['parameters']), model_identity=request['model_identity'],
        max_deliveries=2, transport_replacements=1, cost_upper_microusd=3 * unit)


def compatible(row, current):
    parameters = dict(current['parameters'], max_tokens=row['parameters']['max_tokens'])
    return (row['binding'] == current['binding'] and row['input_bound'] == current['input_bound']
        and row['model_identity'] == current['model_identity'] and row['parameters'] == parameters
        and current['parameters']['max_tokens'] <= row['parameters']['max_tokens'])


def ensure_paid_segment(store, request_ref):
    from .work_continuation import budget_evidence, check_money
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    view = store.view(); request = view.read_object(request_ref)
    current = facts(view, request)
    if current is None:
        return
    existing = view.get(COLLECTION, current['segment_id'])
    if existing is not None:
        if not compatible(existing, current):
            raise StateStoreError('Delivery segment cannot change frozen parameters or material binding.')
        return
    evidence = budget_evidence(view)
    available = check_money(view, evidence, 0)
    if current['cost_upper_microusd'] > available['remaining_microusd']:
        from edara.llm.budget import LLMBudgetError
        raise LLMBudgetError('budget_exhausted',
            'Complete Proposal delivery segment including repair and transport replacement exceeds campaign funds.',
            limit='cost')
    money = check_money(view, evidence, current['cost_upper_microusd'])
    evidence_ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(evidence))
    row = dict(schema_version=SCHEMA, source_state_ref=view.state_ref.as_dict(),
        request_ref=request_ref.as_dict(), budget_evidence_ref=evidence_ref.as_dict(), money=money, **current)
    ref = store.put_object('research_artifact', row)
    store.commit(view.state_ref, CommitBatch((StateUpdate(COLLECTION, row['segment_id'], ref),),
        audit_refs=(ref, evidence_ref), reason='complete_proposal_delivery_segment_frozen'))


def validate(row):
    if (not isinstance(row, dict) or row.get('schema_version') != SCHEMA or set(row) != {
            'schema_version', 'source_state_ref', 'request_ref', 'budget_evidence_ref', 'money',
            'segment_id', 'binding', 'input_bound', 'parameters', 'model_identity',
            'max_deliveries', 'transport_replacements', 'cost_upper_microusd'}
            or row['binding'].get('profile') != PROFILE or row['max_deliveries'] != 2
            or row['transport_replacements'] != 1 or row['segment_id'] != 'delivery-' + digest(row['binding'])):
        raise StateStoreError('Paid delivery segment differs from the registered strategy.')
    StateRef.parse(row['source_state_ref'])
    ObjectRef.parse(row['request_ref']); ObjectRef.parse(row['budget_evidence_ref'])
    return row


def validate_transition(view, batch):
    from .work_continuation import check_money
    for update in batch.updates:
        if update.collection != COLLECTION:
            continue
        row = validate(view.read_object(update.value))
        current = facts(view, view.read_object(ObjectRef.parse(row['request_ref'])))
        evidence = json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
        if (current is None or any(row[k] != v for k, v in current.items())
                or row['source_state_ref'] != view.state_ref.as_dict()
                or update.key != row['segment_id'] or view.reference(COLLECTION, update.key) is not None
                or row['money'] != check_money(view, evidence, row['cost_upper_microusd'])):
            raise StateStoreError('Paid delivery budget lacks its exact request and complete funding.')


CODEC = ObjectCodec('research_artifact', SCHEMA, validate, 'artifact_json')
