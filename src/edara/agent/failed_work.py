"""Derived failure facts for Policy; diagnostic material is never Evidence."""
from copy import deepcopy

from .store_v2 import ObjectRef, StateRef, StateStoreError

SCHEMA = 'edara.failed-work-view/v1'


def project(view):
    from .output_feedback import feedback_applicable, feedbacks
    from .plan_state import read_plan
    from .research_revision import node_request
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    failures = []
    for feedback in feedbacks(view):
        if feedback.get('prepared_ref') is None or not feedback_applicable(view, feedback, nodes):
            continue
        prepared = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
        call = prepared['invocation']
        if nodes.get(call['plan_node_id'], {}).get('state') != 'failed':
            continue
        errors = sorted(feedback['errors'])
        parent = node_request(view, call['plan_node_id'])
        from .work_successor import eligibility, identity, PROFILE
        binding, excluded = eligibility(view, feedback)
        calls = []
        for call_id in feedback['call_ids']:
            saved = view.get('model_calls', call_id)
            if saved is not None:
                calls.append(dict(call_id=call_id, phase=saved['phase'],
                    response_ref=saved.get('response_ref'), usage=deepcopy(saved.get('usage')),
                    retry=deepcopy(saved.get('retry'))))
        layer = ('transport_or_settlement' if any(c['phase'] not in {'received', 'committed'} for c in calls)
            else 'scientific_revision' if 'proposal_scientific_revision_required' in errors
            else 'resources' if any('budget' in e or 'capacity' in e for e in errors) else 'output_contract')
        drafts = []
        for _, ref in view.references('proposal_drafts'):
            draft = view.read_object(ref)
            if draft['invocation_id'] != call['invocation_id']:
                continue
            drafts.append(dict(ref=ref.as_dict(), status=draft['status'],
                contract_version=draft.get('contract_version'),
                dependencies_sha256=draft.get('dependencies_sha256'),
                diagnostics=[{k: d[k] for k in ('path', 'code', 'owner', 'kind') if k in d}
                             for d in draft.get('diagnostics', [])]))
        failures.append(dict(feedback_ref=view.reference('output_feedback', feedback['feedback_id']).as_dict(),
            prepared_ref=feedback['prepared_ref'], capability_id=call['capability_id'],
            plan_node_id=call['plan_node_id'], error_codes=errors,
            parent_ref=None if parent is None else view.reference('revision_requests', parent['request_id']).as_dict(),
            layer=layer, calls=calls,
            continuation=dict(profile=PROFILE if binding is None else binding['delivery_profile'], candidate_id=None if binding is None else identity(binding),
                exclusion_reason=excluded),
            drafts=drafts,
            reuse_condition='Saved drafts require current input, dependency and contract validation; they are not accepted research artifacts.',
            next_condition='Select a registered compatible delivery strategy or changed source materials; exhausted unchanged work cannot be resent.'))
    from .continuation_candidates import obligations
    from .checkpoint_recovery import inherited_failures
    existing = {row['feedback_ref']['sha256'] for row in failures}
    failures.extend(row for row in inherited_failures(view) if row['feedback_ref']['sha256'] not in existing)
    return validate(dict(schema_version=SCHEMA, source_state_ref=view.state_ref.as_dict(),
        diagnostic_only=True, failures=failures, obligations=obligations(view)))


def validate(value):
    if (not isinstance(value, dict) or set(value) != {
            'schema_version', 'source_state_ref', 'diagnostic_only', 'failures', 'obligations'}
            or value['schema_version'] != SCHEMA or value['diagnostic_only'] is not True
            or not isinstance(value['failures'], list)):
        raise StateStoreError('Failure view must be a source-bound diagnostic projection.')
    StateRef.parse(value['source_state_ref'])
    if not isinstance(value['obligations'], list):
        raise StateStoreError('Failure view must retain pending obligations.')
    for item in value['obligations']:
        if set(item) != {'request_ref', 'target_ref', 'selected_work', 'blocked_dependencies', 'next_condition'}:
            raise StateStoreError('Failure obligation fields differ.')
        ObjectRef.parse(item['request_ref']); ObjectRef.parse(item['target_ref'])
        if any(set(n) != {'node_id', 'state', 'capability_id'} for n in item['selected_work']):
            raise StateStoreError('Failure obligation cannot contain model text.')
    fields = {'feedback_ref', 'prepared_ref', 'capability_id', 'plan_node_id', 'error_codes',
              'parent_ref', 'layer', 'drafts', 'reuse_condition', 'next_condition', 'calls', 'continuation'}
    for row in value['failures']:
        if not isinstance(row, dict) or set(row) != fields:
            raise StateStoreError('Failure facts contain unsupported fields.')
        for key in ('feedback_ref', 'prepared_ref', 'parent_ref'):
            if row[key] is not None:
                ObjectRef.parse(row[key])
        if row['layer'] not in {'scientific_revision', 'output_contract', 'transport_or_settlement', 'resources'}:
            raise StateStoreError('Unknown failure layer.')
        if not isinstance(row['error_codes'], list) or any(not isinstance(x, str) for x in row['error_codes']):
            raise StateStoreError('Failure codes must be explicit.')
        if set(row['continuation']) != {'profile', 'candidate_id', 'exclusion_reason'}:
            raise StateStoreError('Continuation diagnosis fields differ.')
        for call in row['calls']:
            if set(call) != {'call_id', 'phase', 'response_ref', 'usage', 'retry'}:
                raise StateStoreError('Failure call diagnosis cannot contain response text.')
        for draft in row['drafts']:
            if set(draft) != {'ref', 'status', 'contract_version', 'dependencies_sha256', 'diagnostics'}:
                raise StateStoreError('Failure draft contains unsupported fields.')
            ObjectRef.parse(draft['ref'])
            if any(set(d) - {'path', 'code', 'owner', 'kind'} for d in draft['diagnostics']):
                raise StateStoreError('Failure diagnostics cannot expose model reasoning.')
    return deepcopy(value)
