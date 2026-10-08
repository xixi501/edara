"""Actual native formatting remedies preserve scientific work and spent calls."""
import json
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.api_analysis_skills import PRIMARY_GENERATE
from edara.agent.execution_state import read_skill_executions
from edara.agent.output_feedback import feedbacks
from test_api_analysis import SOURCE


@pytest.mark.parametrize('progressing', [True, False])
def test_analysis_format_remedies_follow_actual_obligations_not_three_failures(tmp_path,monkeypatch,request,progressing):
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch,target='exploratory-experiment')
        request.addfinalizer(loop.research_context.close)
        response=json.loads(subject.raw)
        value=json.loads(response['choices'][0]['message']['content'])['error']
        response['choices'][0]['message']['content']=json.dumps(dict(judgment=value))
        subject.raw=json.dumps(response).encode('utf-8')
        original=transports[0].response
        requests=[]
        def malformed_then_repaired(prompt):
            body=json.loads(prompt.split('\n<output_correction>',1)[0])
            if body.get('operation')=='implement_primary_analysis':
                requests.append(body)
                if not progressing or len(requests)==1:return dict(extra='The required code field is missing.')
                if len(requests)==2:return dict(code='')
                if len(requests)==3:return dict(code='def missing_parenthesis(')
                return dict(code=SOURCE)
            return original(prompt)
        monkeypatch.setattr(transports[0],'response',malformed_then_repaired)
        previous=policy.transport.choose_action
        def choose_repair(view,default):
            default=previous(view,default) if previous else default
            return next((action for action in view['legal_actions'] if action['capability_id']==PRIMARY_GENERATE
                and 'repair:' in action.get('description','')),default)
        policy.transport.choose_action=choose_repair
        def generated():
            return any(row['skill_invocation']['capability_id']==PRIMARY_GENERATE
                and row['skill_result']['status']=='completed' for row in read_skill_executions(store.view()))
        status=loop.run(clock=lambda:base.NOW,policy_model=policy,stop_requested=generated)
        assert len(requests)==(4 if progressing else 2),status
        if progressing:
            assert generated() and status['reason_code']=='user_paused'
            assert len(feedbacks(store.view()))==3
            progress=[body['material']['work_progress'] for body in requests]
            assert len({tuple(row['work_ids']) for row in progress})==1
            assert [row['action'] for row in progress]==['generate','repair_format','repair_format','repair_format']
            assert [row['obligations'][0]['path'] for row in progress[1:]]==['source_fields','source_content','source_syntax']
        else:
            assert status['reason_code']=='context_management_blocked'
            assert 'development_no_progress' in status['engineering_failure']['message']
            sends=[transport.sends for transport in transports]
            loop.resume(created_at=base.NOW,verify=False)
            again=loop.run(clock=lambda:base.NOW,policy_model=policy)
            assert again['reason_code']=='context_management_blocked'
            assert [transport.sends for transport in transports]==sends
        assert len(subject.calls)==2
        assert store.verify()['verdict']=='passed'
