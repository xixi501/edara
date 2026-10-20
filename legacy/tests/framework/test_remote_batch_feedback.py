"""Reject remote batches without executing a prefix, then use native feedback."""
import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from live_candidate_fixture import LiveCandidateFixture


def install_batch(fixture, monkeypatch, *, unauthorized=False):
    original=fixture.send
    state={"injected":False,"corrected":False,"arguments":None}
    async def send(prepared, profile):
        if profile.profile_id == 'summary':
            fixture.sent.append(prepared); fixture.clock.advance()
            body={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant',
                'content':json.dumps({'kind':'working_summary','notes':'The remote batch was rejected without execution; submit one authorized call.'})}}],
                'usage':{'prompt_tokens':100,'completion_tokens':10,'total_tokens':110}}
            return RawModelResponse(status_code=200,headers={},request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        errors=[row for row in prepared.body['messages'] if row['role']=='tool'
                and 'remote_tools_require_single_call' in (row.get('content') or '')]
        if errors and not state['corrected']:
            assert len(errors)==2
            with fixture.repo.workspace.connection() as db:
                assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=? AND kind='fetch'",(fixture.repo.run_id,)).fetchone()[0]==0
                assert not db.execute("SELECT 1 FROM tools WHERE run_id=? AND operation_id LIKE '%rejected-remote%'",(fixture.repo.run_id,)).fetchone()
            state['corrected']=True
            fixture.sent.append(prepared); fixture.clock.advance()
            body={'model':profile.model,'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':None,
                'tool_calls':[{'id':'one-authorized-acquisition','type':'function','function':{'name':'acquire','arguments':json.dumps(state['arguments'])}}]}}],
                'usage':{'prompt_tokens':100,'completion_tokens':10,'total_tokens':110}}
            return RawModelResponse(status_code=200,headers={},request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        raw=await original(prepared,profile)
        body=json.loads(base64.b64decode(raw.body_base64))
        message=body['choices'][0]['message']; calls=message.get('tool_calls',[])
        if not state['injected'] and len(calls)==1 and calls[0]['function']['name']=='acquire':
            state['injected']=True
            state['arguments']=json.loads(calls[0]['function']['arguments'])
            first=deepcopy(calls[0]); first['id']='rejected-remote-first'
            second=deepcopy(first); second['id']='rejected-remote-second'
            if unauthorized:
                args={**state['arguments'],'candidate_index':999}
                second['function']['arguments']=json.dumps(args)
            message['tool_calls']=[first,second]
            return raw.model_copy(update={'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
        return raw
    monkeypatch.setattr(live,'send_raw',send)
    return state


@pytest.mark.parametrize('boundary',[None,'after_response_saved'])
def test_remote_batch_zero_execution_then_original_task_submit_and_recovery(tmp_path,monkeypatch,boundary):
    fixture=LiveCandidateFixture(tmp_path,monkeypatch)
    task=fixture.dispatch('acquire')
    state=install_batch(fixture,monkeypatch)
    cut=[]
    def fault(at,operation):
        if boundary==at and operation==task.task_id+'/worker/1' and not cut:
            cut.append(operation); raise RuntimeError('saved original remote batch')
    fixture.calls.fault=fault
    if boundary:
        with pytest.raises(RuntimeError,match='saved original'):
            fixture.execute(task)
        fixture.reopen()
    fixture.execute(task)
    assert state['injected'] and state['corrected']
    assert fixture.repo.receipt(task.task_id).status=='recorded'
    rows=[r for r in fixture.calls.rows() if r['task_id']==task.task_id]
    assert all(r['send_count']==1 and r['reserved_microusd']==0 for r in rows)
    assert not any('/format-repair' in r['operation_id'] for r in rows)
    assert len([r for r in rows if r['kind']=='fetch'])==1
    original=next(r for r in rows if r['operation_id']==task.task_id+'/worker/1')
    assert len(original['response']['data']['tool_calls'])==2
    before,money,sent=fixture.calls.rows(),fixture.calls.ledger.summary(),len(fixture.sent)
    fixture.reopen();fixture.execute(task)
    assert fixture.calls.rows()==before and fixture.calls.ledger.summary()==money and len(fixture.sent)==sent


def test_unauthorized_second_remote_call_blocks_entire_batch(tmp_path,monkeypatch):
    fixture=LiveCandidateFixture(tmp_path,monkeypatch)
    task=fixture.dispatch('acquire')
    state=install_batch(fixture,monkeypatch,unauthorized=True)
    with pytest.raises(FrameworkError) as failure:
        fixture.execute(task)
    assert failure.value.code=='scope_violation'
    assert state['injected'] and not state['corrected']
    with fixture.repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=? AND kind='fetch'",(fixture.repo.run_id,)).fetchone()[0]==0
        assert not db.execute("SELECT 1 FROM tools WHERE run_id=? AND operation_id LIKE '%rejected-remote%'",(fixture.repo.run_id,)).fetchone()
