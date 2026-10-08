"""Formal source repair of a received Review, without replacing its model work."""
from copy import deepcopy
import json
from .store_v2 import ObjectRef, StateStoreError, digest

SCHEMA = 'edara.engineering-repair/v4'


def current(view):
    from .stage_checkpoints import continuation_refs
    refs = continuation_refs(view)
    if not refs:
        return None
    repair = view.continuation_metadata(refs[0][1]).get('repair')
    return repair if repair and repair['schema_version'] == SCHEMA else None


def capacity_profile(view):
    row = current(view)
    if row is None:
        return None
    return read_capacity(view, row['retained_capacity'])


def read_capacity(view, authority):
    from .model_capacity import _read_grant, validate_profile
    ref = ObjectRef.parse(authority['ref'])
    if authority['kind'] == 'grant':
        profile = _read_grant(view, ref)['profile']
    elif authority['kind'] == 'config' and authority['ref'] == view.get('task', 'root')['config_capsule']:
        profile = validate_profile(json.loads(view.read_blob(ref))['model_capacity'])
    else:
        raise StateStoreError('Retained Review capacity changed its original authority.')
    if set(authority) != {'kind', 'ref', 'profile_sha256'} or digest(profile) != authority['profile_sha256']:
        raise StateStoreError('Retained Review capacity profile differs from its source.')
    return deepcopy(profile)


def awaiting_capacity(view):
    from .model_capacity import current_grant
    row = current(view)
    return bool(row and current_grant(view) is None)


def consumption_complete(view):
    row = current(view)
    return bool(row and view.reference('executions', row['source_invocation_id']) is not None)


def frontier(view, invocation_ref, target_specs, work_policy, calls):
    from . import engineering_repair as repair, model_capacity
    from .proposal_consumer import JOINT
    from .research_work_policy import FULL_POLICY, effective
    prepared = view.read_object(invocation_ref)
    call = prepared['invocation']
    invocation_id = call['invocation_id']
    targets = [spec for spec in target_specs if spec['capability_id'] == call['capability_id']]
    if (work_policy != FULL_POLICY or effective(view) != work_policy
            or targets != [prepared['skill_spec']]
            or view.get('plan_nodes', call['plan_node_id'])['node']['state'] != 'ready'):
        raise StateStoreError('Received Review repair must preserve its original Skill, inputs and work policy.')
    turns = [(key, ref) for key, ref in view.references('turn_invocations') if ref == invocation_ref]
    if len(turns) != 1:
        raise StateStoreError('Received Review repair requires its original scientific selection.')
    turn_id = turns[0][0]
    turn_ref = view.reference('turn_decisions', turn_id)
    if turn_ref is None:
        raise StateStoreError('Received Review repair lost its original Policy decision.')
    retained = []
    for key, row in calls:
        request = view.read_object(ObjectRef.parse(row['request_ref']))
        belongs = request['operation_id'].startswith(invocation_id + ':')
        if not belongs:
            if row['phase'] != 'committed':
                raise StateStoreError('An unrelated pending call prevents received Review repair.')
            continue
        if row['phase'] not in {'received', 'committed'} or row['response_ref'] is None:
            raise StateStoreError('Received Review repair requires resolved model responses.')
        retained.append(dict(call_id=key, request_ref=row['request_ref'], response_ref=row['response_ref']))
    if not retained or not any(view.get('model_calls', c['call_id'])['phase'] == 'received' for c in retained):
        raise StateStoreError('Received Review repair has no saved response to consume.')
    grant = model_capacity.current_grant(view)
    previous = current(view)
    if grant is not None:
        capacity = dict(kind='grant', ref=grant[0].as_dict(), profile_sha256=digest(grant[1]['profile']))
    elif previous is not None:
        capacity = deepcopy(previous['retained_capacity'])
    else:
        ref = view.get('task', 'root')['config_capsule']
        profile = json.loads(view.read_blob(ObjectRef.parse(ref))).get('model_capacity')
        if profile is None:
            raise StateStoreError('Received Review repair requires its exact prior capacity authority.')
        capacity = dict(kind='config', ref=ref, profile_sha256=digest(profile))
    read_capacity(view, capacity)
    prior_execution = None
    if previous is not None:
        if previous['source_invocation_id'] != invocation_id:
            raise StateStoreError('Finish the retained Review before transferring another operation.')
        prior_execution = previous['prior_completed_execution_ref']
    else:
        old = repair.active_repair(view)
        if old is not None:
            row = next(row for _, row in repair._records(view, metadata=True) if row['repair']['lineage_id'] == old['lineage_id'])
            completed = [view.reference('executions', key) for key, ref in view.references('skill_invocations')
                if repair._matches(row, view.read_object(ref)['invocation'])
                and view.reference('executions', key) is not None
                and view.get('executions', key)['skill_result']['status'] == 'completed']
            if len(completed) != 1:
                raise StateStoreError('Finish the prior repaired operation before retaining the Review.')
            prior_execution = completed[0].as_dict()
    return dict(schema_version=SCHEMA, work_policy=deepcopy(work_policy),
        lineage_id=previous['lineage_id'] if previous else 'repair-lineage-' + digest(dict(
            run_id=view.state_ref.run_id, source_invocation_id=invocation_id)),
        source_invocation_id=invocation_id, source_invocation_ref=invocation_ref.as_dict(),
        source_turn_id=turn_id, source_turn_ref=turn_ref.as_dict(),
        plan_node_id=call['plan_node_id'], capability_id=call['capability_id'],
        original_inputs=deepcopy(call['inputs']), target_spec=deepcopy(prepared['skill_spec']),
        prior_completed_execution_ref=prior_execution, retained_calls=sorted(retained, key=lambda c:c['call_id']),
        retained_capacity=capacity, consumer_contract=JOINT,
        disposition='retained_pending_review_consumer_repair',
        capacity_reauthorization_required=True, automatic_dispatch=False)
