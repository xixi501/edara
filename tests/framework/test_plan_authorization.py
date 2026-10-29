"""Formal Plan-only authorization is local, bounded and separate from old runs."""
import json
import sqlite3
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science_models import EXPERIMENT_ACTIONS
from edara.framework.research.policy import PLAN_POLICY, active_policy
from edara.framework.research.service import ResearchService
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_plan_review_policy import proposal_chain
from tests.framework.test_research_versions import research, approve, promotion
from tests.framework.test_policy_run_requirements import searched, NoHits, choose
from tests.framework.test_policy_offer_integration import prepare, SearchDispositionPolicy
from tests.framework.test_policy_research_loop import run_policy
from tests.framework.test_experiment_api import _state


def current_science(research):
    db, service, contract = research
    proposal = proposal_chain(research)
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract['version_id'])
    return db, service, science, mandate, proposal


def authorization(science, mandate, proposal, job_id, key='authorize-plan'):
    return science.authorize_experiments(scope='plan', expected_mandate_version=mandate['version_id'],
        expected_proposal_version=proposal['version_id'], idempotency_key=key,
        reason='Authorize only drafting and independent review of the exact prospective Plan.', job_id=job_id)


def test_preview_is_readonly_and_cannot_initialize_an_empty_database():
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    try:
        with pytest.raises(FrameworkError):
            PolicyScienceService(conn).plan_authorization_preview(expected_mandate_version='missing',
                                                                  expected_proposal_version='missing')
        assert conn.total_changes == 0
        assert conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0] == 0
    finally:
        conn.close()


def test_formal_plan_authorization_preserves_completed_run_and_grants(research):
    db, service, science, mandate, proposal = current_science(research)
    with execution_scope(db, kind='policy', source='system', config={'mode': 'fake'}, budget_microusd=1000) as prior:
        prior_id = prior['execution_id']
    runtime = RuntimeService(db.conn)
    assert runtime.get_execution(prior_id)['status'] == 'completed'
    old_job = tuple(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (prior_id,)))
    old_state = tuple(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?', (prior_id,)))
    originals = list(db.conn.execute('SELECT request_json,response_json,cost_microusd FROM calls'))
    proposal_binding = service.review_binding(proposal['version_id'])
    budget = runtime.budget()
    grants = [tuple(r) for r in db.conn.execute('SELECT * FROM execution_grants')]
    before = _state(db.path)
    db.conn.execute('PRAGMA query_only=ON')
    preview = science.plan_authorization_preview(expected_mandate_version=mandate['version_id'],
                                                  expected_proposal_version=proposal['version_id'])
    assert preview['applicable'] and preview['scope'] == 'plan'
    assert preview['new_execution_required'] and not preview['execution_authorized']
    assert preview['model_calls_required_for_authorization'] == 0 and not preview['budget_granted']
    assert _state(db.path) == before
    db.conn.execute('PRAGMA query_only=OFF')
    with execution_scope(db, kind='experiment_authorize', source='human', actor='fixture-user',
                         config={'mode': 'local'}, budget_microusd=0) as command:
        result = authorization(science, mandate, proposal, command['execution_id'])
        assert authorization(science, mandate, proposal, command['execution_id']) == result
        with pytest.raises(FrameworkError) as wrong:
            authorization(science, mandate, {'version_id': 'foreign-proposal'}, command['execution_id'])
        assert wrong.value.code == 'idempotency_conflict'
    current = science.mandate()
    assert current['target_stage'] == 'experiment_plan'
    assert current['allowed_artifact_kinds'] == ['experiment_plan']
    assert set(current['allowed_actions']) == {'inspect', 'author_artifact', 'review_version', 'conclude', 'request_user_input'}
    assert not set(EXPERIMENT_ACTIONS) & set(current['allowed_actions'])
    assert current['plan_proposal_version_id'] == proposal['version_id']
    assert active_policy(db.conn) == PLAN_POLICY
    assert not result['budget_granted'] and not result['execution_authorized']
    assert runtime.budget() == budget
    assert [tuple(r) for r in db.conn.execute('SELECT * FROM execution_grants')] == grants
    assert tuple(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (prior_id,))) == old_job
    assert tuple(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?', (prior_id,))) == old_state
    assert service.review_binding(proposal['version_id']) == proposal_binding
    assert list(db.conn.execute('SELECT request_json,response_json,cost_microusd FROM calls')) == originals
    assert not db.fetchone("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'experiment_%'")


def test_nonhuman_and_stale_proposal_cannot_extend_scope(research):
    db, service, science, mandate, proposal = current_science(research)
    with execution_scope(db, kind='experiment_authorize', source='cli', config={'mode': 'local'}) as command:
        with pytest.raises(FrameworkError) as denied:
            authorization(science, mandate, proposal, command['execution_id'])
        assert denied.value.code == 'human_authorization_required'
    service.create_version({'artifact_id': proposal['artifact_id'], 'kind': 'proposal',
        'expected_head': proposal['version_id'], 'topic_contract_version': proposal['topic_contract_version'],
        'dependency_version_ids': [d['version_id'] for d in proposal['dependencies']],
        'idempotency_key': 'edited-proposal', 'reason': 'An actual current-head edit',
        'execution_context': {'source': 'test', 'actor': 'editor'},
        'payload': {**proposal['payload'], 'title': 'A changed exact Proposal'}})
    with pytest.raises(FrameworkError) as stale:
        science.plan_authorization_preview(expected_mandate_version=mandate['version_id'],
                                            expected_proposal_version=proposal['version_id'])
    assert stale.value.code == 'proposal_not_ready'
    assert science.mandate()['version_id'] == mandate['version_id']


def test_http_plan_preview_uses_the_same_readonly_service(research, tmp_path):
    db, _, science, mandate, proposal = current_science(research)
    app = create_app([db.path.parent], data_root=tmp_path / 'profiles')
    run_id = Workspace(db.path.parent).run_id
    with TestClient(app) as client:
        before = _state(db.path)
        response = client.post(f'/api/runs/{run_id}/experiment-authorizations/preview', json={
            'expected_mandate_version': mandate['version_id'], 'expected_proposal_version': proposal['version_id']})
        assert response.status_code == 200, response.text
        assert response.json()['applicable'] and response.json()['scope'] == 'plan'
        assert response.json()['preview_id'] == science.plan_authorization_preview(
            expected_mandate_version=mandate['version_id'], expected_proposal_version=proposal['version_id'])['preview_id']
        assert _state(db.path) == before
        assert not app.state.experiment_workers.threads


def add_qualified_design(db, service):
    """Fixed source-bound design for a searched workspace with its existing contract."""
    contract = service.current_contract()
    rqs = contract['payload']['scope_rq_ids']
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES('p-auth','Fixture','fixture','hash-auth','fixture','fake','parsed','now')")
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES('s-auth','p-auth',1,'Result','A bounded source observation.','section-auth','now')")
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES('e-auth','p-auth','s-auth','atom','A bounded source observation.','{}','A bounded source observation.','admitted','accepted_with_limits','now')")
        conn.execute("INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) VALUES('g-auth','missing_bridge','An untested contrast','[\"e-auth\"]','[]','[]','Compare conditions',?,'now')", (json.dumps(rqs),))
    def create(kind, payload, parents=()):
        return service.create_version({'artifact_id': kind+'-auth', 'kind': kind, 'payload': payload,
            'expected_head': None, 'topic_contract_version': contract['version_id'],
            'dependency_version_ids': list(parents), 'idempotency_key': kind+'-auth', 'reason': 'Fixed scoped design',
            'execution_context': {'source': 'test', 'actor': 'author'}})
    idea = create('idea', {'title': 'Bounded comparison', 'gap_id': 'g-auth', 'operator': 'measurement',
        'mechanism': 'Compare matched conditions', 'prediction': 'The comparison changes observations',
        'falsifier': 'No observed contrast', 'evidence_ids': ['e-auth'], 'mechanism_ids': [], 'rq_ids': rqs})
    approve(db, service, idea); service.promote(promotion(service, idea))
    method = create('method', {'title': 'Bounded method', 'steps': ['Compare conditions'],
        'validation': ['Measure the specified contrast'], 'required_evidence': ['e-auth']}, [idea['version_id']])
    approve(db, service, method)
    proposal = create('proposal', {'title': 'Prospective comparison', 'problem': 'An untested contrast',
        'gap': 'The comparison is unresolved', 'idea': 'Compare matched conditions',
        'method': method['payload']['steps'], 'validation': method['payload']['validation'],
        'rq_coverage': {rq:'direct' for rq in rqs},
        'claims': [{'section': 'problem', 'text': 'A bounded observation motivates this comparison', 'evidence_ids': ['e-auth']}]}, [method['version_id']])
    approve(db, service, proposal)
    return proposal


def test_formal_plan_authorization_revalidates_completed_original_searches(tmp_path):
    db, service, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        result, _ = run_policy(db, SearchDispositionPolicy(choose), steps=2, scout_search=NoHits())
        assert result['validation_complete']
        science = PolicyScienceService(db.conn)
        mandate = science.mandate()
        before = completion(db.conn, mandate, mode='fake')
        assert before['completed']
        proposal = add_qualified_design(db, service)
        query_rows = [tuple(r) for r in db.conn.execute("SELECT * FROM jobs WHERE kind='scout_query'")]
        with execution_scope(db, kind='experiment_authorize', source='human', actor='fixture-user',
                             config={'mode':'local'}, budget_microusd=0) as command:
            authorization(science, mandate, proposal, command['execution_id'])
        after = completion(db.conn, science.mandate(), mode='fake')
        assert after['completed'] and after['search_completed']
        assert after['searches'] == before['searches']
        assert after['accepted_dispositions'] == before['accepted_dispositions']
        assert after['requirement_origin']['mandate_version'] == mandate['version_id']
        assert [tuple(r) for r in db.conn.execute("SELECT * FROM jobs WHERE kind='scout_query'")] == query_rows
    finally:
        db.close()


@pytest.mark.parametrize('tamper', ['no_disposition', 'foreign_parent', 'forged_source'])
def test_reuse_metadata_never_invents_dispositions_or_source_authority(searched, tamper):
    db, mandate = searched
    science = PolicyScienceService(db.conn)
    assert completion(db.conn, mandate, mode='fake')['search_completed']
    if tamper == 'no_disposition':
        proposal = add_qualified_design(db, ResearchService(db.conn))
        preview = science.plan_authorization_preview(expected_mandate_version=mandate['version_id'],
                                                      expected_proposal_version=proposal['version_id'])
        assert not preview['applicable'] and 'prior_search_requirement_incomplete' in preview['blocking_reasons']
        with execution_scope(db, kind='experiment_authorize', source='human', actor='fixture-user',
                             config={'mode':'local'}, budget_microusd=0) as command:
            with pytest.raises(FrameworkError) as blocked:
                authorization(science, mandate, proposal, command['execution_id'])
            assert blocked.value.code == 'plan_authorization_blocked'
        assert science.mandate()['version_id'] == mandate['version_id']
        assert not completion(db.conn, mandate, mode='fake')['completed']
        return
    body = {k: deepcopy(v) for k,v in mandate.items() if k not in {'version_id','mandate_version','created_at','previous_version'}}
    body.update(target_stage='experiment_plan', plan_proposal_version_id='proposal-fixture',
        authorization={'source': 'system' if tamper=='forged_source' else 'human', 'scope':'plan',
            'search_requirement_reuse': {'mandate_version': 'foreign' if tamper=='foreign_parent' else mandate['version_id'],
                'topic_contract_version': mandate['topic_contract_version'], 'proposal_version_id':'proposal-fixture'}})
    with db.transaction():
        current = science._save_mandate(body, mandate['version_id'])
    observed = completion(db.conn, current, mode='fake')
    assert not observed['completed'] and observed['accepted_dispositions'] == []
    assert observed['blocking_reasons'] == ['search_requirement_reuse_invalid']


def test_human_label_without_formal_authorization_receipt_cannot_reuse_completed_searches(tmp_path):
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        result, _ = run_policy(db, SearchDispositionPolicy(choose), steps=2, scout_search=NoHits())
        assert result['validation_complete']
        science = PolicyScienceService(db.conn)
        mandate = science.mandate()
        assert completion(db.conn, mandate, mode='fake')['completed']
        body = {k: deepcopy(v) for k,v in mandate.items()
                if k not in {'version_id','mandate_version','created_at','previous_version'}}
        body.update(target_stage='experiment_plan', plan_proposal_version_id='invented-proposal',
            authorization={'source':'human', 'scope':'plan', 'job_id':'invented-authorization-job',
                'execution_id':'invented-authorization-execution',
                'search_requirement_reuse': {'mandate_version':mandate['version_id'],
                    'topic_contract_version':mandate['topic_contract_version'], 'proposal_version_id':'invented-proposal'}})
        with db.transaction():
            forged = science._save_mandate(body, mandate['version_id'])
        observed = completion(db.conn, forged, mode='fake')
        assert not observed['completed']
        assert observed['blocking_reasons'] == ['search_requirement_reuse_invalid']
    finally:
        db.close()
