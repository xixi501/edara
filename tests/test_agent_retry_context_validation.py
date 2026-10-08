"""Immutable replacements still pass the current managed-work admission checks."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from edara.agent import context_list_batches as batches, model_recovery as recovery
from edara.agent.call_journal import CALL_SCHEMA, REQUEST_SCHEMA, _call_id
from edara.agent.research_context import validate_native_context_transition
from edara.agent.store_v2 import (CommitBatch, ObjectRef, StateRef, StateStoreError,
                                  StateUpdate, canonical_bytes, digest)
from test_agent_context_list_batches import capacity_plan


class BoundView:
    """Read-only object/reference API for one validator, without HTTP or disk."""
    def __init__(self):
        self.state_ref = StateRef('retry-context-fixture', 3, 'a' * 64)
        self.objects, self.refs = {}, {}

    def add(self, kind, schema, value, collection=None, key=None):
        raw = canonical_bytes(value)
        ref = ObjectRef(self.state_ref.run_id, kind, schema,
                        hashlib.sha256(raw).hexdigest(), len(raw))
        self.objects[ref.sha256] = deepcopy(value)
        if collection is not None:
            self.refs[(collection, key or ref.sha256)] = ref
        return ref

    def read_object(self, ref):
        return deepcopy(self.objects[ref.sha256])

    def read_blob(self, ref):
        return canonical_bytes(self.objects[ref.sha256])

    def reference(self, collection, key):
        return self.refs.get((collection, key))

    def references(self, collection):
        return [(key, ref) for (group, key), ref in self.refs.items() if group == collection]

    def get(self, collection, key):
        ref = self.reference(collection, key)
        return None if ref is None else self.read_object(ref)


@pytest.fixture
def replacement(monkeypatch):
    from edara.agent import context_management, task_state
    view = BoundView()
    monkeypatch.setattr(task_state, 'read_task_root', lambda _view: {'task_id': 'fixture-task'})
    monkeypatch.setattr(context_management, 'management_results', lambda _view, _ref: [])
    monkeypatch.setattr(recovery, 'policy', lambda _view: dict(recovery.AUTOMATIC_POLICY))
    plan = capacity_plan(2, shared_size=100, item_size=20)
    plan['state_ref'] = view.state_ref.as_dict()
    plan_ref = view.add('context_plan', 'edara.agent-context-plan/v3', plan, 'context_plans')
    turn_ref = view.add('turn_decision', 'edara.agent-turn-decision/v2', dict(
        selected_action=dict(action_type='context_management', capability_id='context.continue_batch')),
        'turn_decisions', 'turn')
    captured = batches.request_context(view, plan_ref, plan, 'context.continue_batch')
    context_ref = view.add('context_capsule', captured['schema_version'], captured,
                           'contexts', captured['capsule_sha256'])
    operation = batches.operation(plan, (0, 2), 0)
    request = dict(schema_version=REQUEST_SCHEMA, operation_id=operation,
        context_ref=context_ref.as_dict(), model_identity=captured['model_identity'],
        messages=captured['messages'], parameters={'max_tokens': 128})
    original_id = _call_id(view.state_ref.run_id, operation)
    request_ref = view.add('model_request', REQUEST_SCHEMA, request, 'model_requests', original_id)
    previous = dict(schema_version=CALL_SCHEMA, call_id=original_id,
        prepared_state_ref=view.state_ref.as_dict(), request_ref=request_ref.as_dict(),
        phase='dispatched', response_ref=None, usage=None, science_updates=[])
    previous_ref = view.add('model_call', CALL_SCHEMA, previous, 'model_calls', original_id)
    transfer = dict(call_id=original_id, request_ref=request_ref.as_dict(), status='interrupted',
        model_request_write_started=True, phase='response_headers', http_status=None,
        errors=[{'type': 'TimeoutError', 'errno': None}], partial_response_base64=None,
        received_bytes=0, received_sha256=hashlib.sha256(b'').hexdigest())
    transfer_ref = view.add('model_transfer', recovery.TRANSFER_SCHEMA, transfer)
    interruption = dict(schema_version=recovery.SCHEMA, call_id=original_id,
        request_ref=request_ref.as_dict(), transfer_ref=transfer_ref.as_dict(), ended_at=1000)
    interruption_ref = view.add('model_interruption', recovery.SCHEMA, interruption,
                                'model_interruptions', original_id)
    view.state_ref = StateRef(view.state_ref.run_id, 9, 'b' * 64)
    key = _call_id(view.state_ref.run_id, operation + ':transfer-retry:1')
    authorization = dict(schema_version=recovery.AUTHORIZATION_SCHEMA,
        source_state_ref=view.state_ref.as_dict(), previous_ref=previous_ref.as_dict(),
        replacement_call_id=key, reason='Authorized fixture recovery.')
    authorization_ref = view.add('model_replacement_authorization', recovery.AUTHORIZATION_SCHEMA, authorization)
    call = dict(schema_version=recovery.CALL_SCHEMA, call_id=key,
        prepared_state_ref=view.state_ref.as_dict(), request_ref=request_ref.as_dict(),
        phase='prepared', response_ref=None, usage=None, science_updates=[], retry=dict(
            previous_ref=previous_ref.as_dict(), interruption_ref=interruption_ref.as_dict(),
            authorization_ref=authorization_ref.as_dict(), index=1, not_before=1005))
    return SimpleNamespace(view=view, plan=plan, plan_ref=plan_ref, turn_ref=turn_ref,
        captured=captured, context_ref=context_ref, request=request, request_ref=request_ref,
        call=call, authorization_ref=authorization_ref, key=key)


def batch(item, *, request_ref=None, call=None):
    call = item.call if call is None else call
    ref = item.view.add('model_call', call['schema_version'], call)
    return CommitBatch((StateUpdate('model_replacement_authorizations', item.key, item.authorization_ref),
        StateUpdate('model_calls', item.key, ref),
        StateUpdate('model_requests', item.key, request_ref or item.request_ref)))


def test_retry_validates_current_work_without_rewriting_original_capsule(replacement):
    item = replacement
    updates = batch(item)
    before = deepcopy(item.view.objects)
    assert batches.request_context(item.view, item.plan_ref, item.plan, 'context.continue_batch') != item.captured
    validate_native_context_transition(item.view, updates)
    assert item.view.objects == before
    assert item.view.read_object(item.context_ref) == item.captured
    assert item.view.read_object(item.request_ref) == item.request


@pytest.mark.parametrize('change', ['shared_constraint', 'source_order', 'route', 'resolved_plan'])
def test_retry_cannot_bypass_current_list_admission(replacement, change):
    item = replacement
    if change == 'route':
        item.view.objects[item.turn_ref.sha256]['selected_action']['capability_id'] = 'context.split'
    elif change == 'resolved_plan':
        item.view.refs[('context_resolutions', item.plan_ref.sha256)] = item.plan_ref
    else:
        plan = item.view.objects[item.plan_ref.sha256]
        body = json.loads(plan['prompt'])
        if change == 'shared_constraint':
            body['evidence_plan']['shared_constraint'] = 'A changed scientific condition.'
        else:
            body['pairs'].reverse()
        plan['prompt'] = json.dumps(body)
    with pytest.raises(StateStoreError, match='List request'):
        validate_native_context_transition(item.view, batch(item))


@pytest.mark.parametrize('change', ['parameters', 'model', 'operation', 'request_update'])
def test_retry_requires_the_exact_prior_request(replacement, change):
    item = replacement
    request = deepcopy(item.request)
    if change in {'parameters', 'request_update'}:
        request['parameters']['max_tokens'] += 1
    elif change == 'model':
        request['model_identity']['model_id'] = 'another-model'
    else:
        request['operation_id'] += ':forged'
    request_ref = item.view.add('model_request', REQUEST_SCHEMA, request)
    call = deepcopy(item.call)
    if change != 'request_update':
        call['request_ref'] = request_ref.as_dict()
    with pytest.raises(StateStoreError, match='[Rr]eplacement'):
        validate_native_context_transition(item.view, batch(item, request_ref=request_ref, call=call))


@pytest.mark.parametrize('change', ['authorization', 'state', 'capsule_hash', 'rehash_state'])
def test_retry_projection_does_not_hide_untrusted_binding(replacement, change):
    item = replacement
    if change == 'authorization':
        item.view.objects[item.authorization_ref.sha256]['source_state_ref']['sequence'] -= 1
    else:
        captured = item.view.objects[item.context_ref.sha256]
        if change == 'capsule_hash':
            captured['capsule_sha256'] = 'f' * 64
        else:
            captured['state_ref']['sequence'] += 1
            if change == 'rehash_state':
                captured['capsule_sha256'] = digest({k: v for k, v in captured.items() if k != 'capsule_sha256'})
    with pytest.raises(StateStoreError):
        validate_native_context_transition(item.view, batch(item))


def test_old_capsule_is_still_rejected_without_a_bound_replacement(replacement):
    item = replacement
    with pytest.raises(StateStoreError, match='List request changed'):
        validate_native_context_transition(item.view,
            CommitBatch((StateUpdate('model_requests', 'not-a-replacement', item.request_ref),)))
