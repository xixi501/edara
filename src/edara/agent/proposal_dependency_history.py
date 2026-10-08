"""Carry actual dependency objections into the final whole-design judgment."""
from copy import deepcopy


def history(view, invocation):
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .proposal_capability_routing import REVISION_CONTINUATION_PREFIX
    from .store_v2 import ObjectRef
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    attempts = {ref.sha256: ref for _, ref in view.references('action_attempts')}
    ancestors, pending = set(), [invocation['plan_node_id']]
    while pending:
        node = pending.pop()
        if node in ancestors:
            continue
        ancestors.add(node)
        pending.extend(nodes[node]['dependencies'])
        if node.startswith(REVISION_CONTINUATION_PREFIX):
            attempt = view.read_object(attempts[node.removeprefix(REVISION_CONTINUATION_PREFIX)])
            execution = view.read_object(ObjectRef.parse(attempt['source_execution']))
            prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
            pending.append(prepared['invocation']['plan_node_id'])
    calls = set()
    for execution in read_skill_executions(view):
        call, result = execution['skill_invocation'], execution['skill_result']
        if call['plan_node_id'] not in ancestors or call['capability_id'] not in {
                'proposal.experiment.design', 'proposal.design.revise'}:
            continue
        for sha in result['output_artifact_sha256']:
            ref = view.reference('research_artifacts', sha)
            if ref is not None and ref.object_schema.startswith('edara.proposal-composition/'):
                calls.update(row['call_id'] for row in view.read_object(ref)['attempts'])
    if not calls:
        return []
    from .proposal_drafts import COLLECTION
    drafts = [view.read_object(ref) for _, ref in view.references(COLLECTION)]
    drafts = [d for d in drafts if d['call_id'] in calls and d.get('purpose') in {
        'dependency_declaration', 'dependency_coverage'}]
    from .proposal_dependency_views import inventory
    latest = {}
    catalogs = {}
    for draft in sorted(drafts, key=lambda d: (d['source_state_ref']['sequence'], d['ordinal'])):
        authority = draft['authority_inputs']
        catalog = inventory(authority['original_inputs'], authority['dependencies'])
        catalogs[draft['call_id']] = catalog
        declaration = (draft.get('candidate') if draft['purpose'] == 'dependency_declaration'
                       else authority.get('candidate_declaration'))
        if isinstance(declaration, dict):
            latest.update({(catalog['inventory_sha256'], r['source_id']):r for r in declaration.get('bindings', [])})
    records = []
    for draft in drafts:
        if draft['purpose'] != 'dependency_coverage' or not isinstance(draft.get('candidate'), dict):
            continue
        authority = draft['authority_inputs']
        bindings = {r['source_id']:r for r in authority['candidate_declaration']['bindings']}
        prior = {r['source_id']:r for r in authority.get('dependency_recheck', {}).get('declaration', {}).get('bindings', [])}
        for issue in draft['candidate'].get('issues', []):
            key = issue['source_id']
            catalog = catalogs[draft['call_id']]
            latest_binding = latest.get((catalog['inventory_sha256'], key))
            original = next(r for r in catalog['sources'] if r['source_id'] == key)
            records.append(dict(kind='historical_dependency_objection',
                source_inventory_sha256=catalog['inventory_sha256'], original_source=deepcopy(original),
                binding_difference={field:dict(previous=prior.get(key, {}).get(field), current=bindings.get(key, {}).get(field))
                    for field in ('scope','step_ids','requires') if prior.get(key, {}).get(field) != bindings.get(key, {}).get(field)},
                source_call_id=draft['call_id'], reviewer_receipt_ref=deepcopy(draft['receipt_ref']),
                issues=[dict(message=issue['reason'], original_issue=deepcopy(issue))],
                previous_binding=deepcopy(prior.get(key)), reviewed_binding=deepcopy(bindings.get(key)),
                latest_declared_binding=deepcopy(latest_binding),
                instruction='These bindings describe historical input selection. Judge the actual current full design; '
                    'retain or resolve this objection explicitly with original-source support.'))
    return records
