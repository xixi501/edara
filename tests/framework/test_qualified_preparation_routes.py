"""Qualified Plans route using current facts; all work uses isolated fixtures."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments import store
from edara.framework.policy.author_review import verified_preparation_route
from edara.framework.policy.current_state import scoped_pending
from edara.framework.policy.offers import offers_from_view, compile_selection
from edara.framework.policy.reopening import candidates, verify_reopen, basis_errors, PROTOCOL
from edara.framework.policy.research_observation import snapshot
from edara.framework.research.fake import fake_reviewers
from tests.framework.experiment_fixture import JSONClient
from tests.framework.test_preparation_loop import prepare_authority, config
from tests.framework.test_preparation_responsibility import POLICY
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_research_versions import research


def setup(research):
    db,svc,_=research
    svc.apply_review_policy(svc.review_policy_preview(policy_version='research-stage/light-plan-v1',author_review_routing='author-review/v1'),
        idempotency_key='qualified-routing-light',execution_context={'source':'test','actor':'fixture'})
    experiments,plan,mandate=prepare_authority(research,models=True)
    cfg=config(True);cfg['preparation']['responsibility_policy']=POLICY
    return db,svc,experiments,plan,mandate,cfg


def test_eligible_plan_enters_original_preparation_task_without_policy_or_audit(research):
    db,svc,experiments,plan,mandate,cfg=setup(research)
    before=deepcopy(svc.get_version(plan['version_id']))
    def never_policy(view):raise AssertionError('Qualified preparation must not buy a planning decision')
    policy=ObservingPolicy(never_policy)
    implementation=JSONClient(db,{'action':'needs_design','reason':'A real preparation check requires an explicit scientific choice',
        'design_task':{'question':'Choose which declared scoring alternative the implementation should use',
                       'required_outputs':['An explicit reviewed scoring definition']}})
    result,dispatcher=run_policy(db,policy,steps=1,policy_config=cfg|{'policy_protocol':'research/offers-v2'},
        experiment_clients={'implementation':implementation,'reference_analyst':JSONClient(db,{}),
                            'implementation_verifier':JSONClient(db,{})},reviewers=fake_reviewers(db))
    assert result['status']=='paused',result
    assert not policy.observations and not policy.audited and len(implementation.requests)==1
    step=dict(db.fetchone("SELECT * FROM policy_steps WHERE action='implement_experiment' ORDER BY step DESC LIMIT 1"))
    assert step['decision_job_id'] is None and step['audit_job_id'] is None
    assert verified_preparation_route(db.conn,step,json.loads(step['decision_json']))
    with pytest.raises(FrameworkError):
        verified_preparation_route(db.conn,step,{**json.loads(step['decision_json']),'target_version':'foreign'})
    tasks=[dict(r) for r in db.fetchall("SELECT job_id,parent_job_id,execution_id FROM jobs WHERE kind='experiment_preparation'")]
    assert len(tasks)==1 and tasks[0]['parent_job_id']==tasks[0]['execution_id']
    assert svc.get_version(plan['version_id'])==before
    # The new recorded finding can justify reopening; the old qualification alone cannot.
    sources=candidates(db.conn,plan['version_id'],result['execution_id'])
    assert len(sources)==1 and sources[0]['trigger_kind']=='implementation_finding'
    view=snapshot(db.conn)
    reopen=next(o for o in offers_from_view(view) if o.action=='author_artifact' and o.operation=='reopen')
    assert reopen.enabled,reopen.blocking_reasons
    catalogue=reopen.catalog
    trigger=next(k for k,v in catalogue.items() if v['kind']=='design_trigger')
    value=compile_selection(reopen,{'offer_id':reopen.offer_id,'reason':'Act on the actual current preparation finding.',
        'research_task':{'problem_refs':[],'evidence_refs':[k for k,v in catalogue.items() if v['kind']=='evidence'],
            'target_rq_refs':[k for k,v in catalogue.items() if v['kind']=='rq' and v['id']=='rq-1'],
            'change':'Define the exact disputed scoring choice.','approach':'Use the supplied current finding.',
            'expected_information':'A revised independently checkable definition.',
            'reopen_basis':{'target_version':plan['version_id'],'trigger_kind':'implementation_finding','trigger_ref':trigger,
                            'affected_fields':['analysis'],'reason':'The saved preparation finding exposes an undefined choice.'}}})
    assert value.parameters['reopen_basis']['trigger_ref']==sources[0]['trigger_ref']
    assert value.parameters['reopen_source_sha256']==sources[0]['source_sha256']
    from edara.framework.policy.validator import require_valid
    require_valid(value,view,allow_new_version=True,remaining_microusd=100000)


def test_unrelated_old_pending_does_not_hide_current_dependency_or_unknown():
    view={'research':{'artifacts':[{'version_id':'plan','dependencies':[{'version_id':'proposal'}]},
                                  {'version_id':'proposal','dependencies':[{'version_id':'idea-current'}]},
                                  {'version_id':'idea-current','dependencies':[]}]},
          'technical_pending':[{'version_id':'idea-old','status':'unavailable'},{'version_id':'idea-current','status':'unknown'}],
          'output_pending':[]}
    out=scoped_pending(view,target_version='plan',execution_id='run')
    assert {v['version_id'] for v in out['technical_pending']}=={'idea-current'}
    assert any(v.get('version_id')=='idea-old' for v in out['historical_pending'])
    assert view['technical_pending'][1]['status']=='unknown'


def test_qualified_plan_without_new_basis_cannot_select_old_revision(research):
    db,svc,_,plan,_,cfg=setup(research)
    with execution_scope(db,kind='policy',config=cfg,budget_microusd=100000) as e:
        view=snapshot(db.conn);offers=offers_from_view(view)
        old=next(o for o in offers if o.action=='author_artifact' and o.target_version==plan['version_id'] and o.operation=='revise')
        assert not old.enabled and 'qualified_plan_requires_new_basis' in old.blocking_reasons
        assert not any(o.operation=='reopen' for o in offers)
        with pytest.raises(FrameworkError):compile_selection(old,{'offer_id':old.offer_id,'reason':'Repeat the old concern','research_task':{}})
        assert basis_errors({'target_version':plan['version_id'],'trigger_kind':'implementation_finding','trigger_ref':'old-focus',
            'affected_fields':['analysis'],'reason':'Old wording again'},plan['version_id'],[])==['qualified_plan_reopen_source_invalid']


def test_reopen_requires_exact_current_saved_source_and_cannot_reset_with_new_job(research):
    db,svc,_,plan,_,cfg=setup(research)
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy.science import PolicyScienceService
    with execution_scope(db,kind='policy',config=cfg,budget_microusd=100000) as e:
        source_job=start_job(db,kind='preparation-fixture',phase='experiment',payload={})
        with job_scope(db,source_job),store.transaction(db.conn):
            fact=store.put(db.conn,'preparation_steps',plan['version_id'],source_job,
                {'task_id':'actual-task','action':'needs_design','outcome':{'status':'needs_design','plan_version_id':plan['version_id'],
                  'source_job_id':source_job,'reason':'Actual synthetic computation identified an undefined scoring target'}})
        available=candidates(db.conn,plan['version_id'],e['execution_id']);assert len(available)==1
        basis={k:available[0][k] for k in ['target_version','trigger_kind','trigger_ref']}
        basis.update(affected_fields=['analysis'],reason='Resolve the actual saved computation finding')
        decision={'action':'author_artifact','artifact_kind':'experiment_plan','target_version':plan['version_id'],
                  'parameters':{'reopen_contract':PROTOCOL,'reopen_basis':basis,'reopen_source_sha256':available[0]['source_sha256']}}
        job=start_job(db,kind='author-fixture',phase='research',payload={'decision':decision})
        with job_scope(db,job):
            verify_reopen(db.conn,decision)
            assert not candidates(db.conn,'unknown',e['execution_id'])
            with pytest.raises(FrameworkError):verify_reopen(db.conn,{**decision,'parameters':{**decision['parameters'],'reopen_basis':{**basis,'trigger_ref':'old-focus'}}})
            with store.transaction(db.conn):
                # Existing scientific admission is the consumption record; no new reopening ledger.
                db.conn.execute('INSERT INTO policy_science_admissions VALUES(?,?,?,?,?,?,?,?)',
                    ('fixture-reopen-admission',job,'fixture-step','fixture-family',None,'fixture-fingerprint',store.canonical({'decision':decision}),'2026-10-26T23:59:59+00:00'))
            verify_reopen(db.conn,decision)
        assert candidates(db.conn,plan['version_id'],e['execution_id'])==[]
        second=start_job(db,kind='another-author',phase='research',payload={'decision':decision})
        with job_scope(db,second),pytest.raises(FrameworkError,match='already owns'):verify_reopen(db.conn,decision)


def test_new_evidence_requires_new_admitted_content_and_explicit_user_change(research):
    from datetime import datetime,timezone,timedelta
    from edara.framework.policy.science import PolicyScienceService
    db,svc,_,plan,mandate,cfg=setup(research)
    later=(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat()
    original=dict(db.fetchone('SELECT * FROM evidence WHERE evidence_id=?',(plan['evidence'][0]['evidence_id'],)))
    def add(identity,claim=None):
        copied={**original,'evidence_id':identity,'created_at':later}
        if claim:copied['claim']=claim
        db.execute('INSERT INTO evidence('+','.join(copied)+') VALUES('+','.join('?' for _ in copied)+')',tuple(copied.values()))
        db.conn.commit()
    add('new-alias-same-content')
    assert not candidates(db.conn,plan['version_id'])
    add('new-accepted-content','A newly admitted body observation with different scientific content.')
    evidence=candidates(db.conn,plan['version_id'])
    assert [x['trigger_ref'] for x in evidence]==['new-accepted-content']
    with execution_scope(db,kind='research_response',source='human',actor='fixture-user',config=cfg,budget_microusd=100000) as e:
        science=PolicyScienceService(db.conn)
        request=science.request_user_input({'status':'needs_user_decision','question':'Choose how this exact Plan should change.',
            'reason':'An explicit user scientific change is required.','expected_mandate_version':mandate['mandate_version'],
            'plan_version_id':plan['version_id'],'job_id':e['execution_id'],'idempotency_key':'explicit-change-question'})
        response=science.respond(request['request_id'],expected_mandate_version=mandate['mandate_version'],
            idempotency_key='explicit-plan-change',actor='fixture-user',answer={'resolution':'revise_plan','reason':'Change the authorized prospective design.'})
        visible=candidates(db.conn,plan['version_id'])
        assert any(x['trigger_ref']==response['response_id'] and x['trigger_kind']=='user_change' for x in visible)


def test_program_revision_projects_current_review_without_reviving_old_strategy(research, monkeypatch):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.author_review import REVISION_ROUTING
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.execution.store import digest
    from tests.framework.test_plan_only_loop import prepared_proposal, authorize_plan, make_loop
    from tests.framework.test_policy_experiments import PlanAuthor
    from edara.framework.providers import live
    db,service,science,proposal,_=prepared_proposal(research,monkeypatch)
    authorize_plan(db,service,science,proposal)
    old='Previously resolved: prepare synthetic reports before defining the design.'
    current='Define the paired scoring formula in the analysis.'
    reviews=[];authors=[]
    base_review=FakeStageClient.response; base_author=PlanAuthor.response
    def review(self,packet):
        result=base_review(self,packet)
        if packet.get('role')=='reviewer':
            reviews.append(packet['packet']['target']['version_id'])
            if len(reviews)==1:
                result['items']['experimental_design']={'verdict':'partial',
                    'reason':'The paired scoring rule needs an explicit formula.', 'evidence_ids':[],
                    'required_changes':[current], 'artifact_refs':['packet:/target/payload/analysis/aggregation']}
        return result
    def author(self,packet):
        authors.append(deepcopy(packet))
        if not packet.get('target'):return base_author(self,packet)
        analysis=deepcopy(packet['target']['analysis'])
        analysis['aggregation']='Sum each paired difference and divide by the fixed case count.'
        return {'base_version_id':packet['base_version_id'],'replacements':{'analysis':analysis},
                'reason':'Address the exact current independent Review finding.'}
    monkeypatch.setattr(FakeStageClient,'response',review)
    monkeypatch.setattr(PlanAuthor,'response',author)
    loop,dispatcher,policy,sent,_=make_loop(db,monkeypatch)
    loop.config['plan_revision_routing']=REVISION_ROUTING
    send=live.send_raw
    async def saved_history_response(prepared,profile):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        if 'offers' in packet and not authors:
            policy.answers[digest(packet)]['research_task']['approach']=old
        return await send(prepared,profile)
    monkeypatch.setattr(live,'send_raw',saved_history_response)
    result=loop.run()
    assert result['status']=='plan_reviewed',result
    assert len(authors)==2 and len(reviews)==2 and policy.selected==['author_artifact','conclude']
    original=dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' "
                             "AND decision_job_id IS NOT NULL",(loop.run_id,)))
    routed=dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' "
                           "AND decision_job_id IS NULL",(loop.run_id,)))
    before=json.loads(original['decision_json']);after=json.loads(routed['decision_json'])
    assert before['strategy']['mechanism']==old
    assert after['strategy']==before['strategy']  # Stagnation identity is not reset by presentation.
    assert authors[0]['task']['strategy']['mechanism']==old
    projected=authors[1]['task']['strategy']
    assert projected['mechanism']==current and old not in json.dumps(authors[1]['task'])
    assert projected['review_source']['version_id']==after['target_version']
    assert projected['review_source']['findings'][0]['votes'][0]['required_changes']==[current]
    assert projected['historical_route']['author_step_id']==original['step_id']
    job=dict(db.fetchone("SELECT job_id,payload FROM jobs WHERE kind='policy_author_experiment_plan' "
                        "AND json_extract(payload,'$.decision.target_version')=?",(after['target_version'],)))
    actions=ResearchActions(dispatcher,db)
    def must_not_reproject(*args,**kwargs):raise AssertionError('Captured author packet must replay unchanged')
    monkeypatch.setattr('edara.framework.policy.author_review.author_task_strategy',must_not_reproject)
    assert actions._author_packet_for_job(after,job['job_id'])==authors[1]


def test_original_requirement_id_with_partial_child_routes_directly_to_designer(research,monkeypatch):
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.research.models import VersionRequest,ExecutionContext
    from edara.framework.research.fake import FakeStageClient
    from tests.framework.test_research_versions import approve
    from tests.framework.test_policy_research_loop import decision_for
    db,svc,_,original,mandate,cfg=setup(research)
    from edara.framework.research.policy import LIGHT_POLICY
    svc.apply_review_policy(svc.review_policy_preview(policy_version=LIGHT_POLICY,author_review_routing='author-review/v1'),
        idempotency_key='retained-required-obligation-policy',execution_context={'source':'test','actor':'fixture'})
    requirement={'requirement_id':'original-scoring-obligation','text':'Define the scoring formula. Run a synthetic check.',
        'required_by':'plan_to_execution','source_ref':'fixture:original-scoring-obligation'}
    base=svc.create_version(VersionRequest(artifact_id=original['artifact_id'],kind='experiment_plan',
        payload={**original['payload'],'mandate_version':mandate['mandate_version']},expected_head=original['version_id'],
        topic_contract_version=original['topic_contract_version'],dependency_version_ids=(original['payload']['proposal_version_id'],),
        requirements=(requirement,),idempotency_key='original-requirement',reason='Retain the original design and preparation obligation',
        execution_context=ExecutionContext(source='test',actor='fixture')))
    approve(db,svc,base,overrides={'requirement:'+requirement['requirement_id']:'partial','experimental_design':'partial'})
    PolicyScienceService(db.conn).sync_families()
    author_calls=[];review_calls=[]
    def author(packet):
        author_calls.append(deepcopy(packet))
        if len(author_calls)==1:
            replacements={'requirement_classifications':[{'requirement_id':requirement['requirement_id'],
                'reason':'Preserve original wording and classify its design and preparation stages.',
                'parts':[{'verification_stage':'design','quote':'Define the scoring formula.'},
                         {'verification_stage':'preparation','quote':'Run a synthetic check.'}]}]}
        else:
            analysis=deepcopy(packet['target']['analysis']);analysis['aggregation']='Mean of all paired differences over the declared units.'
            replacements={'analysis':analysis}
        return {'base_version_id':packet['base_version_id'],'replacements':replacements,'reason':'Resolve the current independent scientific finding.'}
    base_review=FakeStageClient.response
    def review(self,packet):
        value=base_review(self,packet)
        if packet.get('role')=='reviewer':
            review_calls.append(packet)
            if len(review_calls)<=3:
                criterion=next(c for c in value['items'] if c.startswith('requirement:rqp-'))
                value['items'][criterion]={'verdict':'partial','reason':'The design clause needs a concrete aggregation formula.',
                    'evidence_ids':[],'required_changes':['Define the aggregation formula.'],
                    'artifact_refs':['packet:/target/payload/analysis/aggregation']}
        return value
    monkeypatch.setattr(FakeStageClient,'response',review)
    original_snapshot=PolicyLoop._research_snapshot
    def original_problem_registry(view):
        # Historical observations can contain only the original stored ID while
        # the current read model maps its exact independently reviewed children.
        if any(p['criterion'].startswith('requirement:rqp-') for p in view.get('problems',[])):
            view['problems']=[p for p in view['problems'] if not p['criterion'].startswith('requirement:rqp-')]
            view['current_task']['current_findings']=[p for p in view['current_task']['current_findings']
                if not p['criterion'].startswith('requirement:rqp-')]
        return view
    monkeypatch.setattr(PolicyLoop,'_research_snapshot',lambda loop:original_problem_registry(original_snapshot(loop)))
    from edara.framework.policy import loop as loop_module
    original_build=loop_module.build
    monkeypatch.setattr(loop_module,'build',lambda *args,**kwargs:original_problem_registry(original_build(*args,**kwargs)))
    choose=PolicyLoop._choose
    def pause_at_original_id_route(loop,step,observation):
        decision=choose(loop,step,observation)
        if decision.action=='author_artifact' and decision.target_version!=base['version_id']:
            state=loop.runtime.get_execution(loop.execution_id)
            loop.runtime.control(loop.execution_id,'pause',expected_control_revision=state['control_revision'],
                idempotency_key='pause-after-derived-requirement-route',reason='Inspect the fixed direct Designer delegation')
            raise RuntimeControlError('runtime_paused','Stop at the verified direct routing boundary')
        return decision
    monkeypatch.setattr(PolicyLoop,'_choose',pause_at_original_id_route)
    def first_author(view):
        if author_calls and (not review_calls or len(author_calls)==2):
            return decision_for(view,'review_version',target=svc.head(base['artifact_id']))
        assert not author_calls,'Ordinary current child rejection must not buy another Policy author decision'
        return decision_for(view,'author_artifact',target=base,artifact_kind='experiment_plan',
            parent_versions=[base['payload']['proposal_version_id']],parameters={'target_rq_ids':['rq-1']},
            proposed_change='Classify the retained original obligation without changing its words.')
    class Policy(ObservingPolicy):
        def select(self,offers,observation,**kwargs):
            selected=super().select(offers,observation,**kwargs)
            offer=next(o for o in offers if o['offer_id']==selected.offer_id)
            if offer['action']!='author_artifact':return selected
            catalogue=offer['catalog']
            current={p['problem_id'] for p in observation['current_task']['current_findings']}
            return selected.model_copy(update={'research_task':{**selected.research_task,
                'problem_refs':[k for k,v in catalogue.items() if v['kind']=='problem' and v['id'] in current][:1],
                'target_rq_refs':[k for k,v in catalogue.items() if v['kind']=='rq' and v['id']=='rq-1']}})
    policy=Policy(first_author)
    cfg.update(plan_revision_routing='review-designer/v1',policy_protocol='research/offers-v2')
    result,_=run_policy(db,policy,steps=4,policy_config=cfg,
        experiment_clients={'experiment_plan':JSONClient(db,author),'implementation':JSONClient(db,{}),
            'reference_analyst':JSONClient(db,{}),'implementation_verifier':JSONClient(db,{})},reviewers=fake_reviewers(db))
    assert result['status']=='paused',result
    assert len(author_calls)==1 and len(review_calls)==3 and len(policy.observations)==2
    steps=db.fetchall("SELECT decision_job_id FROM policy_steps WHERE action='author_artifact' ORDER BY step")
    assert len(steps)==2 and steps[0]['decision_job_id'] and steps[1]['decision_job_id'] is None
    routed=json.loads(db.fetchone("SELECT observation_json FROM policy_steps WHERE action='author_artifact' "
                                 "AND decision_job_id IS NULL")['observation_json'])
    blockers=routed['current_task']['qualification']['blocking_reasons']
    assert not [p for p in routed['problems'] if p.get('criterion') in blockers and p.get('blocking_current')]
    assert svc.eligibility(svc.head(base['artifact_id'])['version_id'])['qualification']=='ineligible'
    findings=[f for p in routed['current_task']['current_findings'] for f in p.get('feedback',[])]
    assert any(f.get('original_requirement_id')==requirement['requirement_id'] and f.get('blocking_current')
               and f['votes'][0]['required_changes']==['Define the aggregation formula.'] for f in findings)


def test_unsent_legacy_step_resumes_with_current_route_without_changing_saved_observation(research,monkeypatch):
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.execution.service import RuntimeControlError
    from edara.framework.policy.research_observation import scientific_binding
    from tests.framework.policy_test_control import ControlledPolicyLoop
    db,svc,_,plan,_,cfg=setup(research)
    cfg['policy_protocol']='research/offers-v2'
    saved={};choose=PolicyLoop._choose
    def pause_before_any_selection(loop,step,observation):
        if not saved:
            legacy=deepcopy(observation)
            legacy['focus']=legacy.pop('binding_focus',legacy.get('focus'))
            for key in ('projection','current_task','plan_reopen_candidates','historical_context','historical_pending'):
                legacy.pop(key,None)
            legacy['technical_pending']=[{'version_id':'unrelated-old-idea','status':'unavailable'}]
            encoded=json.dumps(legacy,ensure_ascii=False,sort_keys=True)
            loop.db.execute('UPDATE policy_steps SET observation_json=? WHERE step_id=?',(encoded,step['step_id']))
            loop.db.conn.commit()
            saved.update(step_id=step['step_id'],observation=encoded,binding=scientific_binding(legacy),
                         run_id=loop.run_id,execution_id=loop.execution_id)
            state=loop.runtime.get_execution(loop.execution_id)
            loop.runtime.control(loop.execution_id,'pause',expected_control_revision=state['control_revision'],
                idempotency_key='pause-unsent-historical-step',reason='Offline pause before any selection or dispatch')
            raise RuntimeControlError('runtime_paused','Offline pause before any new work')
        return choose(loop,step,observation)
    monkeypatch.setattr(PolicyLoop,'_choose',pause_before_any_selection)
    def never_policy(view):raise AssertionError('Unsent qualified historical step must route directly to preparation')
    policy=ObservingPolicy(never_policy)
    implementation=JSONClient(db,{'action':'needs_design','reason':'The actual preparation fixture found a design choice.',
        'design_task':{'question':'Select the declared scoring alternative.','required_outputs':['A reviewed scoring choice.']}})
    result,dispatcher=run_policy(db,policy,steps=1,policy_config=cfg,
        experiment_clients={'implementation':implementation,'reference_analyst':JSONClient(db,{}),
                            'implementation_verifier':JSONClient(db,{})},reviewers=fake_reviewers(db))
    assert result['status']=='paused' and not implementation.requests and not policy.observations
    runtime=RuntimeService(db.conn);state=runtime.get_execution(saved['execution_id'])
    runtime.control(saved['execution_id'],'resume',expected_control_revision=state['control_revision'],idempotency_key='resume-unsent-historical-step')
    resumed=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,audit_model=policy,
        max_steps=1,budget_microusd=100000,config=cfg,run_id=saved['run_id'],execution_id=saved['execution_id'])
    out=resumed.run()
    assert out['status']=='paused',out
    assert out['run_id']==saved['run_id'] and out['execution_id']==saved['execution_id']
    assert len(implementation.requests)==1 and not policy.observations and not policy.audited
    step=dict(db.fetchone('SELECT * FROM policy_steps WHERE step_id=?',(saved['step_id'],)))
    assert step['observation_json']==saved['observation']
    assert scientific_binding(json.loads(step['observation_json']))==saved['binding']
    assert step['decision_job_id'] is None and step['audit_job_id'] is None
    assert verified_preparation_route(db.conn,step,json.loads(step['decision_json']))
    assert svc.head(plan['artifact_id'])['version_id']==plan['version_id']
