"""Frozen, capability-specific work boundaries for scientific list requests."""
from __future__ import annotations

import json
from copy import deepcopy

from .store_v2 import StateStoreError, digest, canonical_bytes

# The request owns the pairing and source selection. Partitioning never reruns
# either operation and never treats a model-generated cursor as completed work.
CONTRACTS = {
    'evidence.query.plan': ('atoms', 'needs'),
    'literature.screen': ('candidates', 'items'),
    'literature.atom.extract': ('source_clauses', 'atoms'),
    'evidence.statement.extract': ('chunks', 'statements'),
    'literature.atom.review': ('atoms', 'items'),
    'evidence.relation.review': ('pairs', 'relations'),
}


def output_token_upper_bound(plan, start, end):
    """Heuristic JSON response estimate for a frozen list partition.

    The existing estimate accounts for an envelope and one review item per
    source identity. It does not bound model reasoning tokens or guarantee
    that a response fits. Keep its values stable for v2 replay; provider
    truncation and scientific output validation remain authoritative.
    """
    count = end - start
    per_item = 512 if plan['capability_id'] == 'literature.screen' else 256
    return 1024 + count * per_item


def work(plan):
    contract = CONTRACTS.get(plan['capability_id'])
    if contract is None:
        return None
    try:
        body = json.loads(plan['prompt'])
    except ValueError:
        return None
    field, output = contract
    if (not isinstance(body, dict) or not isinstance(body.get('instructions'), str)
            or not isinstance(body.get(field), list) or not body[field]
            or any(not isinstance(item, dict) for item in body[field])):
        return None
    items = body[field]
    ids = [digest(dict(capability=plan['capability_id'], material=item)) for item in items]
    if len(set(ids)) != len(ids):
        raise StateStoreError('List work repeats an identical source or review identity.')
    if field == 'source_clauses':
        if type(body.get('max_atoms')) is not int or body['max_atoms'] < 1:
            raise StateStoreError('Atom work requires its original extraction allowance.')
    return dict(field=field, output=output, body=body, work_ids=ids)


def partition(plan, start, end):
    frozen = work(plan)
    if frozen is None or type(start) is not int or type(end) is not int:
        raise StateStoreError('List partition lacks a supported frozen request.')
    count = len(frozen['work_ids'])
    if not 0 <= start < end <= count:
        raise StateStoreError('List partition is outside its original work.')
    body = deepcopy(frozen['body'])
    body[frozen['field']] = body[frozen['field']][start:end]
    if plan['capability_id'] == 'evidence.query.plan':
        atom_ids = {row['atom_id'] for row in body['atoms']}
        body['focus_portfolio'] = {
            key: [identity for identity in body['focus_portfolio'][key] if identity in atom_ids]
            for key in ('core', 'supporting', 'context')
        }
    if frozen['field'] == 'source_clauses':
        limit = body['max_atoms'] * end // count - body['max_atoms'] * start // count
        if limit == 0:
            raise StateStoreError('List partition has no remaining extraction allowance.')
        body['max_atoms'] = limit
    return body


def workload_size(plan, start, end):
    """Measure only the variable work; shared scientific input stays intact.

    This is a soft workload target, not a prediction of model reasoning or
    output tokens. The complete request must still fit its hard input limit.
    """
    frozen = work(plan)
    return len(canonical_bytes(partition(plan, start, end)[frozen['field']]))


def split(plan, start, end):
    if end - start < 2:
        return ()
    middle = start + (end - start) // 2
    children = ((start, middle), (middle, end))
    try:
        for first, last in children:
            partition(plan, first, last)
    except StateStoreError:
        return ()
    return children


def batch_id(plan, start, end):
    frozen = work(plan)
    partition(plan, start, end)
    return digest(dict(operation_id=plan['operation_id'],
        source_state_ref=plan['state_ref'], source_hashes=plan['source_hashes'],
        implementation=plan['implementation'], request_sha256=digest(frozen['body']),
        work_ids=frozen['work_ids'][start:end]))


def messages(plan, start, end, *, compact=False):
    body = partition(plan, start, end)
    from .context_management import document
    captured = document(plan)
    if captured is not None and captured['required_sources']:
        body['required_sources'] = captured['required_sources']
    if compact:
        from .output_context import INSTRUCTION
        body['output_instruction'] = INSTRUCTION
    return dict(system=plan['system'], prompt=canonical_bytes(body).decode().strip())


def validate_payload(plan, start, end, payload):
    """Check batch identities and coverage before the original Skill reduces it.

    Scientific field validation remains in the capability's output adapter.
    Open extraction records material coverage, never discovery completeness.
    """
    frozen = work(plan)
    body = partition(plan, start, end)
    from .output_feedback import ModelOutputError
    field = frozen['output']
    allowed = ({field} if plan['capability_id'] != 'literature.screen'
                else {field, 'reason_code', 'revision_requests', 'status'})
    if (not isinstance(payload, dict)
            or (plan['capability_id'] == 'literature.screen' and set(payload) != allowed)
            or (plan['capability_id'] != 'literature.screen' and not set(payload).issubset(allowed))
            or field not in payload or not isinstance(payload[field], list)):
        raise ModelOutputError('Batch output differs from its complete list contract.')
    rows = payload[field]
    if any(not isinstance(row, dict) for row in rows):
        raise ModelOutputError('Batch items must be objects.')
    capability = plan['capability_id']
    if capability == 'evidence.query.plan':
        from edara.errors import ArtifactValidationError
        from .research_evidence_contracts import validate_evidence_need_bindings
        try:
            validate_evidence_need_bindings(needs=rows, focus=body['focus_portfolio'], atoms=body['atoms'])
        except ArtifactValidationError as error:
            raise ModelOutputError(str(error)) from error
    elif capability == 'literature.screen':
        if (payload['status'] not in {'accepted', 'revision_required'}
                or not isinstance(payload['reason_code'], str)
                or not isinstance(payload['revision_requests'], list)):
            raise ModelOutputError('Screen batch status fields are invalid.')
        expected = [item['candidate_id'] for item in body['candidates']]
        identities = [row.get('candidate_id') for row in rows]
        if (len(identities) != len(expected) or set(identities) != set(expected)
                or len(set(identities)) != len(identities)):
            raise ModelOutputError('Screen batch has missing, repeated or wrong-source candidates.')
    elif capability == 'literature.atom.extract':
        sources = {item['chunk_id']: item['source_clauses'] for item in body['source_clauses']}
        seen = set()
        if len(rows) > body['max_atoms']:
            raise ModelOutputError('Atom batch exceeds its frozen allowance.')
        for row in rows:
            key = (row.get('chunk_id'), row.get('source_clause_index'))
            if (not isinstance(key[0], str) or type(key[1]) is not int
                    or key[0] not in sources or not 0 <= key[1] < len(sources[key[0]])
                    or key in seen):
                raise ModelOutputError('Atom batch repeats or changes an exact source clause.')
            seen.add(key)
    elif capability == 'evidence.statement.extract':
        known = {item['source_index'] for item in body['chunks']}
        seen = set()
        for row in rows:
            if type(row.get('source_index')) is not int or row['source_index'] not in known:
                raise ModelOutputError('Statement batch changed its source identity.')
            identity = digest(row)
            if identity in seen:
                raise ModelOutputError('Statement batch repeats an identical item.')
            seen.add(identity)
    else:
        if capability == 'literature.atom.review':
            expected = [item['atom_id'] for item in body['atoms']]
            identities = [row.get('atom_id') for row in rows]
        else:
            expected = [(item['target_atom']['atom_id'], item['statement']['statement_sha256'],
                         item['requested_need'])
                        for item in body['pairs']]
            identities = [(row.get('target_atom_id'), row.get('statement_sha256'),
                           row.get('requested_need')) for row in rows]
        # Equality after sorting is unnecessary and would accept duplicate IDs
        # in malformed source work. Compare exact multiplicity and membership.
        if len(set(expected)) != len(expected):
            raise StateStoreError('Frozen review work contains ambiguous duplicate identities.')
        if (len(identities) != len(expected) or any(identity not in expected for identity in identities)
                or any(identities.count(identity) != 1 for identity in identities)):
            raise ModelOutputError('Review batch has missing, repeated or wrong-source assessments.')
    return payload


def validate_fields(plan, start, end, payload):
    """Reuse the artifact contracts before a batch can release its parent."""
    from types import SimpleNamespace
    from edara.errors import ArtifactValidationError
    from .output_feedback import validate_items
    from .research_evidence_contracts import (validate_atom_review_item,
        validate_relation_assessment, validate_evidence_statement_content)
    from .research_model_ports import normalize_atom_candidate, _normalize_statement_qualifiers
    body = partition(plan, start, end)
    field = work(plan)['output']
    capability = plan['capability_id']
    if capability == 'evidence.query.plan':
        validate_payload(plan, start, end, payload)
        return
    def validate(row):
        if capability == 'literature.atom.extract':
            clauses = {item['chunk_id']: item['source_clauses'] for item in body['source_clauses']}
            candidate = normalize_atom_candidate(row, clauses, body.get('previous_atoms', ()))
            if candidate['atom_role'] not in body['roles']:
                raise ArtifactValidationError('Atom role is outside the frozen assignment.')
        elif capability == 'literature.screen':
            if set(row) != {'candidate_id', 'verdict', 'reason_code'}:
                raise ArtifactValidationError('Candidate screen fields are invalid.')
            if row['candidate_id'] not in {item['candidate_id'] for item in body['candidates']}:
                raise ArtifactValidationError('Candidate screen changed its source identity.')
            if row['verdict'] not in {'accepted', 'rejected', 'support_only'}:
                raise ArtifactValidationError('Candidate screen verdict is invalid.')
            if (not isinstance(row['reason_code'], str) or not row['reason_code']
                    or any(ch.isspace() for ch in row['reason_code'])):
                raise ArtifactValidationError('Candidate screen reason is invalid.')
        elif capability == 'evidence.statement.extract':
            if set(row) != {'source_index', 'statement', 'qualifiers'}:
                raise ArtifactValidationError('Evidence statement fields are invalid.')
            validate_evidence_statement_content(row['statement'], _normalize_statement_qualifiers(row['qualifiers']))
        elif capability == 'literature.atom.review':
            validate_atom_review_item(row)
        else:
            validate_relation_assessment(row)
            pair = next(item for item in body['pairs'] if (item['target_atom']['atom_id'],
                item['statement']['statement_sha256'], item['requested_need']) == (
                    row['target_atom_id'], row['statement_sha256'], row['requested_need']))
            if row['status'] == 'accepted' and row['relation'] != pair['expected_relation']:
                raise ArtifactValidationError('Evidence reviewer accepted a relation outside the requested need.')
        return row
    validate_items(SimpleNamespace(call_ids=[plan['operation_id']]), field, payload[field], validate)
