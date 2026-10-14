"""Private evaluation packets use the same real admission/capture/fee boundary."""
import asyncio
import base64
import json
import pytest
from langchain_core.messages import convert_to_messages
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.live_repository import create_live_run
from edara.framework.storage.workspace import Workspace
from edara.framework.profiles.live import settings
from test_live_profile import public_case, PARSER
from test_framework_proposal_evaluation import configuration, reference


def prepared(tmp_path, monkeypatch):
    config = configuration(public_case())
    monkeypatch.setattr('edara.framework.storage.live_repository.validate_live_configuration',
        lambda c,p: {'status':'ready','settings':settings(c,p)})
    workspace = Workspace.create(tmp_path / 'workspace', mode='live')
    repo = create_live_run(workspace, 'evaluation', config, PARSER)
    with workspace.transaction() as db:
        db.execute('UPDATE runs SET stopped=1 WHERE run_id=?', (repo.run_id,))
    getter = repo._any_artifact
    monkeypatch.setattr(repo, '_any_artifact', lambda db,key:
        {'current':True,'content_hash':'manifest-hash','target_id':'method'} if key=='frozen-manifest' else getter(db,key))
    requests = [{'judge_role':judge, 'model_profile_id':config.models[judge].profile_id,
        'model_family':config.models[judge].model_family,'metric':metric,'manifest_id':'frozen-manifest',
        'projection_hash':'a'*64,'messages':[{'role':'system','content':'Return JSON.'},
            {'role':'user','content':'PRIVATE_REFERENCE_'+metric}]} for judge in ('judge_a','judge_b')
        for metric in ('topic_alignment','motivation_similarity','experiment_plan_similarity')]
    monkeypatch.setattr('edara.framework.evaluation.proposal.build_requests', lambda *a:
        {'projection':{'projection_hash':'a'*64,'manifest_sha256':'manifest-hash'},'requests':requests})
    tasks = repo.prepare_evaluation('frozen-manifest', reference(config.public_case))
    return repo,config,tasks


def test_packet_isolation_six_stable_ids_one_round_and_pause(tmp_path,monkeypatch):
    repo,config,tasks=prepared(tmp_path,monkeypatch)
    assert len(tasks)==6 and len({t.task_id for t in tasks})==6
    assert tasks==repo.prepare_evaluation('frozen-manifest', reference(config.public_case))
    assert not any(t.work_kind=='external_evaluation' for t in repo.observe().tasks)
    with pytest.raises(FrameworkError): repo.evaluation_package(repo.root_task())
    with pytest.raises(FrameworkError): repo.prepare_evaluation('changed-manifest',reference(config.public_case))
    repo.pause(True)
    calls=AsyncCalls(repo); task=tasks[0]; p=config.models[task.subject_id]
    async def never(*a): pytest.fail('Paused evaluation sent a request')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',never)
    from edara.framework.domain.workspace import AdmissionWait
    with pytest.raises(AdmissionWait):
        asyncio.run(calls.invoke('external',task,convert_to_messages(repo.evaluation_package(task)['messages']),[],never,
            model_identity=f'edara-live:{p.profile_id}:{p.model}'))
    assert calls.rows()[0]['send_count']==0


def test_external_result_atomic_consumption_fee_and_replay(tmp_path,monkeypatch):
    repo,config,tasks=prepared(tmp_path,monkeypatch)
    task=tasks[0]; p=config.models[task.subject_id]; calls=AsyncCalls(repo); sends=[]
    score={key:{'alignment':3,'comments':'Bounded overlap'} for key in ('motivation','experiment_plan')}
    async def send(prepared,profile):
        sends.append(prepared.body)
        value={'model':profile.model,'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(score)}}],
               'usage':{'prompt_tokens':30,'completion_tokens':20,'total_tokens':50}}
        return RawModelResponse(status_code=200,headers={},body_base64=base64.b64encode(json.dumps(value).encode()).decode(),request_fingerprint=prepared.request_fingerprint)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    async def forbidden(): pytest.fail('Unrecorded model')
    async def invoke():
        return await calls.invoke('external',task,convert_to_messages(repo.evaluation_package(task)['messages']),[],forbidden,
            model_identity=f'edara-live:{p.profile_id}:{p.model}')
    from edara.framework.runtime.evaluation import evaluate_task
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async def graph():
        async with aiosqlite.connect(repo.root/'checkpoints.sqlite') as connection:
            saver=AsyncSqliteSaver(connection)
            first=await evaluate_task(task,repo,calls,saver)
            assert await evaluate_task(task,repo,calls,saver)==first
            return first
    receipt=asyncio.run(graph())
    call_id=receipt['call_id']
    assert repo.submit_evaluation(task,call_id,score)==receipt
    assert len(sends)==1 and repo.evaluation_status()['completed']==1
    assert repo.receipt(task.task_id).status=='recorded'
    with repo.workspace.connection() as db:
        scopes={r[0] for r in db.execute('SELECT scope_id FROM operation_scopes WHERE operation_id=?',(call_id,))}
        assert 'campaign:evaluation:evaluation' in scopes and 'campaign:evaluation:generation' not in scopes
        assert db.execute('SELECT COUNT(*) FROM consumption WHERE operation_id=?',(call_id,)).fetchone()[0]==1
    assert calls.rows()[0]['cost_microusd']>0
    assert not repo.observe().events
    bad=dict(score,motivation={'alignment':5,'comments':'Changed'})
    with pytest.raises(FrameworkError): repo.submit_evaluation(task,call_id,bad)


def test_external_cannot_add_generation_context_or_tools(tmp_path,monkeypatch):
    repo,config,tasks=prepared(tmp_path,monkeypatch)
    task=tasks[0]; p=config.models[task.subject_id]; calls=AsyncCalls(repo)
    async def never(*a): pytest.fail('Forged evaluation sent')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',never)
    messages=convert_to_messages(repo.evaluation_package(task)['messages']+[{'role':'user','content':'Altered private packet'}])
    with pytest.raises(FrameworkError) as exc:
        asyncio.run(calls.invoke('forged',task,messages,[],never,model_identity=f'edara-live:{p.profile_id}:{p.model}'))
    assert exc.value.code=='unauthorized' and calls.rows()==[]


def test_external_failure_is_durable_without_scientific_wakeup_or_zero_score(tmp_path,monkeypatch):
    repo,_,tasks=prepared(tmp_path,monkeypatch)
    repo.report_failure(tasks[0].task_id,'invalid_evaluation_output','Complete response has an invalid score structure')
    status=repo.evaluation_status()
    assert status['completed']==0 and status['results']==[]
    assert status['failures'][0]['code']=='invalid_evaluation_output'
    assert not repo.observe().events
