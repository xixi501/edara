"""Explicit multi-agent probability comparisons with source-appropriate truths."""
from copy import deepcopy
from decimal import Decimal, localcontext
import json
import math
import statistics

from edara.errors import ArtifactValidationError
from . import probability_analysis as legacy
from . import probability_statistics as primary, probability_reference as reference

REGISTRY_ID = 'probability-item-paired-v2'
SCHEMA = 'edara.probability-analysis/v2'
TRUTH_KINDS = {'observed_binary_outcome', 'known_generative_probability'}
SELECTOR_FIELDS = ('condition_id', 'agent_id', 'round', 'replicate')


def parameter_schema():
    from .proposal_part_contract import _object, _array, _nullable
    schema = legacy.parameter_schema()
    props = schema['properties']
    props['schema_version']['enum'] = [SCHEMA]
    props['truth_kind'] = dict(type='string', enum=sorted(TRUTH_KINDS))
    schema['required'].append('truth_kind')
    population = props['population']['items']
    population['properties']['generative_probability'] = _nullable(dict(type='number', minimum=0, maximum=1))
    selector = _object(dict(condition_id=dict(type='string', minLength=1),
        agent_id=dict(type='string', minLength=1), round=dict(type='integer', minimum=0),
        replicate=dict(type='integer', minimum=0)))
    props['analyses']['items']['properties']['arms']['items'] = _object(dict(
        arm_id=dict(type='string', minLength=1), members=_array(selector, unique=True),
        aggregation=dict(type='string', enum=['mean', 'median']),
        minimum_valid_count=dict(type='integer', minimum=1)))
    return schema


def validate_authoring_shape(parameters):
    from .proposal_part_contract import _check, PartContractError
    issues = []
    _check(parameters, parameter_schema(), '/analysis_plan/oracle_parameters', 'analysis', issues)
    if issues:
        raise PartContractError(issues)


def validate(parameters, quantities):
    exact = legacy._exact
    exact(parameters, {'schema_version', 'input_field', 'truth_kind', 'population', 'analyses', 'outputs'})
    if (parameters['schema_version'] != SCHEMA or parameters['truth_kind'] not in TRUTH_KINDS
            or parameters['input_field'] != 'model_content.probability'):
        raise ArtifactValidationError('Unsupported probability v2 truth or response contract.')
    known = parameters['truth_kind'] == 'known_generative_probability'
    population = parameters['population']
    if not isinstance(population, list) or not population:
        raise ArtifactValidationError('Probability v2 needs its frozen population.')
    ids = set()
    for row in population:
        exact(row, {'item_id', 'outcome', 'generative_probability'})
        if not isinstance(row['item_id'], str) or not row['item_id'] or row['item_id'] in ids:
            raise ArtifactValidationError('Probability item identity is missing or duplicated.')
        ids.add(row['item_id'])
        if type(row['outcome']) is not int or row['outcome'] not in {0, 1}:
            raise ArtifactValidationError('Probability outcome must be a source-bound binary label.')
        if known:
            primary._probability(row['generative_probability'], 'Known generative probability')
        elif row['generative_probability'] is not None:
            raise ArtifactValidationError('Observed outcomes cannot invent a generative probability.')
    analyses = parameters['analyses']
    if not isinstance(analyses, list) or not analyses:
        raise ArtifactValidationError('Probability analyses are missing.')
    by_id = {}
    for a in analyses:
        exact(a, {'analysis_id', 'arms', 'loss', 'tail_cutoff', 'band_width', 'membership',
            'missing_rule', 'missing_penalties', 'minimum_items', 'interval', 'interpretation'})
        if not isinstance(a['analysis_id'], str) or not a['analysis_id'] or a['analysis_id'] in by_id:
            raise ArtifactValidationError('Probability analysis identity is duplicated or missing.')
        by_id[a['analysis_id']] = a
        exact(a['loss'], legacy.LOSS_FIELDS)
        primary.probability_losses([], [], **a['loss'])
        primary._probability(a['tail_cutoff'], 'Tail cutoff')
        if (type(a['band_width']) not in {int, float} or not math.isfinite(a['band_width'])
                or a['band_width'] <= 0 or a['membership'] not in {'before', 'generative'}
                or (not known and a['membership'] == 'generative')
                or a['missing_rule'] not in {'complete_pairs', 'frozen_penalties'}
                or type(a['minimum_items']) is not int or a['minimum_items'] < 1
                or not isinstance(a['interpretation'], str) or not a['interpretation'].strip()):
            raise ArtifactValidationError('Probability selection or interpretation lacks valid authority.')
        arms = a['arms']
        if not isinstance(arms, list) or not arms:
            raise ArtifactValidationError('Probability analysis needs explicit arms.')
        arm_ids = set()
        for arm in arms:
            exact(arm, {'arm_id', 'members', 'aggregation', 'minimum_valid_count'})
            if (not isinstance(arm['arm_id'], str) or not arm['arm_id'] or arm['arm_id'] in arm_ids
                    or arm['aggregation'] not in {'mean', 'median'} or not isinstance(arm['members'], list)
                    or not arm['members'] or type(arm['minimum_valid_count']) is not int
                    or not 1 <= arm['minimum_valid_count'] <= len(arm['members'])):
                raise ArtifactValidationError('Probability arm has invalid aggregation or membership.')
            arm_ids.add(arm['arm_id'])
            seen = set()
            for member in arm['members']:
                exact(member, set(SELECTOR_FIELDS))
                if (any(not isinstance(member[k], str) or not member[k] for k in SELECTOR_FIELDS[:2])
                        or any(type(member[k]) is not int or member[k] < 0 for k in SELECTOR_FIELDS[2:])):
                    raise ArtifactValidationError('Probability observation selector is invalid.')
                key = tuple(member[k] for k in SELECTOR_FIELDS)
                if key in seen:
                    raise ArtifactValidationError('Probability arm repeats an observation selector.')
                seen.add(key)
        if a['missing_rule'] == 'complete_pairs':
            if a['missing_penalties'] is not None:
                raise ArtifactValidationError('Complete pairs cannot hide penalties.')
        else:
            exact(a['missing_penalties'], legacy.METRICS)
            for value in a['missing_penalties'].values():
                primary._finite(value, 'Missing penalty')
        interval = a['interval']
        exact(interval, {'confidence_level', 'quantile_method', 'resample_indices'})
        if (type(interval['confidence_level']) not in {int, float}
                or not 0 < interval['confidence_level'] < 1 or interval['quantile_method'] != 'linear'
                or not isinstance(interval['resample_indices'], dict)):
            raise ArtifactValidationError('Probability intervals need frozen resampling definitions.')
        for count, draws in interval['resample_indices'].items():
            if not isinstance(count, str) or not count.isdigit() or str(int(count)) != count or int(count) < 1:
                raise ArtifactValidationError('Invalid resampling population size.')
            primary.mean_bootstrap_interval([0.0] * int(count), draws,
                confidence_level=interval['confidence_level'], quantile_method='linear')
    outputs = parameters['outputs']
    if not isinstance(outputs, list) or not outputs:
        raise ArtifactValidationError('Probability outputs are missing.')
    for row in outputs:
        exact(row, {'key', 'analysis_id', 'statistic', 'metric', 'left', 'right'})
        a = by_id.get(row['analysis_id'])
        arms = set() if a is None else {arm['arm_id'] for arm in a['arms']}
        shift = row['statistic'] in {'shift_absolute', 'shift_signed'}
        if (row['left'] not in arms
                or row['statistic'] not in {'mean', 'paired_mean', 'paired_lower', 'paired_upper', 'shift_absolute', 'shift_signed'}
                or (row['metric'] is not None if shift else row['metric'] not in legacy.METRICS)
                or (not known and row['metric'] == 'tail_error')
                or (shift and a['missing_rule'] != 'complete_pairs')
                or (row['right'] is not None if row['statistic'] == 'mean' else row['right'] not in arms)):
            raise ArtifactValidationError('Probability output exceeds its registered truth or arm contract.')
    if sorted(row['key'] for row in outputs) != sorted(row['key'] for row in quantities):
        raise ArtifactValidationError('Every quantity must have one frozen output definition.')
    return deepcopy(parameters)


def _primary_arms(observations, population, arms):
    ids = {row['item_id'] for row in population}
    index = {}
    for row in observations:
        key = (row['item_id'], *(row[k] for k in SELECTOR_FIELDS))
        if key in index or key[0] not in ids:
            raise ValueError('Observation identity is duplicated or outside the population.')
        index[key] = row
    result = {}
    for arm in arms:
        selected = {}
        for item in population:
            values = []
            for member in arm['members']:
                row = index.get((item['item_id'], *(member[k] for k in SELECTOR_FIELDS)))
                if row is None or row.get('status') != 'completed':
                    continue
                try:
                    values.append(primary._probability(json.loads(row['model_content'])['probability'], 'Response probability'))
                except (KeyError, TypeError, ValueError):
                    continue
            selected[item['item_id']] = (None if len(values) < arm['minimum_valid_count'] else
                math.fsum(values) / len(values) if arm['aggregation'] == 'mean' else statistics.median(values))
        result[arm['arm_id']] = selected
    return result


def _reference_arms(observations, population, arms):
    # Independent nested selection and Decimal arithmetic; no primary selector.
    identities = set()
    ids = {item['item_id'] for item in population}
    for row in observations:
        key = tuple(row[k] for k in ('item_id', *SELECTOR_FIELDS))
        if key in identities or row['item_id'] not in ids:
            raise ValueError('Reference identity is duplicated or outside the population.')
        identities.add(key)
    result = {}
    with localcontext() as ctx:
        ctx.prec = 50
        for arm in arms:
            selected = {}
            for item in population:
                values = []
                for row in observations:
                    if row['item_id'] != item['item_id'] or row.get('status') != 'completed':
                        continue
                    if not any(all(row[k] == member[k] for k in SELECTOR_FIELDS) for member in arm['members']):
                        continue
                    try:
                        values.append(reference.probabilities([json.loads(row['model_content'])['probability']])[0])
                    except (KeyError, TypeError, ValueError):
                        continue
                values.sort()
                n = len(values)
                value = None
                if n >= arm['minimum_valid_count']:
                    value = (sum(values, Decimal(0)) / n if arm['aggregation'] == 'mean' else
                        values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2)
                selected[item['item_id']] = None if value is None else float(value)
            result[arm['arm_id']] = selected
    return result


def calculate(plan, observations, *, independent=False):
    p = validate(plan['oracle_parameters'], plan['critical_quantities'])
    return legacy._calculate(plan, observations, p, independent=independent,
        select_arms=_reference_arms if independent else _primary_arms,
        metrics={row['metric'] for row in p['outputs'] if row['metric'] is not None})


def registry(plan):
    from .api_analysis import ORACLE_REGISTRY_SCHEMA, _sha256_json
    p = validate(plan['oracle_parameters'], plan['critical_quantities'])
    selectors = sorted({tuple(m[k] for k in SELECTOR_FIELDS)
        for a in p['analyses'] for arm in a['arms'] for m in arm['members']})
    cases = []
    for name, pattern in [('endpoints', [0.0, 1.0]), ('unequal', [0.13, 0.79, 0.41]), ('missing', [None, 0.2, 0.8])]:
        rows = []
        for i, item in enumerate(p['population']):
            for j, selector in enumerate(selectors):
                value = pattern[(i + j) % len(pattern)]
                rows.append(dict(item_id=item['item_id'], **dict(zip(SELECTOR_FIELDS, selector)),
                    status='failed' if value is None else 'completed',
                    model_content=None if value is None else json.dumps(dict(probability=value))))
        cases.append(dict(name='harness-probability-v2-' + name, observations=rows,
            expected=calculate(plan, rows, independent=True)))
    for case in plan['external_validation_cases']:
        cases.append(dict(name='requested-' + case['name'], observations=case['observations'],
            expected=calculate(plan, case['observations'], independent=True)))
    body = dict(schema_version=ORACLE_REGISTRY_SCHEMA, registry_id=REGISTRY_ID, version=2,
        source='edara.probability_reference.v2', generated_at='2026-10-10T00:00:00Z',
        analysis_plan_sha256=_sha256_json(plan), cases=cases)
    return dict(body, registry_sha256=_sha256_json(body))
