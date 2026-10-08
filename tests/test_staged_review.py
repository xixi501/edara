from copy import deepcopy
import json
import pytest
from test_readable_review import inputs
from edara.agent import proposal_review_staged as staged
from edara.agent.output_feedback import ModelOutputError


def leaf(value,path):
    if isinstance(value,dict) and value:
        key=next(iter(value));return leaf(value[key],path+'/'+key)
    if isinstance(value,list) and value:return leaf(value[0],path+'/0')
    return path


def unit(frozen,q):
    source=q['required_source'] or '/candidate'
    refs=list(dict.fromkeys([source,leaf(staged.readable.pointer(frozen,source),source)]))
    if q['question_id']=='cross_material':refs=[leaf(frozen['method'],'/method'),leaf(frozen['experiment'],'/experiment')]
    return dict(assessment=dict(question_id=q['question_id'],status='no_blocker',conclusion='Fixture assessment.',source_refs=refs,issue_indexes=[]),issues=[],finding_dispositions=[])


def all_units(frozen):
    return {q['question_id']:unit(frozen,q) for q in staged.readable.questions(frozen)}


def final(units):
    return dict(assessments=[u['assessment'] for u in units.values()],issues=[],finding_dispositions=[],stage_dispositions=[])


def test_full_materials_and_unknown_fields_preserved_each_phase():
    frozen=inputs();units=all_units(frozen)
    for q,u in units.items():
        msg=json.loads(staged.messages(frozen,q)['prompt'])
        assert msg['inputs']['materials']==frozen
        assert [r['question_id'] for r in msg['inputs']['questions']]==[q]
        assert 'question_reviews' not in msg['inputs']
        staged.validate_unit(u,frozen,q)
    msg=json.loads(staged.messages(frozen,'final',units)['prompt'])
    assert msg['inputs']['question_reviews']==units
    assert msg['inputs']['materials']==frozen
    assert staged.validate_final(final(units),frozen,units)


@pytest.mark.parametrize('missing',['goal','evidence_counterevidence','historical_objections','cross_material','G1','E1'])
def test_missing_phase_cannot_start_or_accept_synthesis(missing):
    frozen=inputs();units=all_units(frozen);units.pop(missing)
    with pytest.raises(ModelOutputError):staged.messages(frozen,'final',units)
    with pytest.raises(ModelOutputError):staged.validate_final(final(units),frozen,units)


@pytest.mark.parametrize('changes',[{'status':'not_assessed'},{'status':'not_applicable'},{'source_refs':['/candidate']},{'status':'blocking'}])
def test_delivery_never_becomes_assessment(changes):
    frozen=inputs();q=staged.readable.questions(frozen)[0];u=unit(frozen,q);u['assessment'].update(changes)
    with pytest.raises(ModelOutputError):staged.validate_unit(u,frozen,q['question_id'])


def test_stage_blocker_requires_independent_sourced_disposition():
    frozen=inputs();units=all_units(frozen)
    issue=dict(rule_id='method_error',evidence_ids=['e1'],message='Conflicting scientific units.')
    units['cross_material']['issues']=[issue]
    units['cross_material']['assessment'].update(status='blocking',issue_indexes=[0])
    result=final(units);result['issues']=[issue]
    with pytest.raises(ModelOutputError):staged.validate_final(result,frozen,units)
    result['stage_dispositions']=[dict(finding_id='cross_material:0',status='retained',issue_indexes=[0],source_refs=['/method/unit','/experiment/unit'],reason='Conflict is still present.')]
    assert staged.validate_final(result,frozen,units)['issues']==[issue]
    result['stage_dispositions'][0].update(status='resolved',issue_indexes=[],source_refs=['/method'])
    with pytest.raises(ModelOutputError):staged.validate_final(result,frozen,units)


def test_historical_unit_cannot_omit_objections():
    frozen=inputs();frozen['review_history']=[dict(issues=[dict(rule_id='method_error',evidence_ids=['e1'],message='Existing issue.')])]
    u=all_units(frozen)['historical_objections']
    with pytest.raises(ModelOutputError):staged.validate_unit(u,frozen,'historical_objections')


def test_raw_reasoning_is_not_a_formal_stage_product():
    frozen=inputs();units=all_units(frozen)
    units['goal']['reasoning_content']='private diagnosis'
    with pytest.raises(ModelOutputError):staged.messages(frozen,'final',units)


def test_unknown_scientific_reference_rejected():
    frozen=inputs();units=all_units(frozen)
    units['E1']['assessment']['source_refs'].append('/evidence_view/absent')
    with pytest.raises(ModelOutputError):staged.validate_unit(units['E1'],frozen,'E1')
