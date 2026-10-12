"""Versioned condition-aware proposal contracts; no scientific truth oracle."""
from copy import deepcopy

from edara.errors import ArtifactValidationError
from . import proposal_contracts as pc

ANCHOR = 'edara.problem-anchor/v2'
CANDIDATE = 'edara.hypothesis-candidate/v2'
SET = 'edara.hypothesis-set/v2'
COMPARISON = 'edara.hypothesis-comparison/v1'
CANDIDATE_V3 = 'edara.hypothesis-candidate/v3'
SET_V3 = 'edara.hypothesis-set/v3'
COMPARISON_V2 = 'edara.hypothesis-comparison/v2'
STATUSES = {'supported', 'unknown', 'contradicted'}
RESOLUTIONS = {'none', 'scope_restricted', 'mechanism_revised', 'boundary_study'}
CRITERIA = ('prb-01', 'prb-02', 'att-01', 'att-02', 'dat-01', 'res-01')
USE_FIELDS = {'use_id', 'atom_id', 'evidence_ids', 'purpose', 'source_condition',
              'target_context', 'adaptation', 'claim', 'condition_status',
              'justification', 'verification'}
CHECK_FIELDS = {'use_id', 'status', 'evidence_ids', 'justification',
                'verification', 'resolution', 'resolution_basis'}
INTERACTION_FIELDS = {'from_use_id', 'to_use_id', 'affected_condition', 'effect',
                      'justification', 'evidence_ids'}
INTERACTION_CHECK_FIELDS = (CHECK_FIELDS - {'use_id'}) | {
    'from_use_id', 'to_use_id', 'affected_condition'}
MECHANISM_FIELDS = {'target_context', 'adaptation', 'claim'}


def ordered_pairs(uses):
    """Directed influence on the target use's premise; not an undirected graph."""
    return {(a['use_id'], b['use_id']) for a in uses for b in uses if a['use_id'] != b['use_id']}


def _pair(row):
    return row['from_use_id'], row['to_use_id']


def validate_interactions(value, uses):
    if not isinstance(value, list):
        raise ArtifactValidationError('Candidate interactions must be a list.')
    by_id = {u['use_id']: u for u in uses}
    pairs = []
    for row in value:
        pc._exact(row, INTERACTION_FIELDS, 'Candidate interaction')
        pair = _pair(row)
        if pair not in ordered_pairs(uses):
            raise ArtifactValidationError('Interaction endpoints must be distinct adopted uses.')
        pairs.append(pair)
        if row['affected_condition'] != by_id[pair[1]]['source_condition']:
            raise ArtifactValidationError('Interaction changed the target canonical source condition.')
        for key in ('effect', 'justification'):
            pc._text(row[key], 'Interaction ' + key)
        pc._ids(row['evidence_ids'], 'Interaction Evidence', allow_empty=False)
        if not set(by_id[pair[0]]['evidence_ids'] + by_id[pair[1]]['evidence_ids']) <= set(row['evidence_ids']):
            raise ArtifactValidationError('Interaction dropped endpoint Evidence.')
    if len(pairs) != len(set(pairs)):
        raise ArtifactValidationError('Candidate repeats an interaction.')
    return deepcopy(value)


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
    schema = value.get('schema_version') if isinstance(value, dict) else None
    if schema not in {CANDIDATE, CANDIDATE_V3}:
        raise ArtifactValidationError('Unsupported condition-aware candidate schema.')
    raw = _bound(value, schema=schema, id_field='candidate_id', prefix='hypothesis',
        extras={'anchor_sha256', 'material_uses'} | ({'interactions'} if schema == CANDIDATE_V3 else set()), legacy_schema=pc.HYPOTHESIS_CANDIDATE_SCHEMA,
        validator=pc.validate_hypothesis_candidate)
    pc._sha(raw['anchor_sha256'], 'Candidate anchor')
    validate_material_uses(raw['material_uses'])
    if any(not set(row['evidence_ids']) <= set(raw['evidence_ids'])
           for row in raw['material_uses']):
        raise ArtifactValidationError('Adopted evidence is outside the candidate source directory.')
    if schema == CANDIDATE_V3:
        validate_interactions(raw['interactions'], raw['material_uses'])
        if any(not set(row['evidence_ids']) <= set(raw['evidence_ids']) for row in raw['interactions']):
            raise ArtifactValidationError('Interaction Evidence is outside the candidate source directory.')
    return raw


def build_candidate(*, schema_version=CANDIDATE, **fields):
    fields.setdefault('derivation', None)
    return _build(schema_version, 'hypothesis', 'candidate_id', validate_candidate, fields)


def validate_set(value):
    schema = value.get('schema_version') if isinstance(value, dict) else None
    if schema not in {SET, SET_V3}:
        raise ArtifactValidationError('Unsupported condition-aware candidate set schema.')
    raw = _bound(value, schema=schema, id_field='hypothesis_set_id', prefix='hypothesis-set',
        extras={'anchor_sha256', 'revision_round', 'parent_set_sha256'},
        legacy_schema=pc.HYPOTHESIS_SET_SCHEMA, validator=pc.validate_hypothesis_set)
    pc._sha(raw['anchor_sha256'], 'HypothesisSet anchor')
    candidate_schema = CANDIDATE_V3 if schema == SET_V3 else CANDIDATE
    if len(raw['candidates']) != 2 or any(c['schema_version'] != candidate_schema or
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


def build_set(*, schema_version=SET, **fields):
    fields.setdefault('revision_round', 0)
    fields.setdefault('parent_set_sha256', None)
    return _build(schema_version, 'hypothesis-set', 'hypothesis_set_id', validate_set, fields)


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
    if isinstance(value, dict) and value.get('schema_version') == COMPARISON_V2:
        fields.add('previous_comparison_sha256')
    raw = pc._exact(value, fields, 'Hypothesis comparison')
    if raw['schema_version'] not in {COMPARISON, COMPARISON_V2} or raw['outcome'] not in {'selected', 'revise', 'stop'}:
        raise ArtifactValidationError('Unsupported hypothesis comparison outcome.')
    for field in ('anchor_sha256', 'evidence_view_sha256', 'hypothesis_set_sha256', 'rubrics_sha256'):
        pc._sha(raw[field], 'Comparison ' + field)
    if type(raw['revision_round']) is not int or raw['revision_round'] not in (0, 1):
        raise ArtifactValidationError('Comparison revision bound is invalid.')
    if raw['outcome'] == 'revise' and raw['revision_round'] != 0:
        raise ArtifactValidationError('Candidate revision allowance is exhausted.')
    if raw['schema_version'] == COMPARISON_V2:
        if raw['revision_round'] == 0:
            if raw['previous_comparison_sha256'] is not None:
                raise ArtifactValidationError('Initial comparison cannot invent a revision parent.')
        else:
            pc._sha(raw['previous_comparison_sha256'], 'Previous comparison')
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
    composition = raw['schema_version'] == COMPARISON_V2
    for assessment in raw['assessments']:
        validate_assessment(assessment, composition=composition, selected=isinstance(assessment, dict) and selected == assessment.get('candidate_id'))
        ids.append(assessment['candidate_id'])
    if len(set(ids)) != 2 or (selected is not None and selected not in ids):
        raise ArtifactValidationError('Comparison selected an unknown or repeated candidate.')
    if target is not None and target not in ids:
        raise ArtifactValidationError('Comparison revision target is unknown.')
    return pc._content_bound(deepcopy(raw), id_field='comparison_id', prefix='hypothesis-comparison')


def validate_assessment(assessment, *, composition=False, selected=False):
    pc._exact(assessment, {'candidate_id', 'candidate_sha256', 'checks', 'criteria'} |
              ({'interaction_checks'} if composition else set()), 'Candidate assessment')
    pc._identifier(assessment['candidate_id'], 'Assessed candidate')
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
            pc._exact(basis, {'field', 'quote'} | ({'use_id'} if composition else set()), 'Resolution location')
            if composition:
                pc._identifier(basis['use_id'], 'Resolution use ID')
            if basis['field'] not in {'target_context', 'adaptation', 'claim'}:
                raise ArtifactValidationError('Resolution must point to the adopted mechanism.')
            pc._text(basis['quote'], 'Resolution quote')
        pc._ids(check['evidence_ids'], 'Condition check Evidence', allow_empty=False)
        pc._text(check['justification'], 'Condition check justification')
        if not isinstance(check['verification'], str):
            raise ArtifactValidationError('Condition check verification must be text.')
        if check['status'] != 'supported':
            pc._text(check['verification'], 'Unresolved condition verification')
        if selected and check['status'] == 'contradicted' and check['resolution'] == 'none':
            raise ArtifactValidationError('An unresolved contradicted mechanism cannot be selected.')
    if len(use_ids) != len(set(use_ids)):
        raise ArtifactValidationError('Independent checks repeat a use.')
    if composition:
        validate_interaction_checks(assessment['interaction_checks'], selected=selected)
    criteria = assessment['criteria']
    if not isinstance(criteria, list):
        raise ArtifactValidationError('Comparison criteria must be a list.')
    for criterion in criteria:
        pc._exact(criterion, {'criterion_id', 'rationale'}, 'Common criterion')
        pc._text(criterion['rationale'], 'Criterion rationale')
    if sorted(c['criterion_id'] for c in criteria) != sorted(CRITERIA):
        raise ArtifactValidationError('Both candidates require the same frozen Rubrics criteria.')
    return deepcopy(assessment)


def build_comparison(*, schema_version=COMPARISON, **fields):
    if schema_version == COMPARISON_V2:
        fields.setdefault('previous_comparison_sha256', None)
    return _build(schema_version, 'hypothesis-comparison', 'comparison_id', validate_comparison, fields)


def validate_interaction_checks(value, *, selected=False):
    """Pure row validation. Coverage, sources and actual changes are bound separately."""
    if not isinstance(value, list):
        raise ArtifactValidationError('Independent interaction checks must be a list.')
    pairs = []
    for row in value:
        pc._exact(row, INTERACTION_CHECK_FIELDS, 'Independent interaction check')
        pair = _pair(row)
        for endpoint in pair:
            pc._identifier(endpoint, 'Checked interaction endpoint')
        if pair[0] == pair[1]:
            raise ArtifactValidationError('An interaction must check distinct uses.')
        pairs.append(pair)
        if row['status'] not in STATUSES | {'no_interaction'} or row['resolution'] not in RESOLUTIONS:
            raise ArtifactValidationError('Invalid independent interaction decision.')
        if row['status'] == 'no_interaction':
            if row['affected_condition'] is not None or row['resolution'] != 'none':
                raise ArtifactValidationError('No-interaction checks cannot claim an affected premise or resolution.')
        else:
            pc._text(row['affected_condition'], 'Affected condition')
        pc._ids(row['evidence_ids'], 'Interaction check Evidence', allow_empty=False)
        pc._text(row['justification'], 'Interaction check justification')
        if not isinstance(row['verification'], str):
            raise ArtifactValidationError('Interaction verification must be text.')
        if row['status'] in {'unknown', 'contradicted'}:
            pc._text(row['verification'], 'Unresolved interaction verification')
        basis = row['resolution_basis']
        if row['resolution'] == 'none':
            if basis is not None:
                raise ArtifactValidationError('Unresolved checks cannot claim a completed change.')
        else:
            pc._exact(basis, {'use_id', 'field', 'quote'}, 'Interaction resolution location')
            if basis['use_id'] not in pair or basis['field'] not in MECHANISM_FIELDS:
                raise ArtifactValidationError('Interaction resolution must point to an actual endpoint.')
            pc._text(basis['quote'], 'Interaction resolution quote')
        if selected and row['status'] == 'contradicted' and row['resolution'] == 'none':
            raise ArtifactValidationError('An unresolved contradicted interaction cannot be selected.')
    if len(pairs) != len(set(pairs)):
        raise ArtifactValidationError('Independent checks repeat an ordered interaction.')
    return deepcopy(value)


def condition_source_diagnostics(check, *, use, evidence_view):
    """Shared source checks, with independent errors retained for diagnostics."""
    errors = []
    try:
        pc.validate_proposal_evidence_membership(check['evidence_ids'], evidence_view,
            context='Independent condition check', allow_empty=False)
    except ArtifactValidationError as error:
        errors.append(dict(path='/evidence_ids', code='source_membership', message=str(error)))
    if not set(use['evidence_ids']) <= set(check['evidence_ids']):
        errors.append(dict(path='/evidence_ids', code='source_omission',
                           message='Independent check dropped adopted Evidence.'))
    basis = check.get('resolution_basis')
    if isinstance(basis, dict) and 'use_id' in basis and basis['use_id'] != use['use_id']:
        errors.append(dict(path='/resolution_basis/use_id', code='resolution_use',
                           message='Single-use resolution must point to that adopted use.'))
    if isinstance(basis, dict) and isinstance(basis.get('field'), str) and basis['field'] in {'target_context', 'adaptation', 'claim'}:
        if basis.get('quote') != use[basis['field']]:
            errors.append(dict(path='/resolution_basis/quote', code='resolution_source',
                               message='Resolution is not present in the assessed candidate.'))
    return errors


def bind_comparison(comparison, *, candidates, anchor, evidence_view, rubrics,
                    previous_candidates=None, previous_comparison=None):
    comparison = validate_comparison(comparison)
    validate_sources(anchor=anchor, candidates=candidates, evidence_view=evidence_view)
    expected = dict(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(evidence_view),
        hypothesis_set_sha256=pc._digest(candidates), rubrics_sha256=pc._digest(rubrics),
        revision_round=candidates['revision_round'])
    if any(comparison[k] != value for k, value in expected.items()) or candidates['selected_candidate_id'] is not None:
        raise ArtifactValidationError('Comparison does not bind the current unselected candidates and rules.')
    by_id = {c['candidate_id']: c for c in candidates['candidates']}
    composition = comparison['schema_version'] == COMPARISON_V2
    if composition != (candidates['schema_version'] == SET_V3):
        raise ArtifactValidationError('Comparison and candidate set versions disagree.')
    if composition and candidates['revision_round'] == 1:
        previous_candidates = validate_set(previous_candidates)
        if (previous_candidates['schema_version'] != SET_V3 or previous_candidates['revision_round'] != 0
                or pc._digest(previous_candidates) != candidates['parent_set_sha256']):
            raise ArtifactValidationError('Recomparison requires its actual parent candidate set.')
        previous_comparison = bind_comparison(previous_comparison, candidates=previous_candidates,
            anchor=anchor, evidence_view=evidence_view, rubrics=rubrics)
        if pc._digest(previous_comparison) != comparison['previous_comparison_sha256']:
            raise ArtifactValidationError('Recomparison changed its triggering comparison.')
        bind_revision(candidates, previous=previous_candidates, comparison=previous_comparison)
    if set(a['candidate_id'] for a in comparison['assessments']) != set(by_id):
        raise ArtifactValidationError('Comparison omitted or replaced a candidate.')
    for assessment in comparison['assessments']:
        candidate = by_id[assessment['candidate_id']]
        bind_assessment(assessment, candidate=candidate, evidence_view=evidence_view)
        if composition:
            if candidates['revision_round'] == 1:
                unchanged = candidate in previous_candidates['candidates']
                parents = ([candidate] if unchanged else
                    [c for c in previous_candidates['candidates'] if c['candidate_id'] == candidate['parent_candidate_id']])
                if len(parents) != 1:
                    raise ArtifactValidationError('Recomparison lost the revised candidate parent.')
                if not unchanged:
                    _substantive_revision(candidate, parents[0])
                prior_assessment = next(a for a in previous_comparison['assessments']
                    if a['candidate_id'] == parents[0]['candidate_id'])
                _bind_revised_resolutions(assessment, candidate, parents[0], prior_assessment)
    return comparison


def bind_assessment(assessment, *, candidate, evidence_view):
    composition = candidate['schema_version'] == CANDIDATE_V3
    validate_assessment(assessment, composition=composition)
    if assessment['candidate_sha256'] != pc._digest(candidate):
        raise ArtifactValidationError('Comparison assessed a changed candidate.')
    uses = {u['use_id']: u for u in candidate['material_uses']}
    if set(c['use_id'] for c in assessment['checks']) != set(uses):
        raise ArtifactValidationError('Comparison omitted a material-use condition.')
    for check in assessment['checks']:
        use = uses[check['use_id']]
        source_errors = condition_source_diagnostics(check, use=use, evidence_view=evidence_view)
        if source_errors:
            raise ArtifactValidationError(source_errors[0]['message'])
    if composition:
        bind_interaction_checks(assessment['interaction_checks'], candidate=candidate, evidence_view=evidence_view)
    return assessment


def bind_interaction_checks(checks, *, candidate, evidence_view):
    """Require both directions, including interactions the author failed to list."""
    validate_interaction_checks(checks)
    uses = {u['use_id']: u for u in candidate['material_uses']}
    if {_pair(row) for row in checks} != ordered_pairs(candidate['material_uses']):
        raise ArtifactValidationError('Independent checks must cover every ordered use pair exactly once.')
    for row in checks:
        source, target = (uses[key] for key in _pair(row))
        if row['status'] != 'no_interaction' and row['affected_condition'] != target['source_condition']:
            raise ArtifactValidationError('Independent interaction changed the canonical target condition.')
        pc.validate_proposal_evidence_membership(row['evidence_ids'], evidence_view,
            context='Independent interaction check', allow_empty=False)
        if not set(source['evidence_ids'] + target['evidence_ids']) <= set(row['evidence_ids']):
            raise ArtifactValidationError('Independent interaction dropped endpoint Evidence.')
        basis = row['resolution_basis']
        if basis is not None and basis['quote'] != uses[basis['use_id']][basis['field']]:
            raise ArtifactValidationError('Interaction resolution is not present in the assessed candidate.')
    return checks


def corresponding_uses(candidate, previous):
    """Stable IDs first; a renamed use can inherit only an unambiguous same-atom source."""
    old = {u['use_id']: u for u in previous['material_uses']}
    mapping = {}
    for use in candidate['material_uses']:
        exact = old.get(use['use_id'])
        if exact is not None and exact['atom_id'] == use['atom_id']:
            mapping[use['use_id']] = exact
            continue
        same_atom = [u for u in old.values() if u['atom_id'] == use['atom_id']]
        if len(same_atom) > 1:
            raise ArtifactValidationError('Ambiguous renamed material use requires its stable use ID.')
        mapping[use['use_id']] = same_atom[0] if same_atom else None
    matched = [u['use_id'] for u in mapping.values() if u is not None]
    if len(matched) != len(set(matched)):
        raise ArtifactValidationError('Revision cannot duplicate a parent use under new IDs.')
    return mapping


def _changed(left, right):
    return ' '.join(left.split()) != ' '.join(right.split())


def _substantive_revision(candidate, previous):
    mapping = corresponding_uses(candidate, previous)
    changed = _changed(candidate['mechanism'], previous['mechanism']) or any(
        mapping[u['use_id']] is not None and any(_changed(u[field], mapping[u['use_id']][field])
        for field in MECHANISM_FIELDS) for u in candidate['material_uses'])
    if not changed:
        raise ArtifactValidationError('Targeted revision must change mechanism, scope, adaptation or claim; labels and receipts do not suffice.')
    return mapping


def _bind_revised_resolutions(assessment, candidate, previous, prior_assessment):
    mapping = corresponding_uses(candidate, previous)
    uses = {u['use_id']: u for u in candidate['material_uses']}
    prior_conflicts = {('single', row['use_id']) for row in prior_assessment['checks']
                      if row['status'] == 'contradicted' and row['resolution'] == 'none'}
    prior_conflicts.update({('pair', *_pair(row)) for row in prior_assessment['interaction_checks']
                           if row['status'] == 'contradicted' and row['resolution'] == 'none'})
    for row in assessment['checks'] + assessment['interaction_checks']:
        basis = row['resolution_basis']
        endpoints = [row['use_id']] if 'use_id' in row else list(_pair(row))
        # Existing valid resolutions need no new change. Only a claimed repair of
        # a previously unresolved conflict must point to this revision's change.
        if all(mapping[key] is not None for key in endpoints):
            key = ('single', mapping[endpoints[0]]['use_id']) if 'use_id' in row else (
                'pair', *(mapping[key]['use_id'] for key in endpoints))
            if key not in prior_conflicts:
                continue
            if row['status'] == 'contradicted' and row['resolution'] == 'none':
                continue
            if basis is None:
                raise ArtifactValidationError('A previous unresolved conflict cannot disappear by changing its status label or no_interaction; '
                    'preserve the conflict and cite an actual endpoint change as its resolution.')
            old = mapping[basis['use_id']]
            if not _changed(uses[basis['use_id']][basis['field']], old[basis['field']]):
                raise ArtifactValidationError('Revision resolution must quote a changed corresponding endpoint field.')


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
    if candidates['schema_version'] == SET_V3:
        if previous['schema_version'] != SET_V3 or comparison['schema_version'] != COMPARISON_V2:
            raise ArtifactValidationError('Targeted revision cannot change its contract version.')
        old = next(c for c in previous['candidates'] if c['candidate_id'] == target)
        _substantive_revision(revised, old)
    return candidates


def comparison_package_id(*, anchor, evidence_view, candidates, rubrics):
    """One scientific input snapshot; never a new retry allowance."""
    return pc._digest(dict(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(evidence_view),
        hypothesis_set_sha256=pc._digest(candidates), rubrics_sha256=pc._digest(rubrics),
        revision_round=candidates['revision_round']))


def validate_assessment_artifact(value):
    from .proposal_response_protocol import ASSESSMENT, validate_response_task
    from .store_v2 import ObjectRef
    raw = pc._exact(value, {'schema_version', 'response_task', 'bindings', 'assessment',
        'call_id', 'request_ref', 'response_ref'}, 'Saved candidate assessment')
    if raw['schema_version'] != ASSESSMENT:
        raise ArtifactValidationError('Unsupported saved assessment.')
    task = validate_response_task(raw['response_task'])
    if task['task_id'] not in {'h1', 'h2'}:
        raise ArtifactValidationError('Saved candidate assessment requires its fixed candidate task.')
    bindings = pc._exact(raw['bindings'], {'anchor_sha256', 'evidence_view_sha256', 'hypothesis_set_sha256',
        'rubrics_sha256', 'comparison_schema'}, 'Assessment bindings')
    for key in ('anchor_sha256', 'evidence_view_sha256', 'hypothesis_set_sha256', 'rubrics_sha256'):
        pc._sha(bindings[key], key)
    if bindings['comparison_schema'] not in {COMPARISON, COMPARISON_V2}:
        raise ArtifactValidationError('Saved assessment has an unknown comparison version.')
    validate_assessment(raw['assessment'], composition=bindings['comparison_schema'] == COMPARISON_V2)
    if (raw['assessment']['candidate_sha256'] != task['candidate_sha256'] or
            bindings['hypothesis_set_sha256'] != task['hypothesis_set_sha256']):
        raise ArtifactValidationError('Saved assessment changed its assigned candidate or common set.')
    pc._text(raw['call_id'], 'Assessment actual call ID')
    for key in ('request_ref', 'response_ref'):
        ObjectRef.parse(raw[key])
    return deepcopy(raw)


def joint_response(value, records):
    """Apply only explicitly authored whole-row changes; retain both originals."""
    fields = {'outcome', 'selected_candidate_id', 'rationale', 'revision_instructions',
              'revision_target_candidate_id', 'assessment_replacements'}
    pc._exact(value, fields, 'Joint comparison response')
    if not isinstance(records, list) or len(records) != 2:
        raise ArtifactValidationError('Joint comparison requires two complete assessments.')
    for record in records:
        validate_assessment_artifact(record)
    assessments = [deepcopy(record['assessment']) for record in records]
    by_id = {row['candidate_id']: index for index, row in enumerate(assessments)}
    if len(by_id) != 2:
        raise ArtifactValidationError('Joint comparison repeats a candidate assessment.')
    replacements = value['assessment_replacements']
    if not isinstance(replacements, list):
        raise ArtifactValidationError('Joint replacements must be an explicit list, including empty.')
    seen = set()
    for replacement in replacements:
        pc._exact(replacement, {'candidate_id', 'assessment', 'rationale'}, 'Joint assessment replacement')
        key = replacement['candidate_id']
        if not isinstance(key, str) or key not in by_id or key in seen:
            raise ArtifactValidationError('Joint replacement has an external or duplicate candidate.')
        pc._text(replacement['rationale'], 'Source-grounded replacement rationale')
        assessment = replacement['assessment']
        validate_assessment(assessment, composition=records[by_id[key]]['bindings']['comparison_schema'] == COMPARISON_V2)
        if assessment['candidate_id'] != key:
            raise ArtifactValidationError('Replacement ID differs from the complete assessment row.')
        seen.add(key)
        assessments[by_id[key]] = deepcopy(assessment)
    return dict({key: deepcopy(content) for key, content in value.items() if key != 'assessment_replacements'},
                assessments=assessments)
