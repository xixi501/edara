from edara.framework.execution.batch import BatchService
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.responsibility import write_research_request, write_research_response
from edara.framework.p1a.db import Database
from edara.framework.policy.entrypoints import finish_job
from tests.framework.test_shared_execution_capacity import batch, entry_scope
import pytest


@pytest.mark.parametrize('admission',[False,True])
def test_waiting_question_frees_worker_slot_and_answer_retains_original_identity(tmp_path, monkeypatch, admission):
    create = BatchService.create
    def two_workers(self, manifest, **kwargs):
        return create(self, {**manifest, 'max_active_topics':2, **({'max_admitted_topics':2} if admission else {})}, **kwargs)
    monkeypatch.setattr(BatchService, 'create', two_workers)
    service, workers, manifest = batch(tmp_path, count=3)
    assert set(workers.entries) == {'0','1'}
    original = workers.entries['0']
    with entry_scope(original) as (db, job):
        with db.transaction() as conn:
            question = write_research_request(conn, {'status':'needs_user_decision','question':'Which authorized direction should continue?',
                'reason':'The alternatives have different scope.', 'options':['first','second'],
                'expected_mandate_version':None,'idempotency_key':'waiting-question','job_id':job})
        finish_job(db, job, result=question)
        runtime = RuntimeService(db.conn)
        runtime.finish(original['execution_id'], 'waiting', result={'status':'needs_user_decision'})
        budget = runtime.budget()
    state = service.tick(manifest['batch_id'])
    assert set(workers.entries) == {'0','1','2'}
    waiting = next(e for e in state['entries'] if e['entry_id']=='0')
    if admission:
        assert not waiting['admitted']
    assert waiting['status'] == 'waiting' and waiting['pending_user_requests'][0]['question'] == question['question']
    db = Database(original['workspace']/'research.db')
    try:
        answer = {'expected_mandate_version':None, 'idempotency_key':'one-answer','answer':'first'}
        write_research_response(db.conn, question['request_id'], **answer)
        state = service.tick(manifest['batch_id'])
        entry = next(e for e in state['entries'] if e['entry_id']=='0')
        assert entry['execution_id'] == original['execution_id']
        assert not entry['pending_user_requests']
        assert RuntimeService(db.conn).budget() == budget
        write_research_response(db.conn, question['request_id'], **answer)
        service.tick(manifest['batch_id'])
        assert len(RuntimeService(db.conn).executions()) == 1
    finally:
        db.close(); service.close()


def test_account_receipt_pauses_shared_users_but_not_an_independent_account(tmp_path, monkeypatch):
    import base64, json
    from edara.framework.domain.contracts import FrameworkError
    from tests.framework.test_shared_execution_capacity import model_call
    from tests.framework.test_execution_operations import _raw
    from edara.framework.bench.aiib_batch import common_provider_failure
    create = BatchService.create
    def separate_account(self, manifest, **kwargs):
        # Two aliases share one account; the last topic has a different route.
        manifest['entries'][2]['config']['fixture_model_config']['credential_env'] = 'OTHER_TEST_KEY'
        manifest['accounts'][2]['credential_env'] = 'OTHER_TEST_KEY'
        return create(self, manifest, **kwargs)
    monkeypatch.setattr(BatchService, 'create', separate_account)
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixed')
    service, workers, manifest = batch(tmp_path, count=3)
    async def send(prepared, profile):
        raw = _raw(prepared)
        return raw.model_copy(update={'status_code':403, 'body_base64':base64.b64encode(
            json.dumps({'error':{'code':'invalid_api_key'}}).encode()).decode()})
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with pytest.raises(FrameworkError):
        model_call(workers.entries['0'])
    state = service.tick(manifest['batch_id'])
    affected = [e for e in state['entries'] if e['shared_account_blocks']]
    assert {e['entry_id'] for e in affected} == {'0','1'}
    assert all(e['desired_control'] == 'pause' for e in affected)
    independent = next(e for e in state['entries'] if e['entry_id']=='2')
    assert independent['desired_control'] == 'run'
    assert not common_provider_failure({'error':'A public paper download returned HTTP 403 invalid_api_key'})
    service.close()
