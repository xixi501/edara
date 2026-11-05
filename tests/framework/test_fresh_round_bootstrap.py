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
    assert result['round_id']==receipt['round_id']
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


def test_fresh_startup_keeps_original_billing_hold_and_topic_cap(research):
    from tests.framework.test_retained_liabilities import captured_rejection,authorized_config,liability_rows
    db,service,contract=research
    original=captured_rejection(db,budget=CAP)
    authorization=authorized_config(db,original['execution_id'],original['operation_id'])['retained_billing_liabilities']
    before=liability_rows(db,original['operation_id'])
    budget=RuntimeService(db.conn).budget()
    request=make_round_request(db,service,contract,predecessor=original['execution_id'],authorization=authorization,paper_ids=())
    request.update(processing_policy=rounds.FRESH_PROCESSING,input_document_sha256s=[])
    receipt=start_round(db,rounds.preview(db.conn,request))
    result=bootstrap(db.path.parent.parent,contract['payload']['topic'],mode='fake',files=[],budget_microusd=CAP,
                     round_id=receipt['round_id'],**factories([]))
    assert result['status']=='bootstrapped'
    assert liability_rows(db,original['operation_id'])==before
    after=RuntimeService(db.conn).budget()
    assert after['limit_microusd']==budget['limit_microusd']
    assert after['outstanding_hold_microusd']==budget['outstanding_hold_microusd']
    assert after['settled_cost_microusd']==budget['settled_cost_microusd']
