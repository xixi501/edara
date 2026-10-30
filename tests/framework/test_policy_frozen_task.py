"""Exact frozen task fields use the original bounded Policy correction path."""
from copy import deepcopy
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offers_from_view,offer_to_decision
from tests.framework.test_atom_evidence_sources import _target
from tests.framework.test_execution_operations import _job,_raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_offers import view
from tests.framework.test_research_versions import research

@pytest.mark.parametrize('fault,historical',[(fault,old) for fault in
    ('scope','need','blank','batch_scope','batch_need','batch_duplicate','batch_queries','batch_results') for old in
    ((False,True) if fault.startswith('batch') else (False,))])
def test_frozen_fields_correct_original_paid_selection_and_preserve_receipts(research,monkeypatch,fault,historical):
    db,_,_=research;observation=view(research);target=_target(db)
    from edara.framework.policy.atom_evidence import atom_binding
    from edara.framework.policy.research_scope import focused
    observation['atom_evidence_targets']=[atom_binding(db.conn,'e1')]
    observation['atom_evidence_limits']=target['limits']
    observation['atom_evidence_needs']=[{'need_id':target['need_id'],'target':target,'stop_reason':None}]
    batch=fault.startswith('batch')
    if batch:observation['research_scope']=focused()
    offers=offers_from_view(observation)
    chosen=next(o for o in offers if o.operation==('atom_evidence_batch' if batch else 'atom_evidence')
                and (batch or o.parameters.get('evidence_target')))
    task={'problem_refs':[],'queries':['mechanism measurement'],'max_results':2,'requested_need':'support',
          'search_scope':target['search_scope'],'approach':'Read a source for the exact mechanism.',
          'expected_information':'Bounded evidence under the original conditions.'}
    if batch:
        alias=next(k for k,v in chosen.catalog.items() if v['id']=='e1')
        task={'members':[{**task,'target_ref':alias}]}
        if fault=='batch_need':
            # Exhausted alternative needs are outside this exact frozen Offer.
            chosen.parameters['targets'][0]['available_needs']=[]
    good={'offer_id':chosen.offer_id,'reason':'Continue the same research task.','research_task':task}
    bad=deepcopy(good);member=bad['research_task']['members'][0] if batch else bad['research_task']
    if fault.endswith('scope'):member['search_scope']='A different scope cannot replace the original.'
    elif fault.endswith('need'):member['requested_need']='extension'
    elif fault=='blank':member['queries']=[' ']
    elif fault.endswith('queries'):member['queries']=['query '+str(i) for i in range(20)]
    elif fault.endswith('results'):member['max_results']=999
    else:bad['research_task']['members'].append(deepcopy(member))
    sent=[]
    async def send(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        return _raw(prepared,model=profile.model,content=json.dumps(good if packet.get('mode')=='policy_task' else bad))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-fixture');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    client=LiveModelClient(db,_profile(),budget_microusd=200_000);policy=PolicyModel(client)
    public=[o.model_dump(mode='json') for o in offers]
    with execution_scope(db,kind='policy-fixture',budget_microusd=200_000,config={'profile':_profile().model_dump(mode='json')}):
        _job(db,'frozen-task')
        if historical:
            def old_failure(code,message,**kwargs):raise FrameworkError(code,message)
            with monkeypatch.context() as old:
                old.setattr('edara.framework.policy.action_contract.fail',old_failure)
                with pytest.raises(OutputIssue):policy.select(public,observation,job_id='frozen-task')
            origin=client.last_call_id;original=deepcopy(OperationService(db.conn).get(origin))
            failures=[dict(r) for r in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?',(origin,))]
        selected=policy.select(public,observation,job_id='frozen-task')
        assert selected.model_dump(mode='json')==good
        decision=offer_to_decision(chosen,selected)
        actual=decision.parameters['members'][0]['evidence_target'] if batch else decision.parameters['evidence_target']
        assert actual==target
        assert policy.select(public,observation,job_id='frozen-task')==selected
        if historical:
            after=OperationService(db.conn).get(origin)
            assert after['raw']==original['raw'] and after['attempts']==original['attempts']
            assert all(r in [dict(x) for x in db.fetchall('SELECT * FROM execution_processing WHERE operation_id=?',(origin,))] for r in failures)
    assert len(sent)==2 and sent[1]['locked_fields']=={'offer_id':good['offer_id']}
    assert sent[1]['original_output']==bad
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='policy_selection'")['n']==1
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n']==1


@pytest.mark.parametrize('field',['family_id','artifact_id','version_id','strategy_window_id','route'])
def test_conclusion_removes_task_identity_without_replacing_offer_binding(research,monkeypatch,field):
    db,_,_=research;observation=view(research);offers=offers_from_view(observation)
    chosen=next(o for o in offers if o.action=='conclude' and o.enabled)
    good={'offer_id':chosen.offer_id,'reason':'Deliver the scoped conclusion.',
        'research_task':{'scope':{'description':'The bounded research question.'},
                         'alternatives':['Consider a different mechanism.']}}
    bad=deepcopy(good);bad['research_task']['scope'][field]='invented-identity'
    sent=[]
    async def send(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        return _raw(prepared,model=profile.model,content=json.dumps(good if packet.get('mode')=='policy_task' else bad))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-fixture');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    policy=PolicyModel(LiveModelClient(db,_profile(),budget_microusd=200_000))
    with execution_scope(db,kind='policy-fixture',budget_microusd=200_000,config={'profile':_profile().model_dump(mode='json')}):
        _job(db,'conclusion-binding')
        selected=policy.select([o.model_dump(mode='json') for o in offers],observation,job_id='conclusion-binding')
        assert selected.model_dump(mode='json')==good
        decision=offer_to_decision(chosen,selected)
        for key,value in chosen.parameters.get('scope',{}).items():assert decision.parameters['scope'][key]==value
        assert policy.select([o.model_dump(mode='json') for o in offers],observation,job_id='conclusion-binding')==selected
    assert len(sent)==2 and sent[1]['locked_fields']=={'offer_id':chosen.offer_id}


def test_blocked_frozen_batch_resumes_through_dispatch_and_independent_plan_gate(tmp_path,monkeypatch):
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.execution.service import RuntimeService
    from tests.framework import test_fresh_topic_workflow as flow
    trace=[];instances=[]
    profile,parser=flow.fixed_boundaries(monkeypatch,tmp_path,trace)
    def clients(db,config,budget):
        live=LiveModelClient(db,profile,budget_microusd=budget,phase='p2')
        return {'cross':flow.MixedEvidence(db,live),'critic':live,'atomize':live,'canonical':live,'gap':live,'idea':live,'method':live}
    monkeypatch.setattr('edara.framework.policy.runtime._p2_clients',clients)
    search=flow.Search.search
    monkeypatch.setattr(flow.Search,'search',lambda self,q,**kw:search(self,'mechanism query' if q.startswith('mechanism query') else q,**kw))
    workspace,receipt,baseline=flow.prepare_fresh_case(tmp_path/'frozen-batch',profile,focused=True)
    config=flow.fresh_config(receipt,profile)
    policy_profile=profile.model_copy(update={'context_window':1_000_000})
    config['policy_model_config']=policy_profile.model_dump(mode='json')
    runtime=flow.factory_for(profile,parser,trace,instances)(workspace,config)
    fixed=runtime.policy;paid=PolicyModel(LiveModelClient(runtime.memory,policy_profile,budget_microusd=flow.CAP,phase='policy'))
    from edara.framework.providers import live as provider
    original_send=provider.send_raw;selected=None;bad=None;batch_count=0;sent=[]
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if packet.get('mode')=='policy_task' or 'offers' in packet:
            correction=packet.get('mode')=='policy_task';sent.append('correction' if correction else 'policy')
            return _raw(prepared,model=configured.model,content=json.dumps(selected if correction else bad))
        if packet.get('kind') == 'core_exploration' and len(packet['review_packet']['artifact']['exploration']['queries']) == 4:
            import base64
            raw = await original_send(prepared, configured)
            body = json.loads(base64.b64decode(raw.body_base64))
            value = json.loads(body['choices'][0]['message']['content'])
            value.update(verdict='needs_more', next_searches=['Check the unresolved applicability boundary'])
            body['choices'][0]['message']['content'] = json.dumps(value)
            return raw.model_copy(update={'body_base64': base64.b64encode(json.dumps(body).encode()).decode()})
        return await original_send(prepared,configured)
    monkeypatch.setattr(provider,'send_raw',send)
    class Policy:
        def select(self,offers,observation,**kwargs):
            nonlocal selected,bad,batch_count
            from edara.framework.policy.selection_packet import saved_selection_request
            if saved_selection_request(paid.client,kwargs.get('job_id') or 'policy'):
                return paid.select(offers,observation,**kwargs)
            result=fixed.select(offers,observation,**kwargs)
            chosen=next(o for o in offers if o['offer_id']==result.offer_id)
            if chosen['operation']!='atom_evidence_batch':return result
            batch_count+=1;selected=result.model_dump(mode='json')
            for member in selected['research_task']['members']:
                member['queries']=[q if batch_count==1 else q+' followup' for q in member['queries']]
            bad=deepcopy(selected)
            if batch_count==2:bad['research_task']['members'][0]['search_scope']='An unauthorized change to the original search scope.'
            return paid.select(offers,observation,**kwargs)
        def audit(self,*args,**kwargs):return fixed.audit(*args,**kwargs)
    runtime.policy=Policy()
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
            budget_microusd=flow.CAP,audit_model=runtime.audit,config=config)
        from edara.framework.execution import correction
        original_child=correction._child
        def pause_before_repair(conn,origin,number,material,job_id):
            if material.get('mode')=='policy_task':
                service=RuntimeService(conn);state=service.get_execution(origin['execution_id'])
                service.control(origin['execution_id'],'pause',expected_control_revision=state['control_revision'],
                                idempotency_key='fixture-pause-frozen-task')
            return original_child(conn,origin,number,material,job_id)
        with monkeypatch.context() as historical:
            historical.setattr(correction,'_child',pause_before_repair)
            blocked=loop.run()
        assert blocked['status']=='paused',blocked
        assert sent==['policy','policy']
        db=runtime.memory;service=RuntimeService(db.conn);state=service.get_execution(loop.execution_id)
        saved={t:[dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')]
               for t in ('calls','execution_raw_responses','execution_attempts','reviews','policy_topic_core_records')}
        service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='resume-frozen-task')
        result=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=flow.CAP,
            audit_model=runtime.audit,config=state['config'],execution_id=loop.execution_id,run_id=loop.run_id,resume=True).run()
        assert result['status']=='plan_reviewed',result
        assert sent==['policy','policy','correction']
        for table,original in saved.items():
            assert [dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')][:len(original)]==original
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atom_evidence_batch_item' AND status='done'")['n']==6
        assert db.fetchone("SELECT COUNT(*) n FROM policy_topic_core_records WHERE kind='core_review'")['n']==1
        assert db.fetchone("SELECT COUNT(*) n FROM policy_topic_core_records WHERE kind='core_exploration'")['n']==6
        calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        again=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=flow.CAP,
            audit_model=runtime.audit,config=state['config'],execution_id=loop.execution_id,run_id=loop.run_id,resume=True).run()
        assert again['status']=='completed' and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls
    finally:runtime.close()
