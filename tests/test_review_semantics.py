from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import review_semantics as semantic, review_cycle as cycle, proposal_review_staged as staged
from edara.agent.output_feedback import ModelOutputError
from test_staged_review import inputs, all_units, final
from test_review_cycle import grant


def fixture():
    frozen=inputs(); units={q:dict(u,limitations=[],comments=[]) for q,u in all_units(frozen).items()}
    units['cross_material']['limitations']=[dict(statement='This design only supports the specified units.',
        source_refs=['/method/unit','/experiment/unit'])]
    result=dict(final(units),limitation_dispositions=[],comment_dispositions=[])
    return frozen,units,result


def test_limitation_requires_sourced_whole_disposition():
    frozen,units,result=fixture()
    for q,u in units.items(): semantic.validate_unit(u,frozen,q)
    with pytest.raises(ModelOutputError,match='omitted'): semantic.validate_final(result,frozen,units)
    finding=semantic.limitation_findings(units)[0]
    result['limitation_dispositions']=[dict(finding_id=finding['finding_id'],status='retained',issue_indexes=[],
        source_refs=finding['source_refs'],reason='Keep this explicit restriction on inference.')]
    semantic.validate_final(result,frozen,units)
    result['limitation_dispositions'][0]['source_refs']=['/method/unit']
    with pytest.raises(ModelOutputError,match='lost'): semantic.validate_final(result,frozen,units)


def test_unknown_fields_and_blocker_reclassification_do_not_pass():
    frozen,units,result=fixture()
    unit=units['cross_material']
    unit['issues']=[dict(rule_id='method_error',evidence_ids=['e1'],message='Unresolved unit conflict.')]
    with pytest.raises(ModelOutputError): semantic.validate_unit(unit,frozen,'cross_material')
    unit['assessment'].update(status='blocking',issue_indexes=[0])
    semantic.validate_unit(unit,frozen,'cross_material')
    unit['reasoning_content']='private-unique-reasoning-token'
    with pytest.raises(ModelOutputError): semantic.messages(frozen,'final',units)


def test_every_question_has_full_readable_material_and_no_reasoning():
    frozen,units,_=fixture()
    for q in units:
        body=json.loads(semantic.messages(frozen,q)['prompt'])
        assert body['inputs']['materials']==frozen
        assert body['output_contract_version']==semantic.CONTRACT
        assert 'limitations' in body['output_schema']['required']
    final_body=json.loads(semantic.messages(frozen,'final',units)['prompt'])
    assert final_body['inputs']['materials']==frozen
    assert final_body['inputs']['question_limitations']==semantic.limitation_findings(units)
    assert 'reasoning_content' not in json.dumps(final_body)


def test_round_parameters_ignore_later_global_defaults(monkeypatch):
    frozen=cycle.semantic_spec(grant())
    row=dict(schema_version=cycle.SEMANTIC_ROUND_SCHEMA,request_wire_encoding=cycle.UTF8_JSON,
        input_bounds={'goal':12345,'final':54321},authorization_ref={},semantics=frozen)
    view=SimpleNamespace(get=lambda collection,key:row,read_object=lambda ref:grant())
    monkeypatch.setattr(cycle.ObjectRef,'parse',lambda value:value)
    monkeypatch.setattr(staged,'UNIT_OUTPUT',1)
    monkeypatch.setattr(staged,'FINAL_TIMEOUT',1)
    for phase,cap,timeout in [('goal',16384,900),('final',32768,1800)]:
        spec=cycle.for_operation(view,staged.operation('inv',phase,'repair'))
        assert spec['parameters']['max_tokens']==cap
        assert spec['parameters']['request_options']['stream'] is True
        assert spec['response_timeout_seconds']==timeout
    assert staged.next_variant(view,'inv','goal','repair','truncated') is None


def test_nonblocking_comment_requires_a_sourced_final_response():
    frozen,units,result=fixture()
    units['cross_material']['limitations']=[]
    units['cross_material']['comments']=[dict(statement='Explain why this analysis unit matches collection.',
        source_refs=['/method/unit','/experiment/unit'])]
    with pytest.raises(ModelOutputError,match='omitted'):
        semantic.validate_final(result,frozen,units)
    comment=semantic.limitation_findings(units,'comments')[0]
    result['comment_dispositions']=[dict(finding_id=comment['finding_id'],status='resolved',issue_indexes=[],
        source_refs=comment['source_refs'],reason='The cited collection and method define the same unit.')]
    semantic.validate_final(result,frozen,units)
    result['comment_dispositions'][0]['status']='retained'
    with pytest.raises(ModelOutputError):semantic.validate_final(result,frozen,units)
def test_default_and_field_repair_share_one_transport_replacement(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import review_cycle as cycle
    monkeypatch.setattr(cycle.ObjectRef, 'parse', lambda r: r)
    prefix = 'inv:model:scientific_reviewer:cycle:hypothesis:'
    objects = {'new': {'operation_id': prefix + 'repair'},
        'old': {'operation_id': prefix + 'default'},
        'retry': {'retry': {'index': 1}, 'request_ref': 'old'}}
    view = SimpleNamespace(read_object=lambda ref: objects[ref],
        references=lambda collection: [('prior', 'retry')])
    spec = dict(transport_replacements=1, variant='repair', round={'semantics': {}})
    assert not cycle.transport_allowed(view, {'request_ref': 'new'}, 1, spec)
    objects['new']['operation_id'] = prefix + 'low'
    spec['variant'] = 'low'
    assert cycle.transport_allowed(view, {'request_ref': 'new'}, 1, spec)
    assert not cycle.transport_allowed(view, {'request_ref': 'new'}, 2, spec)
