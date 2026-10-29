"""Current UI science facts do not materialize immutable full history."""
from copy import deepcopy
import json

import pytest

from edara.framework.p1a.db import Database
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_policy_science import _science, _decision, _job
from tests.framework.test_research_versions import research, idea_request, approve


def populated(research):
    db, service, contract, science, mandate = _science(research)
    first = service.create_version(idea_request(contract))
    approve(db, service, first, overrides={'alignment':'partial'})
    science.sync_families()
    command = _decision(mandate, first, science)
    science.admit(command, _job(db, 'retained-author'))
    outcome = science.record_outcome('retained-author', command,
        {'status':'done', 'version_id':first['version_id'], 'author_result':'unchanged',
         'retained_large_history': {'text':'immutable history ' * 20000}})
    return db, service, contract, science, first, outcome


def test_current_projection_retains_current_fields_and_full_history_remains_exact(research, monkeypatch):
    db, _, _, science, _, outcome = populated(research)
    full = science.observation()
    before = list(db.conn.iterdump())
    def no_progress(*args, **kwargs):
        pytest.fail('A current-only request must not construct full progress/history')
    monkeypatch.setattr(science, 'progress', no_progress)
    statements = []
    db.conn.set_trace_callback(statements.append)
    current = science.observation(include_history=False)
    db.conn.set_trace_callback(None)
    for key in ('mandate','problems','focus','active_candidate_artifact_ids','requests','responses','conclusions','legacy_unbound'):
        assert current[key] == full[key], key
    assert current['families'] == [{k: family[k] for k in ('family_id','active','version_ids')} for family in full['families']]
    assert current['history_projection'] == 'current-only/v1'
    assert current['strategy_windows'] == current['execution_windows'] == []
    assert len(current['outcomes']) == 1
    assert current['outcomes'][0]['step_id'] == outcome['step_id']
    assert current['outcomes'][0]['result'] == {'author_result':'unchanged','status':'done'}
    assert 'retained_large_history' not in json.dumps(current)
    assert not any('SELECT * FROM policy_science_admissions' in q or 'SELECT * FROM policy_science_outcomes' in q for q in statements)
    assert not any('SELECT data_json FROM policy_science_outcomes' in q for q in statements)
    assert list(db.conn.iterdump()) == before
    monkeypatch.undo()
    assert science.observation() == full
    assert science.progress()['outcomes'][0]['result']['retained_large_history']['text'] == 'immutable history ' * 20000


def test_unreviewed_current_version_retains_prior_review_as_pending_feedback(research):
    db, service, contract, science, first, _ = populated(research)
    next_version = service.create_version(idea_request(contract, head=first['version_id'], key='new-science',
        payload={**first['payload'],'prediction':'A revised observation needs an independent new Review.'}))
    science.sync_families()
    full = science.observation()
    current = science.observation(include_history=False)
    assert current['problems'] == full['problems']
    pending = [p for p in current['problems'] if p.get('feedback') and p.get('applicability')=='awaiting_review']
    assert pending and all(f['source_version']==first['version_id'] and f['target_version']==next_version['version_id']
        for p in pending for f in p['feedback'])
    assert all(not p['blocking_current'] for p in pending)


def test_activation_projection_preserves_candidate_ancestry_facts_without_bodies(research):
    db, _, _, science, first, _ = populated(research)
    original = {'artifact_id':first['artifact_id'],'abandonment_ids':['retained-abandonment']}
    with db.transaction() as conn:
        body = {'candidate_activation':original,'created_at':'2026-10-27T00:00:00+00:00',
                'ignored_body':'unchanged scientific history ' * 10000}
        conn.execute('INSERT INTO policy_science_outcomes VALUES(?,?,?,?)',
            ('activation-fixture','activation-admission',json.dumps(body),'stored-outer-time'))
    expected = [{key: item.get(key) for key in ('candidate_activation','created_at')}
                for item in science._values('policy_science_outcomes')]
    assert science._activation_facts() == expected
    before = science._active_candidates()
    assert before == {first['artifact_id']}


def test_empty_current_projection_is_read_only_for_legacy_database(tmp_path):
    db = Database(tmp_path/'research.db')
    try:
        before = list(db.conn.iterdump())
        current = PolicyScienceService(db.conn).observation(include_history=False)
        assert current['legacy_unbound'] and current['outcomes'] == [] and current['families'] == []
        assert list(db.conn.iterdump()) == before
    finally:
        db.close()


def test_completed_current_review_only_loads_exact_bundles_for_all_criteria(research, monkeypatch):
    from edara.framework.policy import review_feedback
    from edara.framework.research import reviews
    from edara.framework.execution.read_scope import read_scope
    db, service, contract, science, _ = _science(research)
    first = service.create_version(idea_request(contract))
    approve(db, service, first, overrides={'alignment':'partial'})
    science.sync_families()
    revised = service.create_version(idea_request(contract, head=first['version_id'], key='reviewed-revision',
        payload={**first['payload'],'prediction':'A newly specified observable contrast'}))
    approve(db, service, revised)
    science.sync_families()
    family = science.family_for(revised['version_id'])
    for criterion in ('grounding', 'rq:rq-1'):
        science.register_problem(family, {'stage':'idea','criterion':criterion,'required_action':'inspect'})
    # A generic non-review problem has no matching criterion in any bundle.
    science.register_problem(family, {'stage':'idea','criterion':'research_design','required_action':'inspect'})
    expected = science.observation()['problems']
    current = service.snapshot()['artifacts']
    required = service.eligibility(revised['version_id'])['review_bundle_id']
    original, evaluated = reviews.evaluate_bundle, []
    def count(conn, identity):
        evaluated.append(identity)
        return original(conn, identity)
    monkeypatch.setattr(reviews, 'evaluate_bundle', count)
    with read_scope(db.conn):
        findings = review_feedback.current_index(science, current, science._values('policy_science_problems'))
    assert evaluated and set(evaluated)=={required}
    assert science.observation(include_history=False)['problems'] == expected
    evaluated.clear()
    review_feedback.index(science)
    assert len(set(evaluated))==2  # Default Policy still constructs its full index.
    assert findings[(family,'idea','grounding')][0]['source_review']==required


def test_old_criterion_missing_from_current_review_uses_original_history(research):
    db, service, contract, science, _ = _science(research)
    def raw_contract(payload):
        return {'topic':payload['topic'],'rq_ids':[q['rq_id'] for q in payload['questions']],
            'research_questions':[q['question'] for q in payload['questions']],
            'scope_rq_ids':payload['scope_rq_ids'],
            'required_rq_ids_by_stage':deepcopy(payload['required_rq_ids_by_stage'])}
    widened = raw_contract(contract['payload'])
    widened['required_rq_ids_by_stage']['idea'] = ['rq-1','rq-2']
    old_contract = service.register_contract(widened, expected_version=contract['version_id'])
    science.ensure_mandate(old_contract['version_id'])
    draft = idea_request(old_contract)
    first = service.create_version(draft.model_copy(update={'payload':{**draft.payload,'rq_ids':['rq-1','rq-2']}}))
    old = approve(db, service, first, overrides={'rq:rq-2':'partial'})
    science.sync_families()
    narrowed = raw_contract(old_contract['payload']); narrowed['required_rq_ids_by_stage']['idea']=['rq-1']
    current_contract = service.register_contract(narrowed, expected_version=old_contract['version_id'])
    science.ensure_mandate(current_contract['version_id'])
    revised = service.create_version(idea_request(current_contract, head=first['version_id'], key='narrowed-scope',
        payload={**first['payload'],'rq_ids':['rq-1'],'prediction':'A revised contrast in the current scope'}))
    approve(db, service, revised);science.sync_families()
    expected = science.observation()['problems']
    current = science.observation(include_history=False)
    assert current['problems'] == expected
    inherited = next(p for p in current['problems'] if p.get('family_id')==science.family_for(revised['version_id']) and p.get('criterion')=='rq:rq-2')
    assert inherited['applicability']=='awaiting_review'
    assert inherited['feedback'][0]['source_version']==first['version_id']
    assert inherited['feedback'][0]['target_version']==revised['version_id']
    assert inherited['feedback'][0]['source_review']==old['review_bundle_id']


def test_unreviewed_head_falls_back_to_prior_review_without_rewriting_it(research, monkeypatch):
    from edara.framework.research import reviews
    db, service, contract, science, first, _ = populated(research)
    old_bundle = service.eligibility(first['version_id'])['review_bundle_id']
    changed = service.create_version(idea_request(contract, head=first['version_id'], key='unreviewed',
        payload={**first['payload'],'prediction':'A different prospective comparison needs Review'}))
    science.sync_families()
    before = list(db.conn.iterdump())
    full = science.observation()
    original, evaluated = reviews.evaluate_bundle, []
    def count(conn, identity):
        evaluated.append(identity)
        return original(conn, identity)
    monkeypatch.setattr(reviews, 'evaluate_bundle', count)
    current = science.observation(include_history=False)
    assert current['problems']==full['problems'] and old_bundle in evaluated
    pending = [p for p in current['problems'] if p.get('applicability')=='awaiting_review' and p.get('feedback')]
    assert pending and all(f['source_version']==first['version_id'] and f['target_version']==changed['version_id'] for p in pending for f in p['feedback'])
    assert list(db.conn.iterdump())==before
