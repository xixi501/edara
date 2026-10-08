"""Opt-in real Docker execution; every model response and observation is synthetic.

These small mean fixtures exercise the latest orchestration, not run18 statistics.
The reviewed probability analysis is verified separately when its definitions exist.
"""
import json
import os
from pathlib import Path
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.api_analysis_skills import PRIMARY_RUN, INDEPENDENT_RUN, RESULT_REVIEW, VERIFY
from test_api_analysis import SOURCE
from edara.agent.container_execution import DockerExperimentExecutor
from edara.agent.execution_state import read_skill_executions


@pytest.mark.parametrize('topic,outcome,repairable', [('correction','negative',True),('concentration','inconclusive',True),('concentration','inconclusive',False)])
def test_latest_native_docker_analysis_resume_review_and_stop(tmp_path,monkeypatch,request,topic,outcome,repairable):
    settings = os.environ.get('EDARA_TEST_DOCKER_CONFIG')
    if not settings:
        pytest.skip('Explicit local Docker configuration is required; default tests use fake providers.')
    executor = DockerExperimentExecutor(**json.loads(Path(settings).read_bytes()))
    completed = []
    original_execute = executor.execute
    def execute(**kwargs):
        result = original_execute(**kwargs)
        completed.append((kwargs['kind'],result['binding_sha256'],result['container_id']))
        return result
    monkeypatch.setattr(executor,'execute',execute)
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports = fixture.setup(store,tmp_path/'unused',monkeypatch,
            topic=topic,target='exploratory-experiment')
        request.addfinalizer(loop.research_context.close)
        response_body = json.loads(subject.raw)
        content = json.loads(response_body['choices'][0]['message']['content'])
        assert set(content) == {'error' if topic=='correction' else 'concentration'}
        response_body['choices'][0]['message']['content'] = json.dumps({'judgment':next(iter(content.values()))})
        subject.raw = json.dumps(response_body).encode('utf-8')
        original_response = transports[0].response
        def analysis_response(prompt):
            payload = original_response(prompt)
            body = json.loads(prompt.split('\n<output_correction>',1)[0])
            if body['operation'].startswith('implement_'):
                code = SOURCE.replace("next(iter(json.loads(row['model_content']).values()))",
                    "json.loads(row['model_content'])['judgment']")
                if body['operation']=='implement_independent_analysis':
                    if topic=='concentration' and (not repairable or 'revision' not in body['material']):
                        # A deliberate defect on constant samples survives the
                        # unequal hidden cases but must fail the real comparison.
                        code = code.replace('sum(values)/len(values)',
                            'sum(values)/len(values) + (0.1 if len(set(values)) == 1 else 0)')
                    else:
                        code = code.replace('sum(values)/len(values)',
                            'sum(v / len(values) for v in values)')
                payload['code'] = code
            return payload
        monkeypatch.setattr(transports[0],'response',analysis_response)
        loop.initialize_direction(created_at=base.NOW)
        for capability in (PRIMARY_RUN,INDEPENDENT_RUN):
            loop.registry.resolve(capability).executor = executor
        previous = policy.transport.choose_action
        def choose_stop(view,default):
            default = previous(view,default) if previous else default
            return next((a for a in view['legal_actions'] if a.get('cycle_action')=='stop'
                and a.get('control_kind')=='finish_exploration'),default)
        policy.transport.choose_action = choose_stop
        status = loop.run(clock=lambda:base.NOW,policy_model=policy,
            stop_requested=lambda:any(kind=='formal' for kind,_,_ in completed))
        assert status['status']=='paused' and status['reason_code']=='user_paused',status
        collection_before = dict(store.view().references('subject_calls'))
        assert len(subject.calls)==2
        assert sum(kind=='formal' for kind,_,_ in completed)==1
        loop.resume(created_at=base.NOW,verify=False)
        status = loop.run(clock=lambda:base.NOW,policy_model=policy)
        if not repairable:
            assert status['status']=='paused' and status['reason_code']=='context_management_blocked',status
            assert 'development_no_progress' in status['engineering_failure']['message']
            sends=[t.sends for t in transports]
            loop.resume(created_at=base.NOW,verify=False)
            again=loop.run(clock=lambda:base.NOW,policy_model=policy)
            assert again['status']=='paused' and [t.sends for t in transports]==sends
            assert len(subject.calls)==2
            assert not any(e['skill_invocation']['capability_id']==RESULT_REVIEW
                for e in read_skill_executions(store.view()))
            assert store.verify()['verdict']=='passed'
            return
        assert status['status']=='completed' and status['reason_code']=='direction_control_finish_exploration',status
        assert status['task_result']['outcome']=='valid_result_reported'
        assert collection_before==dict(store.view().references('subject_calls'))
        assert len(subject.calls)==2
        history = read_skill_executions(store.view())
        capabilities = [e['skill_invocation']['capability_id'] for e in history]
        assert capabilities.count(PRIMARY_RUN)>=1
        assert capabilities.count(INDEPENDENT_RUN)==(2 if topic=='concentration' else 1)
        assert capabilities.count(RESULT_REVIEW)==1
        assert 'paper.compose' not in capabilities
        assert any(ref.object_schema=='edara.proposal-review-dossier/v2'
            for _,ref in store.view().references('research_artifacts'))
        verifications = [store.view().get('research_artifacts',e['skill_result']['outputs']['verification_sha256'])
            for e in history if e['skill_invocation']['capability_id']==VERIFY]
        assert [v['passed'] for v in verifications]==([False,True] if topic=='concentration' else [True])
        if topic=='concentration':
            assert any(c['reason']=='value_mismatch' for c in verifications[0]['checks'])
        verified = verifications[-1]
        analyses = [store.view().get('research_artifacts',verified[k+'_execution_sha256']) for k in ('primary','independent')]
        assert all(r['passed'] and r['environment_image']==executor.image for r in analyses)
        assert analyses[0]['result']==analyses[1]['result']
        assert all(len(r['known_case_checks'])>=3 and all(c['passed'] for c in r['known_case_checks']) for r in analyses)
        execution = next(e for e in history if e['skill_invocation']['capability_id']==RESULT_REVIEW)
        review = store.view().get('research_artifacts',execution['skill_result']['outputs']['result_review_sha256'])
        assert review['scientifically_valid'] and review['outcome']==outcome
        turn_id = next(key for key,_ in store.view().references('task_results'))
        assert store.view().get('turn_decisions',turn_id)['selected_action']['cycle_action']=='stop'
        # Identical trial inputs reuse the same physical container record;
        # repeated function calls are not evidence of a repeated experiment.
        containers = {}
        for _,binding,container in completed:
            assert containers.setdefault(binding,container)==container
        assert len(containers)==len(set(containers.values()))
        assert sum(kind=='verification' for kind,_,_ in completed)==(2 if topic=='concentration' else 1)
        assert store.verify()['verdict']=='passed'
