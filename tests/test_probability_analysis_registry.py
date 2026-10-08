from copy import deepcopy
import pytest
from edara.agent import api_analysis as api, probability_analysis as probability


def plan():
    arms = [dict(arm_id=name,condition_id=name,agent_id='judge',round=0,
        replicates=[0,1],aggregation='mean',minimum_valid_count=1) for name in ('a','b')]
    outputs = [dict(key=metric,analysis_id='main',statistic='mean',metric=metric,left='a',right=None)
               for metric in sorted(probability.METRICS)]
    outputs += [dict(key=kind,analysis_id='main',statistic=kind,metric=None if kind.startswith('shift_') else 'brier',left='a',right='b')
        for kind in ('paired_mean','paired_lower','paired_upper','shift_absolute','shift_signed')]
    definition = dict(schema_version=probability.SCHEMA,input_field='model_content.probability',
        population=[dict(item_id='x',outcome=0,generative_probability=0.1),
                    dict(item_id='y',outcome=1,generative_probability=0.7)],
        analyses=[dict(analysis_id='main',arms=arms,
            loss=dict(threshold=0.5,false_negative_cost=3,false_positive_cost=2,log_clip_lower=0.001,log_clip_upper=0.999),
            tail_cutoff=0.2,band_width=0.3,membership='before',missing_rule='complete_pairs',missing_penalties=None,
            minimum_items=1,interval=dict(confidence_level=0.8,quantile_method='linear',
                resample_indices={'1':[[0]],'2':[[0,0],[0,1],[1,1]]}),
            interpretation='Empty subsets and insufficient items remain undefined; no effect claim follows.')],outputs=outputs)
    return dict(schema_version=api.PLAN_SCHEMA_V2,oracle_registry_id=probability.REGISTRY_ID,oracle_parameters=definition,
        question='Compare probability judgments',unit_of_analysis='item',metrics='Frozen proper scores and losses',
        comparisons='Item-paired a minus b',uncertainty='Frozen whole-item percentile resampling',missing_data_rule='Complete pairs',
        critical_quantities=[dict(key=row['key'],definition='Frozen '+row['key'],unit='dimensionless',
            absolute_tolerance=1e-10,relative_tolerance=1e-10) for row in outputs],external_validation_cases=[])


def test_registered_metrics_match_independent_reference_and_detect_wrong_answers():
    frozen = plan()
    assert api.oracle_capability(frozen)['supported']
    registry = api.fixed_oracle_registry(frozen)
    api.validate_oracle_registry(registry)
    for case in registry['cases']:
        result = probability.calculate(frozen,case['observations'])
        assert api.compare_results(frozen,result,case['expected'],known_case=True)['passed']
    result = probability.calculate(frozen,registry['cases'][1]['observations'])
    wrong = deepcopy(result)
    wrong['quantities'][0]['value'] += 0.1
    assert not api.compare_results(frozen,wrong,result,known_case=True)['passed']


def test_probability_selectors_missingness_and_frozen_sensitivity():
    frozen = plan()
    case = api.fixed_oracle_registry(frozen)['cases'][1]
    rows = deepcopy(case['observations'])
    for row in rows:
        row['agent_id'] = 'critic'
    result = probability.calculate(frozen,rows)
    assert all(q['value'] is None for q in result['quantities'])
    assert api.compare_results(frozen,result,probability.calculate(frozen,rows,independent=True),known_case=True)['passed']
    with pytest.raises(ValueError,match='duplicated'):
        probability.calculate(frozen,case['observations']+[case['observations'][0]])
    missing = deepcopy(frozen)
    missing['oracle_parameters']['analyses'][0]['missing_rule'] = 'frozen_penalties'
    missing['oracle_parameters']['analyses'][0]['missing_penalties'] = dict.fromkeys(probability.METRICS,1.0)
    assert not api.oracle_capability(missing)['supported']
    missing['oracle_parameters']['outputs'] = [row for row in missing['oracle_parameters']['outputs'] if not row['statistic'].startswith('shift_')]
    missing['critical_quantities'] = [row for row in missing['critical_quantities'] if not row['key'].startswith('shift_')]
    expected = probability.calculate(missing,rows,independent=True)
    assert api.compare_results(missing,probability.calculate(missing,rows),expected,known_case=True)['passed']
    malformed = deepcopy(frozen)
    del malformed['oracle_parameters']['analyses'][0]['loss']['threshold']
    assert not api.oracle_capability(malformed)['supported']


def test_legacy_mean_capability_bytes_stay_unchanged():
    from test_api_analysis import plan as old_plan
    frozen = old_plan()
    assert api.oracle_capability(frozen) == dict(supported=True,registry_id='mean-judgment-v1',
        supported_registry_ids=['mean-judgment-v1'],required_quantity_keys=['mean'],reason=None)
