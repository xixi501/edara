"""Raw-input-only startup reuses the existing two-role R2 bootstrap, never old science."""
from copy import deepcopy
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments import responsibility
from edara.framework.policy import research_rounds as rounds
from edara.framework.policy.bootstrap import bootstrap
from tests.framework.test_research_rounds import (
    CAP,
    captured_rejection,
    make_round_request,
    policy_config,
    research,
    start_round,
)
from tests.framework.test_policy_bootstrap import factories


def fresh_round(db, service, contract, goal='plan_reviewed'):
    request = make_round_request(db, service, contract, paper_ids=())
    request.update(
        processing_policy=rounds.FRESH_PROCESSING,
        science_inheritance='raw_inputs_only',
        original_inputs=[],
        input_document_sha256s=[],
        fresh_search_allowance={'max_rounds': 3},
        completion_target=goal,
        materials={'papers': [], 'documents': []},
        request={'input_document_sha256s': [], 'completion_target': goal},
    )
    return start_round(db, request)


def test_fresh_round_has_no_old_scientific_contract_or_mandate_before_independent_startup(research):
    db, service, contract = research
    original_budget = RuntimeService(db.conn).budget()
    receipt = fresh_round(db, service, contract)
    assert service.current_contract() is None
    assert responsibility.read_mandate(db.conn) is None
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
    calls=[]
    receipt=fresh_round(db,service,contract,goal)
    kwargs=dict(mode='fake',files=[],budget_microusd=CAP,round_id=receipt['round_id'],**factories(calls))
    result=bootstrap(workspace.parent,contract['payload']['topic'],**kwargs)
    assert result['status']=='bootstrapped'
    assert result['contract_version']!=contract['version_id']
    assert result['round_contract_binding']['round_id']==receipt['round_id']
    startup=next(e for e in RuntimeService(db.conn).executions() if e['command'].get('kind')=='topic_bootstrap' and e['config'].get('round_id')==receipt['round_id'])
    assert startup['config']['research_tree']['completion_target']==goal
    assert len(calls)==2
    assert service.current_contract()['version_id']==result['contract_version']
    assert responsibility.read_mandate(db.conn)['round_id']==receipt['round_id']
    assert (workspace/'research-rounds'/receipt['round_id']/'bootstrap.json').is_file()
    repeated=bootstrap(workspace.parent,contract['payload']['topic'],**kwargs)
    assert repeated==result
    assert len(calls)==2
    assert {name:(workspace/name).read_bytes() for name in originals}==originals
    with rounds.historical_scope(db.conn,None):
        assert service.current_contract()['version_id']==contract['version_id']
    for _, payload in calls[-2:]:
        assert 'The bridge has not been evaluated.' not in json.dumps(payload)


def _liability_rows(conn, operation_id):
    return {
        'operation': [dict(r) for r in conn.execute('SELECT * FROM execution_operations WHERE operation_id=? ORDER BY rowid', (operation_id,))],
        'attempts': [dict(r) for r in conn.execute('SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY rowid', (operation_id,))],
        'raw': [dict(r) for r in conn.execute('SELECT * FROM execution_raw_responses WHERE operation_id=? ORDER BY rowid', (operation_id,))],
        'settlements': [dict(r) for r in conn.execute(
            "SELECT * FROM execution_commands WHERE kind='operation_settlement' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid", (operation_id,))],
        'processing': [dict(r) for r in conn.execute(
            "SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid", (operation_id,))],
        'call': [dict(r) for r in conn.execute("SELECT * FROM events WHERE kind='fake_call' AND reference=? ORDER BY rowid", (operation_id,))],
    }


def test_fresh_startup_keeps_original_billing_hold_and_topic_cap(research):
    db,service,contract=research
    original=captured_rejection(db,budget=CAP)
    authorization={'protocol':'retained-rejected-billing/v1',
        'authorization_id':'explicit-fixture-user-authorization','authorization_sha256':'a'*64,
        'topic_budget_limit_microusd':CAP,'operations':[original['descriptor']]}
    before=_liability_rows(db.conn,original['operation_id'])
    budget=RuntimeService(db.conn).budget()
    request=make_round_request(db,service,contract,predecessor=original['execution_id'],authorization=authorization,paper_ids=())
    request.update(
        processing_policy=rounds.FRESH_PROCESSING,
        science_inheritance='raw_inputs_only',
        original_inputs=[],
        input_document_sha256s=[],
        materials={'papers': [], 'documents': []},
        request={'input_document_sha256s': [], 'completion_target': 'plan_reviewed'},
    )
    receipt=start_round(db,request)
    result=bootstrap(db.path.parent.parent,contract['payload']['topic'],mode='fake',files=[],budget_microusd=CAP,
                     round_id=receipt['round_id'],**factories([]))
    assert result['status']=='bootstrapped'
    assert _liability_rows(db.conn,original['operation_id'])==before
    after=RuntimeService(db.conn).budget()
    assert after['limit_microusd']==budget['limit_microusd']
    assert after['outstanding_hold_microusd']==budget['outstanding_hold_microusd']
    assert after['settled_cost_microusd']==budget['settled_cost_microusd']
