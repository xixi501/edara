"""New research rounds: real Core/X92/DFS/R1/R2 chain with fixed HTTP only.

Source rows represent explicit carried extraction caches. Core selection, every
cross-paper exploration and all new scientific versions/Reviews are produced by
the real dispatchers. No qualified core or scientific result is SQL-seeded.
"""
from copy import deepcopy
import json
from pathlib import Path
import threading
import time

import pytest

from edara.framework.execution.batch import BatchService
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.p1b.models import WorkItem
from edara.framework.policy import research_rounds, topic_core
from edara.framework.policy.atom_evidence import limits as atom_limits
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.scout.runner import ScoutRunner
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_atom_evidence_sources import _source
from tests.framework.test_evidence_dfs_batch import _fixed_atom_http
from tests.framework.test_execution_operations import _raw
from tests.framework.test_policy_offer_integration import ContrastAuthor, EvidenceResponse, reviewers
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_plan_workflow import PlanWorkflowPolicy, verify_topic, write_proof
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_research_versions import idea_request
from tests.framework.test_topic_core_gate import _prepare_sources, ATOMS

OLD = 'OLD_SCIENTIFIC_ROUTE_MUST_STAY_OUTSIDE_NEW_PACKETS'


def prepare_case(parent, *, predecessor_status="waiting", policy=None, source_setup=None):
    parent.mkdir(parents=True)
    generator=research.__wrapped__(parent)
    db,service,contract=next(generator)
    try:
        _prepare_sources(db)
        _source(db,mode='fake')
        if source_setup is not None:
            source_setup(db)
        old=service.create_version(idea_request(contract).model_copy(update={'payload':{
            **idea_request(contract).payload,'prediction':OLD}}))
        runtime=RuntimeService(db.conn)
        with execution_scope(db,kind='policy',config={'mode':'fake'},budget_microusd=CAP) as previous:
            runtime.finish(previous['execution_id'],predecessor_status,result={'status':'historical_fixture'})
        request=make_round_request(db,service,contract,predecessor=previous['execution_id'],paper_ids=('p','other'))
        if policy:
            request['evidence_search_policy'] = policy
        receipt=start_round(db,research_rounds.preview(db.conn,request))
        assert service.snapshot()['artifacts'] == []
        return db.path.parent,receipt,old['version_id']
    finally:
        generator.close()


def fixed_http(monkeypatch,trace, *, profile_override=None):
    profile=_fixed_atom_http(monkeypatch,trace)
    if profile_override is not None:
        profile=profile_override
    from edara.framework.providers import live as provider
    old_send=provider.send_raw
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        assert OLD not in json.dumps(packet)
        if packet.get('kind') in {'paper_selection','core_draft','core_review','core_exploration'}:
            kind=packet['kind'];material=packet['review_packet']['artifact']
            trace.append({'event':'core_http','kind':kind,'thread':threading.get_ident()})
            if kind=='paper_selection':
                value={'items':[{'candidate_id':c['candidate_id'],
                    'verdict':'accepted' if c['candidate_id']=='carried-paper:p' else 'supporting',
                    'reason':'Preserve the source mechanism for scoped research' if c['candidate_id']=='carried-paper:p' else 'Comparison source for later evidence exploration',
                    'limitations':[]} for c in material['candidates']]}
            elif kind=='core_draft':
                value={'items':[{'atom_id':a['atom_id'],'role':'core','reason':'Distinct measured source conditions',
                    'rq_ids':packet['review_packet']['allowed_rq_ids'],'limitations':[]} for a in material['atoms']],
                    'merges':[],'coverage_gaps':[]}
            elif kind=='core_review':
                value={'verdict':'accepted','findings':[{'criterion':c,'atom_ids':list(ATOMS),'verdict':'accepted',
                    'reason':'Independently checked the frozen original source and conditions','source_refs':['p']}
                    for c in ('source_semantics','unit_conditions','relevance','deduplication','coverage')]}
            else:
                exploration=material['exploration']
                assert exploration['facts'] and not exploration['pending'] and not exploration['unknown']
                value={'atom_id':material['target']['atom_id'],'verdict':'sufficient',
                    'query_refs':[x['query_ref'] for x in exploration['queries']],
                    'read_refs':[x['read_ref'] for x in exploration['reads']],
                    'fact_refs':[x['fact_ref'] for x in exploration['facts']],
                    'review_refs':[x['review_ref'] for x in exploration['reviews']],
                    'reason':'The actual target queries, source reads and independent relation findings delimit the mechanism.',
                    'developments':['A different source reports a condition-dependent reversal.'],
                    'applicability':['Only the measured observation threshold.'],
                    'limitations':['No experiment or general population result is established.'],'gap':None,'next_searches':[]}
            return _raw(prepared,content=json.dumps(value),model=configured.model)
        if 'section_text' in packet:
            quote='The bounded effect reverses when the observation threshold changes.'
            value={'atoms':[{'claim':'Evidence unit '+str(i),'mechanism':'Conditional source variant '+str(i),
                'conditions':['Changed threshold'],'effect':'A bounded effect reverses','limitations':['Fixture source unit'],
                'quote':quote} for i in range(16)],
                'statements':[{'claim':quote,'quote':quote,'metric':'bounded response','conditions':['changed threshold']}]}
            return _raw(prepared,content=json.dumps(value),model=configured.model)
        return await old_send(prepared,configured)
    monkeypatch.setattr(provider,'send_raw',send)
    # Replace only the external model boundary of source selection/extraction.
    # The real AdmissionRunner, source hashes and RuleReviewer still execute.
    from edara.framework.scout.admission import AdmissionRunner
    run_sections=AdmissionRunner._run_sections
    def fixed_source(runner,*args,**kwargs):
        kwargs['client']=LiveModelClient(runner.db,profile,budget_microusd=CAP,phase='p1a')
        return run_sections(runner,*args,**kwargs)
    monkeypatch.setattr(AdmissionRunner,'_run_sections',fixed_source)
    return profile


class Search:
    def __init__(self):self.requests=[]
    def search(self,query,**kwargs):
        self.requests.append(query)
        if query=='mechanism query':
            return [WorkItem(source='crossref',external_id='10.1000/direct',title='Threshold evidence',authors='Fixture',year='2026',
                url='https://doi.org/10.1000/direct',abstract='A condition-dependent reversal directly measures the target.')]
        return []


class MixedAuthor(ContrastAuthor):
    def __init__(self,db,live):super().__init__(db);self.live=live
    def complete_json(self,system,user,**kwargs):
        assert OLD not in user
        client=self.live if kwargs.get('kind','').startswith('topic_') else super()
        value=client.complete_json(system,user,**kwargs)
        if client is self.live:self.last_call_id=self.live.last_call_id
        return value


class MixedEvidence:
    def __init__(self,db,live):self.live=live;self.fixed=EvidenceResponse(db)
    def __getattr__(self,name):return getattr(self.live,name)
    def __setattr__(self,name,value):
        if name in {'last_call_id','last_output_receipt'}:setattr(self.live,name,value)
        else:object.__setattr__(self,name,value)
    def complete_json(self,system,user,**kwargs):
        assert OLD not in user
        return (self.live if 'evidence_target' in json.loads(user) or kwargs.get('kind')=='output_correction'
                else self.fixed).complete_json(system,user,**kwargs)


class CoreThenPlan(PlanWorkflowPolicy):
    def __init__(self,db,**kwargs):super().__init__(**kwargs);self.db=db;self.core_entered=False
    def select(self,offers,observation,**kwargs):
        assert OLD not in json.dumps(observation)
        if not self.core_entered:
            self.core_entered=True
            if self.barrier:self.barrier.wait(timeout=30)
            self.barrier=None
        enabled=[o for o in offers if o['enabled']]
        core=observation['topic_core']
        if not core['usable_for_idea']:
            assert not any(o['action']=='author_artifact' for o in enabled)
            self.observations.append(deepcopy(observation))
            assert len(self.observations)<45, 'Unexpected no-progress Core action loop'
            if not core['topic_search']['completed']:
                offer=next(o for o in enabled if o['action']=='seek_evidence' and o['operation']!='atom_evidence')
                task={'problem_refs':[k for k,v in offer['catalog'].items() if v['kind']=='problem'],'queries':['initial topic query'],'max_results':2,
                    'approach':'Search the original Topic before selecting its source portfolio.',
                    'expected_information':'A recorded ordinary Topic query and source disposition.'}
            elif core['stage'] in {'paper_selection','core_selection','core_review','core_revision'}:
                operation={'paper_selection':'paper_selection','core_selection':'core_draft',
                    'core_review':'core_review','core_revision':'core_draft'}[core['stage']]
                offer=next(o for o in enabled if o['action']=='organize_evidence' and o['parameters']['core_operation']==operation)
                task={'purpose':'Complete the frozen source-first portfolio step.'}
            else:
                assessment=next((o for o in enabled if o['action']=='organize_evidence' and o['parameters']['core_operation']=='core_exploration'),None)
                if assessment:
                    offer=assessment;task={'purpose':'Independently evaluate the exact core exploration evidence.'}
                else:
                    done={m['atom_id'] for m in core['members'] if m['state'] in {'sufficient','gap'}}
                    offer=next(o for o in enabled if o['operation']=='atom_evidence' and o['parameters']['identity'] in set(ATOMS)-done)
                    task={'problem_refs':[],'queries':['mechanism query'],'max_results':2,'requested_need':'support',
                        'search_scope':'Test the exact mechanism and its stated boundary across domains',
                        'approach':'Read the source and independently assess its actual relation.',
                        'expected_information':'Cross-paper evidence with explicit measured boundaries.'}
            result=OfferSelection(offer_id=offer['offer_id'],reason='Complete every frozen core before generating any Idea.',research_task=task)
            self.selections.append(result.model_dump(mode='json'));return result
        selected=super().select(offers,observation,**kwargs)
        offer=next(o for o in offers if o['offer_id']==selected.offer_id)
        if offer['action'] in {'author_artifact','assess_evidence'}:
            task=dict(selected.research_task)
            task['evidence_refs']=[a for a in task.get('evidence_refs',[]) if offer['catalog'][a]['id'] in ATOMS]
            selected=selected.model_copy(update={'research_task':task})
            self.selections[-1]=selected.model_dump(mode='json')
        if offer['action']=='conclude':
            aliases={v['id']:k for k,v in offer['catalog'].items() if v['kind']=='search'}
            dispositions=[{'search_refs':[aliases[s['job_id']]],'outcome':'deferred','source_refs':[],
                'reason':'The fixture preserves the ordinary query while core and X92 receipts supply the actual scoped exploration.'}
                for s in observation['run_requirements']['searches']]
            selected=selected.model_copy(update={'research_task':{**selected.research_task,'search_dispositions':dispositions}})
            self.selections[-1]=selected.model_dump(mode='json')
        return selected


def factory_for(profile,trace,instances,*,parallel=False):
    barrier=threading.Barrier(2) if parallel else None
    def factory(workspace,config):
        workspace=Path(workspace);db=Database(workspace/'research.db')
        live=LiveModelClient(db,profile,budget_microusd=CAP,phase='p2')
        author=MixedAuthor(db,live)
        policy=CoreThenPlan(db,trace=trace,case_id=workspace.name,barrier=barrier)
        actual_reviewers=reviewers(db)
        for reviewer in actual_reviewers:
            original=reviewer.client.response
            def safe(packet,original=original):
                assert OLD not in json.dumps(packet)
                return original(packet)
            reviewer.client.response=safe
        dispatcher=TracingDispatcher(workspace,mode='fake',scout_search=Search(),
            evidence_assessor=MixedEvidence(db,live),reviewers=actual_reviewers,
            p2_clients={'idea':author,'method':author,'cross':live,'critic':live},p3_editor=author,
            experiment_clients={'experiment_plan':PlanAuthor(db)},
            admission_mode='fake',admission_model_config=profile.model_dump(mode='json'))
        instances.append({'workspace':workspace,'db':db,'policy':policy,'dispatcher':dispatcher,'thread':threading.get_ident()})
        return Runtime(policy,policy,dispatcher,memory=db,config=config)
    return factory


def config_for(receipt,profile):
    return {**policy_config(receipt),'policy_protocol':'research/offers-v2','budget_microusd':CAP,
        'atom_evidence_limits':atom_limits({'max_sections':1,'max_atoms_per_section':16}),
        'p2_model_config':profile.model_dump(mode='json'),'p2_critic_model_config':profile.model_dump(mode='json'),
        'supplement_admission_model_config':profile.model_dump(mode='json')}


def check_complete(workspace,instances,old_id,*,source_dispatches=3):
    proof=verify_topic(workspace,instances)
    db=Database(workspace/'research.db')
    try:
        core=topic_core.projection(db.conn)
        assert core['usable_for_idea'] and core['counts']['required']==core['counts']['reviewed']==3
        assert {m['atom_id'] for m in core['members']}==set(ATOMS)
        assert core['counts']['evidence_units']==16
        assert db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='cross_relation'")['n']>0
        assert db.fetchone('SELECT payload_json FROM research_versions WHERE version_id=?',(old_id,))['payload_json'].find(OLD)>=0
        calls=[d for x in instances if x['workspace']==workspace for d in x['dispatcher'].dispatched]
        first_author=next(i for i,d in enumerate(calls) if d['action']=='author_artifact')
        assessments=[i for i,d in enumerate(calls) if d['parameters'].get('core_operation')=='core_exploration']
        assert len(assessments)==3 and max(assessments)<first_author
        assert len([d for d in calls[:first_author] if d['parameters'].get('evidence_target')])==source_dispatches
        proof.update(core_counts=core['counts'],all_core_assessments_before_author=True,old_scientific_history_preserved=True)
        return proof
    finally:db.close()


def test_single_new_round_all_core_exploration_precedes_first_qualified_plan(tmp_path,monkeypatch):
    trace=[];instances=[];profile=fixed_http(monkeypatch,trace)
    workspace,receipt,old=prepare_case(tmp_path/'single')
    config=config_for(receipt,profile);runtime=factory_for(profile,trace,instances)(workspace,config)
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config)
        result=loop.run()
        assert result['status']=='plan_reviewed',result
        proof=check_complete(workspace,instances,old)
        count=runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        repeated=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True).run()
        assert repeated['status']=='completed' and runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']==count
        write_proof(tmp_path,'topic-core-single-proof.json',{**proof,'replay_new_calls':0,'real_model_calls':0})
    finally:runtime.close()


@pytest.mark.parametrize('historical_failure',[False,True],ids=['automatic','paused-source-recovery'])
def test_unavailable_source_replacement_reaches_independent_reviews_and_plan_gate(tmp_path,monkeypatch,historical_failure):
    """A bad public PDF is a read limitation, including at the terminal Gate."""
    import httpx
    from tests.framework.test_public_pdf_admission import fixed_http as public_http
    from edara.framework.providers import live as provider
    from edara.framework.policy.source_reading import resolved_acquisition_failure,verify_acquisition_failure
    trace=[];instances=[];profile=fixed_http(monkeypatch,trace)
    pending_selection=None
    original_send=provider.send_raw
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if 'offers' in packet:
            return _raw(prepared,model=configured.model,content=pending_selection.model_dump_json())
        if packet.get('candidates') and 'hit_id' in packet['candidates'][0]:
            return _raw(prepared,model=configured.model,content=json.dumps({'assessments':[
                {'hit_id':h['hit_id'],'relevant':True,'reason':'A source reporting the target mechanism','limitations':[]}
                for h in packet['candidates']]}))
        return await original_send(prepared,configured)
    monkeypatch.setattr(provider,'send_raw',send)
    original_search=Search.search
    def search(client,query,**kwargs):
        result=original_search(client,query,**kwargs)
        return ([WorkItem(source='fixture',external_id='unavailable',title='Unavailable measurement',authors='Fixture',year='2026',
            url='https://papers.example.org/unavailable.pdf',abstract='A measurement of the same bounded mechanism.')]+result
            if query=='mechanism query' else result)
    monkeypatch.setattr(Search,'search',search)
    downloads=[]
    def download(request):
        downloads.append(str(request.url))
        assert str(request.url)=='https://papers.example.org/unavailable.pdf'
        return httpx.Response(200,headers={'content-type':'text/html'},content=b'<html>Paper is unavailable</html>')
    public_http(monkeypatch,download)
    workspace,receipt,old=prepare_case(tmp_path/'source-replacement')
    policy_profile=profile.model_copy(update={'context_window':1_000_000})
    config={**config_for(receipt,profile),'policy_model_config':policy_profile.model_dump(mode='json')}
    runtime=factory_for(profile,trace,instances)(workspace,config)
    fixed_policy=runtime.policy
    if historical_failure:
        from edara.framework.policy.model import PolicyModel
        paid=PolicyModel(LiveModelClient(runtime.memory,policy_profile,budget_microusd=CAP,phase='policy'))
        class PaidSourcePolicy:
            def select(self,offers,observation,**kwargs):
                nonlocal pending_selection
                if any(o['enabled'] and o['operation']=='atom_evidence' for o in offers):
                    # Only evidence searches need a real saved selection for this recovery fixture.
                    core=observation['topic_core']
                    if core['stage']=='core_exploration' and not any(o['enabled'] and o['parameters'].get('core_operation')=='core_exploration' for o in offers):
                        pending_selection=fixed_policy.select(offers,observation,**kwargs)
                        return paid.select(offers,observation,**kwargs)
                return fixed_policy.select(offers,observation,**kwargs)
            def audit(self,*args,**kwargs):return fixed_policy.audit(*args,**kwargs)
        runtime.policy=PaidSourcePolicy()
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config)
        if historical_failure:
            with monkeypatch.context() as original_code:
                from edara.framework.policy.source_reading import acquisition_failure
                from edara.framework.execution.context import current_context
                def pause_captured_download(conn, *args, **kwargs):
                    if kwargs.get('download_job_id'):
                        context=current_context(conn);service=RuntimeService(conn)
                        state=service.get_execution(context['execution_id'])
                        service.control(state['execution_id'],'pause',expected_control_revision=state['control_revision'],
                            idempotency_key='fixture-pause-captured-download',reason='Offline interruption after the source receipt')
                        service.assert_dispatch(state['execution_id'],context['owner_token'],context['control_revision'])
                    return acquisition_failure(conn,*args,**kwargs)
                original_code.setattr('edara.framework.policy.source_reading.acquisition_failure',pause_captured_download)
                failed=loop.run()
            assert failed['status']=='paused',failed
            db=runtime.memory;service=RuntimeService(db.conn)
            before={table:[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                    for table in ('calls','execution_raw_responses','execution_attempts','execution_settlements')}
            money=service.budget();state=service.get_execution(loop.execution_id)
            assert state['status']=='paused'
            assert service.budget()==money
            assert service.get_execution(loop.execution_id)['config_sha256']==state['config_sha256']
            service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],
                idempotency_key='resume-captured-source')
            loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
                audit_model=runtime.audit,config=state['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id)
            result=loop.run()
            for table,original in before.items():
                current=[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                assert current[:len(original)]==original,table
        else:
            result=loop.run()
        assert result['status']=='plan_reviewed',result
        proof=check_complete(workspace,instances,old,source_dispatches=4 if historical_failure else 3)
        db=runtime.memory
        failures=[json.loads(r['result_json']) for r in db.fetchall('SELECT result_json FROM policy_evidence_reads')
                  if json.loads(r['result_json']).get('status')=='source_unavailable']
        assert len(failures)==3 and len(downloads)==1
        for failure in failures:
            assert verify_acquisition_failure(db.conn,failure)==failure
            assert resolved_acquisition_failure(db.conn,failure['download_job_id'])
            assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(failure['download_job_id'],))['status']=='blocked'
        assert not any(d['action']=='request_user_input' for d in instances[0]['dispatcher'].dispatched)
        before=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        repeated=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True).run()
        assert repeated['status']=='completed' and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==before
        write_proof(tmp_path,'source-replacement-plan-proof.json',{**proof,'source_failures_retained':3,
            'download_attempts':len(downloads),'replay_new_calls':0,'real_model_calls':0})
    finally:runtime.close()


def test_parallel_new_round_topics_keep_core_and_plan_terminals_isolated(tmp_path,monkeypatch):
    trace=[];instances=[];profile=fixed_http(monkeypatch,trace)
    cases=[prepare_case(tmp_path/name,predecessor_status='completed') for name in ('parallel-a','parallel-b')]
    manager=PolicyWorkerManager(runtime_factory=factory_for(profile,trace,instances,parallel=True))
    batch=BatchService(tmp_path/'batch-registry.db',worker_manager=manager)
    try:
        batch.create({'batch_id':'topic-core-offline','authorized_total_microusd':2*CAP,'max_active_topics':2,
            'accounts':[{'account_id':profile.account_id,'base_url':profile.base_url,'credential_env':profile.credential_env,'capacity':2}],
            'entries':[{'entry_id':'case-'+str(i),'workspace':str(w),'allocation_microusd':CAP,'config':config_for(r,profile)}
                for i,(w,r,old) in enumerate(cases)]},idempotency_key='topic-core-offline')
        batch.start();deadline=time.monotonic()+600
        while time.monotonic()<deadline:
            result=batch.snapshot('topic-core-offline')
            if all(e['status']=='plan_reviewed' for e in result['entries']):break
            if any(e['status'] in {'failed','stopped'} for e in result['entries']):raise AssertionError(result)
            for item in instances:
                observed=Database(item['workspace']/'research.db')
                try:
                    run=observed.fetchone('SELECT status,error FROM policy_runs ORDER BY rowid DESC LIMIT 1')
                    if run and run['status'] in {'output_blocked','dispatch_failed','invalid_decision','audit_failed','technical_blocked'}:
                        raise AssertionError(dict(run))
                finally:observed.close()
            threading.Event().wait(.1)
        else:raise AssertionError(result)
        proofs=[check_complete(w,instances,old) for w,r,old in cases]
        assert len({i['thread'] for i in instances})==2
        assert all(e['goal_verified'] and e['completion_origin']=='this_execution' for e in result['entries'])
        write_proof(tmp_path,'topic-core-parallel-proof.json',{'topics':proofs,'batch':result,'real_model_calls':0})
    finally:batch.close()
