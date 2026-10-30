"""Incomplete opinions and access-limited gaps retain original independent results."""
from copy import deepcopy
import base64
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from edara.framework.policy import topic_core_contracts as contracts
from tests.framework.test_topic_core_contracts import exploration_fixture, _coverage_packet


def coverage():
    return [{'relation':name,'status':'found' if name=='support' else 'not_observed',
             'evidence_refs':['fact1'] if name=='support' else [],'reason':'Only the bounded recorded evidence.'}
            for name in ('support','counterexample','boundary','extension')]


def unavailable(target,trace):
    original={**target,'need_id':'need-original','requested_need':'support','search_scope':'Bounded scope'}
    trace['reads']=[]
    trace['candidate_dispositions']=[{'disposition_ref':'d1','target_sha256':digest(target),'hit_id':'source-1',
        'canonical_hit_id':'source-1','query_refs':['q1'],'relevant':True,'reason':'Relevant but unavailable',
        'screen_job_id':'screen1','screen_result_sha256':digest('screen1')}]
    trace['reuse_manifest']={'target_sha256':digest(target),'needs':[{'need_id':'need-original',
        'original_target_sha256':digest(original)}]}
    trace['limitations']=[{'read_ref':'read-failed','reason':'source_read_failed','outcome':{
        'protocol':'atom-source-unavailable/v1','status':'source_unavailable','disposition':'skip_for_this_search',
        'source_ref':'source-1','evidence_target':original,'receipt_sha256':digest('receipt'),
        'download_job_id':'download1','source_job_id':'source-job1',
        'scientific_acceptance':False,'user_material_required':False}}]


@pytest.mark.parametrize('verdict',['needs_more','sufficient','gap'])
def test_missing_coverage_citation_can_only_publish_an_incomplete_opinion(verdict):
    target,trace,raw=exploration_fixture();raw.update(verdict=verdict,relation_coverage=coverage(),next_searches=['Search alternative sources'])
    raw['relation_coverage'][0]['evidence_refs']=[]
    packet=_coverage_packet(target,trace)
    if verdict!='needs_more':
        with pytest.raises(FrameworkError,match='found relation'):contracts.validate_exploration(raw,packet)
    else:
        result=contracts.validate_exploration(raw,packet)
        assert result.model_dump(mode='json')==raw
        assert contracts.exploration_coverage_diagnostics(result)==[{'relation':'support',
            'code':'found_without_evidence_refs','scientific_support':False,'next_action':'continue_targeted_exploration'}]
        raw['next_searches']=[]
        with pytest.raises(FrameworkError,match='search direction'):contracts.validate_exploration(raw,packet)


def test_exact_origin_reference_is_visible_but_does_not_establish_sufficiency():
    target,trace,raw=exploration_fixture();packet=_coverage_packet(target,trace)
    origin=sorted(contracts.exploration_origin_refs(packet['review_packet']['artifact']))[0]
    raw.update(verdict='needs_more',fact_refs=[],review_refs=[],next_searches=['Find independent work'],relation_coverage=coverage())
    raw['relation_coverage'][0]['evidence_refs']=[origin]
    assert contracts.validate_exploration(raw,packet).verdict=='needs_more'
    Draft202012Validator(contracts.output_schema('core_exploration',packet)).validate(raw)
    raw['verdict']='sufficient'
    with pytest.raises(FrameworkError,match='reviewed evidence'):contracts.validate_exploration(raw,packet)
    raw['verdict']='needs_more';raw['relation_coverage'][0]['evidence_refs']=['another-core-paper:section']
    with pytest.raises(FrameworkError,match='exact exploration trace'):contracts.validate_exploration(raw,packet)


@pytest.mark.parametrize('verdict', ['needs_more', 'sufficient'])
def test_empty_reference_projection_retains_opinion_but_cannot_establish_support(verdict):
    from edara.framework.execution.output_contract import OutputContract
    from edara.framework.execution.output_projection import recover_projection
    target, trace, raw = exploration_fixture(); unavailable(target, trace)
    trace['facts'] = []; trace['reviews'] = []
    packet = _coverage_packet(target, trace)
    raw.update(verdict=verdict, read_refs=['read-failed'], fact_refs=[], review_refs=[],
               next_searches=['Find an independent source'], relation_coverage=coverage())
    raw['relation_coverage'][0]['evidence_refs'] = sorted(contracts.exploration_origin_refs(packet['review_packet']['artifact']))[:1]
    contract = OutputContract(role='topic_core_exploration', semantic_validator='fixture/v1',
                              schema=contracts.output_schema('core_exploration', packet))
    request = {'user': json.dumps(packet), 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    value = recover_projection(raw, contract, request)
    assert value['payload'] == {**raw, 'read_refs': []}
    assert value['metadata']['unconsumed_collection_members'][0]['value'] == ['read-failed']
    if verdict == 'needs_more':
        assert contracts.validate_exploration(value['payload'], packet).verdict == 'needs_more'
    else:
        with pytest.raises(FrameworkError, match='reviewed evidence'):
            contracts.validate_exploration(value['payload'], packet)


@pytest.mark.parametrize('fault',[None,'foreign_target','foreign_need','missing_receipt','different_source','pending','unknown','technical_failure','unhandled_failure','missing_limitations'])
def test_gap_needs_exact_access_disposition_and_cannot_turn_failure_into_evidence(fault):
    target,trace,raw=exploration_fixture();unavailable(target,trace)
    raw.update(verdict='gap',read_refs=[],relation_coverage=coverage(),gap={
        'explored_scope':'The bounded conditions','exploration_basis':'Completed search with one inaccessible candidate',
        'unresolved_question':'Does the effect generalize?','not_established':['Unavailable material proves neither support nor absence']})
    value=trace['limitations'][0]['outcome']
    if fault=='foreign_target':value['evidence_target']['atom_id']='other'
    elif fault=='foreign_need':trace['reuse_manifest']['needs'][0]['need_id']='other'
    elif fault=='missing_receipt':value.pop('receipt_sha256')
    elif fault=='different_source':value['source_ref']='other'
    elif fault in {'pending','unknown'}:trace[fault]=True
    elif fault=='technical_failure':trace['technical_failures']=[{'reason':'unfinished_operation'}]
    elif fault=='unhandled_failure':value['protocol']='unhandled-provider-failure'
    elif fault=='missing_limitations':raw['limitations']=[]
    packet=_coverage_packet(target,trace)
    if fault:
        with pytest.raises(FrameworkError):contracts.validate_exploration(raw,packet)
    else:
        assert contracts.validate_exploration(raw,packet).model_dump(mode='json')==raw
        assert contracts.exploration_unavailable_sources(packet['review_packet']['artifact'])=={'source-1'}
        # Unavailable IDs never enter the evidence directory, even for needs_more.
        raw['relation_coverage'][0]['evidence_refs']=['read-failed']
        with pytest.raises(FrameworkError):contracts.validate_exploration(raw,packet)


def test_paid_exploration_recovery_reaches_independent_plan_gate(tmp_path,monkeypatch):
    from tests.framework import test_fresh_topic_workflow as flow
    from tests.framework.test_execution_operations import _raw
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy import topic_core
    from edara.framework.providers import live as provider
    trace=[];instances=[]
    profile,parser=flow.fixed_boundaries(monkeypatch,tmp_path,trace,atom_source_recovery=True)
    def clients(db,config,budget):
        live=LiveModelClient(db,profile,budget_microusd=budget,phase='p2')
        return {'cross':flow.MixedEvidence(db,live),'critic':live,'atomize':live,'canonical':live,'gap':live,'idea':live,'method':live}
    monkeypatch.setattr('edara.framework.policy.runtime._p2_clients',clients)
    search=flow.Search.search
    def sources(self,query,**kwargs):
        if query.startswith('mechanism query') and query.endswith('0'):
            return [flow.WorkItem(source='fixture',external_id='unavailable',title='Unavailable measurement',authors='Fixture',
                year='2026',url='https://example.org/unavailable.pdf',abstract='A condition-dependent mechanism.')]
        return search(self,'mechanism query' if query.startswith('mechanism query') else query,**kwargs)
    monkeypatch.setattr(flow.Search,'search',sources)
    original_send=provider.send_raw;seen={};packets={}
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        response=await original_send(prepared,configured)
        if packet.get('kind')!='core_exploration':return response
        material=packet['review_packet']['artifact'];atom=material['target']['atom_id']
        seen[atom]=seen.get(atom,0)+1
        if seen[atom]>1:return response
        body=json.loads(base64.b64decode(response.body_base64));value=json.loads(body['choices'][0]['message']['content'])
        ordinal=len(seen)
        if ordinal==1:value['verdict']='gap'
        if ordinal in (2,3):
            value.update(verdict='needs_more',next_searches=['Search another independent source under the same conditions'])
            value['relation_coverage'][0].update(status='found',evidence_refs=(
                sorted(contracts.exploration_origin_refs(material))[:1] if ordinal==2 else []))
        packets[atom]={'packet':packet,'value':value}
        return _raw(prepared,model=configured.model,content=json.dumps(value))
    monkeypatch.setattr(provider,'send_raw',send)
    workspace,receipt,baseline=flow.prepare_fresh_case(tmp_path/'exploration-recovery',profile,focused=True)
    config=flow.fresh_config(receipt,profile);runtime=flow.factory_for(profile,parser,trace,instances)(workspace,config)
    fixed=runtime.policy;rounds={};phase={'historical':True}
    class Policy:
        def select(self,offers,observation,**kwargs):
            if phase['historical'] and len(packets)==3:
                from edara.framework.execution.context import current_context
                from edara.framework.execution.service import RuntimeControlError
                service=RuntimeService(runtime.memory.conn);identity=current_context(runtime.memory.conn)['execution_id']
                state=service.get_execution(identity)
                service.control(identity,'pause',expected_control_revision=state['control_revision'],idempotency_key='fixture-historical-outputs-captured')
                raise RuntimeControlError('runtime_paused','Fixture pauses after saving the three original invalid outputs')
            result=fixed.select(offers,observation,**kwargs)
            offer=next(o for o in offers if o['offer_id']==result.offer_id)
            if offer['operation']=='atom_evidence_batch':
                task=deepcopy(result.research_task)
                for member in task['members']:
                    atom=offer['catalog'][member['target_ref']]['id'];rounds[atom]=rounds.get(atom,0)+1
                    if rounds[atom]>1:member['queries']=[q+' alternative' for q in member['queries']]
                result=result.model_copy(update={'research_task':task})
            return result
        def audit(self,*a,**kw):return fixed.audit(*a,**kw)
    runtime.policy=Policy();validate=contracts.validate_exploration
    def historical(value,packet):
        material=packet['review_packet']['artifact'];result=contracts.CoreExplorationAssessment.model_validate(value)
        if result.verdict=='gap' and contracts.exploration_unavailable_sources(material):
            raise FrameworkError('topic_core_contract_invalid','Relevant unread or failed sources are not an empty evidence gap')
        if result.verdict=='needs_more':
            raise FrameworkError('topic_core_contract_invalid','A found relation dimension needs exact evidence references')
        return validate(value,packet)
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
            budget_microusd=flow.CAP,audit_model=runtime.audit,config=config)
        with monkeypatch.context() as old:
            old.setattr(contracts,'validate_exploration',historical)
            # This saved run predates task isolation and automatic CoreSet
            # revisions. Reproduce its old waiting boundary before replaying.
            old.setattr('edara.framework.policy.failure_recovery.capture',
                        lambda *a,**kw:{'next_action':'bounded_replan'})
            result=loop.run()
        phase['historical']=False
        assert result['status'] in {'paused','output_blocked'},result
        assert len(packets)==3 and sum(seen.values())==3
        db=runtime.memory;service=RuntimeService(db.conn);state=service.get_execution(loop.execution_id)
        tables=('calls','execution_operations','execution_attempts','execution_raw_responses','execution_processing','reviews','policy_topic_core_records')
        saved={t:[dict(r) for r in db.fetchall('SELECT * FROM '+t+' ORDER BY rowid')] for t in tables}
        service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],idempotency_key='resume-original-explorations')
        resumed=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
            budget_microusd=flow.CAP,audit_model=runtime.audit,config=state['config'],execution_id=loop.execution_id,
            run_id=loop.run_id,resume=True).run()
        assert resumed['status']=='plan_reviewed',resumed
        for table,before in saved.items():assert [dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')][:len(before)]==before
        assert db.fetchone("SELECT COUNT(*) n FROM policy_topic_core_records WHERE kind='core_review'")['n']==1
        assert sorted(seen.values())==[1,2,2] # New materials, never resampling an original packet.
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n']==0
        records=topic_core.records(db.conn,kind='core_exploration')
        for original in packets.values():
            saved_record=next(r for r in records if r['packet']==original['packet'])
            expected={k:v for k,v in original['value'].items() if k!='verdict_reason'}
            assert saved_record['result']==validate(expected,original['packet']).model_dump(mode='json')
        context=topic_core._assessment_context(db.conn,next(r for r in records if r['status']=='needs_more' and
            any(i['status']=='found' and not i['evidence_refs'] for i in r['result']['relation_coverage'])))
        assert context['coverage_diagnostics'][0]['scientific_support'] is False
        calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        again=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=flow.CAP,
            audit_model=runtime.audit,config=state['config'],execution_id=loop.execution_id,run_id=loop.run_id,resume=True).run()
        assert again['status']=='completed' and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls
    finally:runtime.close()
