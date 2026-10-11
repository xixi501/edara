"""A finite registry of probability analyses, driven by reviewed definitions."""
from copy import deepcopy
import json
import math

from edara.errors import ArtifactValidationError
from . import probability_statistics as primary, probability_reference as reference

REGISTRY_ID = 'probability-item-paired-v1'
SCHEMA = 'edara.probability-analysis/v1'
METRICS = {'brier', 'log_loss', 'decision_loss', 'tail_error'}
LOSS_FIELDS = {'threshold', 'false_negative_cost', 'false_positive_cost', 'log_clip_lower', 'log_clip_upper'}


def parameter_schema():
    """Registered representation for prospective authoring, not scientific acceptance."""
    from .proposal_part_contract import _object, _array, _nullable
    text = dict(type='string', minLength=1)
    number = dict(type='number')
    probability = dict(number, minimum=0, maximum=1)
    integer = dict(type='integer', minimum=0)
    arm = _object(dict(arm_id=text, condition_id=text, agent_id=text, round=integer,
        replicates=_array(integer, unique=True), aggregation=dict(text, enum=['mean', 'median']),
        minimum_valid_count=dict(type='integer', minimum=1)))
    analysis = _object(dict(analysis_id=text, arms=_array(arm, identity='arm_id'),
        loss=_object({k: number for k in sorted(LOSS_FIELDS)}), tail_cutoff=probability,
        band_width=number, membership=dict(text, enum=['before', 'generative']),
        missing_rule=dict(text, enum=['complete_pairs', 'frozen_penalties']),
        missing_penalties=_nullable(_object({k: number for k in sorted(METRICS)})),
        minimum_items=dict(type='integer', minimum=1), interpretation=text,
        interval=_object(dict(confidence_level=probability,
            quantile_method=dict(text, enum=['linear']), resample_indices=dict(type='object')))))
    output = _object(dict(key=text, analysis_id=text,
        statistic=dict(text, enum=['mean', 'paired_mean', 'paired_lower', 'paired_upper',
            'shift_absolute', 'shift_signed']), metric=_nullable(dict(text, enum=sorted(METRICS))),
        left=text, right=_nullable(text)))
    return _object(dict(schema_version=dict(text, enum=[SCHEMA]),
        input_field=dict(text, enum=['model_content.probability']),
        population=_array(_object(dict(item_id=text, outcome=dict(type='integer', enum=[0, 1]),
            generative_probability=probability)), identity='item_id'),
        analyses=_array(analysis, identity='analysis_id'), outputs=_array(output, identity='key')))


def validate_authoring_shape(parameters):
    from .proposal_part_contract import _check, PartContractError
    issues = []
    _check(parameters, parameter_schema(), '/analysis_plan/oracle_parameters', 'analysis', issues)
    if issues:
        raise PartContractError(issues)


def _exact(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ArtifactValidationError('Probability analysis definition fields differ: ' + str(sorted(fields)))


def validate(parameters, quantities):
    _exact(parameters, {'schema_version','input_field','population','analyses','outputs'})
    if parameters['schema_version'] != SCHEMA or parameters['input_field'] != 'model_content.probability':
        raise ArtifactValidationError('Probability analysis requires its version and actual probability response field.')
    population = parameters['population']
    if not isinstance(population, list) or not population:
        raise ArtifactValidationError('Probability analysis needs its frozen item population.')
    ids = []
    for item in population:
        _exact(item, {'item_id','outcome','generative_probability'})
        if not isinstance(item['item_id'],str) or not item['item_id']:
            raise ArtifactValidationError('Probability population item identity is invalid.')
        ids.append(item['item_id'])
        if type(item['outcome']) is not int or item['outcome'] not in {0,1}:
            raise ArtifactValidationError('Probability outcomes must be frozen binary labels.')
        primary._probability(item['generative_probability'], 'Generative probability')
    if len(set(ids)) != len(ids):
        raise ArtifactValidationError('Probability population repeats an item.')
    analyses = parameters['analyses']
    if not isinstance(analyses,list) or not analyses:
        raise ArtifactValidationError('Probability analysis definitions are missing.')
    seen = set()
    for analysis in analyses:
        _exact(analysis, {'analysis_id','arms','loss','tail_cutoff','band_width','membership',
            'missing_rule','missing_penalties','minimum_items','interval','interpretation'})
        name = analysis['analysis_id']
        if not isinstance(name,str) or not name or name in seen:
            raise ArtifactValidationError('Probability analysis IDs must be distinct.')
        seen.add(name)
        _exact(analysis['loss'], LOSS_FIELDS)
        primary.probability_losses([], [], **analysis['loss'])
        primary.tail_probability_error([], [], cutoff=analysis['tail_cutoff'])
        if (type(analysis['band_width']) not in {int,float} or not math.isfinite(analysis['band_width'])
                or analysis['band_width'] <= 0 or analysis['membership'] not in {'before','generative'}
                or analysis['missing_rule'] not in {'complete_pairs','frozen_penalties'}
                or type(analysis['minimum_items']) is not int or analysis['minimum_items'] < 1
                or not isinstance(analysis['interpretation'],str) or not analysis['interpretation'].strip()):
            raise ArtifactValidationError('Probability selection, missingness or undefined-result interpretation is absent.')
        primary.aggregate_probability_observations([], item_ids=ids, arms=analysis['arms'], probability_field='probability')
        if analysis['missing_rule'] == 'complete_pairs':
            if analysis['missing_penalties'] is not None:
                raise ArtifactValidationError('Complete pairs cannot hide penalties.')
        else:
            _exact(analysis['missing_penalties'], METRICS)
            for value in analysis['missing_penalties'].values():
                primary._finite(value, 'Frozen missing metric penalty')
        interval = analysis['interval']
        _exact(interval, {'confidence_level','quantile_method','resample_indices'})
        if (not isinstance(interval['resample_indices'], dict) or interval['quantile_method'] != 'linear'
                or type(interval['confidence_level']) not in {int,float} or not 0 < interval['confidence_level'] < 1):
            raise ArtifactValidationError('Probability intervals need frozen whole-item resampling definitions.')
        for size, draws in interval['resample_indices'].items():
            if not isinstance(size,str) or not size.isdigit() or str(int(size)) != size or int(size) < 1:
                raise ArtifactValidationError('Resampling draws must name their included item count.')
            primary.mean_bootstrap_interval([0.0]*int(size), draws,
                confidence_level=interval['confidence_level'], quantile_method=interval['quantile_method'])
    outputs = parameters['outputs']
    if not isinstance(outputs,list) or not outputs:
        raise ArtifactValidationError('Probability analysis output definitions are missing.')
    by_id = {a['analysis_id']:a for a in analyses}
    for row in outputs:
        _exact(row, {'key','analysis_id','statistic','metric','left','right'})
        analysis = by_id.get(row['analysis_id'])
        arms = set() if analysis is None else {a['arm_id'] for a in analysis['arms']}
        shift = row['statistic'] in {'shift_absolute','shift_signed'}
        if (row['left'] not in arms or row['statistic'] not in {'mean','paired_mean','paired_lower','paired_upper','shift_absolute','shift_signed'}
                or (row['metric'] is not None if shift else row['metric'] not in METRICS)
                or (shift and analysis['missing_rule'] != 'complete_pairs')
                or (row['statistic'] == 'mean' and row['right'] is not None)
                or (row['statistic'] != 'mean' and row['right'] not in arms)):
            raise ArtifactValidationError('Probability output names an unsupported operation or arm.')
    if sorted(row['key'] for row in outputs) != sorted(row['key'] for row in quantities):
        raise ArtifactValidationError('Every registered result needs exactly one frozen probability definition.')
    return deepcopy(parameters)


def _reference_arms(observations, population, arms):
    """Independent selection and Decimal aggregation; no primary selector is called."""
    from decimal import Decimal, localcontext
    ids = {item['item_id'] for item in population}
    index = {}
    for row in observations:
        key = (row['item_id'],row['condition_id'],row['agent_id'],row['round'],row['replicate'])
        if key in index or key[0] not in ids:
            raise ValueError('Reference observation identity is duplicated or outside the population.')
        index[key] = row
    result = {}
    with localcontext() as context:
        context.prec = 50
        for arm in arms:
            selected = {}
            for item in population:
                values = []
                for replicate in arm['replicates']:
                    row = index.get((item['item_id'],arm['condition_id'],arm['agent_id'],arm['round'],replicate))
                    if row is None or row.get('status') != 'completed':
                        continue
                    try:
                        value = reference.probabilities([json.loads(row['model_content'])['probability']])[0]
                    except (KeyError,ValueError,TypeError):
                        continue
                    values.append(value)
                values.sort()
                n = len(values)
                value = None
                if n >= arm['minimum_valid_count']:
                    value = (sum(values,Decimal(0))/n if arm['aggregation']=='mean' else
                        values[n//2] if n%2 else (values[n//2-1]+values[n//2])/2)
                selected[item['item_id']] = None if value is None else float(value)
            result[arm['arm_id']] = selected
    return result


def calculate(plan, observations, *, independent=False):
    p = validate(plan['oracle_parameters'], plan['critical_quantities'])
    return _calculate(plan, observations, p, independent=independent)


def _calculate(plan, observations, p, *, independent=False, select_arms=None, metrics=METRICS):
    population = p['population']; ids = [i['item_id'] for i in population]
    truth = {i['item_id']:i for i in population}
    results = {}
    for analysis in p['analyses']:
        if select_arms is not None:
            arms = select_arms(observations, population, analysis['arms'])
        elif independent:
            arms = _reference_arms(observations,population,analysis['arms'])
        else:
            aggregated = primary.aggregate_probability_observations(observations,item_ids=ids,
                arms=analysis['arms'],probability_field='probability')
            arms = {name:{key:row['value'] for key,row in arm['items'].items()} for name,arm in aggregated.items()}
        losses = reference.losses if independent else primary.probability_losses
        pair = reference.paired_comparison if independent else primary.paired_metric_comparison
        interval = reference.interval if independent else primary.mean_bootstrap_interval
        shift = reference.concentration if independent else primary.shift_concentration
        metric_names = metrics
        losses_by_arm = {}
        for name, probabilities in arms.items():
            losses_by_arm[name] = {metric:{} for metric in metric_names}
            for key, probability in probabilities.items():
                values = (losses([probability],[truth[key]['outcome']],**analysis['loss']) if probability is not None else {})
                for metric in metric_names:
                    losses_by_arm[name][metric][key] = (None if probability is None else
                        (reference.tail_error if independent else primary.tail_probability_error)([probability],
                            [truth[key]['generative_probability']],cutoff=analysis['tail_cutoff'])['value']
                        if metric=='tail_error' else values[metric][0])
        for definition in p['outputs']:
            if definition['analysis_id'] != analysis['analysis_id']:
                continue
            statistic, metric = definition['statistic'], definition['metric']
            left,right = definition['left'],definition['right']
            subset = [key for key in ids if metric!='tail_error' or truth[key]['generative_probability'] < analysis['tail_cutoff']]
            value, n, reason = None, 0, 'empty_tail_subset' if not subset else None
            if statistic.startswith('shift_'):
                included = [key for key in ids if arms[left][key] is not None and arms[right][key] is not None]
                n = len(included)
                calculated = shift([arms[left][key] for key in included],[arms[right][key] for key in included],
                    membership_probabilities=[arms[left][key] if analysis['membership']=='before' else
                        truth[key]['generative_probability'] for key in included],
                    threshold=analysis['loss']['threshold'],width=analysis['band_width'])
                result = calculated[statistic.split('_')[1]]
                value,reason = result['value'],result['missing_reason']
            elif subset:
                a = {key:losses_by_arm[left][metric][key] for key in subset}
                b = {key:0.0 if right is None else losses_by_arm[right][metric][key] for key in subset}
                penalty = None if analysis['missing_penalties'] is None else analysis['missing_penalties'][metric]
                paired = pair(a,b,item_ids=subset,missing_rule=analysis['missing_rule'],
                    left_penalties=None if penalty is None else {key:penalty for key in subset if a[key] is None},
                    right_penalties=None if penalty is None else {key:penalty for key in subset if b[key] is None})
                value,n,reason = paired['estimate'],paired['n'],paired['missing_reason']
                if statistic in {'paired_lower','paired_upper'} and n >= analysis['minimum_items']:
                    frozen = analysis['interval']; draws = frozen['resample_indices'].get(str(n))
                    if draws is None:
                        value,reason = None,'no_frozen_resamples_for_included_count'
                    else:
                        result = interval([paired['differences'][key] for key in sorted(paired['differences'])],draws,
                            confidence_level=frozen['confidence_level'],quantile_method=frozen['quantile_method'])
                        value = result['lower' if statistic=='paired_lower' else 'upper']
            if n < analysis['minimum_items'] and reason is None:
                value,reason = None,'insufficient_items'
            results[definition['key']] = dict(value=value,n=n,missing_reason=reason)
    from .api_analysis import RESULT_SCHEMA, validate_result
    return validate_result(dict(schema_version=RESULT_SCHEMA, quantities=[dict(key=row['key'],unit=row['unit'],
        **results[row['key']]) for row in plan['critical_quantities']], limitations=[]))


def registry(plan):
    from .api_analysis import ORACLE_REGISTRY_SCHEMA, _sha256_json
    p = validate(plan['oracle_parameters'],plan['critical_quantities'])
    patterns = [('endpoints',[0.0,1.0]),('unequal',[0.13,0.79,0.41]),('missing',[None,0.2,0.8])]
    cases = []
    selectors = {(a['condition_id'],a['agent_id'],a['round'],replicate) for analysis in p['analyses']
        for a in analysis['arms'] for replicate in a['replicates']}
    for name, pattern in patterns:
        rows = []
        for i,item in enumerate(p['population']):
            for j,(condition,agent,round_number,replicate) in enumerate(sorted(selectors)):
                value = pattern[(i+j)%len(pattern)]
                rows.append(dict(item_id=item['item_id'],condition_id=condition,agent_id=agent,round=round_number,
                    replicate=replicate,status='failed' if value is None else 'completed',
                    model_content=None if value is None else json.dumps(dict(probability=value))))
        cases.append(dict(name='harness-probability-'+name,observations=rows,expected=calculate(plan,rows,independent=True)))
    for case in plan['external_validation_cases'] or ():
        cases.append(dict(name='requested-'+case['name'],observations=case['observations'],
            expected=calculate(plan,case['observations'],independent=True)))
    body = dict(schema_version=ORACLE_REGISTRY_SCHEMA,registry_id=REGISTRY_ID,version=1,
        source='edara.probability_reference.v1',generated_at='2026-10-04T00:00:00Z',
        analysis_plan_sha256=_sha256_json(plan),cases=cases)
    return dict(body,registry_sha256=_sha256_json(body))
