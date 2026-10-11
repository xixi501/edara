"""Lossless, system-owned projection of atom conditions and source qualifiers."""
from copy import deepcopy

from .store_v2 import ObjectRef, StateStoreError
from .preparation import artifact_sha256 as digest
from .resources import exact

VIEW = 'edara.proposal-evidence-view/v5'
MODEL_INPUT = 'edara.proposal-model-input/v2'


def _identified(body):
    return dict(body, evidence_view_id='proposal-evidence-' + digest(body))


def _legacy(value):
    from .proposal_contracts import validate_proposal_evidence_view
    body = {k: deepcopy(v) for k, v in value.items() if k != 'evidence_view_id'}
    body['schema_version'] = 'edara.proposal-evidence-view/v4'
    for row in body['evidence']:
        row.pop('source_context', None)
    return validate_proposal_evidence_view(_identified(body))


def _context(read, row):
    """Only canonical objects supply the projected scientific conditions."""
    evidence_ref = ObjectRef.parse(row['evidence_ref'])
    evidence = read(evidence_ref)
    if digest(evidence) != evidence_ref.sha256:
        raise StateStoreError('Evidence object differs from its source reference.')
    atom_ref = ObjectRef.parse(evidence['bindings']['atom_set'])
    statement_ref = ObjectRef.parse(evidence['bindings']['statement'])
    if statement_ref.as_dict() != row['statement_ref'] or atom_ref.run_id != evidence_ref.run_id:
        raise StateStoreError('Proposal conditions cross scientific source bindings.')
    from .research_evidence_contracts import validate_technical_atom_set, validate_evidence_statement
    atoms = validate_technical_atom_set(read(atom_ref))
    statement = validate_evidence_statement(read(statement_ref))
    if digest(atoms) != atom_ref.sha256 or digest(statement) != statement_ref.sha256:
        raise StateStoreError('Proposal source content differs from its object reference.')
    from .proposal_contracts import build_proposal_evidence_entry
    expected = build_proposal_evidence_entry(evidence=evidence,
        relation=read(ObjectRef.parse(evidence['artifact'])), statement=statement)
    if {k: v for k, v in row.items() if k != 'source_context'} != expected:
        raise StateStoreError('Projected Evidence differs from its original reviewed relation or identity.')
    selected = [a for a in atoms['atoms'] if a['atom_id'] == row['target_atom_id']]
    if len(selected) != 1 or evidence['target_atom_id'] != row['target_atom_id']:
        raise StateStoreError('Proposal requires the exact atom bound by reviewed Evidence.')
    return dict(atom_set_ref=atom_ref.as_dict(), atom=deepcopy(selected[0]), statement=deepcopy(statement))


def build(base, read):
    from .proposal_contracts import validate_proposal_evidence_view
    base = validate_proposal_evidence_view(base)
    if base['schema_version'] != 'edara.proposal-evidence-view/v4':
        raise StateStoreError('Proposal v5 requires the existing native Evidence gate.')
    body = {k: deepcopy(v) for k, v in base.items() if k != 'evidence_view_id'}
    body['schema_version'] = VIEW
    for row in body['evidence']:
        row['source_context'] = _context(read, row)
    return validate(_identified(body))


def validate(value):
    if not isinstance(value, dict) or value.get('schema_version') != VIEW:
        raise StateStoreError('Unknown conditional Proposal Evidence view.')
    base = _legacy(value)
    if len(base['evidence']) != len(value['evidence']):
        raise StateStoreError('Proposal projection lost source Evidence.')
    from .research_evidence_contracts import validate_evidence_statement, _atom_record
    for row, old in zip(value['evidence'], base['evidence']):
        exact(row, set(old) | {'source_context'}, 'conditional Evidence entry')
        context = row['source_context']
        exact(context, {'atom_set_ref', 'atom', 'statement'}, 'Evidence source context')
        atom_ref = ObjectRef.parse(context['atom_set_ref'])
        if atom_ref.kind != 'research_artifact' or atom_ref.run_id != value['source_state_ref']['run_id']:
            raise StateStoreError('Source atom set is outside the captured task.')
        atom = _atom_record(context['atom'])
        if atom.get('atom_id') != row['target_atom_id']:
            raise StateStoreError('Conditional Evidence changed its target atom.')
        technical = atom.get('technical_atom', {})
        for name in ('mechanism', 'condition', 'expected_effect'):
            if not isinstance(technical.get(name), str) or not technical[name].strip():
                raise StateStoreError('Conditional Evidence omitted an atom field.')
        statement = validate_evidence_statement(context['statement'])
        if (digest(statement) != row['statement_sha256'] or statement['statement'] != row['source_statement']
                or statement['exact_quote'] != row['source_quote']):
            raise StateStoreError('Conditional Evidence changed source text or qualifiers.')
    body = {k: v for k, v in value.items() if k != 'evidence_view_id'}
    if _identified(body) != value:
        raise StateStoreError('Conditional Evidence content identity differs.')
    return value


def verify_sources(value, read):
    validate(value)
    for row in value['evidence']:
        if row['source_context'] != _context(read, row):
            raise StateStoreError('Projected atom conditions differ from canonical sources.')
    return value


def model_input(value):
    from .proposal_contracts import build_proposal_model_input
    validate(value)
    result = build_proposal_model_input(_legacy(value))
    result.pop('projection_sha256')
    result.update(schema_version=MODEL_INPUT, source_evidence_view_sha256=digest(value),
                  evidence_view_id=value['evidence_view_id'])
    for projected, row in zip(result['evidence'], value['evidence']):
        projected['source_context'] = deepcopy(row['source_context'])
    return dict(result, projection_sha256=digest(result))
