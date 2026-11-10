"""A stale downstream Plan cannot hide current authorized upstream findings."""
from copy import deepcopy
import json

import pytest

from edara.framework.policy.current_state import enrich
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.reopening import candidates
from edara.framework.policy.selection_packet import selection_packet, verify_saved_selection
from edara.framework.research.models import VersionRequest, ExecutionContext
from tests.framework.test_current_preparation_state import view
from tests.framework.test_research_plan_tree import authorized, chain
from tests.framework.test_research_versions import research, approve


def stale_route():
    original = view()
    original['mandate'].update(authorization_scope='research_plan',
        allowed_artifact_kinds=['idea', 'method', 'proposal', 'experiment_plan'])
    original['mandate'].pop('preparation_plan_version_id')
    original['research_tree'] = {'enabled': True, 'authorization_scope': 'research_plan'}
    original['research']['artifacts'][0]['eligibility'].update(qualification='stale',
        blocking_reasons=[{'code': 'version_superseded', 'target': 'proposal-v1'}])
    original['focus'] = {'version_id': 'proposal-v2', 'revision': 10, 'reason': 'Revise the upstream design.'}
    original['problems'].append({'problem_id': 'current-upstream', 'family_id': 'family',
        'stage': 'proposal', 'criterion': 'fidelity', 'applicability': 'current_blocker',
        'blocking_current': True, 'required_action': 'resolve', 'status': 'unresolved',
        'feedback': [{'source_version': 'proposal-v2', 'target_version': 'proposal-v2',
            'source_review': 'new-independent-review', 'votes': [{'verdict': 'partial',
                'reason': 'The new design differs from the bound upstream method.',
                'required_changes': ['Revise the bound upstream design.']}]}]})
    return original


@pytest.mark.parametrize('scope', ['research_plan', 'research_preparation'])
def test_fresh_broad_route_retains_upstream_findings_focus_and_financial_state(scope):
    original = stale_route(); before = deepcopy(original)
    original['mandate']['authorization_scope'] = scope
    original['research_tree']['authorization_scope'] = scope
    before = deepcopy(original)
    current = enrich(None, original)
    packet = selection_packet([], current)['observation']
    assert 'current_task' not in current and 'current_task' not in packet
    assert packet['focus'] == original['focus']
    finding = next(p for p in packet['problems'] if p['problem_id'] == 'current-upstream')
    assert finding == original['problems'][-1]
    assert current['budget'] == original['budget'] and current['runtime'] == original['runtime']
    assert current['technical_pending'] == original['technical_pending']
    assert original == before


@pytest.mark.parametrize('boundary', ['no_tree', 'narrow_mandate', 'current_plan', 'different_authority'])
def test_plan_projection_keeps_its_existing_valid_and_narrow_scope(boundary):
    original = stale_route()
    if boundary == 'no_tree': original.pop('research_tree')
    elif boundary == 'narrow_mandate': original['mandate']['allowed_artifact_kinds'] = ['experiment_plan']
    elif boundary == 'current_plan': original['research']['artifacts'][0]['eligibility']['qualification'] = 'eligible'
    elif boundary == 'different_authority': original['research_tree']['authorization_scope'] = 'preparation'
    assert enrich(None, original)['current_task']['plan_version_id'] == 'plan-v2'


def test_old_frozen_plan_projection_remains_exactly_verifiable():
    original = stale_route()
    historical = deepcopy(original); historical.pop('research_tree')
    frozen = enrich(None, historical)
    frozen['research_tree'] = original['research_tree']
    delivered = selection_packet([], frozen)
    assert not any(p['problem_id'] == 'current-upstream' for p in delivered['observation']['problems'])
    assert verify_saved_selection({'user': json.dumps(delivered)}, [], frozen) == []
    assert 'current_task' not in enrich(None, original)


def test_real_revised_proposal_findings_reach_policy_and_reference_catalog(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        approve(db, service, plan, overrides={'experimental_design': 'partial'})
        proposal = service.get_version(plan['payload']['proposal_version_id'])
        revised = service.create_version(VersionRequest(artifact_id=proposal['artifact_id'], kind='proposal',
            expected_head=proposal['version_id'], topic_contract_version=contract['version_id'],
            dependency_version_ids=tuple(d['version_id'] for d in proposal['dependencies']),
            payload={**proposal['payload'], 'validation': ['A new explicit scoring scope.']},
            idempotency_key='current-feedback-upstream-revision', reason='Resolve the independent design finding.',
            execution_context=ExecutionContext(source='test', actor='author')))
        approve(db, service, revised, overrides={'fidelity': 'partial', 'rq:rq-1': 'partial'})
        science.sync_families()
        science.advance_research_tree()
        current = snapshot(db.conn)
        assert service.eligibility(plan['version_id'])['qualification'] == 'stale'
        assert 'current_task' not in current
        offers = offers_from_view(current)
        packet = selection_packet(offers, current)
        expected = [p for p in current['problems'] if p.get('stage') == 'proposal' and p.get('blocking_current')]
        assert {p['criterion'] for p in expected} >= {'fidelity', 'rq:rq-1'}
        assert all(p in packet['observation']['problems'] for p in expected)
        aliases = {key for key, item in offers[0].catalog.items() if item.get('id') in {p['problem_id'] for p in expected}}
        assert aliases and aliases <= packet['references'].keys()
        assert service.eligibility(revised['version_id'])['qualification'] == 'ineligible'
        method = service.get_version(proposal['dependencies'][0]['version_id'])
        idea = service.get_version(method['dependencies'][0]['version_id'])
        original_idea = deepcopy(service.eligibility(idea['version_id']))
        negative = service.eligibility(revised['version_id'])
        assert not any(c['trigger_ref'] == negative['review_bundle_id'] and c['trigger_kind'] == 'review_finding'
                       for c in candidates(db.conn, method['version_id']))
        changed = service.create_version(VersionRequest(artifact_id=method['artifact_id'], kind='method',
            expected_head=method['version_id'], topic_contract_version=contract['version_id'],
            dependency_version_ids=tuple(d['version_id'] for d in method['dependencies']),
            payload={**method['payload'], 'steps': [*method['payload']['steps'], 'Define the amended task population.']},
            idempotency_key='current-feedback-method-revision', reason='Amend the earliest affected definition.',
            execution_context=ExecutionContext(source='test', actor='author')))
        assert service.eligibility(changed['version_id'])['qualification'] != 'eligible'
        assert service.eligibility(revised['version_id'])['qualification'] == 'stale'
        assert service.eligibility(plan['version_id'])['qualification'] == 'stale'
        assert service.eligibility(idea['version_id']) == original_idea
        approve(db, service, changed)
        assert service.eligibility(changed['version_id'])['qualification'] == 'eligible'
        assert service.eligibility(revised['version_id'])['qualification'] == 'stale'
        assert service.eligibility(plan['version_id'])['qualification'] == 'stale'
