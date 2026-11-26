"""Human scope answers become new authority without rewriting old science."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.operations import OperationService
from edara.framework.execution.store import digest
from edara.framework.p1a.db import now
from edara.framework.policy import research_rounds as rounds, research_tree
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.models import ExecutionContext
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, pending_zero_cost_operation, CAP
from tests.framework.test_research_versions import idea_request


CANDIDATE_PROTOCOL = 'idea-first-evidence/v3'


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
    config = {**policy_config(receipt), 'evidence_search_policy': CANDIDATE_PROTOCOL,
        'policy_guidance_version': 'goal-context/v1', 'rubric_policy': 'stage-rubrics/v2'}
    if policy_protocol is not None:
        config['policy_protocol'] = policy_protocol
    if completion_target:
        config['research_tree'] = {**config['research_tree'], 'completion_target': completion_target}
    if reserve_delivery:
        config.update(plan_closeout_policy='budget-reserve/v1', final_plan_review_required=True,
                      benchmark_input_guidance_version='public-supplement/v2')
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=config, budget_microusd=CAP) as search_exec:
        for i in range(query_count):
            jid = f'job-scout-{i}'
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,input_bindings_json,execution_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (jid, 'research', 'scout_query', 'scout', 'done',
                 json.dumps({'search_input': {'query': f'reserve allocation condition {i}'}}),
                 json.dumps({'hits': [], 'contract_version': contract['version_id'],
                             'dispositions': [{'outcome': 'no_hits'}] if report_dispositions else []}),
                 json.dumps({'round_id': receipt['round_id'], 'contract_version': contract['version_id']}),
                 search_exec['execution_id'], now()),
            )
        db.conn.commit()
        runtime.finish(search_exec['execution_id'], 'stopped', result={'status': 'stopped'})
    parent = runtime.submit({'kind': 'policy', 'policy_run_id': 'original'}, source='cli',
        idempotency_key='original', budget_microusd=CAP, config=config)
    science = PolicyScienceService(db.conn)
    with execution_scope(db, kind='policy', execution_id=parent['execution_id']):
        science.configure_research_tree(config, parent['execution_id'])
        req = idea_request(contract).model_copy(update={'execution_context':
            ExecutionContext(source='system', actor='fixture-author', execution_id=parent['execution_id'])})
        db.event('policy', 'research_motivation_proposed', 'g', {'execution_id': parent['execution_id'],
            'job_id': parent['execution_id'], 'round_id': receipt['round_id'],
            'material_sha256': service._material('gap', 'g')['content_hash']})
        idea = service.create_version(req)
        if activate_idea:
            research_tree.sync(db.conn)
            research_tree.activate(db.conn, idea['version_id'], reason='Revise this original active route',
                idempotency_key='activate-original-idea')
        if reserve_delivery:
            runtime.finish(parent['execution_id'], 'failed', error=FrameworkError('fixture_source_failure', 'Original frozen source failed'))
            return db, service, contract, science, runtime.get_execution(parent['execution_id']), None, idea
        question = science.request_user_input({'status': 'needs_user_decision', 'question': 'Narrow the prospective design?',
            'reason': 'Original questions cannot all be addressed by the available design.',
            'expected_mandate_version': science.mandate()['mandate_version'], 'idempotency_key': 'question',
            **({'job_id': parent['execution_id']} if delivery_answer else {})})
        runtime.finish(parent['execution_id'], 'waiting', result={'status': 'needs_user_decision'})
    answer = science.respond(question['request_id'], expected_mandate_version=science.mandate()['mandate_version'],
        idempotency_key='answer', answer={'decision': 'Narrow scope and independently review the revised design.',
            **({'scope_change_authorization': {'changed_questions': True}} if changed_questions else {}),
            **({'resolution': 'deliver_current'} if delivery_answer else {})})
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
    assert _stopped_obsolete_design(db.conn, 'old-review') is False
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
    runtime = RuntimeService(db.conn)
    legacy_cfg = {**parent['config'], 'policy_guidance_version': 'goal-context/v2',
                  'scientific_predecessor_execution_id': parent['execution_id'],
                  'research_route_continuation': {'scientific_revision': 'goal-context/v2'}}
    with pytest.raises(FrameworkError) as retired:
        runtime.submit({'kind': 'policy', 'policy_run_id': 'science-successor-legacy'}, source='cli', actor='user',
            idempotency_key='science-successor-legacy', budget_microusd=min(budget['available_microusd'], parent['budget']['available_microusd']), config=legacy_cfg)
    assert retired.value.code == 'legacy_continuation_retired'
    cfg = {**parent['config'], 'policy_guidance_version': 'goal-context/v2'}
    successor = runtime.submit({'kind': 'policy', 'policy_run_id': 'science-successor'}, source='cli', actor='user',
        idempotency_key='science-successor', budget_microusd=min(budget['available_microusd'], parent['budget']['available_microusd']), config=cfg)
    assert successor['status'] == 'queued'
    assert 'engineering_predecessor_execution_id' not in successor['config']
    assert successor['config']['policy_guidance_version'] == 'goal-context/v2'
    assert runtime.budget() == budget and protected(db) == before
    assert runtime.submit({'kind': 'policy', 'policy_run_id': 'science-successor'}, source='cli', actor='user',
        idempotency_key='science-successor', budget_microusd=successor['budget']['limit_microusd'], config=cfg) == successor
    assert runtime.get_execution(parent['execution_id'])['status'] == 'stopped'
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert science.mandate()['topic_contract_version'] == new['version_id']


def test_amendment_cannot_bypass_owner_or_unresolved_operation(research, fault_list=('no_local_command', 'unknown', 'live_owner')):
    for idx, fault in enumerate(fault_list):
        if idx:
            break
    db, service, old, science, parent, answer, idea = fixture(research)
    before = protected(db)
    with pytest.raises(FrameworkError):
        service.register_contract(amended_input(old), expected_version=old['version_id'])
    assert service.current_contract() == old and protected(db) == before


@pytest.mark.parametrize('fault', ['no_local_command', 'unknown', 'live_owner'])
def test_amendment_cannot_bypass_owner_or_unresolved_operation_cases(research, fault):
    db, service, old, science, parent, answer, idea = fixture(research)
    if fault == 'unknown':
        pending_zero_cost_operation(db, kind='transport', round_id=rounds.active_id(db.conn))
    if fault == 'live_owner':
        RuntimeService(db.conn).submit({'kind': 'policy'}, source='cli', idempotency_key='queued-owner',
            budget_microusd=CAP, config=parent['config'])
    before = protected(db)
    with pytest.raises(FrameworkError):
        if fault == 'no_local_command':
            service.register_contract(amended_input(old), expected_version=old['version_id'])
        else:
            amend(db, service, old)
    assert service.current_contract() == old and protected(db) == before


def test_reserve_closeout_failure_cannot_clear_closing_target(research):
    db, service, contract, science, parent, _, idea = fixture(research, activate_idea=True,
        completion_target='plan_delivered', reserve_delivery=True)
    runtime = RuntimeService(db.conn)
    parent = runtime.get_execution(parent['execution_id'])
    assert parent['status'] == 'failed'
    assert research_tree.closing(db.conn) is None or research_tree.closing(db.conn)['status'] != 'delivered'
