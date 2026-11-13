"""Exact Plan routing alias projection is local and preserves scientific votes."""
from copy import deepcopy
import json

import pytest

from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.output_projection import recover_projection, PLAN_ROUTING_REFERENCE_VERSION
from edara.framework.execution.output import _preview_recovery, apply_recovery, process_captured
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.research.references import with_review_catalog, reference_aliases
from tests.framework.test_output_correction import env
from tests.framework.test_execution_operations import _raw


def fixture():
    packet = with_review_catalog({'target':{'kind':'experiment_plan', 'version_id':'plan',
        'payload':{'hypothesis':'Compare the prospectively declared conditions'}},
        'evidence':[], 'required_criteria':['scope'], 'review_routing_protocol':'plan-repair-routing/v1'})
    reference = 'packet:/target/payload/hypothesis'
    aliases = reference_aliases(packet)
    alias = next(k for k,v in aliases.items() if v == reference)
    strings = {'type':'array','items':{'type':'string'}}
    blocker = {'type':'object','properties':{
        'criterion':{'const':'scope'}, 'action':{'const':'plan_local'},
        'responsible_version':{'const':'plan'}, 'affected_fields':strings,
        'conflict_refs':{'type':'array','items':{'enum':[reference]},'minItems':1},
        'reason':{'type':'string'}}, 'required':['criterion','action','responsible_version','affected_fields','conflict_refs','reason'],
        'additionalProperties':False}
    schema = {'type':'object','properties':{
        'items':{'type':'object','properties':{'scope':{'type':'object','properties':{
            'verdict':{'enum':['partial','pass']},'reason':{'type':'string'}},'required':['verdict','reason']}},'required':['scope']},
        'repair_routing':{'type':'object','properties':{'protocol':{'const':'plan-repair-routing/v1'},
            'blockers':{'type':'array','items':blocker}},'required':['protocol','blockers']}},
        'required':['items','repair_routing']}
    # The exact historical contract omitted the routing reference position.
    contract = OutputContract(role='research_reviewer', schema=schema, semantic_validator='research_reviewer/v2',
        reference_aliases=aliases, reference_fields=('/items/*/artifact_refs/*',))
    raw = {'items':{'scope':{'verdict':'partial','reason':'Keep the unsupported scope limitation and '+alias}},
        'repair_routing':{'protocol':'plan-repair-routing/v1','blockers':[{
            'criterion':'scope','action':'plan_local','responsible_version':'plan',
            'affected_fields':['payload.hypothesis'],'conflict_refs':[alias],
            'reason':'The proposed contrast is incomplete.'}]}}
    request = {'system':'Independent Review', 'user':json.dumps({'packet':packet,'role':'reviewer','stage':'experiment_plan'}),
               'output_contract':contract.model_dump(mode='json',by_alias=True)}
    return packet, contract, request, raw, reference


def test_frozen_routing_aliases_recover_locally_without_changing_opinions(env, monkeypatch):
    db, client, _, sent, _ = env
    packet, contract, request, raw, reference = fixture()
    prepared = client.prepare_json(request['system'], request['user'], kind='research_reviewer', output_contract=contract)
    request = client._output_request(request['system'],request['user'],'research_reviewer',contract)
    db.execute("UPDATE jobs SET payload=? WHERE job_id='origin'", (json.dumps({'reviewer_id':'fixture-independent-reviewer'}),))
    db.conn.commit()
    operations = OperationService(db.conn);operations.initialize()
    operations.prepare('routing-origin',job_id='origin',kind='research_reviewer',profile=client.profile,
        prepared=prepared,request={**request,'prepared':prepared.model_dump(mode='json')})
    operations.claim('routing-origin')
    operations.capture_raw('routing-origin',1,_raw(prepared,content=json.dumps(raw)))
    operations.process_saved('routing-origin')
    with monkeypatch.context() as old:
        old.setattr('edara.framework.research.references.PLAN_ROUTING_REFERENCE_FIELDS', ())
        with pytest.raises(OutputIssue):
            process_captured(db.conn,'routing-origin',job_id='origin')
    original = deepcopy(operations.get('routing-origin'))
    history = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing')]
    budget = RuntimeService(db.conn).budget()
    before = db.conn.total_changes
    preview = _preview_recovery(db.conn,'routing-origin')
    assert db.conn.total_changes == before and preview['status'] == 'ready'
    assert preview['recovery_protocol'] == PLAN_ROUTING_REFERENCE_VERSION
    expected = deepcopy(raw);expected['repair_routing']['blockers'][0]['conflict_refs'] = [reference]
    assert preview['result'] == expected
    result = apply_recovery(db.conn,'routing-origin',job_id='origin')
    assert result['result'] == expected
    assert apply_recovery(db.conn,'routing-origin',job_id='origin')['result'] == expected
    assert not sent and RuntimeService(db.conn).budget() == budget
    after = operations.get('routing-origin')
    for key in ['raw','request','attempts','original_processing']:
        assert after[key] == original[key]
    current = [dict(r) for r in db.fetchall('SELECT * FROM execution_processing')]
    assert all(item in current for item in history)


@pytest.mark.parametrize('damage', ['foreign_alias','different_packet','changed_alias_binding','malformed_routing'])
def test_foreign_alias_or_packet_binding_cannot_recover(damage):
    packet, contract, request, raw, reference = fixture()
    if damage == 'foreign_alias':
        raw['repair_routing']['blockers'][0]['conflict_refs'] = ['f1-foreign-packet']
    elif damage == 'different_packet':
        packet['target']['payload']['hypothesis'] = 'A different scientific object'
        packet = with_review_catalog({k:v for k,v in packet.items() if k != 'reference_catalog'})
        request['user'] = json.dumps({'packet':packet,'role':'reviewer','stage':'experiment_plan'})
    elif damage == 'malformed_routing':
        raw['repair_routing'] = 'not a routing object'
    else:
        request['output_contract']['reference_aliases'] = {'foreign':reference}
    assert recover_projection(raw,contract,request) is None



def test_historical_shape_normalization_keeps_its_original_reference_fields():
    from edara.framework.execution.shape_recovery import normalized
    packet,contract,request,raw,reference=fixture()
    historical,changes=normalized(raw,contract,request)
    assert historical==raw
    recovered=recover_projection(raw,contract,request)
    assert recovered['payload']['repair_routing']['blockers'][0]['conflict_refs']==[reference]
    assert not any(c.get('rule')=='frozen_plan_routing_reference_alias' for c in changes)
