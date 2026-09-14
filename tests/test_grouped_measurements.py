"""Grouped metric identity, required dependency closure and raw-data integrity."""
from copy import deepcopy
import json

import pytest

from edara.errors import ArtifactValidationError
from edara.agent.grouped_measurements import (
    GROUPED_OUTPUT_SCHEMA, check_raw_tables, compare_grouped_results,
    critical_specifications, parse_grouped_output, validate_plan_payload,
)


def test_noop_plan_check_allows_changed_design_or_resource_context():
    from edara.agent.measurement_revision import validate_plan_revision
    from edara.agent.skill_contracts import canonical_sha256
    payload=measurement_payload()
    inputs={k:{'identity':k} for k in ('execution_card','experiment_plan','method','design_origin','resource_summary')}
    inputs['previous_measurement_plan']=dict(payload=deepcopy(payload),
        **{k+'_sha256':canonical_sha256(v) for k,v in inputs.items()})
    with pytest.raises(ArtifactValidationError,match='no content change'):
        validate_plan_revision(deepcopy(payload),inputs)
    for key in ('method','resource_summary'):
        changed=deepcopy(inputs);changed[key]['revision']='new context'
        assert validate_plan_revision(payload,changed)==payload


def test_adopted_plan_revision_compares_bound_materials_not_receipt_identity():
    from edara.agent.measurement_revision import validate_plan_revision
    from edara.agent.skill_contracts import canonical_sha256
    from edara.agent.experiment_input import ADOPTION_SCHEMA
    payload=measurement_payload()
    origin=dict(schema_version=ADOPTION_SCHEMA,adoption_id='old',input_bundle_sha256='a'*64,
        mapping={k:dict(original_sha256='b'*64,current_sha256='b'*64)
                 for k in ('candidate','evidence_view','execution_card','experiment_plan','method')},
        original_review_sha256='c'*64)
    inputs={k:{'identity':k} for k in ('execution_card','experiment_plan','method','resource_summary')}
    inputs['design_origin']=origin
    previous=dict(payload=deepcopy(payload),**{k+'_sha256':canonical_sha256(v) for k,v in inputs.items()})
    inputs['previous_measurement_plan']=previous
    inputs['design_origin']=dict(deepcopy(origin),adoption_id='new',input_bundle_sha256='d'*64)
    def read(sha):
        assert sha==previous['design_origin_sha256']
        return origin
    # Frozen v4 did not compare adoption materials; its old audit stays unchanged.
    assert validate_plan_revision(payload,inputs)==payload
    with pytest.raises(ArtifactValidationError,match='no content change'):
        validate_plan_revision(payload,inputs,read_previous_origin=read)
    for key in ('candidate','evidence_view','method'):
        changed=deepcopy(inputs)
        changed['design_origin']['mapping'][key]['current_sha256']='e'*64
        assert validate_plan_revision(payload,changed,read_previous_origin=read)==payload
    changed=deepcopy(inputs);changed['design_origin']['original_review_sha256']='f'*64
    assert validate_plan_revision(payload,changed,read_previous_origin=read)==payload
    changed=deepcopy(inputs);changed['resource_summary']['revision']='different available resources'
    assert validate_plan_revision(payload,changed,read_previous_origin=read)==payload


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


def test_calculation_diagnostics_separate_count_unit_and_numerical_precision():
    from edara.agent.experiment_checker import compare_calculation_case,repair_comparison
    payload=measurement_payload()
    plan=dict(payload=payload,execution_card_sha256='a'*64)
    expected=measurements(payload)
    case=dict(case_id='original',raw_files=[dict(path='raw.csv',content=raw_data()['raw.csv'].decode())],expected_measurements=expected)
    actual=deepcopy(expected)
    actual[0].update(value=7.0,sample_count=6,unit='wrong')
    result=compare_calculation_case(plan,case,actual,[])
    assert {d['kind'] for d in result['diagnostics']}=={'numeric','sample_count','unit'}
    assert result==compare_calculation_case(plan,dict(case,case_id='renamed'),actual,[])
    repaired=repair_comparison(result)
    assert all(not {'expected','absolute_error','expected_reason'} & set(d) for d in repaired['diagnostics'])
    precise=deepcopy(expected)
    precise[0]['value']+=1e-15
    assert compare_calculation_case(plan,case,precise,[])['valid']
    payload['metrics'][0].update(absolute_tolerance=0,relative_tolerance=0)
    assert not compare_calculation_case(plan,case,precise,[])['valid']


def test_calculation_diagnostics_report_invalid_case_and_missing_group():
    from edara.agent.experiment_checker import compare_calculation_case
    payload=measurement_payload()
    case=dict(case_id='bad',raw_files=[dict(path='raw.csv',content='condition,r,sample,error\na,1,0\n')],
              expected_measurements=measurements(payload))
    result=compare_calculation_case(dict(payload=payload,execution_card_sha256='a'*64),case,[],[])
    assert {d['kind'] for d in result['diagnostics']}=={'input_format','missing_group'}


def test_case_re_review_keeps_unaffected_part_provenance():
    from edara.agent.measurement_skills import merge_review_parts,review_parts
    from edara.agent.measurement_revision import part_sources
    from edara.agent.grouped_measurements import PLAN_SCHEMA
    payload=measurement_payload()
    payload['metrics'][1]['purpose']='decision'
    raw=[dict(path='raw.csv',content=raw_data()['raw.csv'].decode())]
    maximum=dict(case_id='part-1:max',explanation='Hand-computable maxima.',raw_files=raw,expected_measurements=measurements(payload,'maximum'))
    rmse=dict(case_id='part-2:rmse',explanation='Hand-computable RMSE.',raw_files=raw,expected_measurements=measurements(payload))
    previous=dict(validation_cases=[maximum,rmse],part_sources=[dict(part=p,receipt_sha256=str(i+1)*64)
        for i,p in enumerate(['design','maximum::value','rmse::value'])])
    inputs=dict(revision_protocol=True,measurement_plan=dict(schema_version=PLAN_SCHEMA,payload=payload),method={},experiment_plan={},
        previous_case_review=previous,previous_case_review_sha256='a'*64,
        case_failures=[dict(case=rmse,comparison=dict(diagnostics=[dict(problem_id='b'*64,kind='numeric')]))])
    assert review_parts(inputs)==['design','rmse::value']
    accepted=dict(verdict='accepted',issues=[],validation_cases=[],dispositions=[])
    corrected=dict(accepted,validation_cases=[dict(rmse,case_id='corrected')],dispositions=[
        dict(problem_id='b'*64,action='case_corrected',reason='Derive from the raw values; the previous printed reference was rounded.')])
    result=merge_review_parts(inputs,[accepted,corrected])
    assert result['validation_cases'][0]==maximum
    sources=part_sources(inputs,['c'*64,'d'*64])
    assert sources[1]==dict(part='maximum::value',source_review_sha256='a'*64,receipt_sha256='2'*64)
    with pytest.raises(ArtifactValidationError,match='omitted'):
        merge_review_parts(inputs,[accepted,dict(corrected,dispositions=[])])
    wrong=deepcopy(corrected)
    wrong['dispositions'][0]['problem_id']='feedback-format-error'
    with pytest.raises(ArtifactValidationError,match='Allowed case problem IDs') as error:
        merge_review_parts(inputs,[accepted,wrong])
    assert 'b'*64 in str(error.value)


def test_case_re_review_scopes_raw_examples_to_calculation_requests():
    from edara.agent.measurement_skills import request_definition, REVIEW_CAPABILITY
    from edara.agent.contracts import canonical_json_bytes
    payload = measurement_payload()
    case = dict(case_id='part-1:rmse', explanation='Independent derivation retained.',
        raw_files=[dict(path='raw.csv', content=raw_data()['raw.csv'].decode() * 3000)],
        expected_measurements=measurements(payload))
    failure = dict(case=case, comparison=dict(valid=False, errors=['sample count'],
        diagnostics=[dict(problem_id='b'*64, kind='sample_count', expected=2, actual=6)]),
        exit_code=0, records=[dict(path='outputs/recomputed.json', content='original checker output')])
    inputs = dict(revision_protocol=True, measurement_plan=dict(payload=payload),
        method=dict(formula='unchanged method'), experiment_plan=dict(steps=['unchanged design']),
        previous_case_review=dict(validation_cases=[case]), previous_case_review_sha256='a'*64,
        case_failures=[failure])
    original = deepcopy(inputs)
    design = request_definition(REVIEW_CAPABILITY, inputs, review_part='design')
    detail = request_definition(REVIEW_CAPABILITY, inputs, review_part='rmse::value')
    assert len(canonical_json_bytes(design)) < 10000
    assert design['inputs']['case_failures'] == [dict(case_id=case['case_id'],
        comparison=failure['comparison'], exit_code=0)]
    for name in ('method', 'experiment_plan', 'measurement_plan'):
        assert design['inputs'][name] == inputs[name]
    assert detail['inputs']['case_failures'] == [failure]
    assert design['inputs']['disposition_problem_ids'] == detail['inputs']['disposition_problem_ids'] == ['b'*64]
    assert inputs == original
    initial = {k:v for k,v in inputs.items() if k not in {'previous_case_review', 'previous_case_review_sha256', 'case_failures'}}
    first_review = request_definition(REVIEW_CAPABILITY, initial, review_part='design')
    assert first_review['inputs'] == dict(initial, disposition_problem_ids=[])
    assert 'Complete raw examples' not in first_review['instruction']
    from edara.agent.measurement_skills import PLAN_CAPABILITY, _digest
    planning = dict(previous_measurement_plan=inputs['measurement_plan'], method=inputs['method'],
        experiment_plan=inputs['experiment_plan'], previous_review=dict(inputs['previous_case_review'],
            verdict='accepted', issues=[], reviewer_receipt_sha256='c'*64), case_failures=inputs['case_failures'])
    revision = request_definition(PLAN_CAPABILITY, planning)['inputs']
    assert revision['case_failures'] == design['inputs']['case_failures']
    assert revision['previous_review_sha256'] == _digest(planning['previous_review'])
    assert revision['previous_review'] == {k:v for k,v in planning['previous_review'].items() if k != 'validation_cases'}
    for name in ('previous_measurement_plan', 'method', 'experiment_plan'):
        assert revision[name] == planning[name]
    assert planning['previous_review']['validation_cases'] == [case]


def test_measurement_plan_prompt_forbids_policy_research_intent_field():
    from edara.agent.measurement_skills import PLAN_CAPABILITY, request_definition

    request = request_definition(PLAN_CAPABILITY, {
        "execution_card": {"measurements": []},
        "experiment_plan": {},
        "method": {},
        "resource_preparation": {},
    })
    assert "exactly raw_tables, metrics and decision_rules" in request["instruction"]
    assert "Do not include research_intent" in request["instruction"]


def test_checker_request_preserves_literals_and_complete_scientific_inputs():
    from edara.agent.measurement_skills import checker_repair_input
    import hashlib
    text = '{\n "value": 0.90000000000000002, "tiny": 1e-324, "value": 1.0, "label": "a b \\" c"\n}'
    malformed = '{"unfinished": "a b '
    inputs = dict(execution_card={'compiled': 'duplicate design'}, method={'formula': 'unchanged'},
        experiment_plan={'steps': ['unchanged']}, measurement_plan={'execution_card_sha256': 'a'*64},
        previous_checker=dict(files=[dict(path='checker.py', content='original source')], diagnostics=[
            dict(raw_files=[dict(path='raw.csv', content='exact,raw\n1,2\n')], queries=[{'sample_count': 2}],
                comparison={'diagnostics': ['unchanged error']}, observed_outputs=[dict(path='result.json', content=text)]),
            dict(observed_outputs=[dict(path='broken.json', content=malformed)])]))
    original = deepcopy(inputs)
    actual = checker_repair_input(inputs)
    for field in ('method', 'experiment_plan', 'measurement_plan'):
        assert actual[field] == original[field]
    assert actual['previous_checker']['files'] == original['previous_checker']['files']
    row = actual['previous_checker']['diagnostics'][0]
    for field in ('raw_files', 'queries', 'comparison'):
        assert row[field] == original['previous_checker']['diagnostics'][0][field]
    output = row['observed_outputs'][0]
    assert output['content'] == '{"value":0.90000000000000002,"tiny":1e-324,"value":1.0,"label":"a b \\" c"}'
    assert output['original_content_sha256'] == hashlib.sha256(text.encode()).hexdigest()
    assert actual['previous_checker']['diagnostics'][1] == original['previous_checker']['diagnostics'][1]
    assert inputs == original


def test_repeated_format_failures_keep_each_part_and_all_numerical_differences():
    from edara.agent.measurement_skills import checker_repair_input
    def failure(case):
        return dict(case_id=case,exit_code=0,comparison=dict(valid=False,diagnostics=[
            dict(kind='output_format',message='Dimensions must be strings.'),dict(kind='missing_group')]),
            queries=[dict(metric='error',dimensions={'r':'1.0'})],raw_files=[dict(path='raw.csv',content='r,x\n1.0,3\n')],
            observed_outputs=[dict(path='recomputed.json',content='{"measurements":[]}')])
    rows=[failure(case) for case in ('part-1:a','part-1:b','part-2:a','part-1:numeric','part-1:crash')]
    rows[3]['comparison']['diagnostics'].append(dict(kind='numerical_difference',actual=2.5))
    rows[4]['exit_code']=1
    inputs=dict(previous_checker=dict(files=[dict(path='check.py',content='unchanged')],diagnostics=rows))
    original=deepcopy(inputs)
    result=checker_repair_input(inputs)['previous_checker']
    assert [r['case_id'] for r in result['diagnostics']]==[r['case_id'] for r in rows]
    assert result['diagnostics'][1]['same_format_as']=='part-1:a'
    assert len(result['diagnostics'][1]['diagnostic_sha256'])==64
    assert result['diagnostics'][1]['unassessed_query_count']==1
    for index in (0,2,3,4):
        assert result['diagnostics'][index]['comparison']==rows[index]['comparison']
        assert result['diagnostics'][index]['raw_files']==rows[index]['raw_files']
    assert result['files']==inputs['previous_checker']['files'] and inputs==original


def test_repeated_execution_failure_keeps_distinct_inputs_and_partial_results():
    from edara.agent.measurement_skills import checker_repair_input
    def failure(case):
        return dict(case_id=case,exit_code=1,stderr='FileNotFoundError: raw.csv',
            comparison=dict(diagnostics=[dict(kind='execution'),dict(kind='output_format'),dict(kind='missing_group')]),
            queries=[dict(metric='error')],raw_files=[dict(path='case.csv',content='exact,bytes')],observed_outputs=[])
    rows=[failure(case) for case in ('part-1:a','part-1:b','part-2:a','part-1:different','part-1:partial','part-1:numerical')]
    rows[3]['stderr']='ValueError: inconsistent sample'
    rows[4]['observed_outputs']=[dict(path='result.json',content='{"value":2.5}')]
    rows[5]['comparison']['diagnostics'].append(dict(kind='numerical_difference',actual=2.5))
    inputs=dict(previous_checker=dict(diagnostics=rows))
    original=deepcopy(inputs)
    result=checker_repair_input(inputs)['previous_checker']['diagnostics']
    assert result[1]['same_execution_as']=='part-1:a' and result[1]['unassessed_query_count']==1
    for index in (0,2,3,4,5):
        assert result[index]['stderr']==rows[index]['stderr']
        assert result[index]['raw_files']==rows[index]['raw_files']
        assert result[index]['comparison']==rows[index]['comparison']
    assert inputs==original


@pytest.mark.parametrize('problem',['unit','dimensions','metric'])
def test_case_binding_feedback_identifies_the_bad_field(problem):
    from edara.agent.measurement_skills import validate_review_part
    payload=measurement_payload()
    inputs=dict(measurement_plan=dict(payload=payload),method={},experiment_plan={})
    rows=measurements(payload)
    rows[0][problem]={'r':'9.9','condition':'baseline'} if problem=='dimensions' else 'wrong'
    case=dict(case_id='binding-case',explanation='Synthetic inputs with one incorrect binding.',
        raw_files=[dict(path='raw.csv',content=raw_data()['raw.csv'].decode())],expected_measurements=rows)
    with pytest.raises(ArtifactValidationError,match=problem) as error:
        validate_review_part(dict(verdict='accepted',issues=[],validation_cases=[case]),inputs,'rmse::value')
    assert 'binding-case' in str(error.value) and 'rmse::value' in str(error.value)


def test_checker_stagnation_ignores_case_labels_and_preserves_real_progress():
    from edara.agent.measurement_revision import checker_repair_allowed
    payload=measurement_payload()
    values={'plan':dict(payload=payload)}
    executions=[]
    for index in range(3):
        review='review-'+str(index);checker='checker-'+str(index)
        values[review]=dict(validation_cases=[dict(case_id='renamed-'+str(index),explanation='Different wording',
            raw_files=[dict(path='raw.csv',content=raw_data()['raw.csv'].decode())],expected_measurements=measurements(payload))])
        values[checker]=dict(measurement_plan_sha256='plan',measurement_review_sha256=review,
            validation_runs=[dict(comparison=dict(diagnostics=[dict(problem_id='count'),dict(problem_id='numeric')]))])
        executions.append(dict(skill_invocation=dict(capability_id='experiment.checker.generate',invocation_id=str(index)),
            skill_result=dict(status='completed',outputs=dict(checker_sha256=checker))))
    assert not checker_repair_allowed(executions,executions[-1],values.__getitem__)
    values['checker-2']['validation_runs'][0]['comparison']['diagnostics'].pop()
    assert checker_repair_allowed(executions,executions[-1],values.__getitem__)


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
