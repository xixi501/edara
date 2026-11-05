"""Fresh Topic -> qualified Plan, then independent parallel fixture cases.

External answers are fixed; bootstrap, admission, R1 review, Policy, DFS, R2 and
batch ownership are real. No qualified version is seeded and no Backend exists.
"""
from __future__ import annotations
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import threading
import time

import pytest

from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.policy import research_tree as tree
from edara.framework.research.service import ResearchService
from edara.framework.research.policy import LIGHT_POLICY, PLAN_POLICY, active_policy
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_policy_offer_integration import (
    TOPIC, SOURCE, BootstrapResponse, SearchResponse, EvidenceResponse,
    ContrastAuthor, reviewers, choose_work,
)
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, TracingDispatcher, decision_for, selection_for, comparison_for,
)
from tests.framework.test_policy_experiments import PlanAuthor

CONFIG = {'mode':'fake','policy_protocol':'research/offers-v2',
          'authorization_scope':'research_plan',
          'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'}}
FORBIDDEN = {'prepare_resources','implement_experiment','verify_implementation',
             'execute_experiment','analyze_result','review_result','synthesize_study','handoff_writing'}


def write_proof(tmp_path, name, value):
    directory=Path(os.environ.get('EDARA_PLAN_EVIDENCE_DIR',str(tmp_path)))
    directory.mkdir(parents=True,exist_ok=True)
    path=directory/name
    assert not path.exists(), 'Do not overwrite a previous acceptance record'
    path.write_text(json.dumps(value,indent=2),encoding='utf8')


def prepare_case(parent, case_id):
    # X97 regression retains its frozen pre-X98 search policy; mandatory startup
    # and atom coverage are exercised by test_search_obligations_workflow.py.
    parent.mkdir(parents=True, exist_ok=True)
    source=parent/'source.md';source.write_text(SOURCE,encoding='utf8')
    value=bootstrap(parent/'topics',case_id+': '+TOPIC,files=[source],mode='fake',budget_microusd=100_000,
        require_supplementary_search=False,evidence_search_policy=None,min_papers=1,max_papers=3,
        planner_factory=lambda db,budget:BootstrapResponse(db),audit_factory=lambda db,budget:BootstrapResponse(db))
    workspace=Path(value['workspace'])
    db=Database(workspace/'research.db')
    try:
        assert active_policy(db.conn)==LIGHT_POLICY
        assert not ResearchService(db.conn).snapshot()['artifacts']
        assert db.fetchone('SELECT COUNT(*) n FROM research_review_bundles')['n']==0
        assert db.fetchone('SELECT COUNT(*) n FROM evidence')['n']==0
    finally:db.close()
    return workspace


class PlanWorkflowPolicy(ObservingPolicy):
    def __init__(self, *, trace, case_id, barrier=None):
        super().__init__(lambda _:None)
        self.trace,self.case_id,self.barrier=trace,case_id,barrier
        self.entered=False

    def select(self, offers, observation, **kwargs):
        self.observations.append(deepcopy(observation))
        if not self.entered:
            self.entered=True
            self.trace.append({'case_id':self.case_id,'event':'policy_started','time':time.monotonic()})
            if self.barrier:self.barrier.wait(timeout=30)
        enabled=[o for o in offers if o['enabled']]
        assert not any(o['action'] in FORBIDDEN for o in enabled)
        finish=next((o for o in enabled if o['operation']==observation['research_tree']['completion_target']),None)
        if finish:
            assert not any(o['action']=='author_artifact' for o in enabled)
            selected=OfferSelection(offer_id=finish['offer_id'],reason='Stop at the first exact independently qualified Plan.',
                research_task={'scope':'Fixed-response engineering validation only; no implementation or experiment is authorized.',
                    'limitations':['No real model quality or empirical validity is established.']})
        else:
            candidates=observation['candidates'];state=observation['research_tree']
            if len(candidates)<2:
                intent=choose_work(observation)
                if intent['action']=='author_artifact':
                    author=next(o for o in enabled if o['action']=='author_artifact' and o['artifact_kind']=='idea' and o['operation']=='create')
                    permitted={v['id'] for v in author['catalog'].values() if v['kind']=='evidence'}
                    intent=intent.model_copy(update={'evidence_refs':[e for e in intent.get('evidence_refs',[]) if e in permitted]})
                    assert intent['evidence_refs'], 'The author fixture needs a nonempty permitted technical basis'
                selected=selection_for(offers,intent)
            elif not state['active_branch_id']:
                chosen=next(c for c in candidates if 'Pair observation units' in c['payload']['mechanism'])
                focus=next(o for o in enabled if o['action']=='focus_candidate' and o['target_version']==chosen['version_id'])
                order=[chosen['version_id'],*[c['version_id'] for c in candidates if c['version_id']!=chosen['version_id']]]
                selected=OfferSelection(offer_id=focus['offer_id'],reason='Prioritize one candidate and preserve the unexplored alternative.',
                    research_task={'purpose':'Advance one source-bound route at a time.',
                        'candidate_refs':[next(k for k,v in focus['catalog'].items() if v['kind']=='version' and v['id']==identity) for identity in order]})
            else:
                forward=next((o for kind in ('method','proposal','experiment_plan') for o in enabled
                    if o['action']=='author_artifact' and o['artifact_kind']==kind and o['operation']=='create'),None)
                if forward:
                    task={'problem_refs':[k for k,v in forward['catalog'].items() if v['kind']=='problem'],
                          'evidence_refs':[k for k,v in forward['catalog'].items() if v['kind']=='evidence'],
                          'change':'Specify the next exact prospective scientific stage.',
                          'approach':'Use the qualified exact parent, preserve provenance and require independent review.',
                          'expected_information':'A source-bound design with explicit limitations.'}
                    if forward['artifact_kind']=='experiment_plan':
                        task['target_rq_refs']=[k for k,v in forward['catalog'].items() if v['kind']=='rq']
                    selected=OfferSelection(offer_id=forward['offer_id'],reason='Continue the only active scientific route.',research_task=task)
                else:
                    active=[c for c in candidates if c['version_id'] in state['active_version_ids']]
                    review=next((o for o in enabled if o['action']=='review_version'),None)
                    if review:
                        selected=OfferSelection(offer_id=review['offer_id'],reason='Obtain the required independent review.',research_task={'purpose':'Review the exact current version only.'})
                    elif active and observation['research']['current_selection'] is None:
                        selected=selection_for(offers,decision_for(observation,'select_candidate',target=active[0],parameters={'comparison':comparison_for(candidates)}))
                    else:
                        raise AssertionError('No bounded forward action: '+repr([(o['action'],o['operation'],o.get('artifact_kind')) for o in enabled]))
        self.selections.append(selected.model_dump(mode='json'))
        return selected


def runtime_factory(trace, instances, *, parallel=False):
    barrier=threading.Barrier(2) if parallel else None
    started=set();lock=threading.Lock()
    def factory(workspace, config):
        workspace=Path(workspace);case_id=workspace.name
        db=Database(workspace/'research.db')
        with lock:first=case_id not in started;started.add(case_id)
        policy=PlanWorkflowPolicy(trace=trace,case_id=case_id,barrier=barrier if first else None)
        author=ContrastAuthor(db)
        dispatcher=TracingDispatcher(workspace,mode='fake',scout_search=SearchResponse(),
            p2_clients={'idea':author,'method':author},p3_editor=author,evidence_assessor=EvidenceResponse(db),
            reviewers=reviewers(db),experiment_clients={'experiment_plan':PlanAuthor(db)})
        instances.append({'workspace':workspace,'db':db,'policy':policy,'dispatcher':dispatcher,'thread':threading.get_ident()})
        return Runtime(policy,policy,dispatcher,memory=db,config=config)
    return factory


def verify_topic(workspace, instances, target='plan_reviewed'):
    db=Database(Path(workspace)/'research.db')
    try:
        science=ResearchService(db.conn);state=tree.view(db.conn)
        assert state['status']==target
        assert state['completion_target']==target
        assert state['authorization_scope']=='research_plan'
        assert active_policy(db.conn)==PLAN_POLICY
        plan=science.get_version(state['final_version_id']);qualification=science.eligibility(plan['version_id'])
        assert plan['kind']=='experiment_plan' and qualification['qualification']=='eligible'
        assert qualification['required_reviewers']==qualification['completed_reviewers']==1
        assert qualification['review_completed']
        unexplored=[b for b in state['branches'] if b['state']=='unexplored']
        assert len(unexplored)==1 and unexplored[0]['kind']=='idea'
        assert not any(b['parent_id']==unexplored[0]['branch_id'] for b in state['branches'])
        kinds={r['kind'] for r in db.fetchall('SELECT kind FROM research_versions')}
        assert {'idea','method','proposal','experiment_plan'}<=kinds
        assert not {'result_assessment','study_synthesis'} & kinds
        dispatches=[d['action'] for instance in instances if instance['workspace']==Path(workspace) for d in instance['dispatcher'].dispatched]
        assert not set(dispatches) & FORBIDDEN
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")['n']==0
        for table in ('experiment_implementations','experiment_implementation_versions','experiment_runs'):
            if db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)):
                assert db.fetchone('SELECT COUNT(*) n FROM '+table)['n']==0
        return {'status':state['status'],'plan_version_id':plan['version_id'],'qualification':qualification['qualification'],
            'required_reviewers':qualification['required_reviewers'],'unexplored_branches':len(unexplored),
            'calls':db.fetchone('SELECT COUNT(*) n FROM calls')['n'],'budget':RuntimeService(db.conn).budget(),
            'implementation_or_experiment_dispatches':0}
    finally:db.close()


@pytest.mark.parametrize('target', ['plan_reviewed','plan_delivered'])
def test_single_topic_stops_at_first_qualified_plan_before_implementation(tmp_path, target):
    workspace=prepare_case(tmp_path/'single','single-plan')
    trace=[];instances=[];factory=runtime_factory(trace,instances)
    config={**CONFIG,'budget_microusd':100_000, 'research_tree':{'protocol':'priority-dfs/v1','completion_target':target}}
    runtime=factory(workspace,config)
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',budget_microusd=100_000,
            execute=True,audit_model=runtime.audit,config=config)
        result=loop.run()
        assert result['status']==target,result
        proof=verify_topic(workspace,instances,target)
        before=runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        resumed=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',budget_microusd=100_000,
            execute=True,audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True).run()
        assert resumed['status']=='completed'
        stored=RuntimeService(runtime.memory.conn).get_execution(loop.execution_id)
        assert stored['status']=='completed' and stored['result']['status']==target
        assert runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']==before
        proof.update(replay_r2_status=stored['status'],replay_scientific_status=stored['result']['status'],replay_new_calls=0)
        from edara.framework.ui.current import snapshot
        projected=snapshot(runtime.memory.conn)
        assert projected['policy']['research_tree']['completion_target']==target
        assert projected['policy']['research_tree']['authorization_scope']=='research_plan'
        write_proof(tmp_path,'single-plan-proof.json',proof)
    finally:runtime.close()


@pytest.mark.parametrize('target', ['plan_reviewed','plan_delivered'])
def test_parallel_topics_keep_independent_plan_terminals(tmp_path, target):
    workspaces=[prepare_case(tmp_path/name,name) for name in ('parallel-a','parallel-b')]
    trace=[];instances=[];manager=PolicyWorkerManager(runtime_factory=runtime_factory(trace,instances,parallel=True))
    batch=BatchService(tmp_path/'batch-registry.db',worker_manager=manager)
    try:
        batch.create({'batch_id':'fixed-plan-benchmark','authorized_total_microusd':200_000,'max_active_topics':2,
            'entries':[{'entry_id':f'case-{i}','workspace':str(w),'allocation_microusd':100_000,'config':{**deepcopy(CONFIG),'research_tree':{'protocol':'priority-dfs/v1','completion_target':target}}} for i,w in enumerate(workspaces)]},idempotency_key='fixed-plan-benchmark-create')
        batch.start()
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            result=batch.snapshot('fixed-plan-benchmark')
            if all(e['status']==target for e in result['entries']):break
            if any(e['status']=='failed' for e in result['entries']):raise AssertionError(result)
            threading.Event().wait(.05)
        else:raise AssertionError(result)
        proofs=[verify_topic(w,instances,target) for w in workspaces]
        assert len({item['thread'] for item in instances})==2
        assert len([x for x in trace if x['event']=='policy_started'])==2
        assert all(e['completion_target']==target for e in result['entries'])
        assert all(e['goal_verified'] and e['completion_origin']=='this_execution' for e in result['entries'])
        assert all(e['delivery_verified'] and e['plan_reviewed_verified'] for e in result['entries'])
        assert sum(e['budget']['settled_cost_microusd'] for e in result['entries'])<=200_000
        write_proof(tmp_path,'parallel-plan-proof.json',{'batch':result,'topics':proofs,'trace':trace,'real_model_calls':0})
    finally:batch.close()
