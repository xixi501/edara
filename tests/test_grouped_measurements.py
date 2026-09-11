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


@pytest.mark.parametrize('bad_row', ['candidate,0.9,0', 'candidate,0.9,0,1,extra'])
def test_generated_case_csv_reports_wrong_width_without_repair(bad_row):
    from edara.agent.measurement_skills import validate_case_csv
    case = dict(case_id='missing-separator', raw_files=[dict(path='raw.csv',
        content='condition,r,sample,error\n'+bad_row+'\n')])
    original = deepcopy(case)
    with pytest.raises(ArtifactValidationError, match='row 2: expected 4 fields, got'):
        validate_case_csv(case, measurement_payload()['raw_tables'])
    assert case == original


def test_generated_case_csv_preserves_empty_parameter_and_quoted_cell():
    from edara.agent.measurement_skills import validate_case_csv
    case = dict(case_id='quoted', raw_files=[dict(path='raw.csv',
        content='condition,r,sample,error\n"candidate, extra",,0,1\n')])
    validate_case_csv(case, measurement_payload()['raw_tables'])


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


def test_compact_axes_expand_to_the_same_cells_and_sample_checks():
    from edara.agent.grouped_measurements import expanded_groups
    from edara.agent.experiment_checker import calculation_queries
    explicit=measurement_payload();compact=deepcopy(explicit)
    grid={'condition':['baseline','candidate'],'r':['0.9','1.0']}
    for spec in compact['metrics']:spec['groups']=[dict(dimensions=grid,expected_count=2)]
    compact['raw_tables'][0]['groups']=[dict(where=grid,expected_count=2)]
    validate_plan_payload(compact)
    assert len(list(expanded_groups(compact['metrics'][0]['groups'])))==4
    assert calculation_queries({'payload':compact})==calculation_queries({'payload':explicit})
    reported=measurements(explicit)+measurements(explicit,'maximum')
    assert compare_grouped_results(compact,reported,measurements(explicit))==compare_grouped_results(explicit,reported,measurements(explicit))
    assert check_raw_tables(compact,raw_data())==[]
    missing=raw_data();missing['raw.csv']=missing['raw.csv'].replace(b'candidate,1.0,1,2\n',b'')
    assert any('sample count' in error for error in check_raw_tables(compact,missing))
    compact['metrics'][0]['groups'].append(deepcopy(explicit['metrics'][0]['groups'][0]))
    with pytest.raises(ArtifactValidationError,match='repeats'):
        validate_plan_payload(compact)


def test_review_cannot_invent_dimensions_missing_from_its_plan():
    from edara.agent.grouped_measurements import PLAN_SCHEMA,PLAN_REVIEW_SCHEMA,validate_review_coverage
    from edara.agent.experiment_cycle import _content_id
    plan={'schema_version':PLAN_SCHEMA,'payload':measurement_payload()}
    rows=deepcopy(measurements(plan['payload']))
    body=dict(schema_version=PLAN_REVIEW_SCHEMA,source_state_ref={'schema_version':'edara.agent-state-ref/v2',
        'run_id':'11111111-1111-1111-1111-111111111111','sequence':0,'sha256':'a'*64},measurement_plan_sha256='a'*64,
        execution_card_sha256='b'*64,design_origin_sha256='c'*64,reviewer_identity={
        'adapter_id':'review','model_id':'review-model','provider_endpoint_id':'review-endpoint'},
        reviewer_receipt_sha256='d'*64,verdict='accepted',issues=[],created_at='2026-09-11T00:00:00Z',
        validation_cases=[dict(case_id='known',explanation='Independent hand calculation.',
            raw_files=[dict(path='raw.csv',content=raw_data()['raw.csv'].decode())],expected_measurements=rows)])
    review=dict(body,review_id=_content_id('measurement-review',body))
    validate_review_coverage(review,plan)
    # The sample count of a calculation example can shrink, its scientific cell cannot move.
    rows[0]['sample_count']=1
    review=dict(body,review_id=_content_id('measurement-review',body));validate_review_coverage(review,plan)
    rows[0]['dimensions']['r']='invented-value'
    review=dict(body,review_id=_content_id('measurement-review',body))
    with pytest.raises(ArtifactValidationError,match='dimensions are absent'):
        validate_review_coverage(review,plan)


def test_nonnumerical_execution_rules_do_not_invent_numeric_dependencies():
    plan=measurement_payload()
    plan['decision_rules'].append(dict(rule_id='resource_ready',kind='execution_validity',
        statement='Actual execution must stay within the reviewed memory and time budget.',required_metrics=[]))
    validate_plan_payload(plan)
    assert critical_specifications(plan)=={'rmse::value'}
    plan['decision_rules'][-1]['kind']='claim'
    with pytest.raises(ArtifactValidationError,match='resource_ready.*at least one'):
        validate_plan_payload(plan)
    plan['decision_rules'][-1].update(kind='execution_validity',required_metrics=[])
    plan['metrics'][0]['depends_on']=['missing::value']
    plan['decision_rules'][0]['required_metrics'].append('maximum::value')
    with pytest.raises(ArtifactValidationError) as failure:
        validate_plan_payload(plan)
    assert 'rmse::value.depends_on' in str(failure.value)
    assert 'missing::value' in str(failure.value)
    assert 'decision_rules[claim]' in str(failure.value)
    assert 'maximum::value' in str(failure.value)


def test_auxiliary_calculation_preserves_every_original_card_metric():
    from edara.agent.grouped_measurements import PLAN_SCHEMA,validate_plan_card
    from edara.agent.experiment_cycle import _content_id
    from edara.agent.skill_contracts import canonical_sha256
    payload=measurement_payload()
    helper=dict(deepcopy(payload['metrics'][1]),metric='theory')
    payload['metrics'].append(helper);payload['metrics'][0]['depends_on']=['theory::value']
    card=dict(method_sha256='b'*64,experiment_plan_sha256='c'*64,
        measurements=[{'metric':'rmse'},{'metric':'maximum'}])
    body=dict(schema_version=PLAN_SCHEMA,source_state_ref={'schema_version':'edara.agent-state-ref/v2',
        'run_id':'11111111-1111-1111-1111-111111111111','sequence':0,'sha256':'a'*64},
        execution_card_sha256=canonical_sha256(card),method_sha256='b'*64,experiment_plan_sha256='c'*64,
        design_origin_sha256='d'*64,resource_summary_sha256='e'*64,proposer_receipt_sha256='f'*64,
        payload=payload,created_at='2026-09-11T00:00:00Z')
    plan=dict(body,plan_id=_content_id('measurement-plan',body));validate_plan_card(plan,card)
    assert 'theory::value' in critical_specifications(payload)
    payload['metrics']=[s for s in payload['metrics'] if s['metric']!='maximum']
    plan=dict(body,plan_id=_content_id('measurement-plan',body))
    with pytest.raises(ArtifactValidationError,match='omits.*maximum'):
        validate_plan_card(plan,card)
