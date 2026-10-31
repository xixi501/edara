from copy import deepcopy
import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.p1a.db import Database
from edara.framework.p1a.client import LiveModelClient
from tests.framework.test_execution_operations import db, _job, _raw
from tests.framework.test_p1a_live_ledger import _profile


def rejection(prepared, *, code='context_length_exceeded', status=400, answer=False):
    body = {'error': {'code': code, 'message': 'The complete input and reserved output exceed context.'}}
    if answer:
        body['choices'] = [{'message': {'content': 'insufficient'}}]
    return RawModelResponse(status_code=status, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body).encode()).decode())


@pytest.mark.parametrize('role', ['research_reviewer', 'policy_evidence_assessment', 'policy_author_idea'])
@pytest.mark.parametrize('failures', [1, 2, 3])
def test_capacity_reuses_original_contract_and_bounded_slots(tmp_path, monkeypatch, role, failures):
    from edara.framework.execution.capacity_recovery import preview, validate_request
    db = Database(tmp_path/'research.db'); sent = []
    profile = _profile()
    contract = OutputContract(role=role, semantic_validator='fixture/v1', schema={
        'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']}}, 'required': ['verdict']})
    async def send(prepared, actual_profile):
        sent.append((deepcopy(prepared.body), actual_profile))
        return rejection(prepared) if len(sent) <= failures else _raw(prepared, content='{"verdict":"insufficient"}')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    client = LiveModelClient(db, profile, budget_microusd=200000)
    try:
        with execution_scope(db, kind='fixture', config={'profile': profile.model_dump(mode='json')}, budget_microusd=200000):
            _job(db, 'original')
            db.execute("UPDATE jobs SET payload=? WHERE job_id='original'", (json.dumps({'reviewer_id': 'original-independent-reviewer'}),));db.conn.commit()
            def call():
                return client.complete_json('Original scientific instructions.', '{"packet":"all frozen materials"}',
                    job_id='original', kind=role, output_contract=contract)
            if failures == 3:
                with pytest.raises(FrameworkError, match='Both original'):
                    call()
            else:
                assert call() == {'verdict': 'insufficient'}
            original = client.last_call_id
            frozen = deepcopy(OperationService(db.conn).get(original))
            assert len(sent) == min(failures+1, 3)
            assert [x[0]['max_tokens'] for x in sent] == [4096, 2048, 1024][:len(sent)]
            assert all(x[0]['messages'] == sent[0][0]['messages'] for x in sent)
            assert RuntimeService(db.conn).budget()['unknown_hold_microusd'] > 0
            from edara.framework.execution.retained_liabilities import unresolved
            assert unresolved(db.conn, include_not_sent=True) == []
            if failures == 3:
                with pytest.raises(FrameworkError): call()
                assert preview(db.conn, original)['status'] == 'exhausted'
            else:
                assert call() == {'verdict': 'insufficient'}
                proof = consumed_output_receipt(db.conn, original, job_id='original')
                assert proof['result']['verdict'] == 'insufficient'
                assert proof['raw_id'] != frozen['raw']['raw_id']
                assert OperationService(db.conn).verify_receipt(original, 'original')['raw_id'] == proof['raw_id']
                child = OperationService(db.conn).get(proof['correction_operation_id'])
                altered = deepcopy(child['request']); altered['user'] = '{}'
                with pytest.raises(FrameworkError): validate_request(db.conn, child['job_id'], altered)
                with pytest.raises(FrameworkError): validate_request(db.conn, child['job_id'], child['request'], profile)
                from edara.framework.execution.output import record_semantic_failure
                issue = record_semantic_failure(db.conn, original, FrameworkError('invalid_reference', 'Consumer found a mismatched reference'), 'fixture-capacity-consumer')
                assert issue.operation_id == child['operation_id']
                saved = db.fetchone("SELECT raw_id FROM execution_processing WHERE operation_id=? AND processor_version=?",
                                     (child['operation_id'], 'output-semantic/fixture-capacity-consumer'))
                assert saved['raw_id'] == proof['raw_id']
            assert len(sent) == min(failures+1, 3)
            after = OperationService(db.conn).get(original)
            assert after['raw'] == frozen['raw'] and after['attempts'] == frozen['attempts']
    finally: db.close()


@pytest.mark.parametrize('kwargs', [{'code':'invalid_request_error'}, {'answer':True}, {'status':401}])
def test_only_explicit_judgment_free_context_rejection_can_recover(tmp_path, monkeypatch, kwargs):
    db = Database(tmp_path/'research.db'); sent=[]
    async def send(prepared, profile):
        sent.append(1);return rejection(prepared, **kwargs)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    try:
        with execution_scope(db, kind='fixture', config={}, budget_microusd=200000):
            _job(db,'original');client=LiveModelClient(db,_profile(),budget_microusd=200000)
            with pytest.raises(FrameworkError): client.complete_json('Original','{}',job_id='original',kind='policy_evidence_assessment')
            assert len(sent)==1
            assert not db.fetchone("SELECT 1 FROM execution_commands WHERE kind='output_correction'")
    finally:db.close()


@pytest.mark.parametrize('boundary', ['reserved', 'response_saved'])
def test_capacity_pause_reopen_and_field_repair_share_two_slots(tmp_path, monkeypatch, boundary):
    from edara.framework.execution import correction
    from edara.framework.execution.service import RuntimeControlError
    db=Database(tmp_path/'research.db');profile=_profile();sent=[]
    contract=OutputContract(role='research_reviewer',semantic_validator='fixture/v1',schema={
        'type':'object','properties':{'verdict':{'enum':['insufficient']},'reason':{'type':'string'}},
        'required':['verdict','reason']})
    async def send(prepared, actual):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        if len(sent)==1:return rejection(prepared)
        if packet.get('mode')=='schema_repair':
            value={'repairs':[{'field':'/reason','operation':'set','value':'Independent negative preserved'}]}
        else:value={'verdict':'insufficient'}
        return _raw(prepared,content=json.dumps(value))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    client=LiveModelClient(db,profile,budget_microusd=200000); original=correction._child
    def pause(conn,origin,number,material,job):
        value=original(conn,origin,number,material,job)
        runtime=RuntimeService(conn); state=runtime.get_execution(origin['execution_id'])
        runtime.control(origin['execution_id'],'pause',expected_control_revision=state['control_revision'],idempotency_key='pause-capacity')
        raise RuntimeControlError('runtime_paused','Paused after original slot reservation')
    append=correction._append
    def pause_result(conn,origin,number,child,payload,**kwargs):
        if payload.get('protocol')!='model-capacity-recovery/v1':
            return append(conn,origin,number,child,payload,**kwargs)
        runtime=RuntimeService(conn);state=runtime.get_execution(origin['execution_id'])
        runtime.control(origin['execution_id'],'pause',expected_control_revision=state['control_revision'],idempotency_key='pause-result')
        raise RuntimeControlError('runtime_paused','Paused after successful child response')
    with pytest.raises(RuntimeControlError),monkeypatch.context() as stopped:
        stopped.setattr(correction,'_child',pause) if boundary=='reserved' else stopped.setattr(correction,'_append',pause_result)
        with execution_scope(db,kind='fixture',config={'profile':profile.model_dump(mode='json')},budget_microusd=200000) as execution:
            _job(db,'original');db.execute("UPDATE jobs SET payload=? WHERE job_id='original'",(json.dumps({'reviewer_id':'r1'}),));db.conn.commit()
            client.complete_json('Independent task','{}',job_id='original',kind='research_reviewer',output_contract=contract)
    identity=client.last_call_id; before=deepcopy(OperationService(db.conn).get(identity));db.close()
    db=Database(tmp_path/'research.db');runtime=RuntimeService(db.conn);state=runtime.get_execution(execution['execution_id'])
    runtime.control(state['execution_id'],'resume',expected_control_revision=state['control_revision'],idempotency_key='resume-capacity')
    client=LiveModelClient(db,profile,budget_microusd=200000)
    try:
        with execution_scope(db,kind='fixture',execution_id=state['execution_id']):
            value=client.resume_operation(identity,job_id='original')
            assert value=={'verdict':'insufficient','reason':'Independent negative preserved'}
            assert len(sent)==3
            assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n']==2
            assert client.resume_operation(identity,job_id='original')==value and len(sent)==3
            assert OperationService(db.conn).get(identity)['attempts']==before['attempts']
    finally:db.close()


def test_capacity_retains_original_hold_when_budget_blocks_child(tmp_path,monkeypatch):
    db=Database(tmp_path/'research.db');sent=[];profile=_profile()
    client=LiveModelClient(db,profile,budget_microusd=200000)
    contract=OutputContract(role='policy_evidence_assessment',semantic_validator='fixture/v1',schema={'type':'object'})
    quote=client.prepare_json('Frozen','{}',kind='policy_evidence_assessment',output_contract=contract).quote.cost_bound_microusd
    async def send(prepared,actual):sent.append(1);return rejection(prepared)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    try:
        with execution_scope(db,kind='fixture',budget_microusd=quote):
            _job(db,'original')
            with pytest.raises(FrameworkError) as error:
                client.complete_json('Frozen','{}',job_id='original',kind='policy_evidence_assessment',output_contract=contract)
            assert error.value.code=='budget_exceeded'
            assert len(sent)==1 and RuntimeService(db.conn).budget()['unknown_hold_microusd']==quote
            assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']==1
    finally:db.close()


def test_recovered_capacity_response_flows_through_independent_review(db, monkeypatch):
    from tests.framework.test_research_recovery import _bundle, _live_suite
    from edara.framework.research.reviews import run_bundle, get_bundle, evaluate_bundle
    from edara.framework.research.fake import FakeStageClient
    sent=[]
    async def send(prepared, profile):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        if len(sent)==1:return rejection(prepared)
        return _raw(prepared,content=json.dumps(FakeStageClient(db).response(packet)))
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline');monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    reviewers=_live_suite(db)
    with execution_scope(db,kind='fixture',budget_microusd=200000):
        bundle=_bundle(db,reviewers)
        result=run_bundle(db,bundle,reviewers)
        assert result['status']=='pass',result
        assert all(a['status']=='complete' for a in get_bundle(db.conn,bundle)['attempts'])
        count=len(sent);assert evaluate_bundle(db.conn,bundle)['status']=='pass' and len(sent)==count
        assert RuntimeService(db.conn).budget()['unknown_hold_microusd']>0
