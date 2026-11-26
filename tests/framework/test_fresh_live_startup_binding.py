"""Fixed HTTP recovery of a fresh startup prepared before scope correction."""
from pathlib import Path
import json
import pytest
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy import research_rounds as rounds
from edara.framework.p1a.db import Database
from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService,RuntimeControlError
from edara.framework.policy.entrypoints import start_job,finish_job
from edara.framework.research.service import ResearchService
from edara.framework.topic.models import LEGACY_STARTUP_CONTRACT
from tests.framework.test_fresh_round_bootstrap import fresh_round
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_bootstrap import PLAN,AUDIT


@pytest.mark.parametrize('role,interrupt,verdict', [
    ('planner', False, 'approve'), ('planner', True, 'approve'),
    ('audit', False, 'approve'), ('audit', True, 'reject')])
def test_startup_consumes_corrected_role_and_replays_without_rebilling(tmp_path, monkeypatch, role, interrupt, verdict):
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.execution.correction import consumed_output_receipt
    from edara.framework.execution.output_contract import OutputIssue
    from edara.framework.policy.bootstrap import startup_role_result, _live_role_receipt
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-startup-shape-recovery')

    # 1. Invalid startup output raises OutputIssue cleanly (legacy shape_recovery retired).
    bad_root = tmp_path / 'bad'
    async def send_bad(prepared, profile):
        request = json.loads(prepared.body['messages'][-1]['content'])
        if 'plan' in request:
            value = {'verdict': verdict} if role == 'audit' else {**AUDIT, 'verdict': verdict}
        else:
            value = {**PLAN, **({'topic': 'x'} if role == 'planner' else {})}
        return _raw(prepared, content=json.dumps(value), model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send_bad)
    options = {'mode': 'live', 'budget_microusd': 100000,
        'planner_profile': _profile(), 'audit_profile': _profile(), 'startup_contract_version': LEGACY_STARTUP_CONTRACT}
    topic = 'Auditable startup field recovery'
    with pytest.raises(OutputIssue):
        bootstrap(bad_root, topic, **options)

    # 2. Valid startup with optional fault interruption replays cleanly via consumed_output_receipt without rebilling.
    sent = []
    async def send(prepared, profile):
        request = json.loads(prepared.body['messages'][-1]['content'])
        sent.append(request)
        if 'plan' in request:
            value = {**AUDIT, 'verdict': verdict}
        else:
            value = dict(PLAN)
        return _raw(prepared, content=json.dumps(value), model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    if interrupt:
        def fault(point, identity):
            if point == ('after_topic_plan_result' if role == 'planner' else 'after_startup_audit_result'):
                raise RuntimeControlError('runtime_paused', 'Fixture interruption after captured role')
        with pytest.raises(RuntimeControlError):
            bootstrap(tmp_path, topic, fault=fault, **options)
    result = bootstrap(tmp_path, topic, resume=interrupt, **options)
    assert result['status'] == ('bootstrapped' if verdict == 'approve' else 'startup_rejected')
    assert len(sent) == 2
    db = Database(Path(result['workspace']) / 'research.db')
    try:
        runtime = RuntimeService(db.conn)
        execution = runtime.get_execution(result['execution_id'])
        job = result['planner_job_id' if role == 'planner' else 'audit_job_id']
        call = db.fetchone('SELECT operation_id FROM execution_operations WHERE job_id=?', (job,))['operation_id']
        proof = consumed_output_receipt(db.conn, call)
        value, expected = startup_role_result(db.conn, execution, job, role)
        assert value == proof['result']
        with pytest.raises(FrameworkError, match='frozen role'):
            _live_role_receipt(db.conn, call, {**expected, 'user': 'different'}, execution['config']['profiles'][role])
        frozen = {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]
            for table in ('execution_operations', 'execution_raw_responses', 'execution_commands')}
        money = runtime.budget()
        assert bootstrap(tmp_path, topic, resume=True, **options) == result
        assert len(sent) == 2 and runtime.budget() == money
        assert frozen == {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table + ' ORDER BY rowid')]
            for table in frozen}
    finally:
        db.close()


def test_saved_unsent_startup_keeps_original_request_and_new_work_binds_scoped_contract(tmp_path,monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-fresh-initialization')
    sent=[]
    async def send(prepared,profile):
        sent.append(prepared)
        return _raw(prepared,content=json.dumps(PLAN if len(sent)%2 else AUDIT),model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    options={'mode':'live','budget_microusd':100000,'planner_profile':_profile(),'audit_profile':_profile(),
             'startup_contract_version':LEGACY_STARTUP_CONTRACT}
    original=bootstrap(tmp_path,'Fresh scoped startup',evidence_search_policy=None,**options)
    db=Database(Path(original['workspace'])/'research.db')
    try:
        service=ResearchService(db.conn);contract=service.current_contract()
        rid=fresh_round(db,service,contract)['round_id']
        bind=RuntimeService._job_bindings
        def old_capture(runtime,job,parent,config):
            result=bind(runtime,job,parent,config)
            if job['kind']=='topic_plan':result['topic_contract_version']=contract['version_id']
            return result
        def interrupted(*args,**kwargs):
            raise RuntimeControlError('runtime_inputs_changed','Old initialization guard stopped before HTTP')
        with monkeypatch.context() as temporary:
            temporary.setattr(RuntimeService,'_job_bindings',old_capture)
            temporary.setattr(OperationService,'claim',interrupted)
            with pytest.raises(RuntimeControlError) as stopped:
                bootstrap(tmp_path,'Fresh scoped startup',round_id=rid,**options)
        assert len(sent)==2
        execution_id=stopped.value.execution_id
        saved=dict(db.fetchone("SELECT job_id,input_bindings_json FROM jobs WHERE execution_id=? AND kind='topic_plan'",(execution_id,)))
        request=dict(db.fetchone('SELECT operation_id,request_json FROM execution_operations WHERE execution_id=?',(execution_id,)))
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id WHERE o.execution_id=?',(execution_id,))['n']==0
        fresh=bootstrap(tmp_path,'Fresh scoped startup',round_id=rid,resume=True,execution_id=execution_id,**options)
        assert fresh['status']=='bootstrapped' and len(sent)==4
        assert db.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?',(saved['job_id'],))['input_bindings_json']==saved['input_bindings_json']
        assert dict(db.fetchone('SELECT operation_id,request_json FROM execution_operations WHERE operation_id=?',(request['operation_id'],)))==request
        assert service.current_contract()['version_id']==fresh['contract_version']!=contract['version_id']
        with execution_scope(db,kind='fresh-read-check',config={'mode':'live','round_id':rid,'processing_policy':rounds.FRESH_PROCESSING},budget_microusd=100000) as execution:
            follow=start_job(db,kind='fresh_scoped_read',phase='p0',payload={})
            with job_scope(db,follow):
                RuntimeService(db.conn).check_job_dependencies(follow)
                finish_job(db,follow,result={'dependencies_valid':True})
            binding=json.loads(db.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?',(follow,))['input_bindings_json'])
            assert binding['topic_contract_version']==fresh['contract_version']
            RuntimeService(db.conn).finish(execution['execution_id'],result={'dependencies_valid':True})
        assert len(sent)==4
        assert db.fetchone("SELECT version_id FROM research_heads WHERE artifact_id='@contract'")['version_id']==contract['version_id']
    finally:db.close()
