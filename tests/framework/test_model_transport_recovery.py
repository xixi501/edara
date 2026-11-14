"""Offline transport, durable response selection and retained-billing boundaries."""
import base64
from copy import deepcopy
import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution import model_recovery as recovery
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _prepare, _raw, _job, _profile, FIXTURE_OUTPUT


def config(**changes):
    return {'recovery_policy': {'model_transport': {**deepcopy(recovery.DEFAULT_MODEL),
        'backoff_seconds': [0, 0, 0], 'jitter_fraction': 0, **changes},
        'core_review_completion': deepcopy(recovery.DEFAULT_REVIEW)}}


def http(prepared, status=500, *, headers=None, code='internal_error'):
    return RawModelResponse(status_code=status, headers=headers or {}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps({'error': {'code': code, 'message': 'Fixture provider failure'}}).encode()).decode())


def client_run(db, monkeypatch, responses, *, settings=None):
    sent=[]
    async def send(prepared, profile):
        sent.append(prepared)
        response=responses[min(len(sent)-1, len(responses)-1)](prepared)
        if isinstance(response, BaseException):
            raise response
        return response
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-test-only')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client=LiveModelClient(db, _profile(), budget_microusd=100_000)
    return client, sent


def invoke(db, client):
    _job(db, 'model-job')
    return client.complete_json('system', 'user', job_id='model-job', kind='fixture', output_contract=FIXTURE_OUTPUT)


def test_http_failure_then_success_preserves_both_responses(db, monkeypatch):
    client,sent=client_run(db,monkeypatch,[http,_raw])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        assert invoke(db,client)=={'answer':'fixture'}
        op=OperationService(db.conn).get(client.last_call_id)
        assert len(sent)==len(op['attempts'])==len(op['responses'])==2
        assert op['selected_raw_id']==op['responses'][1]['raw_id']
        assert op['attempts'][0]['billing_status']=='billing_unknown'
        assert op['attempts'][0]['held_microusd']==op['attempts'][0]['quote_microusd']
        assert op['attempts'][1]['billing_status']=='settled'
        assert OperationService(db.conn).saved_result(op['operation_id'])['result']=={'answer':'fixture'}
        assert client.complete_json('system','user',job_id='model-job',kind='fixture',output_contract=FIXTURE_OUTPUT)=={'answer':'fixture'}
        assert len(sent)==2
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute('UPDATE execution_raw_responses SET raw_json=?', ('{}',))
        db.conn.rollback()


def test_liability_checks_do_not_load_unrelated_completed_operations(db,monkeypatch):
    from edara.framework.execution.retained_liabilities import unresolved
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db,'paid-operation','paid-job')
        service.claim('paid-operation');service.capture_raw('paid-operation',1,_raw(prepared));service.process_saved('paid-operation')
        _prepare(db,'unknown-operation','unknown-job',user='another original input')
        service.claim('unknown-operation')
        service.record_failure('unknown-operation',1,FrameworkError('outcome_unknown','No closure proof'))
        get=OperationService.get
        def scoped(instance,identity):
            assert identity!='paid-operation','Resolved history must stay outside a current liability query'
            return get(instance,identity)
        monkeypatch.setattr(OperationService,'get',scoped)
        assert len(unresolved(db.conn))==1


def test_exhaustion_keeps_four_responses_and_does_not_reset_on_reentry(db,monkeypatch):
    client,sent=client_run(db,monkeypatch,[http])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        with pytest.raises(FrameworkError) as error:invoke(db,client)
        assert error.value.code=='model_retry_exhausted'
        with pytest.raises(FrameworkError):
            client.complete_json('system','user',job_id='model-job',kind='fixture',output_contract=FIXTURE_OUTPUT)
        op=OperationService(db.conn).get(client.last_call_id)
        assert len(sent)==len(op['responses'])==4
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd']==sum(a['quote_microusd'] for a in op['attempts'])


@pytest.mark.parametrize('status,code', [(400,'bad_request'),(401,'invalid_api_key'),(429,'insufficient_quota'),(500,'context_length_exceeded')])
def test_permanent_errors_do_not_retry(db,monkeypatch,status,code):
    client,sent=client_run(db,monkeypatch,[lambda p:http(p,status,code=code)])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        with pytest.raises(FrameworkError) as error:invoke(db,client)
        assert error.value.code=='provider_http_error' and len(sent)==1


def unknown(prepared):
    error=FrameworkError('outcome_unknown','Fixture read timeout')
    error.transfer_evidence={'transport_closed':True,'response_complete':False,
        'request_fingerprint':prepared.request_fingerprint,'error_type':'ReadTimeout'}
    return error


def test_closed_read_timeout_retries_without_releasing_unknown_fee(db,monkeypatch):
    client,sent=client_run(db,monkeypatch,[unknown,_raw])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        assert invoke(db,client)=={'answer':'fixture'}
        op=OperationService(db.conn).get(client.last_call_id)
        assert len(sent)==2 and op['attempts'][0]['transport_status']=='outcome_unknown'
        assert op['attempts'][0]['held_microusd']>0


@pytest.mark.parametrize('boundary', ['allowed', 'no_proof', 'disabled', 'exhausted', 'budget'])
def test_dispatch_recovery_preserves_proof_attempt_and_budget_boundaries(db, boundary):
    settings = config(retry_closed_unknown=boundary != 'disabled')
    if boundary == 'exhausted':
        settings = config(max_attempts=1, backoff_seconds=[])
    with execution_scope(db, kind='test', config=settings, budget_microusd=100_000) as execution:
        service, prepared = _prepare(db)
        service.claim('op-1')
        service.record_failure('op-1', 1, unknown(prepared) if boundary != 'no_proof'
                               else FrameworkError('outcome_unknown', 'No closure evidence'))
        if boundary == 'budget':
            scope = service.get('op-1')['action_scope_id']
            db.conn.execute('UPDATE execution_scopes SET limit_microusd=? WHERE scope_id=?',
                            (prepared.quote.cost_bound_microusd, scope))
            db.conn.commit()
        with sqlite3.connect(db.path.as_uri()+'?mode=ro', uri=True) as conn:
            conn.row_factory=sqlite3.Row; conn.execute('PRAGMA query_only=ON')
            blockers=recovery.dispatch_blockers(conn, execution['execution_id'])
            assert bool(blockers) == (boundary != 'allowed')
            assert conn.total_changes == 0
        assert len(service.get('op-1')['attempts']) == 1
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] == prepared.quote.cost_bound_microusd


def test_connection_http_and_unknown_failures_share_one_attempt_limit(db,monkeypatch):
    from tests.framework.test_execution_operations import _proof
    client,sent=client_run(db,monkeypatch,[lambda p:_proof(),http,unknown,_raw])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        assert invoke(db,client)=={'answer':'fixture'}
        operation=OperationService(db.conn).get(client.last_call_id)
        assert len(operation['attempts'])==len(sent)==4
        assert operation['attempts'][0]['held_microusd']==0
        assert all(a['held_microusd']>0 for a in operation['attempts'][1:3])


def test_retry_after_schedule_persists_and_readonly_preview_does_not_write(db):
    with execution_scope(db,kind='test',config=config(backoff_seconds=[10,30,90],jitter_fraction=.2),budget_microusd=100_000):
        operations,prepared=_prepare(db);operations.clock=lambda:1000
        operations.claim('op-1');operations.capture_raw('op-1',1,http(prepared,429,headers={'Retry-After':'120'}))
        scheduled=operations.retry_state('op-1',schedule=True)
        assert scheduled['retry_at']==1120
        assert operations.retry_state('op-1',schedule=True)==scheduled
        with pytest.raises(FrameworkError) as error:operations.claim('op-1')
        assert error.value.code=='retry_waiting'
        with sqlite3.connect(db.path.as_uri()+'?mode=ro',uri=True) as conn:
            conn.row_factory=sqlite3.Row;conn.execute('PRAGMA query_only=ON')
            assert recovery.state(conn,OperationService(conn).get('op-1'),clock=1050)['retry_at']==1120
            assert conn.total_changes==0
        operations.clock=lambda:1120
        assert operations.claim('op-1')['attempt_number']==2


def test_budget_rechecked_with_prior_hold(db):
    from tests.framework.test_execution_operations import _prepared
    _,prepared=_prepared();quote=prepared.quote.cost_bound_microusd
    with execution_scope(db,kind='test',config=config(),budget_microusd=quote):
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,http(prepared))
        service.retry_state('op-1',schedule=True)
        with pytest.raises(FrameworkError) as error:service.claim('op-1')
        assert error.value.code=='budget_exceeded' and len(service.get('op-1')['attempts'])==1


def test_preview_checks_original_action_budget_even_with_topic_money(db):
    from tests.framework.test_execution_operations import _prepared
    _,prepared=_prepared();quote=prepared.quote.cost_bound_microusd
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000) as execution:
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,http(prepared))
        scope=service.get('op-1')['action_scope_id']
        db.conn.execute('UPDATE execution_scopes SET limit_microusd=? WHERE scope_id=?',(quote,scope));db.conn.commit()
        RuntimeService(db.conn).finish(execution['execution_id'],'paused')
    value=recovery.preview(db.conn,execution['execution_id'])
    assert value['budget']['available_microusd']>quote
    assert not value['applicable'] and value['transport'][0]['budget_blockers']==[scope]


def test_old_response_schema_migrates_without_changing_facts(db):
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,_raw(prepared))
        expected=service.process_saved('op-1')
        original=[tuple(r) for r in db.conn.execute('SELECT * FROM execution_raw_responses')]
        db.conn.execute('CREATE TABLE old_responses (raw_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE, attempt_number INTEGER NOT NULL, raw_hash TEXT NOT NULL, raw_json TEXT NOT NULL, created_at TEXT NOT NULL)')
        db.conn.execute('INSERT INTO old_responses SELECT * FROM execution_raw_responses')
        db.conn.execute('DROP TABLE execution_raw_responses')
        db.conn.execute('ALTER TABLE old_responses RENAME TO execution_raw_responses')
        db.conn.commit()
        service.initialize()
        assert [tuple(r) for r in db.conn.execute('SELECT * FROM execution_raw_responses')]==original
        assert service.saved_result('op-1')==expected
        with pytest.raises(sqlite3.IntegrityError):db.conn.execute('DELETE FROM execution_raw_responses')
        db.conn.rollback()
        assert db.conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok'


def test_normal_initialization_does_not_reread_historical_response_bodies(db):
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,_raw(prepared))
        service.initialize()
        def no_body_reads(action,table,column,*_):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='execution_raw_responses' and column=='raw_json' else sqlite3.SQLITE_OK
        db.conn.set_authorizer(no_body_reads)
        try:service.initialize()
        finally:db.conn.set_authorizer(None)


def test_explicit_historical_adoption_is_readonly_until_apply_and_keeps_counters(db):
    with execution_scope(db,kind='test',config={'recovery_policy':{'confirmed_not_sent':{'enabled':False}}},budget_microusd=100_000) as execution:
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,http(prepared))
        RuntimeService(db.conn).finish(execution['execution_id'],'paused',error='saved HTTP 500')
    before=db.conn.total_changes;preview=recovery.preview(db.conn,execution['execution_id'])
    assert preview['applicable'] and preview['transport'][0]['remaining_attempts']==3
    assert db.conn.total_changes==before
    original=service.get('op-1');budget=RuntimeService(db.conn).budget()
    with pytest.raises(FrameworkError):
        recovery.apply(db.conn,execution['execution_id'],expected_preview_id='stale',expected_control_revision=preview['control_revision'],idempotency_key='stale',reason='test')
    request=dict(expected_preview_id=preview['preview_id'],expected_control_revision=preview['control_revision'],idempotency_key='adopt',reason='test scoped adoption')
    applied=recovery.apply(db.conn,execution['execution_id'],**request)
    assert recovery.apply(db.conn,execution['execution_id'],**request)==applied
    assert service.get('op-1')==original and RuntimeService(db.conn).budget()==budget
    assert not recovery.preview(db.conn,execution['execution_id'])['applicable']
    assert service.retry_state('op-1')['remaining_attempts']==3
    assert RuntimeService(db.conn).get_execution(execution['execution_id'])['config']==execution['config']


def test_pause_during_backoff_prevents_second_send(db,monkeypatch):
    client,sent=client_run(db,monkeypatch,[http,_raw])
    with execution_scope(db,kind='test',config=config(backoff_seconds=[10,30,90]),budget_microusd=100_000) as execution:
        def pause(_):
            runtime=RuntimeService(db.conn);current=runtime.get_execution(execution['execution_id'])
            runtime.control(execution['execution_id'],'pause',expected_control_revision=current['control_revision'],idempotency_key='pause-backoff')
        monkeypatch.setattr('edara.framework.p1a.client.time.sleep',pause)
        with pytest.raises(FrameworkError) as error:invoke(db,client)
        assert error.value.code=='runtime_paused' and len(sent)==1
        assert len(OperationService(db.conn).get(client.last_call_id)['attempts'])==1


def test_uncertified_disconnect_and_cancellation_never_retry(db,monkeypatch):
    import asyncio
    client,sent=client_run(db,monkeypatch,[lambda p:asyncio.CancelledError()])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        with pytest.raises(asyncio.CancelledError):invoke(db,client)
        assert len(sent)==1
        op=OperationService(db.conn).get(client.last_call_id)
        assert recovery.state(db.conn,op)['status']=='not_retryable'


def test_first_complete_response_wins_late_response_is_metered(db):
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.record_failure('op-1',1,unknown(prepared))
        service.retry_state('op-1',schedule=True);service.claim('op-1')
        winner=service.capture_raw('op-1',2,_raw(prepared,content='{"answer":"first complete"}'))
        expected=service.process_saved('op-1')
        service.capture_raw('op-1',1,_raw(prepared,content='{"answer":"late"}'))
        op=service.get('op-1')
        assert op['selected_raw_id']==winner['raw_id'] and service.saved_result('op-1')==expected
        assert len(op['responses'])==2 and all(a['held_microusd']==0 for a in op['attempts'])


def test_model_policy_never_grants_effect_retries(db):
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.record_failure('op-1',1,unknown(prepared))
        operation=service.get('op-1');operation['profile']={'effect_type':'remote_task'}
        assert recovery.operation_policy(db.conn,operation)=={}
        assert recovery.state(db.conn,operation)['status']=='not_retryable'


def test_parallel_retry_claims_share_one_durable_slot(db):
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from edara.framework.p1a.db import Database
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,http(prepared))
        service.retry_state('op-1',schedule=True)
        barrier=threading.Barrier(2)
        def claim():
            worker=Database(db.path)
            try:
                barrier.wait(timeout=10)
                try:return OperationService(worker.conn).claim('op-1')['status']
                except FrameworkError as error:return error.code
            finally:worker.close()
        contexts=[contextvars.copy_context(),contextvars.copy_context()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=[pool.submit(c.run,claim) for c in contexts]
            assert sorted(f.result(timeout=20) for f in results)==['granted','outcome_unknown']
        assert len(service.get('op-1')['attempts'])==2


def test_complete_invalid_json_does_not_reopen_transport_retry(db,monkeypatch):
    client,sent=client_run(db,monkeypatch,[lambda p:_raw(p,content='not JSON'),_raw])
    with execution_scope(db,kind='test',config=config(),budget_microusd=100_000):
        _job(db,'model-job')
        for _ in range(2):
            with pytest.raises(FrameworkError):
                client.complete_json('system','user',job_id='model-job',kind='fixture',output_contract=FIXTURE_OUTPUT)
        assert len(sent)==1
        assert recovery.state(db.conn,OperationService(db.conn).get(client.last_call_id))['status']=='response_ready'


@pytest.mark.parametrize('jitter,expected',[(.8,1008),(1.2,1012)])
def test_jitter_is_frozen_once_and_http_date_is_a_minimum(db,jitter,expected):
    with execution_scope(db,kind='test',config=config(backoff_seconds=[10,30,90],jitter_fraction=.2),budget_microusd=100_000):
        service,prepared=_prepare(db);service.claim('op-1');service.capture_raw('op-1',1,http(prepared))
        value=recovery.schedule(db.conn,service.get('op-1'),clock=1000,rng=lambda a,b:jitter)
        assert value['retry_at']==expected
        assert recovery.schedule(db.conn,service.get('op-1'),clock=1001,rng=lambda a,b:99)['retry_at']==expected
        assert recovery.retry_after('Thu, 01 Jan 1970 00:18:40 GMT',1000)==120


@pytest.mark.parametrize('recovered', [False, True])
def test_answer_resume_uses_operation_proof_not_retained_hold_amount(db,monkeypatch,recovered):
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.user_wait import resume_answered
    client,sent=client_run(db,monkeypatch,[unknown,_raw])
    settings=config(retry_closed_unknown=recovered)
    with execution_scope(db,kind='policy',config=settings,budget_microusd=100_000) as execution:
        if recovered:
            assert invoke(db,client)=={'answer':'fixture'}
        else:
            with pytest.raises(FrameworkError):invoke(db,client)
        science=PolicyScienceService(db.conn);science.initialize()
        q=science.request_user_input({'status':'needs_user_decision','question':'Choose a route?',
            'reason':'Different scope', 'expected_mandate_version':None,'idempotency_key':'ask',
            'job_id':'model-job'})
        runtime=RuntimeService(db.conn)
        runtime.finish(execution['execution_id'],'waiting',result={'status':'needs_user_decision'})
        science.respond(q['request_id'],expected_mandate_version=None,idempotency_key='answer',answer='first')
        before=runtime.budget()
        assert before['unknown_hold_microusd']>0
        result=resume_answered(db.conn,runtime.get_execution(execution['execution_id']))
        assert bool(result)==recovered
        assert runtime.budget()==before and len(sent)==(2 if recovered else 1)


def test_recovered_unknown_hold_remains_charged_at_reserve_closeout(db, monkeypatch):
    from edara.framework.policy.plan_completion import reserve_basis
    client, sent = client_run(db, monkeypatch, [unknown, _raw])
    settings = {**config(), 'authorization_scope':'research_plan',
        'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_delivered'},
        'final_plan_review_required':True, 'plan_closeout_policy':'budget-reserve/v1'}
    monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve', lambda budget: budget['limit_microusd'])
    with execution_scope(db, kind='test', config=settings, budget_microusd=100_000) as execution:
        assert invoke(db, client) == {'answer':'fixture'}
        budget = RuntimeService(db.conn).budget()
        assert budget['unknown_hold_microusd'] > 0
        basis = reserve_basis(db.conn, execution['execution_id'])
        assert basis['available_microusd'] == budget['available_microusd']
        assert basis['budget_granted'] is False
        assert RuntimeService(db.conn).budget() == budget
        assert len(sent) == 2


def test_send_raw_configures_tcp_keepalive_and_bounded_phase_timeouts(db, monkeypatch):
    import httpx
    from edara.framework.providers import live as providers_live
    from tests.framework.test_p1a_max_capacity import Body, maximum_profile

    captured = {}

    class RecordingTransport(httpx.MockTransport):
        def __init__(self, **kwargs):
            captured['transport_kwargs'] = kwargs
            body = {
                'model': 'deepseek-flash',
                'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': '{"answer":"ok"}'}}],
                'usage': {'prompt_tokens': 5, 'completion_tokens': 5, 'total_tokens': 10},
            }
            super().__init__(lambda request: httpx.Response(200, stream=Body(json.dumps(body).encode())))

    real_async_client = httpx.AsyncClient

    def recording_client(*args, **kwargs):
        captured['client_timeout'] = kwargs.get('timeout')
        return real_async_client(*args, **kwargs)

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr(providers_live.httpx, 'AsyncHTTPTransport', RecordingTransport)
    monkeypatch.setattr(providers_live.httpx, 'AsyncClient', recording_client)

    profile = maximum_profile(context_window=200_000, max_output_tokens=131_072)
    client = LiveModelClient(db, profile, budget_microusd=5_000_000)
    with execution_scope(db, kind='fixture', budget_microusd=5_000_000,
                         config={'model': profile.model_dump(mode='json')}):
        _job(db, 'model-job')
        assert client.complete_json('sys', 'user', job_id='model-job', kind='fixture', output_contract=FIXTURE_OUTPUT) == {'answer': 'ok'}
        saved = OperationService(db.conn).get(client.last_call_id)
        assert saved['prepared']['capacity_decision']['timeout_seconds'] == 1800
    assert captured['transport_kwargs']['socket_options'] == providers_live.tcp_keepalive_socket_options()
    timeout = captured['client_timeout']
    assert timeout.connect == 30.0
    assert timeout.write == 60.0
    assert timeout.pool == 30.0
    assert timeout.read == providers_live.MAX_NON_STREAMING_READ_TIMEOUT_SECONDS
    small = providers_live.transport_timeout(12.0)
    assert (small.connect, small.write, small.pool, small.read) == (12.0, 12.0, 12.0, 12.0)
