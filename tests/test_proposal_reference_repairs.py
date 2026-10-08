"""Only diagnosed references may be rebound to the frozen authority."""
from copy import deepcopy
import pytest

from test_proposal_parts_v5 import owned_fixture
from edara.agent.proposal_part_contract import field_repair_plan, apply_field_replacements
from edara.agent.skill_contracts import canonical_sha256 as digest
from edara.errors import ArtifactValidationError


@pytest.mark.parametrize('part,container,identity', [
    ('analysis','measurements','metric'),('protocol','conditions','condition_id'),
    ('procedures','procedures','step_id'),('items','items','item_id')])
def test_wrong_reference_gets_one_exact_leaf_repair(part,container,identity):
    def fault(node,request,payload):
        if node.split('/')[0]==part and request['inputs']['composition']['attempt']==1:
            (payload['protocol'] if part=='protocol' else payload)[container][0][identity]='mistyped_reference'
    _,_,model,port,args=owned_fixture(fault=fault)
    result=port.design_experiment_parts(**args)
    repairs=[r['inputs']['field_repair'] for r in model.requests if 'field_repair' in r['inputs']]
    assert len(repairs)==1 and result.composition['extra_attempts']==1
    repair=repairs[0]
    path=('/protocol' if part=='protocol' else '')+'/'+container+'/0/'+identity
    assert repair['allowed_paths']==[path]
    assert set(repair['allowed_reference_values'])=={path}
    response=dict(base_candidate_sha256=repair['base_candidate_sha256'],remove_paths=[],
        confirmed_frozen_dependencies=True,replacements=[dict(path=path,value='other_valid_but_wrong_reference')])
    with pytest.raises(ArtifactValidationError,match='exact frozen identity'):
        apply_field_replacements(part,response,repair)
    response['replacements']=[dict(path='/'+container,value=[])]
    with pytest.raises(ArtifactValidationError,match='unauthorized'):
        apply_field_replacements(part,response,repair)


def test_coverage_repair_adds_missing_row_but_preserves_existing_scientific_content():
    row=dict(metric='a',inputs=['raw'],aggregation='Recorded aggregation',interpretation='Preserved interpretation')
    missing=dict(metric='b',inputs=['raw_b'],aggregation='New missing measurement',interpretation='Second comparison')
    baseline=dict(measurements=[row],analysis_plan={})
    dependencies=dict(scientific_manifest=dict(measurements=[dict(metric='a',definition='A'),dict(metric='b',definition='B')]))
    issues=[dict(path='/measurements',code='frozen_binding',owner='analysis',kind='structural',message='Missing frozen metric.')]
    repair=field_repair_plan('analysis',baseline,issues,source_call_id='source',dependencies=dependencies)
    response=dict(base_candidate_sha256=digest(baseline),remove_paths=[],confirmed_frozen_dependencies=True,
        replacements=[dict(path='/measurements',value=[deepcopy(row),missing])])
    assert apply_field_replacements('analysis',response,repair)['measurements']==[row,missing]
    for wrong in ([missing,row],[row], [dict(row,aggregation='Unrequested new rule'),missing]):
        altered=deepcopy(response)
        altered['replacements'][0]['value']=wrong
        with pytest.raises(ArtifactValidationError,match='frozen identities|unaffected scientific row'):
            apply_field_replacements('analysis',altered,repair)


def test_reordering_coverage_preserves_rows_by_frozen_identity():
    rows=[dict(item_id='a',prompt='A',ground_truth=1),dict(item_id='b',prompt='B',ground_truth=2)]
    baseline=dict(items=list(reversed(rows)))
    issue=dict(path='/items',code='frozen_binding',owner='items',kind='structural',message='Out of frozen order.')
    repair=field_repair_plan('items',baseline,[issue],source_call_id='source',dependencies={},work=[dict(item_id='a'),dict(item_id='b')])
    response=dict(base_candidate_sha256=digest(baseline),remove_paths=[],confirmed_frozen_dependencies=True,
        replacements=[dict(path='/items',value=rows)])
    assert apply_field_replacements('items',response,repair)['items']==rows
    response['replacements'][0]['value']=[dict(rows[0],ground_truth=999),rows[1]]
    with pytest.raises(ArtifactValidationError,match='unaffected scientific row'):
        apply_field_replacements('items',response,repair)
