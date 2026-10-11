"""One collection and a durable Policy result decision under frozen task authority."""
import json
from copy import deepcopy
from .store_v2 import ObjectRef, StateUpdate, CommitBatch, StateStoreError, canonical_bytes, digest

CONFIG = dict(schema_version='edara.research-cycle-config/v2', completion='first_result_decision',
    max_subject_collections=1)
SCHEMA = 'edara.first-result-boundary/v1'
COLLECTION = 'first_result_boundary'


def enabled(view):
    root = view.get('task', 'root')
    if root is None:
        return False
    return json.loads(view.read_blob(ObjectRef.parse(root['config_capsule']))).get('research_cycle') == CONFIG


def current(view):
    ref = view.reference(COLLECTION, 'current')
    return None if ref is None else json.loads(view.read_blob(ref))


def update(store, row):
    from .task_state import CAPSULE_SCHEMA
    return StateUpdate(COLLECTION, 'current', store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row)))


def collection_identity(view, card_sha):
    from .execution_preflight import frozen_subject_config
    ref = view.reference('research_artifacts', card_sha)
    if ref is None:
        raise StateStoreError('Collection identity requires its committed execution card.')
    card = view.read_object(ref)
    return dict(execution_card_sha256=card_sha, subject_plan_sha256=digest(card['subject_api']),
        subject_config_sha256=digest(frozen_subject_config(view)))


def bind_collection(store, card_sha):
    if not enabled(store.view()):
        return
    existing = current(store.view())
    if existing is not None:
        assert_collection(store.view(), card_sha)
        return
    row = dict(schema_version=SCHEMA, collection=collection_identity(store.view(), card_sha), decision=None)
    store.commit(store.head(), CommitBatch((update(store, row),), reason='first_collection_bound'))


def assert_collection(view, card_sha):
    if not enabled(view):
        return
    row = current(view)
    if row is None or row['decision'] is not None or row['collection'] != collection_identity(view, card_sha):
        raise StateStoreError('The frozen first-result boundary permits only recovery of its original collection.')


def decision_updates(store, turn, cycle, *, created_at, pending_updates=()):
    if cycle is None or not enabled(store.view()):
        return ()
    row = current(store.view())
    if row is None or row['decision'] is not None:
        raise StateStoreError('A first-result decision requires exactly one bound collection.')
    row = deepcopy(row)
    row['decision'] = dict(turn_id=turn['turn_id'], cycle_id=cycle['cycle_id'],
        result_review_sha256=cycle['parent_result_review_sha256'])
    from .run_control import control_batch, summary_updates
    pause = control_batch(store, status='paused', reason_code='first_result_decision_saved', created_at=created_at)
    updates = (update(store, row), *(u for u in pause.updates if u.collection != 'run_summaries'))
    return (*updates, *summary_updates(store, status='paused', reason_code='first_result_decision_saved',
        created_at=created_at, pending_updates=(*pending_updates, *updates)))


def decision_turn(kernel, plan):
    view = kernel.context.store.view
    if not enabled(view) or current(view) is None or current(view)['decision'] is not None:
        return None
    from .research_cycle import committed_result_review
    context = committed_result_review(view)
    if context is None:
        return None
    from .execution_state import read_skill_executions
    executions = [e for e in read_skill_executions(view)
        if e['skill_result']['outputs'].get('result_review_sha256') == context['review_sha256']]
    node_id = executions[-1]['skill_invocation']['plan_node_id']
    node = next(n for n in plan['nodes'] if n['node_id'] == node_id)
    from .result_action_intent import SCHEMA as INTENT
    actions = []
    for kind in ('stop', 'repair', 'revise_proposal', 'supplement_evidence', 'expand_experiment', 'prepare_paper'):
        action = dict(action_type='pause', capability_id='agent.control.pause', plan_node_id=node_id,
            description='Save the next-step decision (' + kind + ') and pause. No follow-up is executed in this task.',
            cycle_action=kind, cycle_parent_result_review_sha256=context['review_sha256'],
            cycle_preserved_prefix=[context['review_sha256']], cycle_invalidated_suffix=[],
            next_objective=None if kind == 'stop' else 'Policy must state the specific result-based follow-up.',
            cycle_reason='Policy must evaluate the actual reviewed result and explain its decision.',
            cycle_completion_conditions=['Save the specific result-based rationale and completion conditions.'],
            result_action_intent_schema=INTENT)
        if kind == 'supplement_evidence':
            action.update(question='Which unresolved question in the reviewed result needs new evidence?',
                purpose='Policy specifies the question and evidence needed in its saved result-action intent.')
        actions.append(dict(action_id=kernel._proposal_legal_id(action), **action))
    from .kernel_types import PreparedAgentTurn
    return PreparedAgentTurn(plan_node=dict(node), legal_actions=tuple(actions),
        obligation_state_sha256=kernel._obligation_sha(plan), obligation_state={'obligations': []})


def snapshot(view):
    row = current(view)
    return None if row is None else dict(source_ref=view.reference(COLLECTION, 'current').as_dict(), record=row,
        subject_calls={key: ref.as_dict() for key, ref in view.references('subject_calls')})


def checkpoint_blocker(retained, head):
    """A prefix without a spent response cannot safely recover this collection."""
    if not enabled(head) or current(head) is None:
        return None
    if dict(retained.references('subject_calls')) != dict(head.references('subject_calls')):
        return 'First-result continuation must retain every original Subject call and response; use a later checkpoint or recover the source head.'
    return None


def validate_transition(view, batch):
    rows = [u for u in batch.updates if u.collection == COLLECTION]
    active = enabled(view)
    old = current(view)
    controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
    if old is not None and old['decision'] is not None:
        if any(c['status'] == 'running' for c in controls) or any(u.collection in
                {'turn_invocations', 'subject_calls', 'turn_decisions'} for u in batch.updates):
            raise StateStoreError('The first-result decision is saved; ordinary resume cannot authorize M5.')
    for u in batch.updates:
        if active and u.collection == 'subject_calls':
            call = view.read_object(u.value)
            if call['phase'] in {'prepared', 'dispatched'}:
                request = view.read_object(ObjectRef.parse(call['request_ref']))
                assert_collection(view, request['execution_card_sha256'])
    cycles = [view.read_object(u.value) for u in batch.updates if u.collection == 'research_cycles']
    if active and cycles and len(rows) != 1:
        raise StateStoreError('Policy decision, first-result boundary and pause must commit atomically.')
    if not rows:
        return
    if not active or len(rows) != 1 or rows[0].key != 'current':
        raise StateStoreError('First-result boundary requires its frozen task configuration.')
    row = json.loads(view.read_blob(rows[0].value))
    if set(row) != {'schema_version', 'collection', 'decision'} or row['schema_version'] != SCHEMA:
        raise StateStoreError('Unsupported first-result boundary record.')
    continuations = [json.loads(view.read_blob(u.value)) for u in batch.updates if u.collection == 'checkpoint_continuations']
    if continuations:
        inherited = continuations[0].get('inherited_controls', {}).get('first_result_boundary')
        if (inherited is None or inherited['record'] != row
                or json.loads(view.read_blob(ObjectRef.parse(inherited['source_ref']))) != row
                or inherited.get('subject_calls') != {key: ref.as_dict() for key, ref in view.references('subject_calls')}
                or old is not None and (old['collection'] != row['collection']
                    or old['decision'] is not None and old != row)):
            raise StateStoreError('Restoration must preserve the source first-result limit.')
        return
    if old is None:
        if (row['decision'] is not None or len(batch.updates) != 1
                or row['collection'] != collection_identity(view, row['collection']['execution_card_sha256'])
                or view.references('subject_calls') or view.get('run_control', 'current')['status'] != 'running'):
            raise StateStoreError('First collection must be bound before any Subject send.')
        from .prepared_subject_data import admit_card
        admit_card(view, view.read_object(view.reference('research_artifacts', row['collection']['execution_card_sha256'])))
    else:
        turns = [view.read_object(u.value) for u in batch.updates if u.collection == 'turn_decisions']
        if (old['decision'] is not None or row['collection'] != old['collection'] or len(cycles) != 1
                or len(turns) != 1 or turns[0]['mode'] != 'policy'
                or row['decision'] != dict(turn_id=turns[0]['turn_id'], cycle_id=cycles[0]['cycle_id'],
                    result_review_sha256=cycles[0]['parent_result_review_sha256'])
                or len(controls) != 1 or controls[0]['status'] != 'paused'
                or controls[0]['reason_code'] != 'first_result_decision_saved' or controls[0]['turn_id'] is not None):
            raise StateStoreError('First-result decision requires an atomic Policy turn, cycle and pause.')
