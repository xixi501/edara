from copy import deepcopy
import json

import pytest
import control_fixture as f
from edara.agent.store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate
from edara.agent.run_control import control_batch, derive_completion
from edara.agent.turn_state import pending_turn


def test_run_summary_is_versioned_and_exposes_action_diagnostics(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        summary = loop.status()['summary']
        assert summary['schema_version'] == 'edara.agent-run-summary/v1'
        assert summary['task']['task_id']
        assert set(summary['progress']) == {
            'event_write', 'engineering_recovery', 'valid_material_update',
            'research_decision', 'problem_solved'}
        assert 'candidates' in summary['candidate_actions']
        assert summary['budget']['remaining']['model_calls'] >= 0
        assert (status_target := loop.status()['summary_target_state_ref'])
        assert status_target['sequence'] == summary['target_state_sequence']
        assert store.verify()['verdict'] == 'passed'


def test_pause_summary_preserves_the_prepared_candidate_snapshot(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        snapshot = {
            'schema_version': 'edara.agent-action-diagnosis/v1',
            'candidates': [
                {'candidate_id': 'research-request-action', 'excluded_reason': None, 'eligible': True},
            ],
            'route_exhausted': False,
            'safety_blockers': [],
            'safe_to_offer_direction_control': False,
            'pause_required': False,
        }
        loop.pause(
            created_at=f.NOW,
            reason_code='no_legal_action',
            diagnostic={
                'error_type': 'no_legal_action_diagnostic',
                'message': json.dumps(snapshot, sort_keys=True),
            },
        )
        assert loop.status()['summary']['candidate_actions'] == snapshot
        assert store.verify()['verdict'] == 'passed'


def test_continuous_w11_completes_with_independent_current_evidence(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, reviewer, reviews = f.setup(store, initialize=True)
        result = loop.run(clock=lambda:f.NOW, policy_model=policy)
        assert result['status'] == 'completed', result
        assert result['usage']['steps'] > 10 and result['usage']['executor_calls'] > 10
        assert transport.sends > 0 and reviews.sends == 1
        assert pending_turn(store.view()) is None
        records = store.view().references('completions')
        assert len(records) == 1
        completed = store.view().read_object(records[0][1])
        assert completed['verdict']['status'] == 'accepted' and completed['evidence_refs']
        # The summary is part of the same execution/turn commit.  It must
        # expose the material produced by that commit, rather than lagging by
        # one event until the next control transition.
        for event in store.history():
            execution_updates = [row for row in event['updates'] if row['collection'] == 'executions']
            if not execution_updates:
                continue
            summary_updates = [row for row in event['updates'] if row['collection'] == 'run_summaries']
            assert summary_updates
            summary = store.read_object(ObjectRef.parse(summary_updates[0]['value']))
            latest = {row['collection']: row['sha256'] for row in summary['latest_valid_materials']}
            assert latest['executions'] == execution_updates[-1]['value']['sha256']
            assert summary['target_state_sequence'] == event['sequence']
        for event in store.history():
            if not any(row['collection'] == 'completions' for row in event['updates']):
                continue
            summary_updates = [row for row in event['updates'] if row['collection'] == 'run_summaries']
            assert summary_updates
            summary = store.read_object(ObjectRef.parse(summary_updates[0]['value']))
            assert summary['target_state_sequence'] == event['sequence']
            assert summary['problem_solved'] is True
        assert store.verify()['verdict'] == 'passed'
    with f.open_store(tmp_path) as store:
        loop,*_ = f.setup(store)
        assert loop.status() == result


def test_pause_and_step_limit_survive_resume_without_reset(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop,policy,transport,*_ = f.setup(store,initialize=True,steps=2)
        transport.pause_next = True
        paused = loop.step(created_at=f.NOW,policy_model=policy)
        assert paused['status'] == 'paused' and pending_turn(store.view()) is None
        assert paused['usage']['steps'] == 1
    with f.open_store(tmp_path) as store:
        loop,policy,*_ = f.setup(store)
        assert loop.resume(created_at=f.NOW)['usage'] == paused['usage']
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        assert result['status'] == 'paused' and result['reason_code'] == 'step_budget_exhausted'
        assert result['usage']['steps'] == 2
        assert loop.resume(created_at=f.NOW)['remaining']['steps'] == 0
        assert loop.step(created_at=f.NOW,policy_model=policy)['reason_code'] == 'step_budget_exhausted'
        assert store.verify()['verdict'] == 'passed'


def test_direct_completion_and_paused_work_are_rejected(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,*_ = f.setup(store,initialize=True)
        with pytest.raises(StateStoreError,match='independently'):
            store.commit(store.head(),control_batch(store,status='completed',reason_code='forged',created_at=f.NOW))
        with pytest.raises(StateStoreError,match='bypass'):
            store.commit(store.head(),CommitBatch((),reason='forged',terminal=True))
        loop.pause(created_at=f.NOW)
        with pytest.raises(StateStoreError,match='running task'):
            loop.select_next(created_at=f.NOW,policy_model=policy)
        assert store.view().references('completions') == ()


def test_model_reservation_failure_pauses_without_dispatch(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transport,*_ = f.setup(store,initialize=True)
        policy.parameters['max_tokens']=4097
        result=loop.step(created_at=f.NOW,policy_model=policy)
        assert result['status']=='paused' and result['reason_code']=='model_budget_exhausted'
        assert transport.sends==0 and not store.view().references('model_calls')


@pytest.mark.parametrize('limit,reason',[
    ('calls','campaign_call_limit_reached'),
    ('tokens','campaign_token_limit_reached'),
    ('cost','monetary_budget_exhausted'),
])
def test_campaign_limit_pause_preserves_its_reason(tmp_path,monkeypatch,limit,reason):
    from edara.llm.budget import LLMBudgetError
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transport,*_=f.setup(store,initialize=True)
        def exhausted(**kwargs):
            raise LLMBudgetError('budget_exhausted','Synthetic aggregate limit.',limit=limit)
        monkeypatch.setattr(loop,'_step',exhausted)
        state=loop.step(created_at=f.NOW,policy_model=policy)
        assert state['status']=='paused' and state['reason_code']==reason
        assert transport.sends==0
        assert store.verify()['verdict']=='passed'


def test_unknown_model_outcome_pauses_with_diagnostic_without_feedback(tmp_path, monkeypatch):
    from edara.agent.call_journal import CallOutcomeUnknown

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)

        def unknown_delivery(**kwargs):
            raise CallOutcomeUnknown('provider outcome is unknown')

        monkeypatch.setattr(loop, '_step', unknown_delivery)
        result = loop.step(created_at=f.NOW, policy_model=policy)
        assert result['status'] == 'paused'
        assert result['reason_code'] == 'model_response_uncertain'
        assert result['engineering_failure']['error_type'] == 'CallOutcomeUnknown'
        assert 'provider outcome is unknown' in result['engineering_failure']['message']
        assert transport.sends == 0
        assert not store.view().references('output_feedback')
        assert store.verify()['verdict'] == 'passed'


def test_truncated_policy_output_exhausts_management_without_scientific_completion(tmp_path, monkeypatch):
    import base64,json
    from edara.agent.contracts import canonical_json_bytes
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transport,*_=f.setup(store,initialize=True)
        save=transport.journal.save_response
        def truncated(call_id,raw,*,usage):
            delivery=json.loads(raw)
            response=json.loads(base64.b64decode(delivery['provider_response_base64']))
            response['choices'][0]['finish_reason']='length'
            delivery['provider_response_base64']=base64.b64encode(canonical_json_bytes(response)).decode()
            return save(call_id,canonical_json_bytes(delivery),usage=usage)
        monkeypatch.setattr(transport.journal,'save_response',truncated)
        result=loop.step(created_at=f.NOW,policy_model=policy)
        assert result['status']=='paused' and result['reason_code']=='context_management_blocked'
        assert not store.view().references('turn_decisions')
        assert transport.sends==4
        assert all(store.read_object(ref)['phase']=='received' for _,ref in store.view().references('model_calls'))
        assert not store.view().references('output_feedback')
        assert not store.view().references('completions') and not store.view().references('evidence')
        assert store.verify()['verdict']=='passed'
    with f.open_store(tmp_path) as store:
        loop,policy,transport,*_=f.setup(store)
        assert loop.status()==result
        loop.resume(created_at=f.NOW)
        resumed=loop.step(created_at=f.NOW,policy_model=policy)
        assert resumed['reason_code']=='context_management_blocked'
        assert transport.sends==0
        assert len(store.view().references('model_calls'))==4
        assert store.verify()['verdict']=='passed'


def test_completion_rejects_missing_evidence_and_keeps_finish_pending(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,*_ = f.setup(store,initialize=True)
        for _ in range(96):
            turn=loop.select_next(created_at=f.NOW,policy_model=policy)
            if turn['selected_action']['action_type']=='propose_finish':
                break
            loop.step(created_at=f.NOW,policy_model=policy)
        else:
            pytest.fail('Offline controller did not propose completion')
        completion=derive_completion(store.view())
        forged=deepcopy(completion);forged['evidence_refs'].pop()
        with pytest.raises(StateStoreError,match='independently verified'):
            store.commit(store.head(),control_batch(store,status='completed',reason_code='completed',created_at=f.NOW,
                turn_id=turn['turn_id'],completion=forged))
        assert pending_turn(store.view())==turn
        assert loop.step(created_at=f.NOW,policy_model=policy)['status']=='completed'


def test_continuous_reviewer_response_resumes_in_new_process(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    from edara.agent.model_budget_state import model_budget_usage
    from edara.agent.research_evidence_skills import EVIDENCE_RELATION_CAPABILITY
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_,reviewer,reviews=f.setup(store,initialize=True)
        for _ in range(96):
            turn=loop.select_next(created_at=f.NOW,policy_model=policy)
            if turn['selected_action']['capability_id']==EVIDENCE_RELATION_CAPABILITY:
                break
            loop.step(created_at=f.NOW,policy_model=policy)
        reviews.interrupt=True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW,policy_model=policy)
        before=model_budget_usage(store.view())['scientific_reviewer']
        assert reviews.sends==1 and not store.view().references('evidence')
    code='''import sys,json
import control_fixture as f
from edara.agent.model_budget_state import model_budget_usage
with f.open_store(sys.argv[1]) as store:
    loop,policy,_,reviewer,reviews=f.setup(store)
    result=loop.run(clock=lambda:f.NOW,policy_model=policy)
    print(json.dumps({'result':result,'sends':reviews.sends,'usage':model_budget_usage(store.view())['scientific_reviewer'],
        'evidence_count':len(store.view().references('evidence')),'audit':store.verify()['verdict']}))
'''
    child=subprocess.run([sys.executable,'-c',code,str(tmp_path)],cwd=Path(__file__).parent,
                         capture_output=True,text=True,check=True)
    after=json.loads(child.stdout)
    assert after['result']['status']=='completed' and after['sends']==0
    assert after['usage']==before and after['evidence_count']==6 and after['audit']=='passed'


def test_empty_policy_output_commits_feedback_and_new_process_corrects(tmp_path, monkeypatch):
    import base64,json
    from edara.agent.contracts import canonical_json_bytes
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transport,*_=f.setup(store,initialize=True)
        save=transport.journal.save_response
        def empty(call_id,raw,*,usage):
            delivery=json.loads(raw)
            response=json.loads(base64.b64decode(delivery['provider_response_base64']))
            response['choices'][0].update(finish_reason='stop',message={'content':''})
            delivery['provider_response_base64']=base64.b64encode(canonical_json_bytes(response)).decode()
            return save(call_id,canonical_json_bytes(delivery),usage=usage)
        monkeypatch.setattr(transport.journal,'save_response',empty)
        result=loop.step(created_at=f.NOW,policy_model=policy)
        assert result['status']=='running'
        assert transport.sends==1 and not store.view().references('turn_decisions')
        assert len(store.view().references('output_feedback'))==1
        assert not store.view().references('completions') and store.verify()['verdict']=='passed'
    with f.open_store(tmp_path) as store:
        loop,policy,transport,*_=f.setup(store)
        assert loop.status()==result
        after=loop.step(created_at=f.NOW,policy_model=policy)
        assert after['status']=='running'
        assert transport.sends==1 and after['usage']['calls']==result['usage']['calls']+1
        assert len(store.view().references('output_feedback'))==1
        assert store.verify()['verdict']=='passed'


@pytest.mark.parametrize('missing', ['graph', 'coverage'])
def test_verified_partial_plan_cannot_offer_completion(missing):
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.research_capability_routing import research_node
    from edara.agent.research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    capabilities = ['research.topic.frame']
    if missing == 'coverage':
        capabilities.append(EVIDENCE_GRAPH_CAPABILITY)
    plan = dict(schema_version='edara.agent-plan-graph/v2', authority='agent', revision=1,
        created_at=f.NOW, previous_state=None, plan_id='partial-after-reconsideration', nodes=[
        research_node(capability, [], capability, state='verified') for capability in capabilities])
    plan['nodes'].append(research_node('evidence.statement.extract', [], 'retired-failure', state='superseded'))
    prepared = ResearchEvidenceAgentKernel().prepare_turn(plan=plan)
    assert not any(a['action_type'] == 'propose_finish' for a in prepared.legal_actions)
    assert not prepared.auto_action


@pytest.mark.parametrize('missing', [True, False])
def test_saved_premature_finish_pauses_without_completion_or_resend(tmp_path, monkeypatch, missing):
    from edara.agent.run_control import CompletionMaterialsUnavailable
    import edara.agent.native_proposal_state as proposal
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        for _ in range(96):
            turn = loop.select_next(created_at=f.NOW, policy_model=policy)
            if turn['selected_action']['action_type'] == 'propose_finish':
                break
            loop.step(created_at=f.NOW, policy_model=policy)
        else:
            pytest.fail('Fixture did not reach a saved finish decision')
        sends = transport.sends
        original_ref = store.view().reference('turn_decisions', turn['turn_id'])
        error_type = CompletionMaterialsUnavailable if missing else StateStoreError
        def unavailable(view):
            raise error_type('Completion requires one active graph.')
        with monkeypatch.context() as fault:
            fault.setattr(proposal, 'target_completion', unavailable)
            if not missing:
                with pytest.raises(StateStoreError):
                    loop.step(created_at=f.NOW, policy_model=policy)
                assert pending_turn(store.view()) == turn
                return
            status = loop.step(created_at=f.NOW, policy_model=policy)
        assert status['status'] == 'paused'
        assert status['reason_code'] == 'completion_materials_unavailable'
        assert pending_turn(store.view()) is None
        assert store.view().reference('turn_decisions', turn['turn_id']) == original_ref
        assert not store.view().references('completions')
        assert not store.view().references('subject_calls')
        assert transport.sends == sends
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('state,current,expected', [
    ('superseded', True, True), ('invalidated', True, True),
    ('verified', True, False), ('superseded', False, False)])
def test_retired_search_outage_does_not_block_current_query(monkeypatch, state, current, expected):
    from types import SimpleNamespace
    from edara.agent import discovery_planning as discovery, research_capability_routing as routing
    from edara.agent import policy_evidence_need as needs
    from edara.agent.runtime import package_sources
    topic = routing.research_node('research.topic.frame', [], 'current', state='verified')
    search = routing.research_node('literature.search', [], 'old-query', state=state)
    view = object()
    receipt = dict(query_text='old query', candidates=[{'title':'prior paper'}], provider_attempts=[
        dict(status='unavailable', result_count=0), dict(status='completed', result_count=5)])
    source = {'runtime_schema':'edara.agent-runtime/v1', 'package_sources':package_sources()} if current else {'fixture':'old implementation'}
    context = SimpleNamespace(plan=dict(revision=2, nodes=[topic,search]),
        store=SimpleNamespace(view=view,source_manifest=source),
        workspace=SimpleNamespace(read_json=lambda sha: receipt),
        task_root={'allowed_capabilities':['literature.query.plan']})
    monkeypatch.setattr(routing, 'outputs_by_node', lambda reader: {search['node_id']:{'search_receipt_sha256':'saved','candidate_count':0}})
    monkeypatch.setattr(routing, 'execution_history', lambda reader: [])
    monkeypatch.setattr(needs, 'query_available', lambda view: True)
    monkeypatch.setattr(needs, 'developing_pending', lambda view: False)
    actions = discovery.choices(context)
    assert bool(actions) is expected
    assert all(a['capability_id']=='literature.query.plan' for a in actions)


def test_batch_cost_is_reused_but_later_commit_rechecks_budget(tmp_path, monkeypatch):
    from edara.agent import run_control
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.task_state import read_task_root
    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        identity = read_model_authorization(store.view())['roles']['policy']['identity']
        journal = ModelCallJournal(store)
        calls = []
        for index in range(2):
            context = f.context_factory(store.view(), role='policy', system='Fixture', prompt='{}', identity=identity)
            call = journal.prepare('cost-batch-' + str(index), context, parameters={'max_tokens': 20})
            journal.dispatch(call)
            journal.save_response(call, b'saved', usage={'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12})
            calls.append(call)
        scans, charge = [], [0]
        def observe(view):
            scans.append(view.state_ref)
            return charge[0]
        monkeypatch.setattr(run_control, 'run_model_cost', observe)
        source = store.view().references('inputs')[0][1]
        head = store.head()
        journal.commit_science(calls, [StateUpdate('research_artifacts', 'cost-fixture', source)])
        assert scans == [head]
        assert all(journal.record(call)['phase'] == 'committed' for call in calls)
        scans.clear()
        charge[0] = read_task_root(store.view())['hard_budget']['max_cost_microusd'] + 1
        context = f.context_factory(store.view(), role='policy', system='Fixture', prompt='{}', identity=identity)
        next_head = store.head()
        with pytest.raises(StateStoreError, match='monetary budget'):
            journal.prepare('later-cost-check', context, parameters={'max_tokens': 20})
        assert scans == [next_head]
        assert store.head() == next_head
        assert len(store.view().references('model_calls')) == 2
