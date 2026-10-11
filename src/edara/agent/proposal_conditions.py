"""Versioned condition-aware proposal contracts; no scientific truth oracle."""
from copy import deepcopy

from edara.errors import ArtifactValidationError
from . import proposal_contracts as pc

ANCHOR = 'edara.problem-anchor/v2'
CANDIDATE = 'edara.hypothesis-candidate/v2'
SET = 'edara.hypothesis-set/v2'
COMPARISON = 'edara.hypothesis-comparison/v1'
STATUSES = {'supported', 'unknown', 'contradicted'}
RESOLUTIONS = {'none', 'scope_restricted', 'mechanism_revised', 'boundary_study'}
CRITERIA = ('prb-01', 'prb-02', 'att-01', 'att-02', 'dat-01', 'res-01')
USE_FIELDS = {'use_id', 'atom_id', 'evidence_ids', 'purpose', 'source_condition',
              'target_context', 'adaptation', 'claim', 'condition_status',
              'justification', 'verification'}
CHECK_FIELDS = {'use_id', 'status', 'evidence_ids', 'justification',
                'verification', 'resolution', 'resolution_basis'}


def _bound(value, *, schema, id_field, prefix, extras, legacy_schema, validator):
    """Validate legacy content without converting or changing its new identity."""
    if not isinstance(value, dict) or value.get('schema_version') != schema:
        raise ArtifactValidationError('Unsupported condition-aware artifact schema.')
    if not extras <= value.keys():
        raise ArtifactValidationError('Condition-aware artifact omitted required fields.')
    base = {k: deepcopy(v) for k, v in value.items() if k not in extras | {id_field}}
    base['schema_version'] = legacy_schema
    normalized = validator(dict(base, **{id_field: pc._derived(prefix, base)}))
    normalized.update({k: deepcopy(value[k]) for k in extras})
    normalized.update(schema_version=schema, **{id_field: value[id_field]})
    return pc._content_bound(normalized, id_field=id_field, prefix=prefix)


def _build(schema, prefix, id_field, validator, fields):
    body = dict(fields, schema_version=schema)
    return validator(dict(body, **{id_field: pc._derived(prefix, body)}))


def validate_anchor(value):
    raw = _bound(value, schema=ANCHOR, id_field='anchor_id', prefix='problem-anchor',
        extras={'gap', 'delivery'}, legacy_schema=pc.PROBLEM_ANCHOR_SCHEMA,
        validator=pc.validate_problem_anchor)
    gap = pc._exact(raw['gap'], {'limitation', 'evidence_ids', 'target_improvement',
                                 'unknown_boundaries'}, 'Research gap')
    for key in ('limitation', 'target_improvement'):
        pc._text(gap[key], 'Research gap ' + key)
    pc._ids(gap['evidence_ids'], 'Research gap Evidence', allow_empty=False)
    pc._texts(gap['unknown_boundaries'], 'Research gap unknowns', allow_empty=True)
    delivery = pc._exact(raw['delivery'], {'kind', 'requirements'}, 'Proposal delivery')
    if delivery['kind'] not in {'research_proposal', 'executable_experiment'}:
        raise ArtifactValidationError('Unknown Proposal delivery boundary.')
    pc._texts(delivery['requirements'], 'Proposal delivery requirements')
    return raw


def build_anchor(**fields):
    return _build(ANCHOR, 'problem-anchor', 'anchor_id', validate_anchor, fields)


def validate_material_uses(value):
    if not isinstance(value, list) or not value:
        raise ArtifactValidationError('A candidate must identify its adopted mechanisms.')
    ids = []
    for row in value:
        pc._exact(row, USE_FIELDS, 'Candidate material use')
        ids.append(pc._identifier(row['use_id'], 'Material use ID'))
        pc._identifier(row['atom_id'], 'Material atom ID')
        pc._ids(row['evidence_ids'], 'Material use Evidence', allow_empty=False)
        for field in USE_FIELDS - {'evidence_ids', 'condition_status', 'verification'}:
            pc._text(row[field], 'Material use ' + field)
        if row['condition_status'] not in STATUSES:
            raise ArtifactValidationError('Unknown condition status.')
        if not isinstance(row['verification'], str):
            raise ArtifactValidationError('Condition verification must be text.')
        if row['condition_status'] != 'supported':
            pc._text(row['verification'], 'Unresolved condition verification')
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError('Candidate repeats a material use ID.')
    return deepcopy(value)


def validate_candidate(value):
    raw = _bound(value, schema=CANDIDATE, id_field='candidate_id', prefix='hypothesis',
        extras={'anchor_sha256', 'material_uses'}, legacy_schema=pc.HYPOTHESIS_CANDIDATE_SCHEMA,
        validator=pc.validate_hypothesis_candidate)
    pc._sha(raw['anchor_sha256'], 'Candidate anchor')
    validate_material_uses(raw['material_uses'])
    if any(not set(row['evidence_ids']) <= set(raw['evidence_ids'])
           for row in raw['material_uses']):
        raise ArtifactValidationError('Adopted evidence is outside the candidate source directory.')
    return raw


def build_candidate(**fields):
    fields.setdefault('derivation', None)
    return _build(CANDIDATE, 'hypothesis', 'candidate_id', validate_candidate, fields)


def validate_set(value):
    raw = _bound(value, schema=SET, id_field='hypothesis_set_id', prefix='hypothesis-set',
        extras={'anchor_sha256', 'revision_round', 'parent_set_sha256'},
        legacy_schema=pc.HYPOTHESIS_SET_SCHEMA, validator=pc.validate_hypothesis_set)
    pc._sha(raw['anchor_sha256'], 'HypothesisSet anchor')
    if len(raw['candidates']) != 2 or any(c['schema_version'] != CANDIDATE or
            c['anchor_sha256'] != raw['anchor_sha256'] for c in raw['candidates']):
        raise ArtifactValidationError('Two candidates must share the same problem and Evidence snapshot.')
    if type(raw['revision_round']) is not int or raw['revision_round'] not in (0, 1):
        raise ArtifactValidationError('Only one targeted candidate revision is allowed.')
    if raw['revision_round'] == 0:
        if raw['parent_set_sha256'] is not None:
            raise ArtifactValidationError('Initial candidates cannot have a revision parent.')
    else:
        pc._sha(raw['parent_set_sha256'], 'Candidate revision source')
    return raw


def build_set(**fields):
    fields.setdefault('revision_round', 0)
    fields.setdefault('parent_set_sha256', None)
    return _build(SET, 'hypothesis-set', 'hypothesis_set_id', validate_set, fields)


def validate_sources(*, anchor, candidates=None, evidence_view):
    """Enforce membership and canonical conditions, never infer scientific support."""
    anchor = validate_anchor(anchor)
    view = pc.validate_proposal_evidence_view(evidence_view)
    if anchor['evidence_view_sha256'] != pc._digest(view):
        raise ArtifactValidationError('Research problem has stale Evidence.')
    rows = {row['evidence_id']: row for row in view['evidence']}
    pc.validate_proposal_evidence_membership(anchor['gap']['evidence_ids'], view,
                                           context='Research gap', allow_empty=False)
    if candidates is None:
        return
    candidates = validate_set(candidates)
    if candidates['anchor_sha256'] != pc._digest(anchor) or candidates['evidence_view_sha256'] != pc._digest(view):
        raise ArtifactValidationError('Candidates have stale problem or Evidence bindings.')
    for candidate in candidates['candidates']:
        pc.validate_proposal_evidence_membership(candidate['evidence_ids'], view,
                                               context='Candidate', allow_empty=False)
        for use in candidate['material_uses']:
            for evidence_id in use['evidence_ids']:
                row = rows.get(evidence_id)
                if row is None or row['target_atom_id'] != use['atom_id']:
                    raise ArtifactValidationError('Material use does not match its reviewed atom relation.')
                atom = row.get('source_context', {}).get('atom', {})
                if atom.get('technical_atom', {}).get('condition') != use['source_condition']:
                    raise ArtifactValidationError('Material use changed or omitted the canonical source condition.')


def validate_comparison(value):
    fields = {'schema_version', 'comparison_id', 'anchor_sha256', 'evidence_view_sha256',
              'hypothesis_set_sha256', 'rubrics_sha256', 'revision_round', 'assessments',
              'outcome', 'selected_candidate_id', 'rationale', 'revision_instructions'}
    fields.add('revision_target_candidate_id')
    raw = pc._exact(value, fields, 'Hypothesis comparison')
    if raw['schema_version'] != COMPARISON or raw['outcome'] not in {'selected', 'revise', 'stop'}:
        raise ArtifactValidationError('Unsupported hypothesis comparison outcome.')
    for field in ('anchor_sha256', 'evidence_view_sha256', 'hypothesis_set_sha256', 'rubrics_sha256'):
        pc._sha(raw[field], 'Comparison ' + field)
    if type(raw['revision_round']) is not int or raw['revision_round'] not in (0, 1):
        raise ArtifactValidationError('Comparison revision bound is invalid.')
    if raw['outcome'] == 'revise' and raw['revision_round'] != 0:
        raise ArtifactValidationError('Candidate revision allowance is exhausted.')
    pc._text(raw['rationale'], 'Comparison rationale')
    pc._texts(raw['revision_instructions'], 'Comparison instructions', allow_empty=True)
    if raw['outcome'] == 'revise' and not raw['revision_instructions']:
        raise ArtifactValidationError('Targeted revision requires concrete instructions.')
    target = raw['revision_target_candidate_id']
    if (raw['outcome'] == 'revise') != (target is not None):
        raise ArtifactValidationError('Only a targeted revision may specify its candidate.')
    selected = raw['selected_candidate_id']
    if (raw['outcome'] == 'selected') != (selected is not None):
        raise ArtifactValidationError('Comparison outcome and selected candidate disagree.')
    if not isinstance(raw['assessments'], list) or len(raw['assessments']) != 2:
        raise ArtifactValidationError('Comparison must assess both candidates.')
    ids = []
    for assessment in raw['assessments']:
        pc._exact(assessment, {'candidate_id', 'candidate_sha256', 'checks', 'criteria'}, 'Candidate assessment')
        ids.append(pc._identifier(assessment['candidate_id'], 'Assessed candidate'))
        pc._sha(assessment['candidate_sha256'], 'Assessed candidate hash')
        checks = assessment['checks']
        if not isinstance(checks, list) or not checks:
            raise ArtifactValidationError('Comparison omitted adopted mechanism checks.')
        use_ids = []
        for check in checks:
            pc._exact(check, CHECK_FIELDS, 'Independent condition check')
            use_ids.append(pc._identifier(check['use_id'], 'Checked use ID'))
            if check['status'] not in STATUSES or check['resolution'] not in RESOLUTIONS:
                raise ArtifactValidationError('Invalid independent condition decision.')
            basis = check['resolution_basis']
            if check['resolution'] == 'none':
                if basis is not None:
                    raise ArtifactValidationError('Unresolved checks cannot claim a completed change.')
            else:
                pc._exact(basis, {'field', 'quote'}, 'Resolution location')
                if basis['field'] not in {'target_context', 'adaptation', 'claim'}:
                    raise ArtifactValidationError('Resolution must point to the adopted mechanism.')
                pc._text(basis['quote'], 'Resolution quote')
            pc._ids(check['evidence_ids'], 'Condition check Evidence', allow_empty=False)
            pc._text(check['justification'], 'Condition check justification')
            if not isinstance(check['verification'], str):
                raise ArtifactValidationError('Condition check verification must be text.')
            if check['status'] != 'supported':
                pc._text(check['verification'], 'Unresolved condition verification')
            if selected == assessment['candidate_id'] and check['status'] == 'contradicted' and check['resolution'] == 'none':
                raise ArtifactValidationError('An unresolved contradicted mechanism cannot be selected.')
        if len(use_ids) != len(set(use_ids)):
            raise ArtifactValidationError('Independent checks repeat a use.')
        criteria = assessment['criteria']
        if not isinstance(criteria, list):
            raise ArtifactValidationError('Comparison criteria must be a list.')
        for criterion in criteria:
            pc._exact(criterion, {'criterion_id', 'rationale'}, 'Common criterion')
            pc._text(criterion['rationale'], 'Criterion rationale')
        if sorted(c['criterion_id'] for c in criteria) != sorted(CRITERIA):
            raise ArtifactValidationError('Both candidates require the same frozen Rubrics criteria.')
    if len(set(ids)) != 2 or (selected is not None and selected not in ids):
        raise ArtifactValidationError('Comparison selected an unknown or repeated candidate.')
    if target is not None and target not in ids:
        raise ArtifactValidationError('Comparison revision target is unknown.')
    return pc._content_bound(deepcopy(raw), id_field='comparison_id', prefix='hypothesis-comparison')


def build_comparison(**fields):
    return _build(COMPARISON, 'hypothesis-comparison', 'comparison_id', validate_comparison, fields)


def bind_comparison(comparison, *, candidates, anchor, evidence_view, rubrics):
    comparison = validate_comparison(comparison)
    validate_sources(anchor=anchor, candidates=candidates, evidence_view=evidence_view)
    expected = dict(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(evidence_view),
        hypothesis_set_sha256=pc._digest(candidates), rubrics_sha256=pc._digest(rubrics),
        revision_round=candidates['revision_round'])
    if any(comparison[k] != value for k, value in expected.items()) or candidates['selected_candidate_id'] is not None:
        raise ArtifactValidationError('Comparison does not bind the current unselected candidates and rules.')
    by_id = {c['candidate_id']: c for c in candidates['candidates']}
    if set(a['candidate_id'] for a in comparison['assessments']) != set(by_id):
        raise ArtifactValidationError('Comparison omitted or replaced a candidate.')
    for assessment in comparison['assessments']:
        candidate = by_id[assessment['candidate_id']]
        if assessment['candidate_sha256'] != pc._digest(candidate):
            raise ArtifactValidationError('Comparison assessed a changed candidate.')
        uses = {u['use_id']: u for u in candidate['material_uses']}
        if set(c['use_id'] for c in assessment['checks']) != set(uses):
            raise ArtifactValidationError('Comparison omitted a material-use condition.')
        for check in assessment['checks']:
            use = uses[check['use_id']]
            pc.validate_proposal_evidence_membership(check['evidence_ids'], evidence_view,
                context='Independent condition check', allow_empty=False)
            # A check may cite additional boundary/contradiction rows, but cannot
            # drop the adopted mechanism's original reviewed sources.
            if not set(use['evidence_ids']) <= set(check['evidence_ids']):
                raise ArtifactValidationError('Independent check dropped adopted Evidence.')
            basis = check['resolution_basis']
            if basis is not None and basis['quote'] != use[basis['field']]:
                raise ArtifactValidationError('Resolution is not present in the assessed candidate.')
    return comparison


def bind_revision(candidates, *, previous, comparison):
    """A revision is bounded by lineage and cannot silently replace its rival."""
    candidates, previous = validate_set(candidates), validate_set(previous)
    comparison = validate_comparison(comparison)
    if (comparison['outcome'] != 'revise' or comparison['hypothesis_set_sha256'] != pc._digest(previous)
            or previous['revision_round'] != 0 or candidates['revision_round'] != 1
            or candidates['parent_set_sha256'] != pc._digest(previous)):
        raise ArtifactValidationError('Candidate revision does not follow its single authorized comparison.')
    for key in ('anchor_sha256', 'evidence_view_sha256'):
        if candidates[key] != previous[key]:
            raise ArtifactValidationError('Targeted revision changed the common material snapshot.')
    target = comparison['revision_target_candidate_id']
    untouched = next(c for c in previous['candidates'] if c['candidate_id'] != target)
    if untouched not in candidates['candidates']:
        raise ArtifactValidationError('Targeted revision changed the unselected rival.')
    revised = next(c for c in candidates['candidates'] if c != untouched)
    if revised['parent_candidate_id'] != target or revised['status'] != 'revised':
        raise ArtifactValidationError('Revised candidate omitted its actual source lineage.')
    return candidates
