"""Source-bound rechecks preserve complete packets and atomic failed duties."""
from copy import deepcopy
from .store_v2 import StateStoreError

SCHEMA = 'edara.proposal-dependency-recheck/v1'


def build(entry):
    return dict(schema_version=SCHEMA, source_draft_sha256=entry['draft_ref']['sha256'],
        source_call_id=entry['row']['call_id'],
        declaration=deepcopy(entry['authority_inputs']['candidate_declaration']),
        coverage=deepcopy(entry['candidate']))


def semantic(row):
    return dict(source_id=row['source_id'], scope=row['scope'],
        step_ids=sorted(row['step_ids']), requires=sorted(row['requires']))


def duties(authority):
    from .proposal_dependency_views import inventory, validate_declaration, validate_coverage
    recheck = authority['dependency_recheck']
    if (set(recheck) != {'schema_version','source_draft_sha256','source_call_id','declaration','coverage'}
            or recheck['schema_version'] != SCHEMA
            or authority['composition']['implementation'] not in {'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}
            or authority['composition']['purpose'] != 'dependency_coverage'):
        raise StateStoreError('Dependency recheck contract differs.')
    ids = authority['source_ids']
    inv = inventory(authority['original_inputs'], authority['dependencies'])
    validate_declaration(recheck['declaration'], inv, ids)
    validate_declaration(authority['candidate_declaration'], inv, ids)
    validate_coverage(recheck['coverage'], ids)
    old = {row['source_id']:row for row in recheck['declaration']['bindings']}
    current = {row['source_id']:row for row in authority['candidate_declaration']['bindings']}
    changed = {key for key in ids if semantic(old[key]) != semantic(current[key])}
    required = changed | {issue['source_id'] for issue in recheck['coverage']['issues']}
    # Preserve the exact old binding for unchanged duties, including old list order:
    # a hash or formatting change alone must not evade an already attempted remedy.
    return [key for key in ids if key in required], {
        key:current[key] if key in changed else old[key] for key in required}


def validate_source(view, prepared, authority):
    from .engineering_repair import seed_for_invocation
    recheck = authority.get('dependency_recheck')
    if recheck is None:
        return
    duties(authority)
    invocation = prepared['invocation']
    seed = seed_for_invocation(view, invocation)
    inherited = {entry['row']['call_id'] for entry in seed['entries']} if seed else set()
    matches = [view.read_object(ref) for _,ref in view.references('proposal_drafts')
        if ref.sha256 == recheck['source_draft_sha256']]
    if len(matches) != 1:
        raise StateStoreError('Dependency recheck lacks its actual earlier coverage draft.')
    saved = matches[0]
    prior = saved['authority_inputs']
    if (saved['call_id'] != recheck['source_call_id'] or saved['purpose'] != 'dependency_coverage'
            or saved['status'] != 'validated' or saved['candidate'] != recheck['coverage']
            or prior['candidate_declaration'] != recheck['declaration']
            or saved['invocation_id'] != invocation['invocation_id'] and saved['call_id'] not in inherited
            or any(prior[key] != authority[key] for key in ('source_ids','dependencies','original_inputs'))
            or saved['ordinal'] >= authority['composition']['compound_ordinal']):
        raise StateStoreError('Dependency recheck differs from its source-bound independent coverage.')
