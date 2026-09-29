"""Durable operator boundary before collecting a reviewed experimental design."""
from __future__ import annotations

import json

from .contracts import _created_at
from .store_v2 import (CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate,
                      canonical_bytes, digest)

SCHEMA = 'edara.stage-boundary-control/v1'
COLLECTION = 'stage_boundaries'
UNTIL = 'design_ready'


class StageBoundaryReached(StateStoreError):
    pass


def _latest(view):
    from .stage_checkpoints import execution_scope
    scope = execution_scope(view)
    rows = [(view.version_sequence(COLLECTION, key), ref, json.loads(view.read_blob(ref)))
            for key, ref in view.references(COLLECTION)]
    rows = [row for row in rows if row[2]['scope_id'] == scope]
    return max(rows, key=lambda row: row[0])[1:] if rows else (None, None)


def oracle_diagnostic(card):
    """Check fixed reference coverage without exposing its expected answers."""
    from .api_analysis import (PLAN_SCHEMA_V2, fixed_oracle_registry, oracle_capability,
                               validate_plan)
    from .skill_contracts import canonical_sha256
    from edara.errors import ArtifactValidationError
    if 'analysis_plan' not in card:
        return dict(supported=False, reason='subject_analysis_plan_unavailable', registry_id=None,
                    supported_registry_ids=[], required_quantity_keys=[], analysis_plan_sha256=None,
                    case_count=0, registry_sha256=None)
    plan = validate_plan(card['analysis_plan'])
    result = dict(oracle_capability(plan), analysis_plan_sha256=canonical_sha256(plan),
                  case_count=0, registry_sha256=None)
    if plan['schema_version'] != PLAN_SCHEMA_V2:
        result.update(supported=False, reason='structured_analysis_plan_required')
    if result['supported']:
        try:
            registry = fixed_oracle_registry(plan)
        except ArtifactValidationError as error:
            result.update(supported=False, reason='invalid_reference_cases', diagnostic=str(error))
        else:
            result.update(case_count=len(registry['cases']), registry_sha256=registry['registry_sha256'])
    return result


def current_design(view):
    from .execution_state import read_skill_executions
    from .native_proposal_state import derive_proposal_completion
    from .plan_state import read_plan
    plan = read_plan(view)
    if plan is None:
        return None
    nodes = {node['node_id']: node for node in plan['nodes']}
    cards = [entry for entry in read_skill_executions(view)
             if entry['skill_invocation']['capability_id'] == 'proposal.execution_card.compile'
             and entry['skill_result']['status'] == 'completed'
             and nodes[entry['skill_invocation']['plan_node_id']]['state'] == 'verified']
    if not cards:
        return None
    source = cards[-1]
    pending = [source['skill_invocation']['plan_node_id']]
    checked = set()
    while pending:
        key = pending.pop()
        if key in checked:
            continue
        checked.add(key)
        if nodes[key]['state'] in {'invalidated', 'superseded'}:
            return None
        pending.extend(nodes[key]['dependencies'])
    try:
        completion = derive_proposal_completion(view)
    except StateStoreError as error:
        if str(error) == 'Proposal completion uses stale evidence.':
            return None
        raise
    card_ref = ObjectRef.parse(completion['material_refs']['execution_card'])
    if source['skill_result']['outputs']['execution_card_sha256'] != card_ref.sha256:
        raise StateStoreError('Stage boundary design and producer identity differ.')
    producer = source['skill_invocation']['invocation_id']
    return dict(execution_card_sha256=card_ref.sha256, execution_id=producer,
                producer_ref=view.reference('executions', producer).as_dict(),
                state_ref=view.version_ref('executions', producer).as_dict(),
                oracle=oracle_diagnostic(view.read_object(card_ref)))


def _binding(design):
    return None if design is None else {key: value for key, value in design.items() if key != 'oracle'}


def status(view):
    ref, row = _latest(view)
    if row is None:
        return dict(enabled=False, until=None, state='disabled', control_ref=None, design=None)
    design = current_design(view)
    released = (row['action'] in {'release', 'inherit'} and _binding(row['design']) == _binding(design)
                and design is not None and design['oracle']['supported'])
    return dict(enabled=True, until=UNTIL, state=('waiting_for_design' if design is None else
                'released' if released else 'awaiting_release'), control_ref=ref.as_dict(), design=design)


def _expected(store, expected):
    if expected is not None:
        expected = expected if isinstance(expected, StateRef) else StateRef.parse(expected)
        if expected != store.head():
            raise StateStoreError('Stage boundary state changed; inspect the current design again.')


def _update(store, *, action, created_at, reason, design=None, scope_id=None, inherited_from=None):
    from .stage_checkpoints import execution_scope
    from .task_state import CAPSULE_SCHEMA
    previous, _ = _latest(store.view())
    body = dict(schema_version=SCHEMA, scope_id=scope_id or execution_scope(store.view()),
                source_state_ref=store.head().as_dict(), previous_ref=None if previous is None else previous.as_dict(),
                until=UNTIL, action=action, created_at=created_at, reason=reason, design=design,
                inherited_from=inherited_from)
    row = dict(body, boundary_id='stage-boundary-' + digest(body))
    return StateUpdate(COLLECTION, row['boundary_id'],
                       store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row)))


def arm(store, *, created_at, until=UNTIL, expected_state_ref=None,
        reason='Pause for discussion before Subject collection.'):
    _expected(store, expected_state_ref)
    if until != UNTIL:
        raise StateStoreError('Only the design_ready operator boundary is supported.')
    if _latest(store.view())[1] is not None:
        return status(store.view())
    control = store.view().get('run_control', 'current')
    if control is None or control['status'] not in {'running', 'paused'}:
        raise StateStoreError('A stage boundary requires an initialized active or paused run.')
    if store.view().references('subject_calls'):
        raise StateStoreError('Cannot promise a pre-collection boundary after Subject calls already exist.')
    update = _update(store, action='arm', created_at=created_at, reason=reason)
    store.commit(store.head(), CommitBatch((update,), reason='stage_boundary_armed'))
    return status(store.view())


def release(store, *, execution_card_sha256, expected_state_ref, created_at, reason):
    _expected(store, expected_state_ref)
    result = status(store.view())
    control = store.view().get('run_control', 'current')
    if control is None or control['status'] != 'paused':
        raise StateStoreError('Release requires a paused run and a reviewed design.')
    if not result['enabled'] or result['design'] is None:
        raise StateStoreError('No current reviewed design is available to release.')
    if execution_card_sha256 != result['design']['execution_card_sha256']:
        raise StateStoreError('Release must bind the current execution card.')
    if not result['design']['oracle']['supported']:
        raise StateStoreError('Analysis capability is unavailable; the design remains paused.')
    if result['state'] == 'released':
        return result
    update = _update(store, action='release', created_at=created_at, reason=reason, design=result['design'])
    store.commit(store.head(), CommitBatch((update,), reason='stage_boundary_released'))
    return status(store.view())


def pause_if_reached(store, *, created_at):
    from .run_control import control_batch
    result = status(store.view())
    if result['state'] != 'awaiting_release':
        return False
    if store.view().get('run_control', 'current')['status'] == 'running':
        update = _update(store, action='reached', created_at=created_at,
                         reason='The reviewed design requires discussion before collection.', design=result['design'])
        pause = control_batch(store, status='paused', reason_code='stage_boundary_reached', created_at=created_at)
        store.commit(store.head(), CommitBatch((*pause.updates, update), reason='stage_boundary_reached'))
    return True


def assert_subject_allowed(view, execution_card_sha256):
    if view.replaying:
        # An updated reference implementation cannot undo a past, valid authorization.
        _, row = _latest(view)
        if row is None:
            return
        design = current_design(view)
        released = (row['action'] in {'release', 'inherit'} and row['design'] is not None
                    and row['design']['oracle']['supported'] is True
                    and design is not None and _binding(row['design']) == _binding(design)
                    and design['execution_card_sha256'] == execution_card_sha256)
        if not released:
            raise StageBoundaryReached('Historical Subject collection lacks its bound design release.')
        return
    result = status(view)
    if result['enabled'] and (result['state'] != 'released'
            or result['design']['execution_card_sha256'] != execution_card_sha256):
        raise StageBoundaryReached('Subject collection requires release of its current reviewed design.')


def continuation_snapshot(view, *, retained_view=None):
    ref, row = _latest(view)
    if row is None:
        return None
    source = status(view)
    retained = None if retained_view is None else current_design(retained_view)
    if source['state'] != 'released':
        reason = 'source_has_no_current_release'
    elif retained is None:
        reason = 'no_retained_design'
    elif _binding(source['design']) != _binding(retained):
        reason = 'retained_design_changed'
    elif not retained['oracle']['supported']:
        reason = 'oracle_unavailable'
    else:
        reason = 'same_current_reviewed_design'
    preserve = reason == 'same_current_reviewed_design'
    return dict(until=UNTIL, source_ref=ref.as_dict(), source_record=row,
                release_reset=not preserve, reason=reason, retained_design=retained if preserve else None)


def prepare_inherited_boundary(store, *, snapshot, branch_id, source_head, created_at):
    if snapshot is None:
        return None
    from .task_state import CAPSULE_SCHEMA
    copied = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(snapshot['source_record']))
    if copied.as_dict() != snapshot['source_ref']:
        raise StateStoreError('Stage boundary handoff cannot rebind its source control.')
    return _update(store, action='inherit', created_at=created_at,
                   reason='Inherit the source branch design boundary: ' + snapshot['reason'],
                   scope_id=branch_id, design=snapshot['retained_design'],
                   inherited_from=dict(source_head=source_head, snapshot=snapshot))


def _validate_record(row):
    fields = {'schema_version', 'boundary_id', 'scope_id', 'source_state_ref', 'previous_ref',
              'until', 'action', 'created_at', 'reason', 'design', 'inherited_from'}
    if (not isinstance(row, dict) or set(row) != fields or row['schema_version'] != SCHEMA
            or row['until'] != UNTIL or row['action'] not in {'arm', 'reached', 'release', 'inherit'}
            or not isinstance(row['scope_id'], str) or not row['scope_id']
            or not isinstance(row['reason'], str) or not row['reason'].strip()
            or row['boundary_id'] != 'stage-boundary-' + digest({k: v for k, v in row.items() if k != 'boundary_id'})):
        raise StateStoreError('Stage boundary record fields or identity differ.')
    StateRef.parse(row['source_state_ref'])
    _created_at(row['created_at'], 'Stage boundary creation time')
    if row['previous_ref'] is not None:
        ObjectRef.parse(row['previous_ref'])
    design = row['design']
    if design is not None:
        if (not isinstance(design, dict) or set(design) != {'execution_card_sha256', 'execution_id',
                'producer_ref', 'state_ref', 'oracle'} or not isinstance(design['oracle'], dict)
                or type(design['oracle'].get('supported')) is not bool):
            raise StateStoreError('Stage boundary design or historical oracle report differs.')
        if row['action'] in {'release', 'inherit'} and not design['oracle']['supported']:
            raise StateStoreError('A historical release requires a supported oracle report.')
    return row


def validate_transition(view, batch):
    updates = [u for u in batch.updates if u.collection == COLLECTION]
    if not updates:
        return
    from .stage_checkpoints import execution_scope
    if len(updates) != 1 or updates[0].value.kind != 'run_capsule':
        raise StateStoreError('A stage boundary transaction contains one control record.')
    item = updates[0]
    row = _validate_record(json.loads(view.read_blob(item.value)))
    previous, old = _latest(view)
    if (view.reference(COLLECTION, item.key) is not None or item.key != row['boundary_id']
            or row['source_state_ref'] != view.state_ref.as_dict()
            or row['previous_ref'] != (None if previous is None else previous.as_dict())):
        raise StateStoreError('Stage boundary control cannot overwrite or detach its history.')
    control = view.get('run_control', 'current')
    if row['action'] == 'inherit':
        continuations = [json.loads(view.read_blob(u.value)) for u in batch.updates
                         if u.collection == 'checkpoint_continuations']
        inherited = row['inherited_from']
        if (len(continuations) != 1 or not isinstance(inherited, dict)
                or set(inherited) != {'source_head', 'snapshot'}
                or row['scope_id'] != continuations[0]['branch_id']
                or inherited['source_head'] != continuations[0]['source_head']
                or inherited['snapshot'] != continuations[0]['inherited_controls']['stage_boundary']):
            raise StateStoreError('Inherited stage boundary must bind its continuation handoff.')
        snapshot = inherited['snapshot']
        if (set(snapshot) != {'until', 'source_ref', 'source_record', 'release_reset', 'reason', 'retained_design'}
                or snapshot['until'] != UNTIL or type(snapshot['release_reset']) is not bool
                or snapshot['reason'] not in {'source_has_no_current_release', 'no_retained_design',
                                             'retained_design_changed', 'oracle_unavailable',
                                             'same_current_reviewed_design'}
                or row['design'] != snapshot['retained_design']):
            raise StateStoreError('Inherited stage boundary snapshot differs.')
        source = _validate_record(snapshot['source_record'])
        source_ref = ObjectRef.parse(snapshot['source_ref'])
        if (source_ref.kind != 'run_capsule' or source_ref.sha256 != digest(source)
                or source_ref.run_id != view.state_ref.run_id
                or StateRef.parse(source['source_state_ref']).sequence > StateRef.parse(inherited['source_head']).sequence):
            raise StateStoreError('Inherited stage boundary provenance differs.')
        if snapshot['release_reset']:
            if row['design'] is not None or snapshot['reason'] == 'same_current_reviewed_design':
                raise StateStoreError('A reset boundary cannot inherit a released design.')
        else:
            design = current_design(view)
            if (source['action'] not in {'release', 'inherit'} or design is None
                    or _binding(source['design']) != _binding(design)
                    or _binding(row['design']) != _binding(design)
                    or (not view.replaying and not design['oracle']['supported'])
                    or snapshot['reason'] != 'same_current_reviewed_design'):
                raise StateStoreError('Inherited release requires the same still-valid reviewed design.')
        return
    if (row['scope_id'] != execution_scope(view) or row['inherited_from'] is not None
            or control is None or control['status'] not in {'running', 'paused'}):
        raise StateStoreError('Stage boundary must belong to the current active execution branch.')
    if row['action'] == 'arm':
        if old is not None or row['design'] is not None or view.references('subject_calls'):
            raise StateStoreError('Initial stage boundary must precede collection and cannot reset a release.')
    else:
        design = current_design(view)
        if old is None or design is None or _binding(row['design']) != _binding(design):
            raise StateStoreError('Stage boundary must bind its current reviewed design and oracle report.')
        if row['action'] == 'release':
            if control['status'] != 'paused' or (not view.replaying and not design['oracle']['supported']):
                raise StateStoreError('Stage release requires a paused, supported design.')
        else:
            controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
            if (control['status'] != 'running' or len(controls) != 1 or controls[0]['status'] != 'paused'
                    or controls[0]['reason_code'] != 'stage_boundary_reached'):
                raise StateStoreError('Reaching the design boundary must atomically pause the run.')
    allowed = {COLLECTION, 'run_control', 'control_events', 'run_summaries'}
    if any(u.collection not in allowed for u in batch.updates):
        raise StateStoreError('Stage boundary changes cannot commit scientific work.')
