"""Human scope answers become new authority without rewriting old science."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.operations import OperationService
from edara.framework.execution.store import digest
from edara.framework.execution.retained_liabilities import effective_execution_id
from edara.framework.policy import research_rounds as rounds, research_tree
from edara.framework.policy.route_continuation import preview_scientific, repaired_failure_ids
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.search_obligations import CANDIDATE_PROTOCOL
from edara.framework.research.models import ExecutionContext
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_research_versions import idea_request
from tests.framework.test_retained_liabilities import pending_zero_cost_operation
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_policy_run_requirements import NoHits, choose


def fixture(research, *, query_count=1, policy_protocol=None, activate_idea=False, changed_questions=False,
            report_dispositions=False, completion_target=None, delivery_answer=False, reserve_delivery=False):
    db, service, contract = research
    request = make_round_request(db, service, contract)
    request['evidence_search_policy'] = CANDIDATE_PROTOCOL
    if completion_target:
        request['completion_target'] = completion_target
    receipt = start_round(db, rounds.preview(db.conn, request))
    runtime = RuntimeService(db.conn)
    OperationService(db.conn).initialize()
    config = {**policy_config(receipt),'evidence_search_policy':CANDIDATE_PROTOCOL,
        'policy_guidance_version':'goal-context/v1','rubric_policy':'stage-rubrics/v2'}
    if policy_protocol is not None:
        config['policy_protocol'] = policy_protocol
    if completion_target:
        config['research_tree'] = {**config['research_tree'], 'completion_target':completion_target}
    if reserve_delivery:
        config.update(plan_closeout_policy='budget-reserve/v1', final_plan_review_required=True,
                      benchmark_input_guidance_version='public-supplement/v2')
    def search_choice(observation):
        choice = choose(observation)
        if choice['action'] == 'seek_evidence' and query_count != 1:
            choice['parameters']['queries'] = ['reserve allocation condition '+str(i) for i in range(query_count)]
        return choice
    from tests.framework.test_policy_offer_integration import SearchDispositionPolicy
    policy = SearchDispositionPolicy(search_choice) if report_dispositions else ObservingPolicy(search_choice)
    searched, _ = run_policy(db, policy, steps=2 if report_dispositions else 1,
        scout_search=NoHits(), policy_config=config)
    if report_dispositions:
        assert searched['run_requirements']['completed'], searched
    search_owner = runtime.get_execution(searched['execution_id'])
    if search_owner['status'] not in {'completed','stopped'}:
        runtime.control(search_owner['execution_id'], 'stop', expected_control_revision=search_owner['control_revision'],
            idempotency_key='close-search-fixture', reason='Fixed search fixture completed')
    if delivery_answer:
        config['policy_protocol'] = 'research/offers-v2'
    parent = runtime.submit({'kind':'policy','policy_run_id':'original'}, source='cli',
        idempotency_key='original', budget_microusd=CAP, config=config)
    science = PolicyScienceService(db.conn)
    with execution_scope(db, kind='policy', execution_id=parent['execution_id']):
        science.configure_research_tree(config, parent['execution_id'])
        request = idea_request(contract).model_copy(update={'execution_context':
            ExecutionContext(source='system', actor='fixture-author', execution_id=parent['execution_id'])})
        # Bind the fixture's existing source-derived motivation to this round;
        # no accepted opinion, promotion or completed scientific result is inserted.
        db.event('policy','research_motivation_proposed','g',{'execution_id':parent['execution_id'],
            'job_id':parent['execution_id'],'round_id':receipt['round_id'],
            'material_sha256':service._material('gap','g')['content_hash']})
        idea = service.create_version(request)
        if activate_idea:
            research_tree.sync(db.conn)
            research_tree.activate(db.conn, idea['version_id'], reason='Revise this original active route',
                idempotency_key='activate-original-idea')
        if reserve_delivery:
            from edara.framework.policy import plan_completion as delivery
            from unittest.mock import patch
            with patch('edara.framework.policy.budget_stage.closing_reserve',return_value=CAP):
                delivery.begin(db.conn, trigger='budget_reserve', reason='Frozen reserve boundary',
                    basis=delivery.reserve_basis(db.conn,parent['execution_id']),execution_id=parent['execution_id'])
            runtime.finish(parent['execution_id'],'failed',error=FrameworkError('fixture_source_failure','Original frozen source failed'))
            return db,service,contract,science,runtime.get_execution(parent['execution_id']),None,idea
        question = science.request_user_input({'status':'needs_user_decision','question':'Narrow the prospective design?',
            'reason':'Original questions cannot all be addressed by the available design.',
            'expected_mandate_version':science.mandate()['mandate_version'],'idempotency_key':'question',
            **({'job_id':parent['execution_id']} if delivery_answer else {})})
        runtime.finish(parent['execution_id'], 'waiting', result={'status':'needs_user_decision'})
    answer = science.respond(question['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
        idempotency_key='answer', answer={'decision':'Narrow scope and independently review the revised design.',
            **({'scope_change_authorization':{'changed_questions':True}} if changed_questions else {}),
            **({'resolution':'deliver_current'} if delivery_answer else {})})
    current = runtime.get_execution(parent['execution_id'])
    runtime.control(parent['execution_id'], 'stop', expected_control_revision=current['control_revision'],
        idempotency_key='stop-for-amendment', reason='User-authorized scope and guidance amendment')
    return db, service, contract, science, runtime.get_execution(parent['execution_id']), answer, idea


def amended_input(contract):
    payload = deepcopy(contract['payload'])
    payload.update(rq_ids=[q['rq_id'] for q in payload['questions']],
        research_questions=[q['question'] for q in payload['questions']],
        scope_rq_ids=['rq-1'], required_rq_ids_by_stage={s:['rq-1'] for s in ('idea','method','proposal')},
        out_of_scope=['Original remaining questions remain unanswered; do not claim their completion.'])
    return payload


def amend(db, service, old, key='amend'):
    with execution_scope(db, kind='research_contract', source='cli',
            config={'mode':'local','round_id':rounds.active_id(db.conn)}, budget_microusd=0,
            idempotency_key=key):
        new = service.register_contract(amended_input(old), expected_version=old['version_id'])
        PolicyScienceService(db.conn).ensure_mandate(new['version_id'])
        return new


def protected(db):
    return {t:[dict(r) for r in db.fetchall('SELECT * FROM '+t)] for t in
        ('research_versions','research_review_bundles','research_review_attempts','calls','policy_research_rounds')}


def test_amendment_changes_active_contract_and_invalidates_old_science_without_rewriting_history(research):
    db, service, old, science, parent, answer, idea = fixture(research)
    before, budget = protected(db), RuntimeService(db.conn).budget()
    assert service._version_issues(idea) == []
    new = amend(db, service, old)
    assert service.current_contract() == new and rounds.contract_version(db.conn) == new['version_id']
    assert science.mandate()['topic_contract_version'] == new['version_id']
    assert service._contract(old['version_id']) == old
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert service._version_issues(idea) == [{'code':'contract_superseded','target':idea['version_id']}]
    assert protected(db) == before and RuntimeService(db.conn).budget() == budget
    event = json.loads(db.fetchone("SELECT payload FROM events WHERE kind='research_contract_selected' ORDER BY rowid DESC LIMIT 1")[0])
    assert event['previous'] == old['version_id'] and event['requires_new_bound_science']
    assert event['original_unresolved_rq_ids'] == sorted(set(old['payload']['scope_rq_ids'])-{'rq-1'})
    with rounds.historical_scope(db.conn, None):
        assert service.current_contract() == old
        with pytest.raises(FrameworkError):
            service.register_contract(amended_input(new), expected_version=new['version_id'])
    with pytest.raises(FrameworkError):
        service.register_contract(amended_input(old), expected_version=old['version_id'])


@pytest.mark.parametrize('defect',[None,'current_contract','active_owner','unknown_zero_cost','prepared','unbound'])
def test_stopped_obsolete_review_does_not_block_current_route(research,defect):
    from edara.framework.policy.research_tree import _stopped_obsolete_design
    from edara.framework.p1a.db import now
    db,service,old,science,parent,answer,idea=fixture(research)
    if defect!='current_contract':
        amend(db,service,old)
    decision={'action':'review_version','target_version':idea['version_id'],
        'contract_version':'unbound' if defect=='unbound' else old['version_id']}
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,execution_id) VALUES(?,?,?,?,?,?,?,?)",
        ('old-review','fixture','policy_review_version','policy_actions','blocked',json.dumps({'decision':decision}),now(),parent['execution_id']))
    if defect=='active_owner':
        db.execute("UPDATE jobs SET status='running' WHERE job_id=?",(parent['execution_id'],))
    if defect in ('unknown_zero_cost','prepared'):
        db.execute('INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,0,0,0,?,?)',
            ('uncertain','old-review','research_reviewer','live','fixture','unknown' if defect=='unknown_zero_cost' else 'prepared',now(),now()))
    db.conn.commit()
    before=protected(db)
    assert _stopped_obsolete_design(db.conn,'old-review') is (defect is None)
    assert protected(db)==before


def test_fresh_round_amendment_keeps_bootstrap_binding_and_preview_identity(research):
    from edara.framework.policy.bootstrap import bootstrap
    from edara.framework.research.service import contract_payload
    from tests.framework.test_fresh_round_bootstrap import fresh_round
    from tests.framework.test_policy_bootstrap import factories
    db, service, old = research
    receipt = fresh_round(db, service, old)
    bootstrap(db.path.parent.parent, old['payload']['topic'], mode='fake', files=[],
        budget_microusd=CAP, round_id=receipt['round_id'], **factories([]))
    started = service.current_contract()
    binding = deepcopy(rounds.contract_binding(db.conn, receipt['round_id']))
    expected = service.contract_identity(contract_payload(amended_input(started)))
    new = amend(db, service, started)
    assert service.current_contract() == new and new['version_id'] == expected
    assert rounds.contract_binding(db.conn, receipt['round_id']) == binding
    assert service._contract(started['version_id']) == started


def test_scientific_continuation_retains_budget_history_and_explicit_new_versions(research):
    db, service, old, science, parent, answer, idea = fixture(research)
    new = amend(db, service, old)
    before, budget = protected(db), RuntimeService(db.conn).budget()
    args = {'changes':{'policy_guidance_version':'goal-context/v2'}, 'response_ids':[answer['response_id']]}
    writes = db.conn.total_changes
    proposed = preview_scientific(db.conn, parent['execution_id'], **args)
    assert db.conn.total_changes == writes
    runtime = RuntimeService(db.conn)
    successor = runtime.submit(proposed['command'], source='cli', actor='user', idempotency_key='science-successor',
        budget_microusd=proposed['budget_microusd'], config=proposed['config'])
    assert successor['status'] == 'paused'
    assert successor['config']['scientific_predecessor_execution_id'] == parent['execution_id']
    assert 'engineering_predecessor_execution_id' not in successor['config']
    assert successor['config']['policy_guidance_version'] == 'goal-context/v2'
    assert effective_execution_id(db.conn, parent['execution_id']) == successor['execution_id']
    assert successor['budget']['limit_microusd'] == min(budget['available_microusd'],parent['budget']['available_microusd'])
    assert runtime.budget() == budget and protected(db) == before
    assert runtime.submit(proposed['command'], source='cli', actor='user', idempotency_key='science-successor',
        budget_microusd=proposed['budget_microusd'], config=proposed['config']) == successor
    assert runtime.get_execution(parent['execution_id'])['status'] == 'stopped'
    assert not repaired_failure_ids(db.conn)
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    with pytest.raises(FrameworkError):
        preview_scientific(db.conn, parent['execution_id'], **args)


def test_scientific_successor_has_no_engineering_exemption_and_requires_frozen_source(research, monkeypatch):
    db, service, old, science, parent, answer, idea = fixture(research)
    proposed = preview_scientific(db.conn, parent['execution_id'],
        changes={'policy_guidance_version':'goal-context/v2'}, response_ids=[answer['response_id']])
    runtime = RuntimeService(db.conn)
    successor = runtime.submit(proposed['command'], source='cli', idempotency_key='worker-successor',
        budget_microusd=proposed['budget_microusd'], config=proposed['config'])
    runtime.control(successor['execution_id'],'resume', expected_control_revision=successor['control_revision'],
        idempotency_key='resume-worker')
    before = runtime.budget()
    with execution_scope(db, kind='policy', execution_id=successor['execution_id']):
        assert repaired_failure_ids(db.conn) == set()
        monkeypatch.setattr('edara.framework.version.source_version', lambda:'changed-worker-source')
        with pytest.raises(FrameworkError, match='exact frozen scientific'):
            repaired_failure_ids(db.conn)
    assert runtime.budget() == before


@pytest.mark.parametrize('pending', ['decision', 'current_review', 'obsolete_review'])
def test_scientific_continuation_checks_original_pending_work_before_submission(research, pending):
    from edara.framework.p1a.db import now
    db, service, old, science, parent, answer, idea = fixture(research)
    if pending == 'obsolete_review':
        amend(db, service, old)
    decision = {'action':'review_version', 'target_version':idea['version_id'],
                'contract_version':old['version_id']}
    db.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,execution_id) '
        'VALUES(?,?,?,?,?,?,?,?)', ('unfinished-predecessor', 'fixture',
        'policy' if pending == 'decision' else 'policy_review_version', 'policy_actions',
        'blocked', json.dumps({'decision':decision}), now(), parent['execution_id']))
    db.conn.commit()
    before, budget, writes = protected(db), RuntimeService(db.conn).budget(), db.conn.total_changes
    args = {'changes':{'policy_guidance_version':'goal-context/v2'}, 'response_ids':[answer['response_id']]}
    if pending == 'obsolete_review':
        assert preview_scientific(db.conn, parent['execution_id'], **args)['applicable']
    else:
        with pytest.raises(FrameworkError, match='unfinished-predecessor'):
            preview_scientific(db.conn, parent['execution_id'], **args)
    assert protected(db) == before and RuntimeService(db.conn).budget() == budget
    assert db.conn.total_changes == writes


@pytest.mark.parametrize('fault',['missing_answer','wrong_answer','models','budget','rubric','unknown'])
def test_scientific_continuation_rejects_unapproved_changes_and_unknown(research, fault):
    db, service, old, science, parent, answer, idea = fixture(research)
    changes = {'policy_guidance_version':'goal-context/v2'}
    answers = [answer['response_id']]
    if fault == 'missing_answer':answers = []
    if fault == 'wrong_answer':answers = ['answer-missing']
    if fault == 'models':changes['policy_model_config'] = {'model':'different'}
    if fault == 'budget':changes['budget_microusd'] = CAP*2
    if fault == 'rubric':changes['rubric_policy'] = 'stage-rubrics/v3'
    if fault == 'unknown':pending_zero_cost_operation(db, kind='transport', round_id=rounds.active_id(db.conn))
    before = protected(db)
    with pytest.raises(FrameworkError):
        preview_scientific(db.conn, parent['execution_id'], changes=changes, response_ids=answers)
    assert protected(db) == before


@pytest.mark.parametrize('fault',['no_local_command','unknown','live_owner'])
def test_amendment_cannot_bypass_owner_or_unresolved_operation(research, fault):
    db, service, old, science, parent, answer, idea = fixture(research)
    if fault == 'unknown':pending_zero_cost_operation(db, kind='transport', round_id=rounds.active_id(db.conn))
    if fault == 'live_owner':
        RuntimeService(db.conn).submit({'kind':'policy'},source='cli',idempotency_key='queued-owner',
            budget_microusd=CAP,config=parent['config'])
    before = protected(db)
    with pytest.raises(FrameworkError):
        if fault == 'no_local_command':service.register_contract(amended_input(old),expected_version=old['version_id'])
        else:amend(db,service,old)
    assert service.current_contract() == old and protected(db) == before


@pytest.mark.parametrize('change', ['source', 'guidance'])
def test_failed_frozen_reserve_owner_allows_only_bound_source_repair(research, monkeypatch, change):
    from edara.framework.policy import plan_completion as delivery
    db,service,contract,science,parent,_,idea=fixture(research,activate_idea=True,
        completion_target='plan_delivered',reserve_delivery=True)
    runtime=RuntimeService(db.conn);parent=runtime.get_execution(parent['execution_id'])
    before=runtime.budget();old=deepcopy(parent)
    from edara.framework.version import source_version
    changes={'source_revision':source_version()} if change=='source' else {'policy_guidance_version':'goal-context/v2'}
    if change=='guidance':
        with pytest.raises(FrameworkError):
            preview_scientific(db.conn,parent['execution_id'],changes=changes,response_ids=[])
        return
    prior=deepcopy(delivery.closing(db.conn))
    proposed=preview_scientific(db.conn,parent['execution_id'],changes=changes,response_ids=[])
    assert proposed['revision']['reserve_closeout_sha256'] == digest(prior)
    successor=runtime.submit(proposed['command'],source='cli',idempotency_key='reserve-source-successor',
        config=proposed['config'],budget_microusd=proposed['budget_microusd'])
    assert runtime.get_execution(parent['execution_id'])==old
    assert runtime.budget()==before
    assert successor['budget']['limit_microusd']==min(before['available_microusd'],parent['budget']['available_microusd'])
    runtime.control(successor['execution_id'],'resume',expected_control_revision=successor['control_revision'],idempotency_key='resume-reserve-source')
    with execution_scope(db,kind='policy',execution_id=successor['execution_id']):
        science.configure_research_tree(successor['config'],successor['execution_id'])
        rebound=delivery.begin(db.conn,trigger='budget_reserve',reason='Source-only repair of frozen closeout',
            basis={'reserve_closeout_sha256':digest(prior)},execution_id=successor['execution_id'])
        assert rebound['previous_delivery_sha256']==digest(prior)
        assert rebound['execution_id']==successor['execution_id']
    assert runtime.budget()==before
