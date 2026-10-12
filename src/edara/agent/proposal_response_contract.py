"""Complete Proposal response rules and deterministic multi-error diagnostics.

The shared rule dialect describes representation. Source gates and independent
scientific review remain authoritative; a valid shape never proves a claim.
"""
from copy import deepcopy

from edara.errors import ArtifactValidationError
from . import proposal_contracts as pc, proposal_conditions as conditions
from .proposal_response_protocol import VERSION, DIAGNOSTIC, STAGES
from .response_structure import _text, _array, _object, _nullable, _check
from .store_v2 import StateStoreError


def _identifier():
    return dict(type='string', pattern=pc._IDENTIFIER.pattern)


def _texts(empty=False):
    return _array(_text(pc.TEXT_ITEM_LIMIT), 0 if empty else 1,
                  pc.TEXT_LIST_LIMIT, unique=True)


def _ids(empty=False, choices=None):
    item = _identifier()
    if choices is not None:
        item['enum'] = sorted(choices)
    return _array(item, 0 if empty else 1, 64, unique=True)


def _string():
    # Rubrics' resources.string permits surrounding whitespace but not blanks.
    return dict(type='string', nonblank=True)


def _alignment():
    from . import proposal_rubrics as rubrics
    return _array(_object(dict(
        criterion_id=dict(type='string', enum=sorted(rubrics.CRITERIA)),
        paths=_array(dict(type='string', pattern=r'(?:|/.*)'), 0),
        evidence_ids=_array(dict(type='string', minLength=1), 0, unique=True),
        explanation=_string(),
        pending=_array(_object(dict(responsible_stage=dict(type='string',
            enum=sorted(rubrics.STAGES | {'preparation', 'analysis'})), resolution=_string())), 0),
        claims=_array(_object(dict(path=dict(type='string', pattern=r'(?:|/.*)'),
            conditions=_string(), extrapolation=_string())), 0))),
        len(rubrics.CRITERIA), len(rubrics.CRITERIA), identity='criterion_id')


def _comparison(inputs):
    composition = inputs.get('candidates', {}).get('schema_version') == conditions.SET_V3
    basis = _object(dict(field=dict(type='string', enum=['target_context', 'adaptation', 'claim']),
                         quote=_text(pc.TEXT_LIMIT), **({'use_id': _identifier()} if composition else {})))
    check = _object(dict(use_id=_identifier(), status=dict(type='string', enum=sorted(conditions.STATUSES)),
        evidence_ids=_ids(), justification=_text(pc.TEXT_LIMIT), verification=dict(type='string'),
        resolution=dict(type='string', enum=sorted(conditions.RESOLUTIONS)), resolution_basis=_nullable(basis)))
    assessment = _object(dict(candidate_id=_identifier(), candidate_sha256=dict(type='string', pattern=pc._SHA256.pattern),
        checks=_array(check, identity='use_id'),
        criteria=_array(_object(dict(criterion_id=dict(type='string', enum=list(conditions.CRITERIA)),
            rationale=_text(pc.TEXT_LIMIT))), len(conditions.CRITERIA), len(conditions.CRITERIA), identity='criterion_id')))
    if composition:
        interaction = deepcopy(check['properties'])
        interaction.pop('use_id')
        interaction.update(from_use_id=_identifier(), to_use_id=_identifier(),
            affected_condition=_nullable(_text(pc.TEXT_LIMIT)),
            status=dict(type='string', enum=sorted(conditions.STATUSES | {'no_interaction'})))
        assessment['properties']['interaction_checks'] = _array(_object(interaction), 0)
        assessment['required'].append('interaction_checks')
    result = _object(dict(assessments=_array(assessment, 2, 2, identity='candidate_id'),
        outcome=dict(type='string', enum=['selected', 'revise', 'stop']),
        selected_candidate_id=_nullable(_identifier()), rationale=_text(pc.TEXT_LIMIT),
        revision_instructions=_texts(True), revision_target_candidate_id=_nullable(_identifier())))
    return result


def _method(method_schema):
    from .proposal_skills import _METHOD_MODEL_FIELDS
    limit = pc.TEXT_LIMIT if method_schema == pc.METHOD_DESIGN_SCHEMA else pc.METHOD_DOCUMENT_LIMIT
    properties = {name: _text(pc.METHOD_DOCUMENT_LIMIT if name == 'formalism' else limit)
                  for name in _METHOD_MODEL_FIELDS}
    for name in ('inputs', 'outputs', 'excluded_complexity'):
        properties[name] = _texts(name == 'excluded_complexity')
    if method_schema == pc.METHOD_PREPARATION_SCHEMA:
        from .preparation import requirement_contract
        properties['preparation_requirements'] = dict(type='array', items=dict(type='object'), minItems=0,
                                                       declaration_contract=requirement_contract())
    return _object(properties)


def _plan(inputs):
    from . import proposal_delivery as delivery
    properties = {name: _text(pc.TEXT_LIMIT) for name in delivery.TEXT_FIELDS}
    properties.update({name: _texts(name in {'unknowns', 'ablations'}) for name in delivery.LIST_FIELDS})
    test = {name: _text(pc.TEXT_LIMIT) for name in ('test', 'supports', 'falsifies', 'inconclusive')}
    properties['condition_tests'] = _array(_object(dict(use_id=_identifier(), **test)), identity='use_id')
    if inputs.get('candidate', {}).get('schema_version') == conditions.CANDIDATE_V3:
        properties['interaction_tests'] = _array(_object(dict(from_use_id=_identifier(),
            to_use_id=_identifier(), **test)), 0)
    return _object(properties)


def _review(coverage_manifest):
    properties = dict(issues=_array(_object(dict(rule_id=dict(type='string', enum=sorted(pc.PROPOSAL_REVIEW_RULES)),
        evidence_ids=_ids(True), message=_text(pc.TEXT_LIMIT))), 0))
    if coverage_manifest is not None:
        ids = [row['item_id'] for row in coverage_manifest]
        item = dict(type='string', enum=ids)
        properties['coverage'] = _object(dict(checked_ids=_array(item, len(ids), len(ids), unique=True),
                                             unresolved_ids=_array(item, 0, unique=True)))
    return _object(properties)


def describe_response(operation, *, inputs, rubrics=None, coverage_manifest=None, method_schema=None,
                      response_task=None, assessment_records=None):
    """Return exactly the rule description used for prompts and local checking."""
    if operation not in STAGES:
        raise ValueError('Unsupported Proposal response operation: ' + str(operation))
    if not isinstance(inputs, dict):
        raise ValueError('Proposal response inputs must be a mapping.')
    method_schema = method_schema or pc.METHOD_DESIGN_SCHEMA
    if method_schema not in {pc.METHOD_DESIGN_SCHEMA, pc.METHOD_DOCUMENT_SCHEMA, pc.METHOD_PREPARATION_SCHEMA}:
        raise ValueError('Unsupported Method response schema.')
    schema = (_comparison(inputs) if operation == 'compare_hypotheses' else
              _method(method_schema) if operation == 'design_method' else
              _plan(inputs) if operation == 'design_research_plan' else _review(coverage_manifest))
    if response_task is not None:
        from .proposal_response_protocol import validate_response_task
        validate_response_task(response_task)
        if operation != 'compare_hypotheses':
            raise ValueError('Only comparison has fixed response tasks.')
        task_id = response_task['task_id']
        if task_id in {'h1', 'h2'}:
            item = schema['properties']['assessments']['items']
            schema = _object(dict(assessments=_array(item, 1, 1, identity='candidate_id')))
        elif task_id == 'joint':
            item = schema['properties']['assessments']['items']
            schema = _object(dict({k: v for k, v in schema['properties'].items() if k != 'assessments'},
                assessment_replacements=_array(_object(dict(candidate_id=_identifier(), assessment=item, rationale=_text(pc.TEXT_ITEM_LIMIT))), 0, 2, identity='candidate_id')))
    if rubrics is not None and operation in {'design_method', 'design_research_plan'}:
        schema = _object(dict(payload=schema, alignment=_alignment()))
    rules = dict(
        compare_hypotheses=[
            'Assess each current candidate and each material use exactly once; preserve original Evidence.',
            'verification is always a string; only supported permits the empty string. Unknown and contradicted need concrete verification.',
            'resolution=none requires resolution_basis=null. Other resolutions must quote the actual complete adopted field.',
            'Only selected has selected_candidate_id. Only revise has revision_target_candidate_id and nonempty revision_instructions.',
            'An unresolved contradicted adopted condition forbids selection; scientific eligibility is independently reviewed.'],
        design_method=[
            'Use only the selected candidate, current sources and actual independent comparison.',
            'Preserve source conditions and unresolved verification duties. Detailed formulas belong in formalism.'],
        design_research_plan=[
            'condition_tests covers every selected material use exactly once; specify support, falsification and inconclusive outcomes.',
            'A proposal is not an executed experiment. Do not invent results or replace uncertainty tests with resource preparation.'],
        review_research_proposal=[
            'Use allowed rule IDs and current Evidence. An empty issues list is allowed only after independent scientific review.',
            'When coverage is present, check all manifest IDs exactly once; unresolved IDs require blocking issues.'])
    result = dict(schema_version=VERSION, operation=operation, output_schema=schema,
        rules=rules[operation], acceptance='Representation and binding checks only; scientific review is still required.')
    if rubrics is not None and operation in {'design_method', 'design_research_plan'}:
        result['rules'] += ['alignment paths refer to the payload object itself, never /payload; all fourteen criterion IDs exactly once.',
            'Only att-01 and dat-01 may have detailed claims. Empty paths, evidence_ids, pending and claims are allowed when justified.']
    if response_task is not None and response_task['task_id'] != 'full':
        result['task_id'] = response_task['task_id']
        result['rules'] = ([
            'Assess only the assigned candidate; return its complete checks and common criteria, without making the final selection.',
            'Keep all source conditions, conflicting evidence and unresolved verification duties.'] + rules[operation][1:3]
            if response_task['task_id'] in {'h1', 'h2'} else [
            'Make a real common-standard decision using both frozen complete assessments and original materials.',
            'Preserve both original assessments. To change a judgment, provide its complete row in assessment_replacements with a source-grounded rationale; otherwise return [].',
            'Unresolved conflicts cannot be selected; stop or request the one scientific revision.'])
    if operation == 'design_method':
        result['method_schema'] = method_schema
    return result


def _add(rows, path, code, message, kind='binding'):
    rows.append(dict(path=path or '/', code=code, message=str(message), kind=kind))


def _try(rows, path, code, function, *, kind='binding'):
    try:
        function()
    except (ArtifactValidationError, StateStoreError, ValueError, KeyError, TypeError) as error:
        _add(rows, path, code, error, kind)
        return False
    return True


def _shape(value, schema, path, rows):
    found = []
    _check(value, schema, path, None, found)
    for row in found:
        message = row['message']
        if row['code'] == 'string':
            message = 'String violates the declared rule: ' + message.rsplit('; expected ', 1)[-1]
        elif row['code'] == 'enum':
            message = 'Value must be one of ' + message.rsplit('; expected one of ', 1)[-1]
        rows.append(dict(path=row['path'], code=row['code'], message=message, kind=row['kind']))
    return not found


def _alignment_bindings(value, inputs, issues):
    from . import proposal_rubrics as rubrics
    payload, rows = value.get('payload'), value.get('alignment')
    if not isinstance(payload, dict) or not isinstance(rows, list):
        return
    active = {row.get('evidence_id') for row in inputs.get('evidence_view', {}).get('evidence', []) if isinstance(row, dict)}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        path = f'/alignment/{index}'
        for number, pointer in enumerate(row.get('paths', []) if isinstance(row.get('paths'), list) else []):
            if isinstance(pointer, str):
                _try(issues, f'{path}/paths/{number}', 'payload_pointer', lambda: rubrics._pointer(payload, pointer))
        ids = row.get('evidence_ids')
        if isinstance(ids, list):
            for number, evidence_id in enumerate(ids):
                if isinstance(evidence_id, str) and evidence_id not in active:
                    _add(issues, f'{path}/evidence_ids/{number}', 'source_membership', 'Evidence is outside the current source view.')
        claims = row.get('claims')
        if isinstance(claims, list):
            if claims and (not isinstance(row.get('criterion_id'), str) or row['criterion_id'] not in {'att-01', 'dat-01'}):
                _add(issues, path + '/claims', 'claim_criterion', 'Detailed claims are allowed only for att-01 and dat-01.', 'structural')
            for number, claim in enumerate(claims):
                if isinstance(claim, dict) and isinstance(claim.get('path'), str):
                    _try(issues, f'{path}/claims/{number}/path', 'payload_pointer', lambda: rubrics._pointer(payload, claim['path']))


def _comparison_bindings(value, inputs, issues, not_checked):
    candidates = inputs.get('candidates', {}).get('candidates')
    if not isinstance(candidates, list):
        _add(not_checked, '/assessments', 'missing_input', 'Current candidates are unavailable.')
        return
    by_id = {row['candidate_id']: row for row in candidates}
    assessments = value.get('assessments')
    if not isinstance(assessments, list):
        _add(not_checked, '/assessments', 'invalid_shape', 'Candidate and source bindings require assessment objects.')
        return
    seen = {row.get('candidate_id') for row in assessments if isinstance(row, dict) and isinstance(row.get('candidate_id'), str)}
    if seen != set(by_id):
        _add(issues, '/assessments', 'candidate_coverage', 'Assess exactly the two current candidates.')
    for index, row in enumerate(assessments):
        if not isinstance(row, dict):
            continue
        path = f'/assessments/{index}'
        candidate_id = row.get('candidate_id')
        candidate = by_id.get(candidate_id) if isinstance(candidate_id, str) else None
        if candidate is None:
            _add(not_checked, path, 'unknown_candidate', 'Cannot bind checks before resolving the candidate ID.')
            continue
        if row.get('candidate_sha256') != pc._digest(candidate):
            _add(issues, path + '/candidate_sha256', 'source_hash', 'The candidate hash differs from the current candidate.')
        uses = {use['use_id']: use for use in candidate['material_uses']}
        checks = row.get('checks')
        if not isinstance(checks, list):
            _add(not_checked, path + '/checks', 'invalid_shape', 'Material-use bindings require check objects.')
            continue
        actual = {c.get('use_id') for c in checks if isinstance(c, dict) and isinstance(c.get('use_id'), str)}
        if actual != set(uses):
            _add(issues, path + '/checks', 'use_coverage', 'Check every adopted use exactly once.')
        for number, check in enumerate(checks):
            if not isinstance(check, dict):
                continue
            check_path = f'{path}/checks/{number}'
            status, resolution = check.get('status'), check.get('resolution')
            if isinstance(status, str) and status in {'unknown', 'contradicted'}:
                _try(issues, check_path + '/verification', 'required_verification',
                     lambda: pc._text(check.get('verification'), 'Unresolved condition verification'), kind='structural')
            if resolution == 'none' and check.get('resolution_basis') is not None:
                _add(issues, check_path + '/resolution_basis', 'resolution_shape', 'resolution=none requires null.', 'structural')
            if isinstance(resolution, str) and resolution in conditions.RESOLUTIONS - {'none'} and check.get('resolution_basis') is None:
                _add(issues, check_path + '/resolution_basis', 'resolution_shape', 'An actual resolution requires a source-bound field and quote.', 'structural')
            if value.get('selected_candidate_id') == candidate_id and status == 'contradicted' and resolution == 'none':
                _add(issues, check_path, 'unresolved_conflict', 'An unresolved contradicted mechanism cannot be selected.')
            use = uses.get(check.get('use_id')) if isinstance(check.get('use_id'), str) else None
            if use is None:
                _add(not_checked, check_path, 'unknown_use', 'Source binding requires an existing adopted use.')
                continue
            evidence_ids = check.get('evidence_ids')
            if isinstance(evidence_ids, list) and all(isinstance(v, str) for v in evidence_ids):
                for detail in conditions.condition_source_diagnostics(check, use=use, evidence_view=inputs.get('evidence_view')):
                    _add(issues, check_path + detail['path'], detail['code'], detail['message'])
        if candidate['schema_version'] == conditions.CANDIDATE_V3 and isinstance(row.get('interaction_checks'), list):
            _try(issues, path + '/interaction_checks', 'interaction_binding', lambda: conditions.bind_interaction_checks(
                row['interaction_checks'], candidate=candidate, evidence_view=inputs.get('evidence_view')))
    outcome, selected, target = value.get('outcome'), value.get('selected_candidate_id'), value.get('revision_target_candidate_id')
    if (outcome == 'selected') != (selected is not None):
        _add(issues, '/selected_candidate_id', 'outcome_binding', 'Only selected outcomes require a selected candidate.')
    if isinstance(selected, str) and selected not in by_id:
        _add(issues, '/selected_candidate_id', 'candidate_membership', 'Selected candidate is not current.')
    if (outcome == 'revise') != (target is not None):
        _add(issues, '/revision_target_candidate_id', 'outcome_binding', 'Only revise outcomes require a revision target.')
    if isinstance(target, str) and target not in by_id:
        _add(issues, '/revision_target_candidate_id', 'candidate_membership', 'Revision target is not current.')
    if outcome == 'revise':
        if inputs.get('candidates', {}).get('revision_round') != 0:
            _add(issues, '/outcome', 'revision_exhausted', 'The existing targeted scientific revision is exhausted.')
        if not value.get('revision_instructions'):
            _add(issues, '/revision_instructions', 'required_revision', 'Targeted revision requires concrete instructions.', 'structural')


def _plan_bindings(payload, inputs, issues):
    candidate = inputs.get('candidate', {})
    expected = {row['use_id'] for row in candidate.get('material_uses', [])}
    tests = payload.get('condition_tests')
    if isinstance(tests, list):
        actual = {row.get('use_id') for row in tests if isinstance(row, dict) and isinstance(row.get('use_id'), str)}
        if actual != expected:
            _add(issues, '/payload/condition_tests', 'condition_coverage', 'Test every selected material use exactly once.')
    if candidate.get('schema_version') == conditions.CANDIDATE_V3:
        comparison = inputs.get('comparison', {})
        assessment = next((row for row in comparison.get('assessments', [])
                           if row.get('candidate_id') == comparison.get('selected_candidate_id')), {})
        expected_pairs = {(row['from_use_id'], row['to_use_id']) for row in assessment.get('interaction_checks', [])
                          if row['status'] != 'no_interaction'}
        tests = payload.get('interaction_tests')
        if isinstance(tests, list):
            actual = [(row.get('from_use_id'), row.get('to_use_id')) for row in tests if isinstance(row, dict)
                      and isinstance(row.get('from_use_id'), str) and isinstance(row.get('to_use_id'), str)]
            if set(actual) != expected_pairs or len(actual) != len(set(actual)):
                _add(issues, '/payload/interaction_tests', 'interaction_coverage', 'Test each selected non-no_interaction pair exactly once.')


def diagnose_response(operation, value, *, inputs, rubrics=None, coverage_manifest=None, method_schema=None,
                      response_task=None, assessment_records=None):
    description = describe_response(operation, inputs=inputs, rubrics=rubrics,
                                    coverage_manifest=coverage_manifest, method_schema=method_schema,
                                    response_task=response_task, assessment_records=assessment_records)
    issues, not_checked = [], []
    shape_ok = _shape(value, description['output_schema'], '', issues)
    if not isinstance(value, dict):
        _add(not_checked, '/', 'invalid_shape', 'Source checks require a response object.')
        return dict(schema_version=DIAGNOSTIC, operation=operation, issues=issues, not_checked=not_checked)
    authored = rubrics is not None and operation in {'design_method', 'design_research_plan'}
    payload = value.get('payload') if authored else value
    if authored:
        _alignment_bindings(value, inputs, issues)
    fixed_task = None if response_task is None else response_task['task_id']
    if operation == 'compare_hypotheses' and fixed_task in {'h1', 'h2'}:
        assigned = [row for row in inputs['candidates']['candidates'] if pc._digest(row) == response_task['candidate_sha256']]
        if len(assigned) != 1:
            _add(issues, '/assessments', 'task_candidate', 'Fixed task must bind exactly its current candidate.')
        else:
            projected = dict(inputs, candidates=dict(inputs['candidates'], candidates=assigned))
            _comparison_bindings(value, projected, issues, not_checked)
            if shape_ok and not issues:
                _try(issues, '/assessments/0', 'assessment_binding', lambda: conditions.bind_assessment(
                    value['assessments'][0], candidate=assigned[0], evidence_view=inputs['evidence_view']))
        return dict(schema_version=DIAGNOSTIC, operation=operation, issues=issues, not_checked=not_checked)
    if operation == 'compare_hypotheses' and fixed_task == 'joint':
        if not isinstance(assessment_records, list) or len(assessment_records) != 2:
            _add(issues, '/', 'assessment_dependencies', 'Joint decision requires both complete saved assessments.')
        else:
            for index, record in enumerate(assessment_records):
                _try(issues, f'/comparison_assessments/{index}', 'assessment_artifact',
                     lambda record=record: conditions.validate_assessment_artifact(record))
            if not issues:
                try:
                    payload = conditions.joint_response(value, assessment_records)
                except ArtifactValidationError as error:
                    _add(issues, '/assessment_replacements', 'replacement_binding', error)
    if operation == 'compare_hypotheses':
        _comparison_bindings(payload, inputs, issues, not_checked)
    elif operation == 'design_research_plan' and isinstance(payload, dict):
        _plan_bindings(payload, inputs, issues)
    elif operation == 'review_research_proposal':
        if coverage_manifest is not None and isinstance(value.get('coverage'), dict):
            if value['coverage'].get('unresolved_ids') and not value.get('issues'):
                _add(issues, '/coverage/unresolved_ids', 'unresolved_coverage', 'Unresolved coverage requires blocking review findings.')
        for index, row in enumerate(value.get('issues', []) if isinstance(value.get('issues'), list) else []):
            if not isinstance(row, dict):
                continue
            _try(issues, f'/issues/{index}/evidence_ids', 'source_membership', lambda: pc.validate_proposal_evidence_membership(
                row.get('evidence_ids'), inputs.get('evidence_view'), context='Proposal reviewer Evidence', allow_empty=True))
    if not shape_ok:
        _add(not_checked, '/', 'artifact_build', 'Full artifact construction requires a structurally complete response.')
    elif not issues:
        _full_gate(operation, payload, inputs, rubrics, method_schema, issues, not_checked)
    else:
        _add(not_checked, '/', 'artifact_build', 'Final artifact construction is blocked by the listed independent binding errors.')
    return dict(schema_version=DIAGNOSTIC, operation=operation, issues=issues, not_checked=not_checked)


def _full_gate(operation, payload, inputs, rubrics, method_schema, issues, not_checked):
    """Use native builders as the final backstop; never approximate acceptance."""
    view = inputs.get('evidence_view')
    if not isinstance(view, dict) or view.get('source_evidence_view_sha256') is not None:
        _add(not_checked, '/inputs/evidence_view', 'native_source_required',
             'Full artifact binding requires the canonical EvidenceView, not its model projection.')
        return
    def gate():
        if operation == 'compare_hypotheses':
            from .proposal_condition_runtime import build_comparison
            build_comparison(payload, anchor=inputs['anchor'], view=view, candidates=inputs['candidates'],
                rubric_config=rubrics, previous_candidates=inputs.get('previous_candidates'),
                previous_comparison=inputs.get('previous_comparison'))
        else:
            candidate = conditions.validate_candidate(inputs['candidate'])
            pc.validate_proposal_evidence_binding(candidate, view, context='Selected candidate')
            if candidate['status'] != 'selected':
                raise ArtifactValidationError('Downstream authoring requires the selected candidate.')
            comparison = inputs.get('comparison')
            if comparison is not None:
                conditions.validate_comparison(comparison)
                if (comparison['outcome'] != 'selected' or candidate['parent_candidate_id'] != comparison['selected_candidate_id']
                        or comparison['evidence_view_sha256'] != pc._digest(view)):
                    raise ArtifactValidationError('Downstream design must consume its actual selected comparison.')
            if operation == 'design_method':
                pc.build_method_design(schema_version=method_schema or pc.METHOD_DESIGN_SCHEMA,
                    candidate_sha256=pc._digest(candidate), evidence_view_sha256=pc._digest(view),
                    evidence_ids=candidate['evidence_ids'], **payload)
            elif operation == 'design_research_plan':
                from . import proposal_delivery as delivery
                composition = candidate['schema_version'] == conditions.CANDIDATE_V3
                plan = delivery.build_plan(schema_version=delivery.PLAN_V2 if composition else delivery.PLAN,
                    candidate_sha256=pc._digest(candidate), method_sha256=pc._digest(inputs['method']),
                    evidence_view_sha256=pc._digest(view), **({'comparison_sha256': pc._digest(comparison)} if composition else {}), **payload)
                delivery.bind_plan(plan, candidate=candidate, method=inputs['method'], evidence_view=view, comparison=comparison)
            else:
                from . import proposal_delivery as delivery
                from .proposal_skills import _reviewer_finding
                delivery.bind_plan(inputs['experiment'], candidate=candidate, method=inputs['method'],
                                   evidence_view=view, comparison=comparison)
                for row in payload['issues']:
                    _reviewer_finding(row, candidate_sha256=pc._digest(candidate))
    _try(issues, '/', 'artifact_binding', gate)


CAPABILITY_OPERATIONS = {
    'proposal.hypothesis.select': 'compare_hypotheses',
    'proposal.method.design': 'design_method',
    'proposal.experiment.design': 'design_research_plan',
    'proposal.design.review': 'review_research_proposal',
}


def validate_request_contract(view, prepared, request):
    """Bind prompt rules to the prepared source version, never today's files."""
    import json
    from .store_v2 import StateRef
    from .output_context import scientific_prompt
    from . import proposal_delivery, proposal_rubrics
    call = prepared['invocation']
    operation = CAPABILITY_OPERATIONS.get(call['capability_id'])
    if operation is None:
        return
    source = view.at(StateRef.parse(call['source_state_ref']))
    enabled = (proposal_delivery.enabled(source) and
        'agent/proposal_response_protocol.py' in source.source_manifest.get('package_sources', {}))
    body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
    if not enabled:
        if 'response_contract' in body:
            raise StateStoreError('Historical source cannot claim a new Proposal response contract.')
        return
    if body.get('operation') != operation:
        raise StateStoreError('Proposal response contract operation differs from its prepared capability.')
    method_schema = None
    if operation == 'design_method':
        from .preparation_authority import current as preparation
        from .method_document_recovery import current as recovered_method
        method_schema = pc.METHOD_DOCUMENT_SCHEMA if recovered_method(view, call['invocation_id']) else pc.METHOD_DESIGN_SCHEMA
        if preparation(source) is not None:
            method_schema = pc.METHOD_PREPARATION_SCHEMA
    expected = describe_response(operation, inputs=body.get('inputs', {}), rubrics=proposal_rubrics.effective(source),
        coverage_manifest=body.get('coverage_manifest'), method_schema=method_schema,
        response_task=body.get('response_task'), assessment_records=body.get('comparison_assessments'))
    output_reference = dict(response_contract=VERSION, path='/response_contract/output_schema')
    if body.get('response_contract') != expected or body.get('output_contract') != output_reference:
        raise StateStoreError('Proposal request changed its explicit response rules or target schema.')
