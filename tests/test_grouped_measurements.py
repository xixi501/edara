"""Grouped metric identity, required dependency closure and raw-data integrity."""
from copy import deepcopy
import json

import pytest

from edara.errors import ArtifactValidationError
from edara.agent.grouped_measurements import (
    GROUPED_OUTPUT_SCHEMA, check_raw_tables, compare_grouped_results,
    critical_specifications, parse_grouped_output, validate_plan_payload,
)


def measurement_payload():
    groups = [dict(dimensions={'condition': c, 'r': r}, expected_count=2)
              for c in ('baseline', 'candidate') for r in ('0.9', '1.0')]
    common = dict(component='value', unit='error', definition='Root mean square of original error.',
                  groups=groups, depends_on=[], absolute_tolerance=1e-10,
                  relative_tolerance=1e-8, undefined_reason=None)
    return dict(raw_tables=[dict(path='raw.csv', columns=[
        dict(name=n, meaning=n, unit='1', kind='measurement' if n == 'error' else 'parameter')
        for n in ('condition', 'r', 'sample', 'error')], sample_key=['condition', 'r', 'sample'],
        groups=[dict(where=g['dimensions'], expected_count=2) for g in groups],
        pairing=[dict(group_columns=['r'], sample_columns=['sample'],
                      condition_column='condition', conditions=['baseline', 'candidate'])])],
        metrics=[dict(common, metric='rmse', purpose='decision'),
                 dict(common, metric='maximum', purpose='descriptive')],
        decision_rules=[dict(rule_id='claim', kind='claim', statement='Compare declared RMSE groups.',
                             required_metrics=['rmse::value'])])


def measurements(payload, metric='rmse'):
    spec = next(s for s in payload['metrics'] if s['metric'] == metric)
    return [dict(metric=metric, component='value', dimensions=g['dimensions'], value=float(i+1),
                 unit='error', sample_count=2, undefined_reason=None) for i, g in enumerate(spec['groups'])]


def raw_data():
    return {'raw.csv': ('condition,r,sample,error\n' + ''.join(
        f'{c},{r},{n},{n+1}\n' for c in ('baseline', 'candidate')
        for r in ('0.9', '1.0') for n in range(2))).encode()}


def test_multiple_conditions_survive_with_descriptive_results_unchecked():
    plan = validate_plan_payload(measurement_payload())
    rows = measurements(plan) + measurements(plan, 'maximum')
    parsed = parse_grouped_output(json.dumps(dict(schema_version=GROUPED_OUTPUT_SCHEMA, measurements=rows)))
    result = compare_grouped_results(plan, parsed, measurements(plan), raw_errors=check_raw_tables(plan, raw_data()))
    assert result['valid']
    assert [c['status'] for c in result['checks']].count('verified') == 4
    assert [c['status'] for c in result['checks']].count('not_checked') == 4


@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'unit', 'sample_count', 'wrong_value', 'extra'])
def test_group_corruption_is_not_a_scientific_negative(mutation):
    plan = measurement_payload()
    reported = measurements(plan) + measurements(plan, 'maximum')
    checked = measurements(plan)
    if mutation == 'missing':
        checked.pop()
    elif mutation == 'duplicate':
        reported.append(deepcopy(reported[0]))
    elif mutation == 'unit':
        reported[0]['unit'] = 'percent'
    elif mutation == 'sample_count':
        checked[0]['sample_count'] = 1
    elif mutation == 'wrong_value':
        reported[0]['value'] += 0.1
    else:
        reported[0]['dimensions'] = {'condition': 'unknown', 'r': '0.9'}
    assert not compare_grouped_results(plan, reported, checked)['valid']


def test_key_dependencies_are_checked_even_if_descriptively_labelled():
    plan = measurement_payload()
    plan['metrics'][0]['depends_on'] = ['maximum::value']
    validate_plan_payload(plan)
    assert critical_specifications(plan) == {'rmse::value', 'maximum::value'}
    assert not compare_grouped_results(plan, measurements(plan) + measurements(plan, 'maximum'), measurements(plan))['valid']
    plan['metrics'][0]['purpose'] = 'descriptive'
    with pytest.raises(ArtifactValidationError, match='downgraded'):
        validate_plan_payload(plan)


def test_raw_counts_duplicate_keys_and_pairing_are_independent_of_aggregates():
    plan = measurement_payload()
    assert not check_raw_tables(plan, raw_data())
    raw = raw_data()
    raw['raw.csv'] = raw['raw.csv'].replace(b'candidate,0.9,1,2', b'candidate,0.9,0,2')
    errors = check_raw_tables(plan, raw)
    assert any('duplicate sample identity' in e for e in errors)
    assert any('paired samples' in e for e in errors)
    raw = raw_data()
    raw['raw.csv'] += b'candidate,1.2,9,3\n'
    assert any('outside' in e for e in check_raw_tables(plan, raw))


def test_undefined_and_nonfinite_values_cannot_silently_become_zero():
    plan = measurement_payload()
    rows = measurements(plan) + measurements(plan, 'maximum')
    rows[0]['value'] = float('nan')
    with pytest.raises(ArtifactValidationError, match='finite'):
        parse_grouped_output(json.dumps(dict(schema_version=GROUPED_OUTPUT_SCHEMA, measurements=rows)))
    rows[0].update(value=None, undefined_reason='zero denominator')
    assert not compare_grouped_results(plan, rows, measurements(plan))['valid']
    plan['metrics'][0]['undefined_reason'] = 'zero denominator'
    independent = measurements(plan)
    independent[0].update(value=None, undefined_reason='zero denominator')
    assert compare_grouped_results(plan, rows, independent)['valid']


def test_repeated_checker_error_keeps_history_and_stops_identical_retry():
    from edara.agent.proposal_capability_routing import measurement_retry_allowed
    plan={'execution_card_sha256':'a'*64,'payload':measurement_payload()}
    values={'plan':plan}
    attempts=[]
    for i in range(3):
        values[str(i)]={'measurement_plan_sha256':'plan','validation_runs':[{'comparison':{'valid':False,'errors':['same missing column']}}]}
        attempts.append({'skill_invocation':{'invocation_id':str(i),'capability_id':'experiment.checker.generate'},
            'skill_result':{'status':'completed','outputs':{'checker_sha256':str(i),'checks_passed':False}}})
    assert measurement_retry_allowed(attempts[:1],attempts[1],values.__getitem__)
    assert not measurement_retry_allowed(attempts[:2],attempts[2],values.__getitem__)
    values['2']['validation_runs'][0]['comparison']['errors']=['different remaining issue']
    assert measurement_retry_allowed(attempts[:2],attempts[2],values.__getitem__)
