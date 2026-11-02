"""Plain evaluator responses share R2 transport, settlement and replay."""
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_output_execution import db
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_max_capacity import maximum_profile


def client_fixture(db,monkeypatch, *, content='Rating: 7\nExplanation: A bounded overlap.', finish='stop', alias=None, unknown=False):
    profile=maximum_profile(text_response_model_aliases=(alias,) if alias else None)
    monkeypatch.setenv(profile.credential_env,'offline-fixture')
    calls=[]
    async def send(prepared, configured):
        calls.append(prepared)
        if unknown:raise FrameworkError('outcome_unknown','Fixture response lost after sending')
        value=_raw(prepared,content=content,model=alias or profile.model)
        body=json.loads(base64.b64decode(value.body_base64))
        body['choices'][0]['finish_reason']=finish
        return value.model_copy(update={'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    return profile,calls,LiveModelClient(db,profile,budget_microusd=100_000,phase='external_evaluation')


@pytest.mark.parametrize('system',['','Unchanged evaluator system'])
def test_plain_prompts_and_original_text_replay_without_new_fee(db,monkeypatch,system):
    profile,calls,client=client_fixture(db,monkeypatch,alias='explicit-returned-snapshot')
    with execution_scope(db,kind='evaluation',budget_microusd=100_000,config={'model':profile.model_dump(mode='json')}):
        _job(db,'judge')
        output=client.complete_text(system,'Official question',job_id='judge',kind='overlap')
        assert output=='Rating: 7\nExplanation: A bounded overlap.'
        assert calls[0].body['messages']==([{'role':'system','content':system}] if system else [])+[{'role':'user','content':'Official question'}]
        assert 'response_format' not in calls[0].body
        receipt=OperationService(db.conn).saved_result(client.last_call_id)
        assert receipt['response_model']=='explicit-returned-snapshot' and receipt['result']==output
        before=RuntimeService(db.conn).budget()
        monkeypatch.delenv(profile.credential_env)
        assert client.resume_operation(client.last_call_id,job_id='judge')==output
        assert RuntimeService(db.conn).budget()==before and len(calls)==1
        with pytest.raises(FrameworkError,match='saved operation'):
            client.complete_json(system,'Official question',job_id='judge',kind='overlap')


@pytest.mark.parametrize('content,finish,expected', [('','stop','invalid_model_output'),('Rating: 7','length','model_output_truncated')])
def test_invalid_or_truncated_text_is_settled_without_rejudging(db,monkeypatch,content,finish,expected):
    profile,calls,client=client_fixture(db,monkeypatch,content=content,finish=finish)
    with execution_scope(db,kind='evaluation',budget_microusd=100_000,config={'model':profile.model_dump(mode='json')}):
        _job(db,'judge')
        for _ in range(2):
            with pytest.raises(FrameworkError) as caught:
                client.complete_text('','Prompt',job_id='judge',kind='rank')
            assert caught.value.code==expected
        assert len(calls)==1
        budget=RuntimeService(db.conn).budget()
        assert budget['settled_cost_microusd']>0 and budget['outstanding_hold_microusd']==0


def test_unknown_text_delivery_retains_hold_without_resending(db,monkeypatch):
    profile,calls,client=client_fixture(db,monkeypatch,unknown=True)
    with execution_scope(db,kind='evaluation',budget_microusd=100_000,config={'model':profile.model_dump(mode='json')}):
        _job(db,'judge')
        for _ in range(2):
            with pytest.raises(FrameworkError) as caught:
                client.complete_text('','Prompt',job_id='judge',kind='rank')
            assert caught.value.code=='outcome_unknown'
        assert len(calls)==1 and RuntimeService(db.conn).budget()['unknown_hold_microusd']>0


def test_budget_exhausted_text_cannot_send(db,monkeypatch):
    profile,calls,client=client_fixture(db,monkeypatch)
    with execution_scope(db,kind='evaluation',budget_microusd=1,config={'model':profile.model_dump(mode='json')}):
        _job(db,'judge')
        with pytest.raises(FrameworkError):client.complete_text('','Prompt',job_id='judge',kind='rank')
        assert not calls


def test_text_alias_does_not_relax_independent_json_identity(db,monkeypatch):
    profile,calls,client=client_fixture(db,monkeypatch,content='{"answer":"fixture"}',alias='explicit-returned-snapshot')
    from tests.framework.test_execution_operations import FIXTURE_OUTPUT
    with execution_scope(db,kind='evaluation',budget_microusd=100_000,config={'model':profile.model_dump(mode='json')}):
        _job(db,'review')
        with pytest.raises(FrameworkError) as caught:
            client.complete_json('System','Question',job_id='review',kind='review',output_contract=FIXTURE_OUTPUT)
        assert caught.value.code=='response_model_mismatch'
        assert len(calls)==1
