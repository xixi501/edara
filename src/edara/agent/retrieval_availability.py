"""Immutable provider decisions; transport failures never establish scientific evidence."""
from __future__ import annotations

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256

SNAPSHOT_SCHEMA = 'edara.provider-availability/v1'
DECISION_SCHEMA = 'edara.retrieval-provider-decision/v1'


def validate_snapshot(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'operation', 'providers'}
            or value['schema_version'] != SNAPSHOT_SCHEMA or value['operation'] != 'search'
            or not isinstance(value['providers'], list) or not value['providers']):
        raise ArtifactValidationError('Provider availability fields differ.')
    names = []
    for row in value['providers']:
        if (not isinstance(row, dict) or set(row) != {'provider', 'state', 'diagnostic'}
                or row['provider'] not in {'arxiv', 'openalex', 'crossref', 'semantic_scholar'}
                or row['state'] not in {'healthy', 'degraded', 'quarantined'}):
            raise ArtifactValidationError('Provider capability is invalid.')
        diagnostic = row['diagnostic']
        if diagnostic is not None:
            from edara.search.adapter import _SAFE_SEARCH_CATEGORIES
            if (set(diagnostic) != {'last_category', 'operation', 'state', 'updated_at', 'cooldown_until'}
                    or diagnostic['last_category'] not in _SAFE_SEARCH_CATEGORIES | {'provider_unavailable'}
                    or diagnostic['operation'] != 'search'
                    or diagnostic['state'] not in {'degraded', 'quarantined'}
                    or any(type(diagnostic[k]) not in {int, float} or diagnostic[k] < 0
                           for k in ('updated_at', 'cooldown_until'))):
                raise ArtifactValidationError('Provider diagnostic is invalid.')
        if row['state'] != 'healthy' and diagnostic is None:
            raise ArtifactValidationError('Unavailable provider lacks a diagnostic.')
        names.append(row['provider'])
    if names != sorted(set(names)):
        raise ArtifactValidationError('Provider snapshot repeats or reorders providers.')
    return value


def validate_decision(value):
    fields = {'schema_version', 'query_plan_sha256', 'availability_sha256',
              'search_receipt_sha256', 'status'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != DECISION_SCHEMA:
        raise ArtifactValidationError('Retrieval provider decision fields differ.')
    from .research_evidence_contracts import _sha
    for field in ('query_plan_sha256', 'availability_sha256'):
        _sha(value[field], field)
    if value['search_receipt_sha256'] is not None:
        _sha(value['search_receipt_sha256'], 'search receipt')
    if value['status'] not in {'planned', 'observed', 'inconclusive_provider'}:
        raise ArtifactValidationError('Retrieval provider decision status is invalid.')
    if (value['status'] == 'planned') != (value['search_receipt_sha256'] is None):
        raise ArtifactValidationError('Provider decision lacks its search receipt.')
    return value


def record_decision(workspace, *, snapshot, plan_sha, receipt=None):
    snapshot = validate_snapshot(snapshot)
    snapshot_sha = workspace.write_json(snapshot)['sha256']
    terminal = False
    if receipt is not None and not receipt['candidates'] and not receipt['validation_injected']:
        attempts = receipt['provider_attempts']
        terminal = ({p['provider'] for p in attempts} == {p['provider'] for p in snapshot['providers']}
                    and all(p['status'] == 'unavailable' for p in attempts))
    decision = validate_decision(dict(schema_version=DECISION_SCHEMA,
        query_plan_sha256=plan_sha, availability_sha256=snapshot_sha,
        search_receipt_sha256=canonical_sha256(receipt) if receipt is not None else None,
        status='inconclusive_provider' if terminal else 'observed' if receipt is not None else 'planned'))
    return [snapshot_sha, workspace.write_json(decision)['sha256']]


def terminal_decision(result, read_json):
    for sha in result.get('output_artifact_sha256', []):
        value = read_json(sha)
        if value.get('schema_version') != DECISION_SCHEMA:
            continue
        decision = validate_decision(value)
        if decision['status'] != 'inconclusive_provider':
            continue
        snapshot = validate_snapshot(read_json(decision['availability_sha256']))
        from .research_evidence_contracts import validate_literature_search_receipt_v2
        receipt = validate_literature_search_receipt_v2(read_json(decision['search_receipt_sha256']))
        if (receipt['candidates'] or receipt['validation_injected']
                or receipt['query_plan_sha256'] != decision['query_plan_sha256']
                or result['outputs'].get('search_receipt_sha256') != decision['search_receipt_sha256']
                or {p['provider'] for p in receipt['provider_attempts']} != {p['provider'] for p in snapshot['providers']}
                or not all(p['status'] == 'unavailable' for p in receipt['provider_attempts'])):
            raise ArtifactValidationError('Inconclusive retrieval differs from its complete provider attempts.')
        return sha, decision
    return None
