"""Policy-selected, immutable successors of failed work in the native plan."""
from copy import deepcopy
import json

from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, digest

SCHEMA = 'edara.work-successor-selection/v1'
SCHEMA_V2 = 'edara.work-successor-selection/v2'
PROFILE = 'readable-contract-delivery/v1'
COLLECTION = 'work_successor_selections'
SUPPORTED = {'proposal.experiment.design': 'v16', 'proposal.design.revise': 'v12'}


def readable_skill(capability, version):
    # Delivery selection is separate from authorizing a new successor strategy.
    return version == SUPPORTED.get(capability) or (capability, version) in {
        ('proposal.experiment.design', 'v17'), ('proposal.design.revise', 'v13')}


def identity(binding):
    from .candidate_id_delivery import PROFILE as ID_PROFILE
    if binding['delivery_profile'] == ID_PROFILE:
        return binding['strategy_key']
    return digest({k: binding[k] for k in ('source_execution_ref', 'capability_id', 'inputs', 'delivery_profile')})


class _Ineligible(Exception):
    pass


def eligibility(view, feedback):
    try:
        binding = _binding_for_feedback(view, feedback)
        used = any(view.read_object(ref)['candidate_id'] == identity(binding)
                   for _, ref in view.references(COLLECTION))
        return (None, 'strategy_already_selected') if used else (binding, None)
    except _Ineligible as exc:
        return None, str(exc)


def binding_for_feedback(view, feedback):
    return eligibility(view, feedback)[0]


def _binding_for_feedback(view, feedback):
    from .resume_state import continuation_enabled
    from .output_feedback import feedback_applicable
    from .plan_state import read_plan
    from .research_revision import node_request
    if not continuation_enabled(view) or feedback.get('prepared_ref') is None:
        raise _Ineligible('implementation_or_source_not_bound')
    prepared = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
    call = prepared['invocation']
    capability = call['capability_id']
    from .candidate_id_delivery import CAPABILITY as ID_CAPABILITY, binding as id_binding, enabled as id_enabled
    if capability == ID_CAPABILITY and id_enabled(view):
        return id_binding(view, feedback)
    if capability not in SUPPORTED or 'proposal_composition_exhausted' not in feedback['errors']:
        raise _Ineligible('no_registered_delivery_strategy_for_failure')
    from .stage_checkpoints import effective_skill_specs
    if not any(s['capability_id'] == capability and s['skill_version'] == SUPPORTED[capability]
               for s in effective_skill_specs(view)):
        raise _Ineligible('registered_strategy_not_installed')
    # A second exhausted invocation under this same profile is not new strategy evidence.
    if view.get(COLLECTION, call['plan_node_id']) is not None:
        raise _Ineligible('registered_strategy_exhausted')
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    node = nodes.get(call['plan_node_id'])
    if (node is None or node['state'] != 'failed' or not feedback_applicable(view, feedback, nodes)
            or any(nodes[k]['state'] != 'verified' for k in node['dependencies'])):
        raise _Ineligible('source_or_recursive_dependencies_not_current')
    from .review_cycle import dependency_refs
    try:
        ancestors = dependency_refs(view, call['plan_node_id'])
    except StateStoreError:
        raise _Ineligible('source_or_recursive_dependencies_not_current') from None
    execution_ref = view.reference('executions', call['invocation_id'])
    if execution_ref is None:
        raise _Ineligible('failure_execution_not_committed')
    if any((view.get('model_calls', key) or {}).get('phase') not in {'received', 'committed'}
           for key in feedback['call_ids']):
        raise _Ineligible('transport_or_settlement_pending')
    parent = node_request(view, call['plan_node_id'])
    output_schema = prepared['skill_spec']['output_schema']
    required = sorted(k for k, v in output_schema.items() if v == 'sha256')
    return dict(source_execution_ref=execution_ref.as_dict(), source_prepared_ref=feedback['prepared_ref'],
        feedback_ref=view.reference('output_feedback', feedback['feedback_id']).as_dict(),
        parent_ref=None if parent is None else view.reference('revision_requests', parent['request_id']).as_dict(),
        capability_id=capability, inputs=deepcopy(call['inputs']), dependencies=list(node['dependencies']),
        dependency_refs=ancestors,
        delivery_profile=PROFILE, required_outputs=required)


def candidates(context, *, parent_ref=None):
    from .output_feedback import feedbacks
    view = context.store.view
    used = {view.read_object(ref)['candidate_id'] for _, ref in view.references(COLLECTION)}
    result = []
    for feedback in feedbacks(view):
        binding = binding_for_feedback(view, feedback)
        if binding is None:
            continue
        if parent_ref is not None and binding['parent_ref'] != parent_ref:
            parent = None if binding['parent_ref'] is None else view.read_object(ObjectRef.parse(binding['parent_ref']))
            if parent is None or parent.get('parent_ref') != parent_ref:
                continue
        key = identity(binding)
        if key in used:
            continue
        node = dict(node_id='node-continuation-' + key, capability_id=binding['capability_id'],
            dependencies=binding['dependencies'], state='pending')
        from .candidate_id_delivery import PROFILE as ID_PROFILE
        description = ('Deliver the latest saved initial candidates through the registered exact ID mapping, with zero new author calls. '
            'Selection consumes this strategy once for this scientific work; preserve all failures and fees. Scientific comparison remains required.'
            if binding['delivery_profile'] == ID_PROFILE else 'Continue this failed source-bound delivery using the registered '
            'complete-readable-material and explicit-contract profile. Keep the parent obligation open until its '
            'required artifacts validate. Reuse compatible saved parts; retain every failed attempt and fee.')
        result.append(dict(action_type='propose_plan_delta', capability_id=node['capability_id'],
            plan_node_id=node['node_id'], description=description
            + '\n<node>\n' + json.dumps(node, sort_keys=True) + '\n</node>\n<materials>\n'
            + json.dumps(['continuation:' + key]) + '\n</materials>'))
    return result


def selection(view, turn):
    from .parameterized_planning import turn_materials
    from .output_feedback import feedbacks
    fixed = view.at(StateRef.parse(turn['source_state_ref']))
    key = turn_materials(view, turn)[0].removeprefix('continuation:')
    matches = [b for f in feedbacks(fixed) if (b := binding_for_feedback(fixed, f)) is not None and identity(b) == key]
    if len(matches) != 1:
        raise StateStoreError('Successor lacks one eligible failure at the selected source state.')
    from .candidate_id_delivery import PROFILE as ID_PROFILE
    value = dict(schema_version=SCHEMA_V2 if matches[0]['delivery_profile'] == ID_PROFILE else SCHEMA, candidate_id=key, binding=matches[0],
        source_state_ref=turn['source_state_ref'], turn_ref=view.reference('turn_decisions', turn['turn_id']).as_dict(),
        research_intent=turn['policy_decision']['research_intent'])
    return validate(value)


def validate(value):
    modern = isinstance(value, dict) and value.get('schema_version') == SCHEMA_V2
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'candidate_id', 'binding',
            'source_state_ref', 'turn_ref', 'research_intent'} or value['schema_version'] not in {SCHEMA, SCHEMA_V2}):
        raise StateStoreError('Successor selection fields differ.')
    b = value['binding']
    from .candidate_id_delivery import PROFILE as ID_PROFILE, CAPABILITY as ID_CAPABILITY, validate_delivery
    if (not isinstance(b, dict) or set(b) != ({'source_execution_ref', 'source_prepared_ref', 'feedback_ref', 'parent_ref',
            'capability_id', 'inputs', 'dependencies', 'dependency_refs', 'delivery_profile', 'required_outputs'}
            | ({'strategy_key', 'delivery'} if modern else set()))
            or b['delivery_profile'] != (ID_PROFILE if modern else PROFILE)
            or b['capability_id'] not in ({ID_CAPABILITY} if modern else SUPPORTED)
            or value['candidate_id'] != identity(b)):
        raise StateStoreError('Successor has an unregistered strategy or changed identity.')
    if modern:
        validate_delivery(b['delivery'])
        if not isinstance(b['strategy_key'], str) or len(b['strategy_key']) != 64:
            raise StateStoreError('Candidate delivery needs its atomic strategy identity.')
    if (not isinstance(b['inputs'], dict) or not isinstance(b['dependencies'], list)
            or any(not isinstance(x, str) or not x for x in b['dependencies'])
            or len(set(b['dependencies'])) != len(b['dependencies'])
            or not isinstance(b['required_outputs'], list) or not b['required_outputs']
            or any(not isinstance(x, str) or not x for x in b['required_outputs'])
            or b['required_outputs'] != sorted(set(b['required_outputs']))):
        raise StateStoreError('Successor requires exact inputs, dependencies and target artifacts.')
    StateRef.parse(value['source_state_ref']); ObjectRef.parse(value['turn_ref'])
    if not isinstance(b['dependency_refs'], dict):
        raise StateStoreError('Successor recursive dependencies must be frozen.')
    for ref in b['dependency_refs'].values():
        ObjectRef.parse(ref)
    for key in ('source_execution_ref', 'source_prepared_ref', 'feedback_ref', 'parent_ref'):
        if b[key] is not None:
            ObjectRef.parse(b[key])
    from .research_autonomy import validate_research_plan_intent
    validate_research_plan_intent(value['research_intent'])
    return deepcopy(value)


def for_node(view, node_id):
    row = view.get(COLLECTION, node_id)
    return None if row is None else validate(row)


def inputs(view, node):
    row = for_node(view, node['node_id'])
    if row is None:
        return None
    b = row['binding']
    from .plan_state import read_plan
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    if (node['capability_id'] != b['capability_id'] or node['dependencies'] != b['dependencies']
            or any(nodes[k]['state'] != 'verified' for k in b['dependencies'])):
        raise StateStoreError('Successor inputs or dependencies changed after Policy selection.')
    from .review_cycle import dependency_refs
    if dependency_refs(view, node['node_id']) != b['dependency_refs']:
        raise StateStoreError('Successor recursive dependency bindings changed after Policy selection.')
    return deepcopy(b['inputs'])


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection != COLLECTION:
            continue
        row = validate(view.read_object(update.value))
        turn = view.read_object(ObjectRef.parse(row['turn_ref']))
        if (row != selection(view, turn) or update.key != 'node-continuation-' + row['candidate_id']
                or view.reference(COLLECTION, update.key) is not None
                or not any(u.collection == 'turn_outcomes' and u.key == turn['turn_id'] for u in batch.updates)):
            raise StateStoreError('Successor must be atomically bound to its unique Policy plan delta.')


def seed_for_invocation(view, call):
    row = for_node(view, call['plan_node_id'])
    if row is None:
        return None
    b = row['binding']
    from .candidate_id_delivery import PROFILE as ID_PROFILE
    if b['delivery_profile'] == ID_PROFILE:
        return None  # This profile uses output-reuse/v3, never experiment composition parts.
    source = view.at(StateRef.parse(row['source_state_ref']))
    prepared = view.get('skill_invocations', call['invocation_id'])
    if (call['inputs'] != b['inputs'] or call['capability_id'] != b['capability_id']
            or prepared['skill_spec']['skill_version'] != SUPPORTED[b['capability_id']]):
        raise StateStoreError('Successor seed does not match its frozen selected capability and inputs.')
    original = source.read_object(ObjectRef.parse(b['source_prepared_ref']))['invocation']
    from .proposal_repair_seed import build_repair_seed
    return build_repair_seed(source, original['invocation_id'], target_spec=prepared['skill_spec'])


CODEC = ObjectCodec('research_artifact', SCHEMA, validate, 'artifact_json')
ID_CODEC = ObjectCodec('research_artifact', SCHEMA_V2, validate, 'artifact_json')
