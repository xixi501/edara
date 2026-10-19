"""Task-local history batches use original read admission and checkpoint replay."""
import base64
import json
from copy import deepcopy

import pytest
from langchain_core.messages import AIMessage

from edara.framework.context.working_history import save_history, read_working_history
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.runtime.science import validate_batch
from edara.framework.runtime.ownership import own_run
from edara.framework.storage import readonly_tools, execution_maintenance as maintenance
from edara.framework.providers import live
from test_research_memory import memory_run
from test_science_storage import authorize, setup_science
from test_readonly_batches import tool_rows, tool_limit
from test_execution_maintenance import specification
import live_candidate_fixture as candidate_fixture


def enable_task_history(repo, task):
    # Freeze the isolated worker fixture before its first request. Policy
    # memory projection has independent production-graph coverage.
    task=task.model_copy(update={'allowed_capabilities':(*task.allowed_capabilities,'read_working_history')})
    with repo.workspace.transaction() as db:
        value=json.loads(db.execute('SELECT data FROM questions WHERE run_id=? AND target_id=?',(repo.run_id,task.target_id)).fetchone()[0])
        value['memory_contract']='edara.research-memory/v1'
        db.execute('UPDATE questions SET data=? WHERE run_id=? AND target_id=?',(json.dumps(value),repo.run_id,task.target_id))
        db.execute('UPDATE tasks SET data=? WHERE run_id=? AND task_id=?',(task.model_dump_json(),repo.run_id,task.task_id))
    return task


def history_calls(repo, task):
    refs=[save_history(repo,task,'message',{'text':text})['reference_id'] for text in ['first prior tool result','second unresolved obligation']]
    return [{'id':f'history-{i}','name':'read_working_history','args':{'reference_id':ref}} for i,ref in enumerate(refs)]


@pytest.mark.parametrize('invalid',[None,'foreign','quota','duplicate'])
def test_history_batch_scope_quota_and_no_scientific_read_receipt(tmp_path,invalid):
    repo=setup_science(tmp_path);task=enable_task_history(repo,authorize(repo,'acquire'));calls=history_calls(repo,task)
    if invalid=='foreign': calls[1]['args']['reference_id']='working-history:'+'0'*64
    if invalid=='duplicate': calls[1]['id']=calls[0]['id']
    if invalid=='quota': task=tool_limit(repo,task,1)
    before=repo.science_reads(task.task_id)
    if invalid:
        with pytest.raises(FrameworkError):validate_batch(AIMessage(content='',tool_calls=calls),task,repo)
        assert tool_rows(repo,task)==[]
    else:
        validate_batch(AIMessage(content='',tool_calls=calls),task,repo)
        rows=tool_rows(repo,task);assert len(rows)==2
        validate_batch(AIMessage(content='',tool_calls=calls),task,repo)
        assert tool_rows(repo,task)==rows
        assert all(read_working_history(repo,task,c['args']['reference_id'])['advisory'] for c in calls)
    assert repo.science_reads(task.task_id)==before


@pytest.mark.parametrize('prior_maintenance',[False,True])
def test_old_rejected_history_batch_resumes_saved_response_and_submits(tmp_path,monkeypatch,prior_maintenance):
    fixture=candidate_fixture.LiveCandidateFixture(tmp_path,monkeypatch);repo=fixture.repo;task=enable_task_history(repo,fixture.dispatch('acquire'))
    calls=history_calls(repo,task);original=fixture.send;state={'injected':False,'delivered':False}
    async def send(prepared,profile):
        if profile.profile_id=='summary':
            fixture.sent.append(prepared);fixture.clock.advance()
            body={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':json.dumps({'kind':'working_summary','notes':'History is advisory; acquisition is still required.'})}}],'usage':{'prompt_tokens':100,'completion_tokens':10,'total_tokens':110}}
            return RawModelResponse(status_code=200,headers={},request_fingerprint=prepared.request_fingerprint,body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        actual=[m for m in prepared.body['messages'] if m.get('role')=='tool' and m.get('tool_call_id') in {'history-0','history-1'}]
        if actual:
            assert {m['tool_call_id'] for m in actual}=={'history-0','history-1'}
            assert all(json.loads(m['content'])['advisory'] for m in actual)
            state['delivered']=True
        raw=await original(prepared,profile)
        if not state['injected']:
            state['injected']=True;body=json.loads(base64.b64decode(raw.body_base64))
            body['choices'][0]={'finish_reason':'tool_calls','message':{'role':'assistant','content':None,'tool_calls':[{'id':c['id'],'type':'function','function':{'name':c['name'],'arguments':json.dumps(c['args'])}} for c in calls]}}
            return raw.model_copy(update={'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
        return raw
    monkeypatch.setattr(live,'send_raw',send)
    schema=readonly_tools.LOCAL_READ_INPUTS.pop('read_working_history')
    try:
        with pytest.raises(FrameworkError) as error:fixture.execute(task)
    finally:readonly_tools.LOCAL_READ_INPUTS['read_working_history']=schema
    repo.report_failure(task.task_id,error.value.code,str(error.value));repo.pause(True)
    with own_run(repo.root):pass
    if prior_maintenance:
        # Exact legacy v1 shape: the first repair receipt remains immutable,
        # and this later saved operation failed after that repair.
        with repo.workspace.transaction() as db:
            db.execute('INSERT INTO metadata VALUES (?,?)',(maintenance.PREFIX+'task:'+task.task_id,json.dumps({'receipt':'prior-repair','operation_id':task.task_id+'/previous-worker'})))
            db.execute('INSERT INTO metadata VALUES (?,?)',(maintenance.PREFIX+'failed-again:'+task.task_id,json.dumps({'code':error.value.code,'message':str(error.value)})))
    before=deepcopy(fixture.calls.rows());spec=specification(repo);spec['readonly_batch_tasks']=[task.task_id]
    plan=maintenance.preview(repo,spec);receipt=maintenance.apply(repo,plan);assert maintenance.apply(repo,plan)==receipt
    assert fixture.calls.rows()==before and task.task_id in repo.observe().pending_task_ids
    repo.pause(False);fixture.execute(task)
    assert state['delivered'] and repo.receipt(task.task_id).status=='recorded'
    for row in before:
        now=next(r for r in fixture.calls.rows() if r['operation_id']==row['operation_id'])
        assert now['send_count']==row['send_count'] and now['cost_microusd']==row['cost_microusd']
    rows=fixture.calls.rows();fixture.reopen();fixture.execute(task);assert fixture.calls.rows()==rows
    repo.report_failure(task.task_id,'source_delivery','A new failure must remain blocking')
    assert task.task_id in repo.observe().blocked_task_ids
