"""Scope clarification retains real query work, never scientific acceptance."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds, research_scope
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.search_obligations import topic_state
from tests.framework.test_round_contract_amendment import fixture, amend, amended_input, protected
from tests.framework.test_research_rounds import research


def test_amendment_reuses_real_search_without_resetting_queries_or_accepting_old_science(research):
    db, service, old, science, parent, answer, idea = fixture(research, query_count=6)
    original = completion(db.conn, science.mandate())
    assert original['search_completed']
    new = amend(db, service, old)
    before, budget = protected(db), RuntimeService(db.conn).budget()
    used = research_scope.topic_query_usage(db.conn, research_rounds.active_id(db.conn))
    assert research_scope.topic_query_contract(research_scope.current(db.conn), used)['max_queries'] == 0
    value = completion(db.conn, science.mandate())
    assert value['search_completed'] and topic_state(db.conn)['completed']
    assert {s['job_id'] for s in value['searches']} == {s['job_id'] for s in original['searches']}
    assert {s['contract_version'] for s in value['searches']} == {old['version_id']}
    assert value['contract_amendment_reuse'][0]['current_contract_version'] == new['version_id']
    assert research_scope.topic_query_usage(db.conn, research_rounds.active_id(db.conn)) == used
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert protected(db) == before and RuntimeService(db.conn).budget() == budget


@pytest.mark.parametrize('change', ['topic', 'question', 'expanded_scope'])
def test_amendment_does_not_reuse_changed_topic_or_question(research, change):
    db, service, old, science, parent, answer, idea = fixture(research)
    if change == 'expanded_scope':
        old = amend(db, service, old)
    payload = amended_input(old)
    if change == 'topic':
        payload['topic'] += ' for a different intervention'
    elif change == 'question':
        payload['research_questions'][0] += ' with a new endpoint'
        payload['questions'][0]['question'] = payload['research_questions'][0]
    else:
        payload['scope_rq_ids'] = [q['rq_id'] for q in payload['questions']]
    with execution_scope(db, kind='research_contract', source='cli',
            config={'mode':'local','round_id':research_rounds.active_id(db.conn)},
            budget_microusd=0, idempotency_key='changed-scope'):
        new = service.register_contract(payload, expected_version=old['version_id'])
        science.ensure_mandate(new['version_id'])
    assert not completion(db.conn, science.mandate())['search_completed']


@pytest.mark.parametrize('fault', ['missing_event', 'wrong_round', 'wrong_authority', 'missing_contract', 'query_result'])
def test_amendment_requires_original_receipts_and_local_authority(research, fault, monkeypatch):
    db, service, old, science, parent, answer, idea = fixture(research)
    amend(db, service, old)
    event = db.fetchone("SELECT rowid AS event_rowid,payload FROM events WHERE kind='research_contract_selected' ORDER BY rowid DESC LIMIT 1")
    payload = json.loads(event['payload'])
    if fault == 'missing_event':
        db.execute('DELETE FROM events WHERE rowid=?', (event['event_rowid'],))
    elif fault == 'wrong_round':
        payload['round_id'] = 'foreign-round'
        db.execute('UPDATE events SET payload=? WHERE rowid=?', (json.dumps(payload), event['event_rowid']))
    elif fault == 'wrong_authority':
        payload['execution_id'] = parent['execution_id']
        db.execute('UPDATE events SET payload=? WHERE rowid=?', (json.dumps(payload), event['event_rowid']))
    elif fault == 'missing_contract':
        original = type(service)._contract
        def missing(instance, identity):
            if identity == old['version_id']:
                raise FrameworkError('contract_not_found', 'Unavailable historical contract fixture')
            return original(instance, identity)
        monkeypatch.setattr(type(service), '_contract', missing)
    else:
        db.execute("UPDATE jobs SET result='{}' WHERE kind='scout_query'")
    assert not completion(db.conn, science.mandate())['search_completed']


@pytest.mark.parametrize('fault',[None,'no_explicit_scope_authority','missing_response','changed_topic'])
def test_changed_questions_require_explicit_discovery_carryover_and_fresh_dispositions(research,fault):
    db,service,old,science,parent,answer,idea=fixture(research,query_count=6,
        changed_questions=fault!='no_explicit_scope_authority',report_dispositions=True)
    original=completion(db.conn,science.mandate())
    assert original['accepted_dispositions']
    payload=amended_input(old)
    payload['questions'].append({'rq_id':'rq-new','question':'Does the authorized replacement design support a different prospective prediction?'})
    payload['research_questions']=[q['question'] for q in payload['questions']]
    payload['rq_ids']=[q['rq_id'] for q in payload['questions']]
    payload['scope_rq_ids']=['rq-new']
    payload['required_rq_ids_by_stage']={s:['rq-new'] for s in ('idea','method','proposal')}
    if fault=='changed_topic':payload['topic']+=' with different source materials'
    config={'mode':'local','round_id':research_rounds.active_id(db.conn),
        'topic_discovery_carryover':{'protocol':'amended-topic-discovery/v1',
            'response_id':'missing' if fault=='missing_response' else answer['response_id']}}
    with execution_scope(db,kind='research_contract',source='cli',config=config,budget_microusd=0,idempotency_key='authorized-question-change'):
        new=service.register_contract(payload,expected_version=old['version_id']);science.ensure_mandate(new['version_id'])
    before=protected(db);budget=RuntimeService(db.conn).budget()
    value=completion(db.conn,science.mandate())
    assert value['search_completed'] is (fault is None)
    if fault is None:
        assert {x['job_id'] for x in value['searches']}=={x['job_id'] for x in original['searches']}
        assert value['contract_amendment_reuse'][0]['requires_current_scope_dispositions']
        assert value['accepted_dispositions']==[] and not value['completed']
        assert 'search_disposition_required' in value['blocking_reasons']
        assert research_scope.topic_query_usage(db.conn,research_rounds.active_id(db.conn))==6
        assert not service.eligibility(idea['version_id'])['review_completed']
    assert protected(db)==before and RuntimeService(db.conn).budget()==budget
