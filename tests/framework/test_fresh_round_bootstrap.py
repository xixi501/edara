"""Raw-input-only startup reuses the existing two-role R2 bootstrap, never old science."""
from copy import deepcopy
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds as rounds
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_policy_bootstrap import factories


def fresh_round(db,service,contract,goal='plan_reviewed'):
    request=make_round_request(db,service,contract,paper_ids=())
    request.update(processing_policy=rounds.FRESH_PROCESSING,input_document_sha256s=[],fresh_search_allowance={'max_rounds':3},completion_target=goal)
    proposed=rounds.preview(db.conn,request)
    assert proposed['science_inheritance']=='raw_inputs_only'
    return start_round(db,proposed)


def test_fresh_round_has_no_old_scientific_contract_or_mandate_before_independent_startup(research):
    db,service,contract=research
    original_budget=RuntimeService(db.conn).budget()
    receipt=fresh_round(db,service,contract)
    assert service.current_contract() is None
    assert PolicyScienceService(db.conn).mandate() is None
    assert not rounds.allows_paper(db.conn,'p')
    assert rounds.original_inputs(db.conn)==[]
    config={**policy_config(receipt),'processing_policy':rounds.FRESH_PROCESSING,
            'authorization_scope':'research_plan','research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'}}
    with pytest.raises(FrameworkError) as error:
        RuntimeService(db.conn).submit({'kind':'policy'},idempotency_key='forbidden-before-startup',config=config,budget_microusd=CAP)
    assert error.value.code=='research_round_startup_required'
    assert RuntimeService(db.conn).budget()==original_budget
    with rounds.historical_scope(db.conn,None):
        assert service.current_contract()['version_id']==contract['version_id']


@pytest.mark.parametrize('goal', ['plan_reviewed','plan_delivered'])
def test_fresh_topic_planner_and_audit_are_new_and_same_round_replay_is_zero_send(research, goal):
    db,service,contract=research
    workspace=db.path.parent
    originals={name:(workspace/name).read_bytes() for name in ['topic.json','bootstrap-request.json','bootstrap.json']}
    before=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    receipt=fresh_round(db,service,contract,goal)
    kwargs=dict(mode='fake',files=[],budget_microusd=CAP,round_id=receipt['round_id'],**factories([]))
    result=bootstrap(workspace.parent,contract['payload']['topic'],**kwargs)
    assert result['status']=='bootstrapped'
    assert result['contract_version']!=contract['version_id']
    assert result['round_contract_binding']['round_id']==receipt['round_id']
    startup=next(e for e in RuntimeService(db.conn).executions() if e['command'].get('kind')=='topic_bootstrap' and e['config'].get('round_id')==receipt['round_id'])
    assert startup['config']['research_tree']['completion_target']==goal
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==before+2
    assert service.current_contract()['version_id']==result['contract_version']
    assert PolicyScienceService(db.conn).mandate()['round_id']==receipt['round_id']
    assert (workspace/'research-rounds'/receipt['round_id']/'bootstrap.json').is_file()
    repeated=bootstrap(workspace.parent,contract['payload']['topic'],**kwargs)
    assert repeated==result
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==before+2
    assert {name:(workspace/name).read_bytes() for name in originals}==originals
    with rounds.historical_scope(db.conn,None):
        assert service.current_contract()['version_id']==contract['version_id']
    for saved in db.fetchall('SELECT request_json FROM calls ORDER BY rowid DESC LIMIT 2'):
        assert 'The bridge has not been evaluated.' not in saved['request_json']


def test_fresh_round_cannot_turn_original_pdf_hashes_into_old_source_authority(research):
    db,service,contract=research
    request=make_round_request(db,service,contract)
    request.update(processing_policy=rounds.FRESH_PROCESSING,input_document_sha256s=[])
    with pytest.raises(FrameworkError) as error:rounds.preview(db.conn,request)
    assert error.value.code=='fresh_derived_carryover_forbidden'


def _liability_rows(conn, operation_id):
    tables = {
        'operation': ('execution_operations', 'operation_id'),
        'attempts': ('execution_attempts', 'operation_id'),
        'raw': ('execution_raw_responses', 'operation_id'),
        'settlements': ('execution_settlements', 'operation_id'),
        'processing': ('execution_processing', 'operation_id'),
        'call': ('calls', 'call_id'),
    }
    return {name: [dict(r) for r in conn.execute('SELECT * FROM ' + table + ' WHERE ' + key + '=? ORDER BY rowid', (operation_id,))]
            for name, (table, key) in tables.items()}


def _captured_rejection(db, *, budget=1_000_000):
    import base64
    import uuid
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.providers.live import prepare_call
    from edara.framework.research.service import ResearchService
    from edara.framework.storage.legacy_ro_adapter import describe
    from tests.framework.test_p1a_live_ledger import _profile
    profile = _profile()
    plan_cfg = {'mode': 'fake', 'policy_protocol': 'research/offers-v2', 'authorization_scope': 'research_plan',
                'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'}}
    configuration = {**plan_cfg, 'profile': profile.model_dump(mode='json')}
    operation_id = 'retained-test-' + uuid.uuid4().hex
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=configuration, budget_microusd=budget) as execution:
        science = PolicyScienceService(db.conn); science.initialize()
        science.ensure_mandate(ResearchService(db.conn).current_contract()['version_id'])
        science.configure_research_tree(configuration, execution['execution_id'])
        job = start_job(db, kind='policy', phase='policy', payload={'fixture': 'original rejected request'})
        prepared = prepare_call(profile, [SystemMessage(content='A fixed rejected policy request'), HumanMessage(content='Original oversized fixture input')], [], output_limit=4096)
        request = {'system': 'A fixed rejected policy request', 'user': 'Original oversized fixture input', 'prepared': prepared.model_dump(mode='json')}
        operations = OperationService(db.conn); operations.initialize()
        operations.prepare(operation_id, job_id=job, kind='policy_selection', profile=profile, prepared=prepared, request=request)
        operations.claim(operation_id)
        error = {'error': {'type': 'invalid_request_error', 'code': 'invalid_request_error',
            'message': "This model's maximum context length is 100 tokens. However, you requested 200 tokens. Please reduce the length of the messages or completion."}}
        raw = RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(error).encode()).decode())
        operations.capture_raw(operation_id, 1, raw)
        with pytest.raises(FrameworkError):
            operations.process_saved(operation_id)
        db.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (job,)); db.conn.commit()
        runtime.finish(execution['execution_id'], 'failed', error='Captured context rejection; billing remains unconfirmed')
    value = describe(db.conn, operation_id)
    assert OperationService(db.conn).get(operation_id)['processing']['error_code'] == 'model_context_exceeded'
    return {'execution_id': execution['execution_id'], 'operation_id': operation_id, 'held_microusd': value['held_microusd'], 'descriptor': value}


def test_fresh_startup_keeps_original_billing_hold_and_topic_cap(research):
    db,service,contract=research
    original=_captured_rejection(db,budget=CAP)
    authorization={'protocol':'retained-rejected-billing/v1',
        'authorization_id':'explicit-fixture-user-authorization','authorization_sha256':'a'*64,
        'topic_budget_limit_microusd':CAP,'operations':[original['descriptor']]}
    before=_liability_rows(db.conn,original['operation_id'])
    budget=RuntimeService(db.conn).budget()
    request=make_round_request(db,service,contract,predecessor=original['execution_id'],authorization=authorization,paper_ids=())
    request.update(processing_policy=rounds.FRESH_PROCESSING,input_document_sha256s=[])
    receipt=start_round(db,rounds.preview(db.conn,request))
    result=bootstrap(db.path.parent.parent,contract['payload']['topic'],mode='fake',files=[],budget_microusd=CAP,
                     round_id=receipt['round_id'],**factories([]))
    assert result['status']=='bootstrapped'
    assert _liability_rows(db.conn,original['operation_id'])==before
    after=RuntimeService(db.conn).budget()
    assert after['limit_microusd']==budget['limit_microusd']
    assert after['outstanding_hold_microusd']==budget['outstanding_hold_microusd']
    assert after['settled_cost_microusd']==budget['settled_cost_microusd']
