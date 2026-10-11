"""Author-owned scientific definitions and cheap, reproducible consistency checks.

No prose is parsed into scientific values. Source assertions are supplied by the
author; semantic adequacy is a separate independent Review obligation.
"""
from copy import deepcopy
from .store_v2 import StateStoreError, ObjectRef
from .resources import exact, string
from .preparation import sha, artifact_sha256

DEFINITION = 'edara.scientific-definition/v1'
REVIEW = 'edara.scientific-feasibility-review/v1'
INPUT = 'edara.scientific-feasibility-input/v1'
INPUT_V2 = 'edara.scientific-feasibility-input/v2'
REVIEW_V2 = 'edara.scientific-feasibility-review/v2'
OWNERS = {'hypothesis', 'method', 'analysis', 'evidence', 'engineering', 'budget'}
OUTCOMES = {'pass', 'scientific_revision', 'missing_evidence', 'missing_capability', 'budget_insufficient'}
SOURCE_KEYS = {'goal', 'hypothesis', 'method', 'evidence'}
DEFINITION_FIELDS = {'research_question', 'claim_kind', 'allowed_claims', 'analysis_unit',
    'independent_samples', 'repetitions', 'controls', 'primary_comparison',
    'information_basis', 'parameters', 'aggregations', 'acceptance_basis',
    'source_diagnostics', 'experiment_commitment'}


def texts(value, label, *, empty=False):
    if not isinstance(value, list) or (not empty and not value):
        raise StateStoreError(label + ' must be a nonempty list.')
    for item in value:
        string(item, label)
    return value


def validate_issue(row, *, rubrics=None):
    if rubrics is None:
        rubrics = isinstance(row, dict) and 'criterion_id' in row
    exact(row, {'code', 'owner', 'source', 'path', 'message'} |
          ({'criterion_id', 'required_change'} if rubrics else set()), 'scientific diagnostic')
    for key in row:
        string(row[key], 'diagnostic.' + key)
    if row['owner'] not in OWNERS or row['source'] not in SOURCE_KEYS | {'definition', 'experiment'}:
        raise StateStoreError('Diagnostic must name its responsible author and source.')
    if not row['path'].startswith('/'):
        raise StateStoreError('Diagnostic requires an explicit JSON pointer.')
    if rubrics:
        from .proposal_rubrics import CRITERIA
        if row['criterion_id'] not in CRITERIA:
            raise StateStoreError('Scientific issue requires an exact frozen criterion.')
    return row


def pointer(document, path):
    if not isinstance(path, str) or not path.startswith('/'):
        raise StateStoreError('Source binding requires a literal JSON pointer.')
    value = document
    for raw in path[1:].split('/'):
        key = raw.replace('~1', '/').replace('~0', '~')
        try:
            value = value[int(key)] if isinstance(value, list) and key.isdigit() else value[key]
        except (KeyError, TypeError, IndexError):
            raise StateStoreError('Source binding does not resolve: ' + path) from None
    return value



def check_issue_paths(issues,sources):
    for issue in issues:
        validate_issue(issue)
        if issue['source'] not in sources:
            raise StateStoreError('Diagnostic names a source absent from the current material.')
        if issue['path']!='/':
            pointer(sources[issue['source']],issue['path'])


def validate_input(value):
    newer = isinstance(value, dict) and value.get('schema_version') == INPUT_V2
    exact(value, {'schema_version', 'sources', 'experiment_commitment'} |
          ({'proposal_rubrics', 'author_alignments'} if newer else set()), 'feasibility input')
    if value['schema_version'] not in {INPUT, INPUT_V2}:
        raise StateStoreError('Unknown scientific input.')
    exact(value['sources'], SOURCE_KEYS, 'scientific sources')
    for ref in value['sources'].values():
        ObjectRef.parse(ref)
    from .experiment_commitment import validate_commitment
    validate_commitment(value['experiment_commitment'])
    if newer:
        from .proposal_rubrics_native import validate_scientific_binding
        validate_scientific_binding(value)
    return value


def validate_definition(value):
    exact(value, {'schema_version', 'input_sha256', 'model_receipt_sha256', *DEFINITION_FIELDS},
          'scientific definition')
    if value['schema_version'] != DEFINITION:
        raise StateStoreError('Unknown scientific definition.')
    for field in ('input_sha256', 'model_receipt_sha256'):
        sha(value[field], field)
    for field in ('research_question', 'analysis_unit'):
        string(value[field], field)
    if value['claim_kind'] not in {'workflow_validation', 'finite_description', 'scientific_inference'}:
        raise StateStoreError('The author must explicitly define the permitted claim.')
    for field in ('allowed_claims', 'controls'):
        texts(value[field], field)
    for field in ('independent_samples', 'repetitions'):
        if type(value[field]) is not int or value[field] < 1:
            raise StateStoreError(field + ' must be author-supplied positive integer.')
    comparison = value['primary_comparison']
    exact(comparison, {'left', 'right', 'metric', 'difference', 'better', 'threshold',
                       'hypothesis_relation', 'falsification_relation', 'unit'}, 'primary comparison')
    for field in ('left', 'right', 'metric', 'unit'):
        string(comparison[field], field)
    if comparison['difference'] != 'left_minus_right' or comparison['better'] not in {'lower', 'higher'}:
        raise StateStoreError('Comparison must define the subtraction and improvement direction.')
    if comparison['hypothesis_relation'] not in {'less_than','greater_than','not_applicable'}:
        raise StateStoreError('The hypothesis must explicitly state its relation to the comparison threshold.')
    if comparison['falsification_relation'] not in {'greater_equal', 'less_equal', 'not_applicable'}:
        raise StateStoreError('Unknown falsification relation.')
    if type(comparison['threshold']) not in {int, float}:
        raise StateStoreError('Comparison threshold must be explicitly authored.')
    import math
    if not math.isfinite(comparison['threshold']):
        raise StateStoreError('Comparison threshold must be finite.')
    info = value['information_basis']
    exact(info, {'visible_information', 'truth_relation', 'identifiable_contrast', 'limitations'}, 'information basis')
    for field in info:
        string(info[field], 'information_basis.' + field)
    if not isinstance(value['parameters'], dict) or not value['parameters']:
        raise StateStoreError('Repeated scientific parameters need one author-owned definition.')
    for name, row in value['parameters'].items():
        string(name, 'parameter')
        exact(row, {'value', 'bindings'}, 'parameter')
        if not isinstance(row['bindings'], list) or not row['bindings']:
            raise StateStoreError('A parameter requires source-field bindings.')
        for binding in row['bindings']:
            exact(binding, {'source', 'path'}, 'parameter binding')
            if binding['source'] not in SOURCE_KEYS | {'experiment'}:
                raise StateStoreError('Parameter source is not in the scientific input.')
            string(binding['path'], 'parameter.path')
    if not isinstance(value['aggregations'], list):
        raise StateStoreError('Aggregations must be explicit.')
    for row in value['aggregations']:
        exact(row, {'id', 'statistic', 'observation_keys', 'missing_policy', 'max_valid',
                    'independent_robustness'}, 'aggregation')
        string(row['id'], 'aggregation.id')
        if row['statistic'] not in {'mean', 'median', 'log_odds_mean', 'other'}:
            raise StateStoreError('Unknown aggregation statistic.')
        texts(row['observation_keys'], 'aggregation.observation_keys')
        string(row['missing_policy'], 'missing_policy')
        if type(row['max_valid']) is not int or row['max_valid'] < 1:
            raise StateStoreError('Aggregation valid-count bound is missing.')
        if type(row['independent_robustness']) is not bool:
            raise StateStoreError('Robustness claim must be explicit.')
    if not isinstance(value['acceptance_basis'], list):
        raise StateStoreError('Acceptance basis must be explicit, including [] when not needed.')
    for row in value['acceptance_basis']:
        exact(row, {'requirement_id', 'output', 'basis', 'reference', 'independence'}, 'acceptance basis')
        for field in row:
            string(row[field], 'acceptance.' + field)
        if row['basis'] not in {'independent_reference', 'independent_recomputation',
                                'producer_assertion', 'range_only', 'output_hash'}:
            raise StateStoreError('Acceptance basis must describe its independent evidence.')
    if not isinstance(value['source_diagnostics'], list):
        raise StateStoreError('Author diagnostics must be explicit.')
    for row in value['source_diagnostics']:
        validate_issue(row, rubrics=False)
    from .experiment_commitment import validate_commitment
    validate_commitment(value['experiment_commitment'])
    return value


def diagnostics(definition, sources):
    """Return facts; never rewrite the scientific definition or source material."""
    d = validate_definition(definition)
    check_issue_paths(d['source_diagnostics'],dict(sources,definition=d))
    result = deepcopy(d['source_diagnostics'])
    def add(code, owner, source, path, message):
        result.append(dict(code=code, owner=owner, source=source, path=path, message=message))
    for name, row in d['parameters'].items():
        for binding in row['bindings']:
            if binding['source']=='experiment' and 'experiment' not in sources:
                continue  # Explicit deferred consumer obligation, never an inferred value.
            actual = pointer(sources[binding['source']], binding['path'])
            if actual != row['value']:
                add('scientific_parameter_conflict', binding['source'] if binding['source'] in OWNERS else 'analysis' if binding['source']=='experiment' else 'method',
                    binding['source'], binding['path'], 'Bound value differs from author parameter ' + name + '.')
    p = d['primary_comparison']
    opposite={'less_than':'greater_equal','greater_than':'less_equal','not_applicable':'not_applicable'}
    if p['falsification_relation']!=opposite[p['hypothesis_relation']]:
        add('falsification_direction_conflict', 'hypothesis', 'definition', '/primary_comparison',
            'The falsification relation does not complement the explicitly asserted hypothesis at its threshold; author must resolve the criterion.')
    for index, a in enumerate(d['aggregations']):
        for b in d['aggregations'][:index]:
            if ({a['statistic'], b['statistic']} == {'mean', 'median'}
                    and sorted(a['observation_keys']) == sorted(b['observation_keys'])
                    and a['missing_policy'] == b['missing_policy']
                    and a['max_valid'] == b['max_valid'] <= 2
                    and len(a['observation_keys']) <= 2
                    and (a['independent_robustness'] or b['independent_robustness'])):
                add('equivalent_robustness', 'analysis', 'definition', '/aggregations/' + str(index),
                    'Ordinary mean and median of the same at-most-two valid observations are equal, not independent robustness evidence.')
    for index, row in enumerate(d['acceptance_basis']):
        if row['basis'] in {'producer_assertion', 'range_only', 'output_hash'}:
            add('independent_acceptance_missing', 'method', 'definition', '/acceptance_basis/' + str(index),
                'Producer status, range or output file hash alone does not validate scientific correctness.')
    declared = {r['requirement_id'] for r in sources['method'].get('preparation_requirements', [])}
    covered = {r['requirement_id'] for r in d['acceptance_basis']}
    for rid in sorted(declared - covered):
        add('independent_acceptance_missing', 'method', 'method', '/preparation_requirements',
            'Missing independent acceptance basis for requirement ' + rid + '.')
    return result


def schedule_summary(plan):
    """No second call-count model; absent executable inputs stay unknown."""
    if plan is None:
        return dict(observations=None, physical_requests=None, status='awaiting_complete_inputs')
    from .subject_schedule import enumerate_calls
    rows = list(enumerate_calls(plan))
    return dict(observations=len(rows), physical_requests=len({r['physical_key'] for r in rows}),
                status='exact')


def validate_review(value):
    newer = isinstance(value, dict) and value.get('schema_version') == REVIEW_V2
    exact(value, {'schema_version', 'input_sha256', 'definition_sha256', 'model_receipt_sha256',
                  'outcome', 'issues', 'rationale'} | ({'assessment'} if newer else set()), 'scientific feasibility review')
    if value['schema_version'] not in {REVIEW, REVIEW_V2} or value['outcome'] not in OUTCOMES:
        raise StateStoreError('Unknown scientific feasibility outcome.')
    for key in ('input_sha256', 'definition_sha256', 'model_receipt_sha256'):
        sha(value[key], key)
    string(value['rationale'], 'feasibility.rationale')
    if not isinstance(value['issues'], list):
        raise StateStoreError('Feasibility issues must be explicit.')
    for issue in value['issues']:
        validate_issue(issue, rubrics=newer)
    if newer:
        from .proposal_rubrics import validate_assessment
        assessment = validate_assessment(value['assessment'])
        if (assessment['model_receipt_sha256'] != value['model_receipt_sha256']
                or assessment['material_sha256'][-1] != value['definition_sha256']):
            raise StateStoreError('Scientific assessment changed its reviewer or definition.')
    if (value['outcome'] == 'pass') != (not value['issues']):
        raise StateStoreError('Only an issue-free feasibility review may pass.')
    required_owner = {'missing_evidence':'evidence', 'missing_capability':'engineering',
                      'budget_insufficient':'budget'}.get(value['outcome'])
    if required_owner and not any(i['owner']==required_owner for i in value['issues']):
        raise StateStoreError('Feasibility outcome lacks its responsible evidence, engineering or budget route.')
    return value


VALIDATORS = {INPUT: validate_input, INPUT_V2: validate_input, DEFINITION: validate_definition,
              REVIEW: validate_review, REVIEW_V2: validate_review}



def output_diagnostics(payload, sources):
    """Explain saved output defects without editing it or inferring source values."""
    fields = DEFINITION_FIELDS - {'experiment_commitment'}
    errors = []
    def add(path, message):
        errors.append(dict(path=path, message=message))
    if not isinstance(payload, dict):
        return dict(errors=[dict(path='/', message='Expected the complete JSON object.')])
    missing, extra = sorted(fields - payload.keys()), sorted(payload.keys() - fields)
    if missing or extra:
        add('/', 'Output fields differ: missing=' + repr(missing) + '; unexpected=' + repr(extra) + '.')
    def bound(source, path, location):
        if not isinstance(source, str) or source not in sources:
            add(location, 'Source is absent from these fixed inputs: ' + str(source) + '.')
            return
        if path == '/':
            return  # Diagnostic pointer to the whole source is allowed.
        try:
            pointer(sources[source], path)
        except StateStoreError as error:
            add(location, str(error))
    if isinstance(payload.get('parameters'), dict):
        for name, parameter in payload['parameters'].items():
            if not isinstance(parameter, dict) or not isinstance(parameter.get('bindings'), list):
                continue
            for index, binding in enumerate(parameter['bindings']):
                if not isinstance(binding, dict):
                    continue
                source, path = binding.get('source'), binding.get('path')
                if source == 'experiment' and source not in sources:
                    continue  # Existing explicit downstream binding remains deferred.
                location = 'parameters.' + name + '.bindings[' + str(index) + ']'
                if path == '/':
                    add(location, 'Parameter binding must resolve a literal field, not the diagnostic root marker.')
                else:
                    bound(source, path, location)
    field = 'source_diagnostics'
    issues = payload.get(field)
    if isinstance(issues, list):
        for index, issue in enumerate(issues):
            location = field + '[' + str(index) + ']'
            try:
                validate_issue(issue)
            except StateStoreError as error:
                add(location, str(error))
                continue
            available = dict(sources, definition=payload)
            if issue['source'] not in available:
                add(location, 'Diagnostic source is absent from these fixed inputs: ' + issue['source'] + '.')
            elif issue['path'] != '/':
                try:
                    pointer(available[issue['source']], issue['path'])
                except StateStoreError as error:
                    add(location, str(error))
    return dict(errors=errors, source_field_types={
        name: {key: type(value).__name__ for key, value in source.items()}
        for name, source in sources.items() if isinstance(source, dict)})
