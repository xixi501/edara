"""Upstream changes rewind DFS without rewriting science or buying a retry."""
from copy import deepcopy
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy import research_tree as tree
from edara.framework.policy.author_review import pending
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.research.models import VersionRequest
from tests.framework.experiment_fixture import make_version
from tests.framework.test_author_review_routing import saved_author
from tests.framework.test_research_dfs import method
from tests.framework.test_research_plan_tree import authorized, chain, report
from tests.framework.test_research_versions import research, idea_request, approve


def history(db):
    return {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] for table in
            ('calls', 'research_versions', 'research_review_bundles', 'research_review_attempts')}


def revise_idea(db, service, contract, *, reviewed=True, key='changed-idea'):
    old = service.head('preferred')
    revised = service.create_version(idea_request(contract, artifact=old['artifact_id'],
        head=old['version_id'], key=key,
        payload={**old['payload'], 'prediction': 'A different prospective contrast: ' + key}))
    saved_author(db, revised, identity=key)
    if reviewed:
        approve(db, service, revised)
    return revised


def observe(db):
    return snapshot(db.conn, budget_microusd=1_000_000)


def test_repair_reaches_saved_method_and_its_independent_review(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, sibling = chain(db, service, contract, science)
        updated = revise_idea(db, service, contract)
        replacement = method(service, contract, updated, 'replacement-method')
        saved_author(db, replacement, identity='saved-method')
        tree.sync(db.conn)
        before = history(db)
        original = list(db.conn.iterdump())
        stale = tree.view(db.conn)
        assert stale['active_branch_id'] == tree.branch_for(db.conn, plan['version_id'])
        repair = stale['pending_repair']
        assert repair['ancestor_branch_id'] == tree.branch_for(db.conn, updated['version_id'])
        assert len(repair['invalidated_branch_ids']) == 2
        assert pending(db.conn, service) == []
        assert tree.action_errors(stale, {'action': 'conclude', 'parameters': {'status': 'inconclusive'}}) == ['research_tree_repair_required']
        with pytest.raises(FrameworkError) as blocked:
            science.conclude({'status': 'inconclusive', 'reason': 'No usable downstream route is presented',
                'scope': 'The current bounded planning task', 'mandate_version': science.mandate()['mandate_version'],
                'idempotency_key': 'premature-stop'})
        assert blocked.value.code == 'research_tree_repair_required'
        assert list(db.conn.iterdump()) == original  # Observation is never recovery.

        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, replacement['version_id'])
        assert 'pending_repair' not in current
        assert plan['version_id'] not in current['active_version_ids']
        assert [x['version_id'] for x in pending(db.conn, service)] == [replacement['version_id']]
        review = next(x for x in offers_from_view(observe(db)) if x.action == 'review_version'
                      and x.target_version == replacement['version_id'])
        assert review.enabled, review.blocking_reasons
        assert service.eligibility(replacement['version_id'])['qualification'] == 'undetermined'
        assert history(db) == before
        assert next(b for b in current['branches'] if b['artifact_id'] == sibling['artifact_id'])['state'] == 'unexplored'
        assert all(next(b for b in current['branches'] if b['branch_id'] == identity)['state'] == 'invalidated'
                   for identity in repair['invalidated_branch_ids'])
        events = deepcopy(current['events'])
        science.advance_research_tree()
        assert tree.view(db.conn)['events'] == events
        replay = tree.repair_path(db.conn, repair)
        assert replay['scientific_rejection'] is False
        assert tree.view(db.conn)['events'] == events


def test_policy_loop_repairs_path_then_reviews_the_saved_method_without_reauthoring(research):
    from edara.framework.research.fake import fake_reviewers
    from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
    from tests.framework.test_research_plan_tree import PLAN_CONFIG

    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        updated = revise_idea(db, service, contract)
        replacement = method(service, contract, updated, 'saved-current-method')
        saved_author(db, replacement, identity='saved-current-method')
        tree.sync(db.conn)
        versions = [dict(r) for r in db.fetchall('SELECT * FROM research_versions')]
    policy = ObservingPolicy(lambda _: pytest.fail('Path repair and pending Review must not buy another Policy decision'))
    result, _ = run_policy(db, policy, steps=1, policy_config=PLAN_CONFIG, reviewers=fake_reviewers(db))
    steps = [dict(r) for r in db.fetchall('SELECT action,target,status FROM policy_steps WHERE policy_run_id=?', (result['run_id'],))]
    assert steps == [{'action': 'review_version', 'target': replacement['version_id'], 'status': 'done'}]
    assert service.eligibility(replacement['version_id'])['qualification'] == 'eligible'
    assert [dict(r) for r in db.fetchall('SELECT * FROM research_versions')] == versions
    assert policy.observations == []


@pytest.mark.parametrize('alternatives', [0, 2])
def test_repair_keeps_generation_and_multiple_alternatives_reachable(research, alternatives):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        updated = revise_idea(db, service, contract)
        candidates = [method(service, contract, updated, 'alternative-' + str(i)) for i in range(alternatives)]
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, updated['version_id'])
        offers = offers_from_view(observe(db))
        if alternatives:
            for candidate in candidates:
                assert any(o.enabled and o.operation == 'activate_path' and o.target_version == candidate['version_id'] for o in offers)
            tree.activate(db.conn, candidates[1]['version_id'], reason='Choose a distinct prospective alternative',
                priority=[c['version_id'] for c in reversed(candidates)], idempotency_key='choose-alternative')
            assert tree.view(db.conn)['active_branch_id'] == tree.branch_for(db.conn, candidates[1]['version_id'])
        else:
            assert any(o.enabled and o.action == 'author_artifact' and o.artifact_kind == 'method'
                       and o.parent_versions == (updated['version_id'],) for o in offers)
        assert service.eligibility(service.head('method')['version_id'])['qualification'] == 'stale'


def test_stale_unexplored_sibling_does_not_hide_the_only_current_successor(research):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        outdated = method(service, contract, service.head('preferred'), 'outdated-alternative')
        updated = revise_idea(db, service, contract)
        replacement = method(service, contract, updated, 'current-alternative')
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, replacement['version_id'])
        assert service.eligibility(outdated['version_id'])['qualification'] == 'stale'
        assert next(b for b in current['branches'] if b['artifact_id'] == outdated['artifact_id'])['state'] == 'unexplored'


def test_repair_stops_at_unreviewed_ancestor_before_reviewing_its_child(research):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        updated = revise_idea(db, service, contract, reviewed=False)
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, updated['version_id'])
        assert [x['version_id'] for x in pending(db.conn, service)] == [updated['version_id']]
        assert service.eligibility(updated['version_id'])['qualification'] == 'undetermined'
        approve(db, service, updated)
        replacement = method(service, contract, updated, 'new-method')
        saved_author(db, replacement, identity='saved-method')
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, replacement['version_id'])
        assert [x['version_id'] for x in pending(db.conn, service)] == [replacement['version_id']]


def test_proposal_revision_rewinds_only_plan_and_retains_qualified_method(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        old = service.get_version(plan['dependencies'][0]['version_id'])
        updated = service.create_version(VersionRequest(artifact_id=old['artifact_id'], kind='proposal',
            expected_head=old['version_id'], topic_contract_version=contract['version_id'],
            dependency_version_ids=tuple(d['version_id'] for d in old['dependencies']),
            payload={**old['payload'], 'validation': ['Measure the revised independent contrast.']},
            reason='Revise the prospective validation design', idempotency_key='updated-proposal',
            execution_context={'source': 'test', 'actor': 'author'}))
        approve(db, service, updated)
        tree.sync(db.conn)
        repair = tree.view(db.conn)['pending_repair']
        assert repair['invalidated_branch_ids'] == [tree.branch_for(db.conn, plan['version_id'])]
        before = history(db)
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, old['version_id'])
        assert updated['version_id'] in current['active_version_ids']
        assert science.mandate()['plan_proposal_version_id'] == updated['version_id']
        assert history(db) == before
        replacement = make_version(service, contract, 'experiment_plan',
            {**plan['payload'], 'proposal_version_id': updated['version_id'],
             'mandate_version': science.mandate()['mandate_version']}, [updated['version_id']], artifact='new-plan')
        saved_author(db, replacement, identity='saved-plan')
        assert science.advance_research_tree()['active_branch_id'] == tree.branch_for(db.conn, replacement['version_id'])
        assert [x['version_id'] for x in pending(db.conn, service)] == [replacement['version_id']]


def test_active_plan_navigation_does_not_depend_on_proposal_qualification(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        view = observe(db)
        view['mandate'].pop('plan_proposal_version_id', None)
        navigation = [o for o in offers_from_view(view) if o.action == 'focus_candidate'
                      and o.target_version == plan['version_id']]
        assert {o.operation for o in navigation} == {'activate_path', 'backtrack'}
        assert next(o for o in navigation if o.operation == 'backtrack').enabled


@pytest.mark.parametrize('phase', ['unknown', 'dispatching', 'received_raw'])
def test_repair_preserves_original_uncertain_operation_and_path(research, phase):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        revise_idea(db, service, contract)
        tree.sync(db.conn)
        db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,request_json,cost_microusd,held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ('uncertain', 'original', 'fixture', 'fake', 'fixed', phase, 1, '{}', 0, 31, 'now', 'now'))
        db.conn.commit()
        before = list(db.conn.iterdump())
        with pytest.raises(FrameworkError) as error:
            science.advance_research_tree()
        assert error.value.code == 'research_tree_waiting'
        assert list(db.conn.iterdump()) == before


def test_repair_rejects_outdated_proof(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        revise_idea(db, service, contract)
        tree.sync(db.conn)
        repair = tree.view(db.conn)['pending_repair']
        revise_idea(db, service, contract, key='changed-again')
        tree.sync(db.conn)
        before = list(db.conn.iterdump())
        with pytest.raises(FrameworkError) as error:
            tree.repair_path(db.conn, repair)
        assert error.value.code == 'research_tree_repair_stale'
        assert list(db.conn.iterdump()) == before


def test_completed_tree_is_not_reopened_by_dependency_repair(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        approve(db, service, plan)
        tree.complete(db.conn, science.conclude(report(science, plan)))
        before = list(db.conn.iterdump())
        with pytest.raises(FrameworkError) as error:
            tree.repair_path(db.conn, {'protocol': tree.REPAIR_PROTOCOL})
        assert error.value.code == 'research_tree_complete'
        assert science.advance_research_tree()['status'] == 'plan_reviewed'
        assert list(db.conn.iterdump()) == before


def test_ordinary_independent_rejection_remains_scientific_backtracking(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, sibling = chain(db, service, contract, science)
        rejected = approve(db, service, plan, overrides={'alignment': 'misaligned'})
        before = history(db)
        current = tree.view(db.conn)
        assert 'pending_repair' not in current
        event = tree.backtrack(db.conn, reason='The independent review rejects this research route',
            basis={'kind': 'review_rejection', 'reference': rejected['review_bundle_id']}, idempotency_key='reject-plan')
        assert event['branch_id'] == tree.branch_for(db.conn, sibling['version_id'])
        assert history(db) == before


def test_scientific_backtrack_skips_stale_sibling_and_selects_current_alternative(research):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        stale = method(service, contract, service.head('preferred'), 'old-alternative')
        updated = revise_idea(db, service, contract)
        rejected = method(service, contract, updated, 'rejected-alternative')
        viable = method(service, contract, updated, 'viable-alternative')
        rejection = approve(db, service, rejected, overrides={'alignment': 'misaligned'})
        science.advance_research_tree()
        tree.activate(db.conn, rejected['version_id'], reason='Explore the ranked scientific alternative',
            priority=[rejected['version_id'], stale['version_id'], viable['version_id']], idempotency_key='choose-rejected')
        before = history(db)
        event = tree.backtrack(db.conn, reason='Independent review rejects the current method',
            basis={'kind': 'review_rejection', 'reference': rejection['review_bundle_id']}, idempotency_key='scientific-backtrack')
        assert event['branch_id'] == tree.branch_for(db.conn, viable['version_id'])
        assert history(db) == before
