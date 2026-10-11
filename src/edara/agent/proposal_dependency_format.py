"""Exact response-envelope adaptation; source science and failed calls stay intact."""
from copy import deepcopy
from . import proposal_dependency_views as views
from .store_v2 import StateStoreError, digest

NORMALIZATION = 'edara.proposal-dependency-normalization/v1'


def normalize(raw, authority):
    purpose = authority['composition']['purpose']
    expected = {'dependency_declaration': views.DECLARATION,
        'dependency_coverage': views.COVERAGE}.get(purpose)
    if expected is None:
        raise StateStoreError('Only dependency response envelopes can be normalized.')
    result = deepcopy(raw)
    if isinstance(result, dict) and 'schema_version' in result:
        if result.pop('schema_version') != expected:
            raise StateStoreError('Dependency response schema tag differs from its requested contract.')
    if purpose == 'dependency_declaration':
        inventory = views.inventory(authority['original_inputs'], authority['dependencies'])
        views.validate_declaration(result, inventory, authority['source_ids'])
    else:
        views.validate_coverage(result, authority['source_ids'])
    return result


def adaptations(entries):
    """Derive only the latest saved response of each unchanged auxiliary work item."""
    latest = {}
    for entry in entries:
        if entry['row'].get('purpose', 'part') != 'part':
            latest[entry['row']['node_id']] = entry
    result = []
    for entry in latest.values():
        row, raw = entry['row'], entry['candidate']
        if (entry['reusable'] or row['status'] != 'invalid' or not isinstance(raw, dict)
                or 'schema_version' not in raw or 'authority_inputs' not in entry):
            continue
        try:
            candidate = normalize(raw, entry['authority_inputs'])
        except StateStoreError:
            continue
        result.append(dict(schema_version=NORMALIZATION,
            source_draft_ref=deepcopy(entry['draft_ref']), source_call_id=row['call_id'],
            source_request_ref=deepcopy(entry['request_ref']), source_response_ref=deepcopy(entry['response_ref']),
            source_output_sha256=digest(raw), purpose=row['purpose'],
            removed_metadata=dict(schema_version=raw['schema_version']),
            candidate=candidate, candidate_sha256=digest(candidate)))
    return result


def validate_adaptations(seed):
    if seed['normalizations'] != adaptations(seed['entries']):
        raise StateStoreError('Dependency normalization changed its saved source or scientific content.')


def for_entry(seed, entry):
    return next((row for row in (seed or {}).get('normalizations', [])
        if row['source_call_id'] == entry['row']['call_id']), None)


def validate_proof(view, proof, field, saved, inputs, invocation_id):
    """An old invalid draft remains invalid; the new seed proves its projection."""
    from .engineering_repair import seed_for_invocation
    from .store_v2 import ObjectRef
    normalization = proof[field + '_normalization']
    if inputs['composition']['implementation'] not in {'proposal-parts/v8', 'proposal-parts/v9', 'proposal-parts/v10', 'proposal-parts/v11'}:
        raise StateStoreError('Historical dependency proof cannot acquire a new normalization.')
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None:
        raise StateStoreError('Dependency normalization lacks its successor invocation.')
    seed = seed_for_invocation(view, prepared['invocation'])
    if seed is None or normalization not in seed.get('normalizations', []):
        raise StateStoreError('Dependency normalization lacks its formal repair seed.')
    source = ObjectRef.parse(normalization['source_draft_ref'])
    if (source.sha256 != proof[field + '_draft_sha256'] or saved['status'] != 'unvalidated'
            or saved['call_id'] != normalization['source_call_id']
            or digest(saved['raw_output']) != normalization['source_output_sha256']
            or normalize(saved['raw_output'], saved['authority_inputs']) != proof[field]
            or normalization['candidate'] != proof[field]):
        raise StateStoreError('Dependency normalization differs from its actual original response.')
