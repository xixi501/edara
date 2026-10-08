from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from edara.agent import review_output_contract as contract, review_cycle as cycle, proposal_review_staged as staged
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError
from test_readable_review import inputs
from test_staged_review import all_units, final


def round_row(schema):
    ref=ObjectRef('fixture','fixture','fixture/v1','1'*64,1).as_dict()
    row=dict(schema_version=schema,source_state_ref=StateRef('fixture',1,'2'*64).as_dict(),
        invocation_id='inv',authorization_ref=ref,prepared_ref=ref,snapshot_ref=ref,
        frozen_inputs_sha256='3'*64,questions=[dict(question_id='goal')],dependencies={},
        input_bounds=dict(goal=3000,final=4000),money={},budget_evidence_ref=ref)
    if schema!=cycle.ROUND_SCHEMA:row['request_wire_encoding']=cycle.UTF8_JSON
    if schema==cycle.EXPLICIT_ROUND_SCHEMA:row['output_contract']=contract.CONTRACT
    return row


def test_materials_and_required_paths_preserved():
    frozen=inputs();frozen['method']['new/key~']=dict(value='unchanged science')
    units=all_units(frozen)
    for phase in [*units,'final']:
        body=json.loads(contract.messages(frozen,phase,units if phase=='final' else None)['prompt'])
        assert body['inputs']['materials']==frozen
        assert body['output_schema']['additionalProperties'] is False
        assert body['output_contract_version']==contract.CONTRACT
        for source,paths in body['citation_contract']['required_source_fields'].items():
            assert paths
            assert all(p==source or p.startswith(source+'/') for p in paths)
            assert all(staged.readable._specific_reference(frozen,p) for p in paths)
        if phase=='method':assert '/method/new~1key~0/value' in body['citation_contract']['required_source_fields']['/method']
        if phase=='final':
            assert body['inputs']['question_reviews']==units
            assert set(body['output_schema']['required'])=={'assessments','issues','finding_dispositions','stage_dispositions'}
        else:
            shape=body['output_schema']['properties']['assessment']
            assert set(shape['required'])=={'question_id','status','conclusion','source_refs','issue_indexes'}
            assert 'required_source' not in shape['properties'] and shape['additionalProperties'] is False
            assert shape['allOf'][0]['then']['properties']['issue_indexes']['minItems']==1
            assert shape['allOf'][0]['else']['properties']['issue_indexes']['maxItems']==0


@pytest.mark.parametrize('schema',[cycle.ROUND_SCHEMA,cycle.UTF8_ROUND_SCHEMA,cycle.EXPLICIT_ROUND_SCHEMA])
def test_saved_round_selects_frozen_prompt_contract(monkeypatch,schema):
    from edara.agent import proposal_review_v3
    frozen=inputs();row=round_row(schema)
    monkeypatch.setattr(proposal_review_v3,'saved_full_inputs',lambda *a:frozen)
    view=SimpleNamespace(get=lambda *a:row)
    actual=staged.expected_messages(view,'inv','goal','default')
    expected=(contract.messages if schema==cycle.EXPLICIT_ROUND_SCHEMA else staged.messages)(frozen,'goal')
    assert actual==expected
    assert cycle.validate_round(row)==row
    bad=deepcopy(row);bad['output_contract']='unknown'
    with pytest.raises(StateStoreError):cycle.validate_round(bad)


@pytest.mark.parametrize('defect',['extra_field','annotated_reference','invented_root','status_issue_conflict'])
def test_old_failures_remain_invalid(defect):
    frozen=inputs();payload=all_units(frozen)['goal']
    if defect=='extra_field':payload['assessment']['required_source']='/research_goal'
    elif defect=='annotated_reference':payload['assessment']['source_refs']=['/research_goal (original goal)']
    elif defect=='invented_root':payload['assessment']['source_refs']=['/experiment_preflight/issues']
    else:payload['assessment']['status']='blocking'
    with pytest.raises(staged.ModelOutputError):staged.validate_unit(payload,frozen,'goal')


def test_prompt_does_not_prefill_a_scientific_verdict():
    frozen=inputs();body=json.loads(contract.messages(frozen,'goal')['prompt'])
    props=body['output_schema']['properties']['assessment']['properties']
    assert props['status']['enum']==['no_blocker','blocking']
    assert 'default' not in props['status'] and 'const' not in props['status']
    assert 'reasoning_content' not in json.dumps(body)
    assert staged.validate_final(final(all_units(frozen)),frozen,all_units(frozen))
