from copy import deepcopy
import pytest
from edara.agent.proposal_review_readable import packet, questions, validate_final, response_category, pointer
from edara.agent.output_feedback import ModelOutputError


def inputs():
    return dict(candidate=dict(claim='Bounded claim', novel_unknown={'keep': ['all', {'units': 'percent'}]}),
        method=dict(metric='p',unit='probability',depends_on=['e1']),
        experiment=dict(metric='p',unit='percent',run_id='same'),
        evidence_view=dict(evidence=[dict(evidence_id='e1',relation='contradicts',text='Counterevidence remains')]),
        research_goal=[dict(kind='objective',text='Compare independent aggregation and discussion.')],
        research_goal_sources=[dict(value=dict(source_text='Compare errors。Distinguish risk decisions。'))],
        review_history=[])


def answer(frozen):
    return dict(assessments=[dict(question_id=q['question_id'],status='no_blocker',
        conclusion='Bounded assessment with original material support.',source_refs=['/method','/experiment'] if q['question_id']=='cross_material' else [q['required_source'] or '/candidate'],issue_indexes=[])
        for q in questions(frozen)],issues=[],finding_dispositions=[])


def test_complete_scientific_fields_and_unknowns_preserved():
    frozen=inputs(); model,audit=packet(frozen)
    assert model['materials']==frozen
    assert 'source_manifest' not in model and 'required_relations' not in model
    assert audit['reviewed_by_model'] is False
    for source in audit['sources']:
        assert pointer(model['materials'],source['path'])==source['value']
    assert model['materials']['method']['unit'] != model['materials']['experiment']['unit']
    assert validate_final(answer(frozen),frozen)


@pytest.mark.parametrize('missing',['goal','evidence_counterevidence','cross_material','historical_objections','G2','E1'])
def test_missing_mandatory_obligation_cannot_accept(missing):
    frozen=inputs(); payload=answer(frozen)
    payload['assessments']=[r for r in payload['assessments'] if r['question_id']!=missing]
    with pytest.raises(ModelOutputError): validate_final(payload,frozen)


@pytest.mark.parametrize('change',[{'status':'not_assessed'},{'status':'blocking'},{'source_refs':['/missing']},{'status':'not_applicable'}])
def test_delivery_does_not_substitute_for_scientific_review(change):
    frozen=inputs(); payload=answer(frozen); payload['assessments'][0].update(change)
    with pytest.raises(ModelOutputError): validate_final(payload,frozen)


def test_scientific_rejection_is_valid_delivery():
    frozen=inputs(); payload=answer(frozen)
    payload['issues']=[dict(rule_id='method_error',evidence_ids=['e1'],message='Probability and percent are inconsistent.')]
    row=next(r for r in payload['assessments'] if r['question_id']=='cross_material')
    row.update(status='blocking',issue_indexes=[0],source_refs=['/method/unit','/experiment/unit'])
    assert validate_final(payload,frozen)['issues']
    payload['issues'][0]['evidence_ids']=['unavailable']
    with pytest.raises(ModelOutputError): validate_final(payload,frozen)


def test_historical_objections_require_actual_dispositions():
    frozen=inputs(); issue=dict(rule_id='method_error',evidence_ids=['e1'],message='Conflicting units.')
    frozen['review_history']=[dict(issues=[issue])]; payload=answer(frozen)
    with pytest.raises(ModelOutputError): validate_final(payload,frozen)
    finding=packet(frozen)[0]['previous_findings'][0]
    payload['issues']=[issue]
    payload['finding_dispositions']=[dict(finding_id=finding['finding_id'],status='retained',issue_indexes=[0],source_ids=finding['source_ids'],reason='The conflict is retained.')]
    assert validate_final(payload,frozen)
    payload['finding_dispositions'][0].update(status='resolved',issue_indexes=[],reason='')
    with pytest.raises(ModelOutputError): validate_final(payload,frozen)


@pytest.mark.parametrize('finish,content,reasoning,expected',[
    ('length','','thinking','truncated'),(None,'','thinking','final_missing'),
    ('stop','','','empty'),('stop','{bad json','thinking','answer'),('stop','{"issues":[]}', '','answer')])
def test_delivery_categories(finish,content,reasoning,expected):
    assert response_category(dict(choices=[dict(finish_reason=finish,message=dict(content=content,reasoning_content=reasoning))]))==expected

def strict_answer(frozen):
    payload = answer(frozen)
    fields = dict(goal='/research_goal/0/text', hypothesis='/candidate/claim',
        method='/method/metric', experiment_analysis='/experiment/metric',
        evidence_counterevidence='/evidence_view/evidence/0/text',
        execution='/candidate/claim', E1='/evidence_view/evidence/0/text')
    for row in payload['assessments']:
        if row['question_id'] == 'cross_material':
            row['source_refs'] = ['/method/metric', '/experiment/metric']
        elif row['question_id'] in fields:
            row['source_refs'].append(fields[row['question_id']])
    return payload


def test_strict_contract_rejects_mandatory_not_applicable():
    from edara.agent.proposal_review_readable import validate_strict_final
    frozen = inputs()
    complete = strict_answer(frozen)
    assert validate_strict_final(complete, frozen) == complete
    legacy_waivable = {'hypothesis', 'method', 'experiment_analysis', 'evidence_counterevidence', 'execution'}
    for target in complete['assessments']:
        payload = deepcopy(complete)
        row = next(r for r in payload['assessments'] if r['question_id'] == target['question_id'])
        row['status'] = 'not_applicable'
        with pytest.raises(ModelOutputError):
            validate_strict_final(payload, frozen)
        # A historical v4 result keeps its original contract, including the old
        # waiver behavior. The prospective fix must not rewrite that history.
        if target['question_id'] in legacy_waivable:
            assert validate_final(payload, frozen) == payload
        else:
            with pytest.raises(ModelOutputError):
                validate_final(payload, frozen)


def test_strict_contract_requires_specific_original_fields():
    from edara.agent.proposal_review_readable import validate_strict_final
    frozen = inputs()
    complete = strict_answer(frozen)
    for key, refs in [
        ('goal', ['/research_goal', '/candidate/claim']),
        ('method', ['/method']),
        ('evidence_counterevidence', ['/evidence_view']),
        ('E1', ['/evidence_view/evidence/0']),
        ('cross_material', ['/method/metric', '/experiment']),
    ]:
        payload = deepcopy(complete)
        next(r for r in payload['assessments'] if r['question_id'] == key)['source_refs'] = refs
        assert validate_final(payload, frozen)
        with pytest.raises(ModelOutputError, match='specific original field'):
            validate_strict_final(payload, frozen)
    # An explicitly empty history can be cited as empty; it must still receive
    # an actual assessment rather than an N/A or a delivery-generated check.
    history = next(r for r in complete['assessments'] if r['question_id'] == 'historical_objections')
    assert history['source_refs'] == ['/review_history']
    assert validate_strict_final(complete, frozen)
    bad = deepcopy(complete)
    bad['assessments'][0]['source_refs'].append('/research_goal/0/missing')
    with pytest.raises(ModelOutputError, match='missing original material path'):
        validate_strict_final(bad, frozen)


def test_strict_dossier_and_prompt_require_explicit_version():
    import json
    from edara.errors import ArtifactValidationError
    from edara.agent.proposal_review_readable import (
        IMPLEMENTATION, SCHEMA, STRICT_IMPLEMENTATION, STRICT_SCHEMA,
        messages, strict_messages, result, strict_result,
        validate_dossier, validate_strict_dossier)
    from edara.agent.store_v2 import ObjectRef
    frozen = inputs()
    original_messages = messages(frozen)
    old_prompt = json.loads(original_messages['prompt'])
    new_prompt = json.loads(strict_messages(frozen)['prompt'])
    assert IMPLEMENTATION == 'proposal-review/v6' and SCHEMA == 'edara.proposal-review-dossier/v4'
    assert new_prompt['operation'] == 'proposal.review.readable.strict'
    assert new_prompt['inputs']['review_composition']['implementation'] == STRICT_IMPLEMENTATION
    assert old_prompt['inputs']['review_composition']['implementation'] == IMPLEMENTATION
    assert new_prompt['inputs']['review_composition']['root_sha256'] != old_prompt['inputs']['review_composition']['root_sha256']
    assert new_prompt['inputs']['materials'] == old_prompt['inputs']['materials'] == frozen
    assert messages(frozen) == original_messages
    authorization = ObjectRef('fixture', 'review_handoff', 'edara.review-handoff/v1', 'a'*64, 1).as_dict()
    args = dict(inputs=frozen, receipt={'fixture': 'receipt'}, usage={'model_calls': 1},
        call_id='call-fixture', authorization_ref=authorization)
    old_payload = answer(frozen)
    next(r for r in old_payload['assessments'] if r['question_id'] == 'method')['status'] = 'not_applicable'
    old_result = result(payload=old_payload, **args)
    before = deepcopy(old_result.dossier)
    assert validate_dossier(old_result.dossier) == before
    with pytest.raises(ArtifactValidationError, match='version differs'):
        validate_strict_dossier(old_result.dossier)
    # Relabelling an old unchecked result cannot make it satisfy the new rules.
    relabelled = deepcopy(before)
    relabelled.update(schema_version=STRICT_SCHEMA, implementation=STRICT_IMPLEMENTATION)
    with pytest.raises(ArtifactValidationError):
        validate_strict_dossier(relabelled)
    new_result = strict_result(payload=strict_answer(frozen), **args)
    assert validate_strict_dossier(new_result.dossier) == new_result.dossier
    with pytest.raises(ArtifactValidationError, match='version differs'):
        validate_dossier(new_result.dossier)
    assert old_result.dossier == before
