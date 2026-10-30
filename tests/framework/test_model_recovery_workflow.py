"""Fixed-model end-to-end recovery through Core, DFS and the existing Plan Gate."""
import json
import pytest

from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.loop import PolicyLoop
from tests.framework.test_model_transport_recovery import config as recovery_config, http
from tests.framework.test_topic_core_workflow import (
    fixed_http, prepare_case, config_for, factory_for, check_complete, CAP, ATOMS, _raw,
)


@pytest.mark.parametrize('completion_rounds',[1,2])
def test_transient_model_then_two_completion_rounds_reach_qualified_plan(tmp_path, monkeypatch,completion_rounds):
    trace=[]; instances=[]; profile=fixed_http(monkeypatch,trace)
    from edara.framework.providers import live
    original_send=live.send_raw
    review_calls=[]; supplements=[]

    async def send(prepared, configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if packet.get('kind')=='core_review':
            review_calls.append(prepared)
            if len(review_calls)==1:
                return http(prepared)
            value={'verdict':'accepted','packet_id':packet['packet_id'],'findings':[
                {'criterion':c,'atom_ids':[ATOMS[0]] if c=='unit_conditions' else list(ATOMS),
                 'verdict':'accepted','reason':'Independent source finding','source_refs':['p']}
                for c in ('source_semantics','unit_conditions','relevance','deduplication','coverage')]}
            for finding in value['findings']:
                if finding['criterion'] in {'relevance','deduplication','coverage'}:
                    finding.pop('source_refs')
            return _raw(prepared,content=json.dumps(value),model=configured.model)
        if packet.get('protocol')=='output-correction/v7':
            checks=packet['review_task']['missing_checks']; supplements.append(checks)
            selected=checks[:1] if len(supplements)==1 and completion_rounds==2 else checks
            value={'protocol':packet['protocol'],'origin_operation_id':packet['origin_operation_id'],
                'packet_id':packet['review_task']['original_packet']['packet_id'],
                'findings':[{'check_id':c['check_id'],'verdict':'accepted',
                'reason':'Independent frozen-source check','source_refs':c['source_material_refs']} for c in selected]}
            return _raw(prepared,content=json.dumps(value),model=configured.model)
        return await original_send(prepared,configured)

    monkeypatch.setattr(live,'send_raw',send)
    workspace,receipt,old=prepare_case(tmp_path/'recovered')
    settings={**config_for(receipt,profile),**recovery_config()}
    runtime=factory_for(profile,trace,instances)(workspace,settings)
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
            budget_microusd=CAP,audit_model=runtime.audit,config=settings)
        result=loop.run()
        assert result['status']=='plan_reviewed',result
        check_complete(workspace,instances,old)
        assert len(review_calls)==2 and [len(c) for c in supplements]==([2] if completion_rounds==1 else [2,1])
        if completion_rounds==2:assert supplements[1]==supplements[0][1:]
        identity=runtime.memory.fetchone("SELECT call_id FROM calls WHERE kind='topic_core_review'")['call_id']
        operation=OperationService(runtime.memory.conn).get(identity)
        assert len(operation['responses'])==2
        assert operation['attempts'][0]['held_microusd']>0
        assert RuntimeService(runtime.memory.conn).budget()['unknown_hold_microusd']==operation['attempts'][0]['held_microusd']
        count=runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        repeated=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
            budget_microusd=CAP,audit_model=runtime.audit,config=settings,run_id=loop.run_id,resume=True).run()
        assert repeated['status']=='completed'
        assert runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']==count
    finally:
        runtime.close()
