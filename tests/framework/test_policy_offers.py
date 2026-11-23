"""V2 offers compiled against real R1/Science observations, not shaped dicts."""
from __future__ import annotations

import copy
import pytest
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.offers import OfferSelection, offers_from_view, compile_selection
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.validator import validate_research
from tests.framework.test_policy_research_loop import comparison_for, decision_for, selection_for
from tests.framework.test_research_versions import research, idea_request, approve


def view(research):
    db, _, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'])
    science.sync_families()
    return snapshot(db.conn, budget_microusd=100_000)


@pytest.mark.parametrize('protocol', ['mainline-task/v1', 'mainline-task/v2'])
@pytest.mark.parametrize('ready', [False, True])
def test_problem_assessment_waits_for_core_gate_in_new_menus(research, protocol, ready):
    from edara.framework.policy.action_contract import binding_errors
    observation = view(research)
    observation.update(task_constraint_protocol=protocol, topic_core={
        'protocol': 'topic-core-first-atom/v2', 'round_id': 'core-round',
        'usable_for_idea': ready, 'blocking_reasons': [] if ready else ['core_exploration_incomplete'],
        'operations': [] if ready else [{'operation': 'core_exploration', 'target_id': 'e1',
                                        'summary': 'Independently assess this core.'}]})
    offers = offers_from_view(observation)
    offer = next(o for o in offers if o.action == 'assess_evidence')
    deferred = protocol == 'mainline-task/v2' and not ready
    assert offer.enabled is not deferred
    assert ('core_exploration_incomplete' in offer.blocking_reasons) is deferred
    assert ('core_exploration_incomplete' in binding_errors(
        'assess_evidence', None, 'assess', None, [], observation)) is deferred
    if deferred:
        with pytest.raises(FrameworkError):
            compile_selection(offer, OfferSelection(offer_id=offer.offer_id,
                reason='This cannot advance the unresolved Core gate.', research_task={}))
    if not ready:
        assert any(o.enabled and o.operation == 'core_exploration' for o in offers)
        assert any(o.enabled and o.action == 'inspect' for o in offers)


def test_constraint_upgrade_changes_snapshot_without_mutating_old_menu(research, monkeypatch):
    from edara.framework.policy import action_contract
    with monkeypatch.context() as old:
        old.setattr(action_contract, 'TASK_CONSTRAINT_PROTOCOL', 'mainline-task/v1')
        original = view(research)
        menu = offers_from_view(original)
    current = view(research)
    assert current['scientific_snapshot_token'] != original['scientific_snapshot_token']
    assert current['task_constraint_protocol'] == 'mainline-task/v3'
    assert offers_from_view(original) == menu


def author_selection(observation, offers):
    topic = observation['research']['topic_contract']['payload']
    problem = next(p for p in observation['problems'] if p.get('family_id') == 'topic')
    choice = decision_for(observation, 'author_artifact', artifact_kind='idea',
        problem_ids=[problem['problem_id']], evidence_refs=[e['evidence_id'] for e in observation['evidence']],
        proposed_change='Form a prospective paired comparison that could falsify the observed contrast.',
        reason='The evidence motivates a bounded comparison, not an established answer.',
        parameters={'motivation': {'claim': 'The declared contrast leaves a testable prospective question.',
            'reason': 'Admitted observations motivate a comparison under stated conditions.',
            'rq_ids': topic['required_rq_ids_by_stage']['idea']}})
    return selection_for([item.model_dump(mode='json') for item in offers], choice)


def test_author_offer_compiles_current_bindings_and_model_scientific_task(research):
    observation = view(research)
    offers = offers_from_view(observation)
    selection = author_selection(observation, offers)
    offer = next(o for o in offers if o.offer_id == selection.offer_id)
    decision = compile_selection(offer, selection)
    assert validate_research(decision, observation, remaining_microusd=100_000) == []
    assert decision.contract_version == observation['research']['topic_contract']['version_id']
    assert decision.observation_id == observation['observation_id']
    assert decision.mandate_version == observation['mandate']['version_id']
    assert decision.reason == selection.reason
    assert decision.proposed_change == selection.research_task['change']
    assert decision.problem_ids and decision.evidence_refs and decision.budget_microusd > 0
    assert decision.parameters['motivation']['rq_ids'] == ['rq-1']


@pytest.mark.parametrize('field,value', [('target_version', 'invented'), ('budget_microusd', 99_999_999),
                                         ('family_id', 'invented'), ('parameters', {'accepted': True})])
def test_selection_rejects_model_written_transaction_fields(field, value):
    with pytest.raises(ValidationError):
        OfferSelection.model_validate({'offer_id': 'offer-fixture', 'reason': 'A bounded scientific rationale.',
            'research_task': {'purpose': 'Read the selected evidence.'}, field: value})


@pytest.mark.parametrize('defect', ['unknown_alias', 'wrong_kind', 'transaction_in_task'])
def test_compiler_rejects_unbound_or_wrong_kind_scientific_references(research, defect):
    observation = view(research)
    offers = offers_from_view(observation)
    selected = author_selection(observation, offers)
    offer = next(o for o in offers if o.offer_id == selected.offer_id)
    task = copy.deepcopy(selected.research_task)
    if defect == 'unknown_alias':
        task['problem_refs'] = ['p-missing']
    elif defect == 'wrong_kind':
        task['problem_refs'] = [next(a for a, item in offer.catalog.items() if item['kind'] == 'evidence')]
    else:
        task['target_version'] = 'invented'
    with pytest.raises((FrameworkError, ValidationError)):
        compile_selection(offer, selected.model_copy(update={'research_task': task}))


def test_unreviewed_idea_has_review_but_cannot_author_an_unqualified_method(research):
    _, service, contract = research
    idea = service.create_version(idea_request(contract))
    observation = view(research)
    offers = offers_from_view(observation)
    review = next(o for o in offers if o.action == 'review_version' and o.target_version == idea['version_id'])
    assert review.enabled
    selected = OfferSelection(offer_id=review.offer_id, reason='Independently assess the prospective draft.',
        research_task={'purpose': 'Check the exact unreviewed Idea against the current stage criteria.'})
    decision = compile_selection(review, selected)
    assert decision.expected_head == idea['version_id'] and decision.budget_microusd > 0
    assert validate_research(decision, observation, remaining_microusd=100_000) == []
    assert not any(o.enabled and o.action == 'author_artifact' and o.artifact_kind == 'method' for o in offers)


def test_partial_review_cannot_be_repolled_but_actual_revision_has_a_new_review_offer(research):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea, overrides={'rq:rq-1': 'partial'})
    calls = db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    assert not any(o.enabled and o.action == 'review_version' and o.target_version == idea['version_id']
                   for o in offers_from_view(view(research)))
    revised = service.create_version(idea_request(contract, head=idea['version_id'], key='resolve-comparison',
        payload={**idea['payload'], 'mechanism': 'Pair observation units before applying the declared comparison.'}))
    assert any(o.enabled and o.action == 'review_version' and o.target_version == revised['version_id']
               for o in offers_from_view(view(research)))
    assert service.eligibility(revised['version_id'])['qualification'] == 'undetermined'
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls


def test_selection_compiles_comparison_without_promoting_a_partial_candidate(research):
    db, service, contract = research
    partial = service.create_version(idea_request(contract, artifact='a-promising', key='partial'))
    eligible = service.create_version(idea_request(contract, artifact='z-modest', key='eligible',
        payload={**partial['payload'], 'mechanism': 'A matched-unit design isolates the declared prospective contrast.'}))
    approve(db, service, partial, overrides={'rq:rq-1': 'partial'})
    approve(db, service, eligible)
    observation = view(research)
    offers = offers_from_view(observation)
    target = next(c for c in observation['candidates'] if c['version_id'] == eligible['version_id'])
    choice = decision_for(observation, 'select_candidate', target=target,
        parameters={'comparison': comparison_for(observation['candidates'])})
    selected = selection_for([o.model_dump(mode='json') for o in offers], choice)
    decision = compile_selection(next(o for o in offers if o.offer_id == selected.offer_id), selected)
    assert decision.target_version == eligible['version_id']
    assert {c['version_id'] for c in decision.parameters['comparison']} == {partial['version_id'], eligible['version_id']}
    assert not any(o.enabled and o.action == 'select_candidate' and o.target_version == partial['version_id'] for o in offers)
    assert service.current_selection() is None


def test_offer_enumeration_is_read_only_and_keeps_explicit_stopping_routes(research):
    db, _, _ = research
    observation = view(research)
    db.conn.execute('PRAGMA query_only=ON')
    changes = db.conn.total_changes
    first = offers_from_view(observation)
    assert offers_from_view(observation) == first and db.conn.total_changes == changes
    assert {'conclude', 'request_user_input'} <= {o.action for o in first}
    assert any(o.action == 'inspect' for o in first)


@pytest.mark.parametrize('remaining', [0, 1])
def test_novelty_search_obeys_the_shared_topic_query_budget(research, remaining):
    from edara.framework.policy.research_scope import portfolio_default
    observation=view(research)
    scope=portfolio_default()
    observation['research_scope']=scope
    observation['core_evidence_budget']={'topic_queries':scope['max_initial_queries']-remaining}
    observation['mandate']['idea_portfolio']={'protocol':'candidate-comparison/v2','oversight_protocol':'research-design/v1'}
    observation['idea_portfolio']={'candidates':[{'lineage_id':'candidate','version_id':'candidate-v1'}],
        'novelty_search_remaining':{'candidate':1}}
    novelty=next(o for o in offers_from_view(observation) if o.operation=='novelty_search')
    assert ('topic_search_query_limit' in novelty.blocking_reasons) == (remaining == 0)
    assert novelty.parameters['query_contract']['max_queries'] == remaining


def _scoped_batch_view(research, atom_ids, *, completed_ids=(), blocked_ids=(), available_microusd=600_000):
    from edara.framework.p1a.db import now
    from edara.framework.policy import research_scope
    from edara.framework.policy.atom_evidence import atom_binding, limits
    db, _, _ = research
    stamp = now()
    with db.transaction() as conn:
        for atom_id in atom_ids:
            if not conn.execute('SELECT 1 FROM evidence WHERE evidence_id=?', (atom_id,)).fetchone():
                conn.execute(
                    'INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (atom_id, 'p', 's', 'atom', f'Claim for {atom_id}.', '{}',
                     f'Quote for {atom_id}.', 'admitted', 'accepted_with_limits', stamp),
                )
    observation = view(research)
    atom_limits = limits()
    observation.update(
        task_constraint_protocol='mainline-task/v3',
        research_scope=research_scope.focused(),
        atom_evidence_targets=[atom_binding(db.conn, atom_id) for atom_id in atom_ids],
        atom_evidence_limits=atom_limits,
        atom_evidence_needs=[],
        core_evidence_budget={
            'stage': {'queries': 0},
            'search_allowed': {atom_id: atom_id not in blocked_ids for atom_id in atom_ids},
            'usage': {
                atom_id: {
                    'queries': atom_limits['max_queries'] if atom_id in blocked_ids else (1 if atom_id in completed_ids else 0),
                    'rounds': 0,
                    'evaluations': 1 if atom_id in completed_ids else 0,
                    'latest_verdict': 'sufficient' if atom_id in completed_ids else None,
                }
                for atom_id in atom_ids
            },
        },
        search_obligations={
            'atoms': {
                'targets': [
                    {'atom_id': atom_id, 'completed': atom_id in completed_ids}
                    for atom_id in atom_ids
                ]
            }
        },
        budget={**observation.get('budget', {}), 'limit_microusd': 1_500_000, 'available_microusd': available_microusd},
    )
    return observation


def test_atom_evidence_batch_prioritizes_single_pending_obligation_under_budget_cap(research):
    observation = _scoped_batch_view(
        research, ('e1', 'e2', 'e3'), completed_ids={'e1', 'e2'}, available_microusd=600_000
    )
    batch = next(o for o in offers_from_view(observation) if o.operation == 'atom_evidence_batch')
    assert batch.enabled
    assert [t['atom_id'] for t in batch.parameters['targets']] == ['e3']
    assert {item['id'] for item in batch.catalog.values()} == {'e3'}
    assert batch.task_schema['properties']['members']['maxItems'] == 1
    member_schema = batch.task_schema['$defs']['AtomEvidenceBatchMember']
    target_ref_enum = member_schema['properties']['target_ref']['enum']
    assert [batch.catalog[ref]['id'] for ref in target_ref_enum] == ['e3']


def test_atom_evidence_batch_prioritizes_multiple_pending_obligations_ahead_of_completed(research):
    observation = _scoped_batch_view(
        research, ('e1', 'e2', 'e3', 'e4'), completed_ids={'e1', 'e2'}, available_microusd=900_000
    )
    batch = next(o for o in offers_from_view(observation) if o.operation == 'atom_evidence_batch')
    assert batch.enabled
    assert [t['atom_id'] for t in batch.parameters['targets']] == ['e3', 'e4']
    assert {item['id'] for item in batch.catalog.values()} == {'e3', 'e4'}
    assert batch.task_schema['properties']['members']['maxItems'] == 2


def test_atom_evidence_batch_keeps_blocked_pending_obligation_excluded(research):
    observation = _scoped_batch_view(
        research, ('e1', 'e2', 'e3'), completed_ids={'e1'}, blocked_ids={'e2'}, available_microusd=600_000
    )
    batch = next(o for o in offers_from_view(observation) if o.operation == 'atom_evidence_batch')
    assert batch.enabled
    offered_ids = [t['atom_id'] for t in batch.parameters['targets']]
    assert offered_ids == ['e3']
    assert 'e2' not in {item['id'] for item in batch.catalog.values()}


def test_idea_first_evidence_gates_atom_batch_until_topic_search_and_candidate_exist(research):
    observation = _scoped_batch_view(research, ('e1', 'e2'), available_microusd=900_000)
    observation['research'] = {**observation.get('research', {}), 'artifacts': []}
    observation['candidates'] = []
    observation['search_obligations'] = {
        'protocol': 'idea-first-evidence/v3',
        'topic_search': {'completed': False, 'status': 'topic_search_required'},
        'atoms': {'targets': [{'atom_id': 'e1', 'completed': False}]},
    }
    offers = offers_from_view(observation)
    search_offer = next(o for o in offers if o.action == 'seek_evidence' and o.operation == 'search')
    batch_offer = next(o for o in offers if o.operation == 'atom_evidence_batch')
    assert search_offer.enabled
    assert 'topic_search_required' in search_offer.summary
    assert not batch_offer.enabled
    assert 'topic_search_required' in batch_offer.blocking_reasons

    observation['search_obligations']['topic_search'] = {'completed': True, 'status': 'searched_with_results'}
    offers_after_search = offers_from_view(observation)
    batch_before_candidate = next(o for o in offers_after_search if o.operation == 'atom_evidence_batch')
    assert not batch_before_candidate.enabled
    assert 'candidate_draft_required' in batch_before_candidate.blocking_reasons

    observation['candidates'] = [{'version_id': 'idea-v1'}]
    offers_after = offers_from_view(observation)
    batch_after = next(o for o in offers_after if o.operation == 'atom_evidence_batch')
    assert batch_after.enabled


def test_idea_first_evidence_gates_atom_batch_for_inactive_tree_once_obligations_clear(research):
    observation = _scoped_batch_view(research, ('e1', 'e2'), available_microusd=900_000)
    candidate_version = {
        'version_id': 'idea-v1',
        'artifact_id': 'research-idea-1',
        'kind': 'idea',
        'dependencies': [],
    }
    observation['research'] = {**observation.get('research', {}), 'artifacts': [candidate_version]}
    observation['candidates'] = [{'version_id': 'idea-v1'}]
    observation['research_tree'] = {
        'enabled': True,
        'protocol': 'priority-dfs/v1',
        'completion_target': 'plan_reviewed',
        'status': 'selecting',
        'active_branch_id': None,
        'active_path_revision': 0,
        'active_version_ids': [],
        'branches': [{
            'branch_id': 'branch-1',
            'artifact_id': 'research-idea-1',
            'kind': 'idea',
            'parent_id': None,
            'state': 'unexplored',
            'current_version_ids': ['idea-v1'],
            'route_version_ids': ['idea-v1'],
            'qualifications': {'idea-v1': {'qualification': 'undetermined'}},
            'parent_qualifications': {},
        }],
    }
    observation['search_obligations'] = {
        'protocol': 'idea-first-evidence/v3',
        'topic_search': {'completed': True, 'status': 'searched_with_results'},
        'atoms': {'targets': [{'atom_id': 'e1', 'completed': False}]},
    }
    offers_pending_atom = offers_from_view(observation)
    batch_pending_atom = next(o for o in offers_pending_atom if o.operation == 'atom_evidence_batch')
    assert batch_pending_atom.enabled
    # Strict pending-dependency scoping: unrelated background atom e2 is excluded while e1 is pending
    assert [t['atom_id'] for t in batch_pending_atom.parameters['targets']] == ['e1']

    observation['search_obligations']['atoms'] = {'targets': [{'atom_id': 'e1', 'completed': True}]}
    offers_needs_focus = offers_from_view(observation)
    batch_needs_focus = next(o for o in offers_needs_focus if o.operation == 'atom_evidence_batch')
    focus_offer = next(
        o for o in offers_needs_focus
        if o.action == 'focus_candidate' and o.operation == 'activate_path'
    )
    assert not batch_needs_focus.enabled
    assert 'activate_research_path_required' in batch_needs_focus.blocking_reasons
    assert 'research_tree_inactive_path' in focus_offer.summary

    # Child branch fork/rewind while active parent is already eligible also gates until focus_candidate
    method_version = {
        'version_id': 'method-v1',
        'artifact_id': 'research-method-1',
        'kind': 'method',
        'dependencies': [{'version_id': 'idea-v1'}],
    }
    observation['research'] = {**observation['research'], 'artifacts': [candidate_version, method_version]}
    observation['research_tree'] = {
        **observation['research_tree'],
        'status': 'active',
        'active_branch_id': 'branch-1',
        'active_path_revision': 1,
        'active_version_ids': ['idea-v1'],
        'branches': [
            {
                **observation['research_tree']['branches'][0],
                'state': 'active',
                'qualifications': {'idea-v1': {'qualification': 'eligible'}},
            },
            {
                'branch_id': 'branch-method-1',
                'artifact_id': 'research-method-1',
                'kind': 'method',
                'parent_id': 'branch-1',
                'state': 'unexplored',
                'current_version_ids': ['method-v1'],
                'route_version_ids': ['method-v1'],
                'qualifications': {'method-v1': {'qualification': 'undetermined'}},
                'parent_qualifications': {'idea-v1': 'eligible'},
            },
        ],
    }
    offers_child_unfocused = offers_from_view(observation)
    batch_child_unfocused = next(o for o in offers_child_unfocused if o.operation == 'atom_evidence_batch')
    assert not batch_child_unfocused.enabled
    assert 'activate_research_path_required' in batch_child_unfocused.blocking_reasons

    # Once active leaf branch is selected (undetermined), follow-up atom_evidence_batch is re-enabled
    observation['research_tree'] = {
        **observation['research_tree'],
        'active_branch_id': 'branch-method-1',
        'active_path_revision': 2,
        'active_version_ids': ['idea-v1', 'method-v1'],
    }
    offers_active = offers_from_view(observation)
    batch_active = next(o for o in offers_active if o.operation == 'atom_evidence_batch')
    assert batch_active.enabled
