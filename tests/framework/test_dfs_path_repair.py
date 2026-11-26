"""Upstream changes rewind DFS without rewriting science or buying a retry."""
from contextlib import contextmanager
from copy import deepcopy
import json
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.policy import research_tree as tree
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import VersionRequest
from edara.framework.research.policy import LIGHT_POLICY
from tests.framework.experiment_fixture import make_version
from tests.framework.test_research_dfs import idea, method
from tests.framework.test_research_versions import research, idea_request, approve

PLAN_CONFIG = {
    'mode': 'fake',
    'policy_protocol': 'research/offers-v2',
    'authorization_scope': 'research_plan',
    'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'},
}


def saved_author(db, version, identity="authored", *, run="test-run", result=None):
    ensure_schema(db)
    db.execute(
        "INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,result_json,created_at) "
        "VALUES(?,?,1,?,'snapshot','author_artifact','{}','done',?,'now')",
        (identity, run, identity, json.dumps(result or {"version_id": version["version_id"]})),
    )
    db.conn.commit()


def _plan_author_output(packet, payload):
    if packet.get('author_contract_version') not in {'experiment-plan-design/v3', 'experiment-plan-design/v4'}:
        return payload
    value = deepcopy(payload)
    value['resource_requirements'] = {'model_api': [], 'compute': [], 'access': []}
    value.pop('design_contract', None)
    if packet.get('base_version_id'):
        from edara.framework.policy.plan_revision import LOCKED_FIELDS
        return {
            'base_version_id': packet['base_version_id'],
            'replacements': {k: v for k, v in value.items() if k not in LOCKED_FIELDS and v != packet['target'].get(k)},
            'reason': 'Resolve the exact independently reviewed design findings.',
        }
    return value


class PlanAuthor(FakeStageClient):
    def response(self, packet):
        proposal = next(p for p in packet["upstream"] if p["kind"] == "proposal")
        payload = {
            "proposal_version_id": proposal["version_id"],
            "mandate_version": packet["mandate_version"],
            "rq_ids": packet["experimental_materials"]["target_rq_ids"],
            "purpose": "feasibility",
            "objective": "Measure the delegated prospective contrast using declared observation units.",
            "hypothesis": "The declared comparison changes the observed outcome.",
            "alternative_explanations": ["An allocation imbalance explains the contrast."],
            "conditions": ["baseline", "candidate"],
            "falsification": "No difference across the declared paired units.",
            "independent_unit": "case",
            "sampling_plan": "Use every predeclared case exactly once per condition.",
            "sample_size_rationale": "Two controlled cases test feasibility without a population claim.",
            "units": ["case-a", "case-b"],
            "randomization": "A fixed disclosed seed assigns order.",
            "seeds": [41],
            "protocol": [{"node_id": "contrast", "kind": "compute", "purpose": "Compute the declared contrast."}],
            "data": [],
            "analysis": {
                "estimand": "The mean paired contrast over the declared cases.",
                "metrics": ["mean_contrast"],
                "independent_unit": "case",
                "aggregation": "Mean paired difference.",
                "missing_rule": "error",
                "exclusion_rules": [],
                "uncertainty_method": "Report both case outcomes.",
                "interpretation_rules": ["Feasibility supports no population-level conclusion."],
            },
            "resource_requirements": {"backend": "fixture", "timeout_seconds": 5},
            "stop_conditions": ["Stop at the declared time bound or malformed output."],
            "decision_rules": ["A failed known-answer check requires technical investigation."],
            "limitations": ["This is a bounded engineering fixture, not scientific validation."],
        }
        return _plan_author_output(packet, payload)


@contextmanager
def authorized(research, *, required=False):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light',
        execution_context={'source': 'test', 'actor': 'bootstrap'},
    )
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'], require_supplementary_search=required)
    with execution_scope(db, kind='policy', config=PLAN_CONFIG, budget_microusd=1_000_000) as execution:
        mandate = science.configure_research_tree(PLAN_CONFIG, execution['execution_id'])
        yield db, service, contract, science, mandate, execution


def chain(db, service, contract, science):
    preferred = idea(service, contract, 'preferred')
    sibling = idea(service, contract, 'untouched')
    tree.sync(db.conn)
    tree.activate(
        db.conn,
        preferred['version_id'],
        reason='Prioritize one scientific route',
        priority=[preferred['version_id'], sibling['version_id']],
        idempotency_key='focus',
    )
    approve(db, service, preferred)
    chosen = method(service, contract, preferred, 'method')
    approve(db, service, chosen)
    proposal = make_version(
        service,
        contract,
        'proposal',
        {
            'title': 'A prospective bounded comparison',
            'problem': 'The contrast has not been measured.',
            'gap': 'No controlled comparison exists.',
            'idea': 'Measure the declared contrast.',
            'method': ['Measure each independent unit.'],
            'validation': ['Report every declared observation.'],
            'rq_coverage': {'rq-1': 'direct'},
        },
        [chosen['version_id']],
    )
    approve(db, service, proposal)
    science.advance_research_tree()
    payload = PlanAuthor(db).response(
        {
            'upstream': [proposal],
            'mandate_version': science.mandate()['mandate_version'],
            'author_contract_version': 'experiment-plan-design/v4',
            'experimental_materials': {'target_rq_ids': ['rq-1']},
        }
    )
    plan = make_version(service, contract, 'experiment_plan', payload, [proposal['version_id']])
    science.advance_research_tree()
    return plan, sibling


def report(science, plan):
    return {
        'status': 'plan_reviewed',
        'version_id': plan['version_id'],
        'mandate_version': science.mandate()['mandate_version'],
        'reason': 'The exact Plan was independently qualified.',
        'scope': 'Only the prospective design and its independent Review; no implementation or empirical result.',
        'idempotency_key': 'finish-plan',
    }


def _active_unreviewed(conn, service):
    state = tree.view(conn)
    if not state or state.get('pending_repair'):
        return []
    out = []
    for vid in state.get('active_version_ids') or []:
        if service.eligibility(vid)['qualification'] != 'undetermined':
            continue
        ver = service.get_version(vid)
        if not ver or service._version_issues(ver):
            continue
        if any(service.eligibility(d['version_id'])['qualification'] != 'eligible' for d in ver.get('dependencies', [])):
            continue
        out.append(ver)
    return out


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
        assert len(repair['invalidated_branch_ids']) == 3
        assert _active_unreviewed(db.conn, service) == []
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
        assert [x['version_id'] for x in _active_unreviewed(db.conn, service)] == [replacement['version_id']]
        assert tree.action_errors(current, {'action': 'review_version', 'target_version': replacement['version_id']}) == []
        tree.check_action(db.conn, {'action': 'review_version', 'target_version': replacement['version_id']})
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
    import asyncio
    import hashlib
    from edara.framework.execution.context import inherited_execution_context
    from edara.framework.execution.service import RuntimeService
    from edara.framework.execution.store import digest
    from edara.framework.policy import tree_store
    from edara.framework.policy.tree_engine import (
        TreePipelineEngine,
        build_world_state_summary,
        compute_stage_dependency_digest,
    )
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.models import ExecutionContext, VersionRequest
    from edara.framework.research.policy import LIGHT_POLICY
    from edara.framework.research.reviews import Reviewer

    db, service, contract = research
    ws = db.path.parent
    RuntimeService(db.conn).initialize()
    tree_store.ensure_tree_schema(db.conn)
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light',
        execution_context={'source': 'test', 'actor': 'bootstrap'},
    )
    reviewers = [
        Reviewer(
            f'rev-dfs-{idx}',
            fam,
            hashlib.sha256(f'rev-dfs-{fam}'.encode()).hexdigest(),
            FakeStageClient(db),
        )
        for idx, fam in enumerate(('reviewer-claude', 'reviewer-gemini', 'reviewer-gpt'))
    ]
    eng = TreePipelineEngine(
        ws,
        db=db,
        mode='fake',
        config={'execution_profile': 'tree_research', 'authorization_scope': 'research_plan'},
        reviewers=reviewers,
        stage_adapters={'stage_4': lambda *_a, **_kw: pytest.fail('Path repair and pending Review must not re-author')},
    )
    ex = eng._ensure_execution(idempotency_key='dfs-repair-review')
    eid = ex['execution_id']
    owner = eng.runtime.claim_owner('dfs-owner', ttl_seconds=120)
    eng._owner_token = owner
    eng.runtime.start(eid, owner)
    try:
        ectx = ExecutionContext(source='test', actor='dfs-repair', execution_id=eid)
        with inherited_execution_context(
            {
                'database': str((ws / 'research.db').resolve()),
                'execution_id': eid,
                'owner_token': owner,
                'control_revision': ex['control_revision'],
            }
        ):
            idea_v1 = service.create_version(
                idea_request(contract, artifact='art-dfs-idea', key='dfs-idea-v1')
            )
            eng._review_version(idea_v1, stage='stage_3', exec_ctx=ectx)
            meth_v1 = method(service, contract, idea_v1, 'art-dfs-method')
            eng._review_version(meth_v1, stage='stage_4', exec_ctx=ectx)
            prop_v1 = make_version(
                service,
                contract,
                'proposal',
                {
                    'title': 'A prospective bounded comparison',
                    'problem': 'The contrast has not been measured.',
                    'gap': 'No controlled comparison exists.',
                    'idea': 'Measure the declared contrast.',
                    'method': ['Measure each independent unit.'],
                    'validation': ['Report every declared observation.'],
                    'rq_coverage': {'rq-1': 'direct'},
                },
                [meth_v1['version_id']],
                artifact='art-dfs-prop',
            )
            eng._review_version(prop_v1, stage='stage_5', exec_ctx=ectx)
            mandate = eng._ensure_mandate_for_scope(contract)
            plan_payload = PlanAuthor(db).response(
                {
                    'upstream': [prop_v1],
                    'mandate_version': mandate['mandate_version'],
                    'author_contract_version': 'experiment-plan-design/v4',
                    'experimental_materials': {'target_rq_ids': ['rq-1']},
                }
            )
            plan_v1 = make_version(service, contract, 'experiment_plan', plan_payload, [prop_v1['version_id']], artifact='art-dfs-plan')

            summary = build_world_state_summary(topic_contract_version=contract['version_id'], admitted_evidence_ids=['e1'])
            dep = compute_stage_dependency_digest(contract['version_id'], digest(['dfs-repair']))
            br_idea = tree_store.insert_branch(
                db.conn, branch_id='br-idea', execution_id=eid, artifact_id='art-dfs-idea', kind='idea', fork_reason='initial'
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-idea',
                execution_id=eid,
                branch_id='br-idea',
                stage='stage_3',
                stage_status='active',
                version_id=idea_v1['version_id'],
                evidence_bundle_sha256='sha-dfs',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_method = tree_store.insert_branch(
                db.conn,
                branch_id='br-method',
                execution_id=eid,
                parent_branch_id=br_idea['branch_id'],
                artifact_id='art-dfs-method',
                kind='method',
                fork_reason='review_finding',
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-method',
                execution_id=eid,
                branch_id='br-method',
                stage='stage_4',
                stage_status='active',
                version_id=meth_v1['version_id'],
                evidence_bundle_sha256='sha-dfs',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_prop = tree_store.insert_branch(
                db.conn,
                branch_id='br-prop',
                execution_id=eid,
                parent_branch_id=br_method['branch_id'],
                artifact_id='art-dfs-prop',
                kind='proposal',
                fork_reason='review_finding',
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-prop',
                execution_id=eid,
                branch_id='br-prop',
                stage='stage_5',
                stage_status='active',
                version_id=prop_v1['version_id'],
                evidence_bundle_sha256='sha-dfs',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_plan = tree_store.insert_branch(
                db.conn,
                branch_id='br-plan',
                execution_id=eid,
                parent_branch_id=br_prop['branch_id'],
                artifact_id='art-dfs-plan',
                kind='experiment_plan',
                fork_reason='review_finding',
            )
            ckpt_plan = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-plan',
                execution_id=eid,
                branch_id='br-plan',
                stage='stage_5b',
                stage_status='active',
                version_id=plan_v1['version_id'],
                evidence_bundle_sha256='sha-dfs',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            eng.runtime.update_tree_cursor(
                eid,
                active_branch_id=br_plan['branch_id'],
                active_checkpoint_id=ckpt_plan['checkpoint_id'],
            )

            # Revise idea_v1 -> idea_v2 and seed saved unreviewed replacement method on br_repl.
            idea_v2 = service.create_version(
                idea_request(
                    contract,
                    artifact='art-dfs-idea',
                    head=idea_v1['version_id'],
                    key='dfs-idea-v2',
                    payload={**idea_v1['payload'], 'prediction': 'A revised prospective contrast: dfs-idea-v2'},
                )
            )
            eng._review_version(idea_v2, stage='stage_3', exec_ctx=ectx)
            replacement = method(service, contract, idea_v2, 'saved-current-method')
            br_repl = tree_store.insert_branch(
                db.conn,
                branch_id='br-repl',
                execution_id=eid,
                artifact_id='saved-current-method',
                kind='method',
                fork_reason='divergent_candidate',
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-repl',
                execution_id=eid,
                branch_id='br-repl',
                stage='stage_4',
                stage_status='active',
                version_id=replacement['version_id'],
                evidence_bundle_sha256='sha-dfs',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )

            rep = eng.dependency_repair()
            assert rep['scientific_rejection'] is False
            assert {'br-method', 'br-prop', 'br-plan'} <= set(rep['invalidated_branch_ids'])
            assert br_repl['branch_id'] not in rep['invalidated_branch_ids']
            assert [c['branch_id'] for c in eng.forward_candidates()] == [br_repl['branch_id']]

            versions = [dict(r) for r in db.fetchall('SELECT * FROM research_versions')]
            assert service.eligibility(replacement['version_id'])['qualification'] == 'undetermined'
            review = asyncio.run(eng._areview_version(replacement, stage='stage_4', exec_ctx=ectx))
            assert review['status'] == 'pass'
            assert service.eligibility(replacement['version_id'])['qualification'] == 'eligible'
            assert [dict(r) for r in db.fetchall('SELECT * FROM research_versions')] == versions
            assert eng.control_menu_calls == 0
    finally:
        if eng._owner_token is not None:
            eng.runtime.release(eng._owner_token)
            eng._owner_token = None


@pytest.mark.parametrize('alternatives', [0, 2])
def test_repair_keeps_generation_and_multiple_alternatives_reachable(research, alternatives):
    with authorized(research) as (db, service, contract, science, _, _):
        chain(db, service, contract, science)
        updated = revise_idea(db, service, contract)
        candidates = [method(service, contract, updated, 'alternative-' + str(i)) for i in range(alternatives)]
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, updated['version_id'])
        if alternatives:
            for candidate in candidates:
                assert tree.action_errors(
                    current,
                    {'action': 'focus_candidate', 'operation': 'activate_path', 'target_version': candidate['version_id']},
                ) == []
            tree.activate(db.conn, candidates[1]['version_id'], reason='Choose a distinct prospective alternative',
                priority=[c['version_id'] for c in reversed(candidates)], idempotency_key='choose-alternative')
            assert tree.view(db.conn)['active_branch_id'] == tree.branch_for(db.conn, candidates[1]['version_id'])
        else:
            assert tree.action_errors(
                current,
                {'action': 'author_artifact', 'artifact_kind': 'method', 'parent_versions': [updated['version_id']]},
            ) == []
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
        assert [x['version_id'] for x in _active_unreviewed(db.conn, service)] == [updated['version_id']]
        assert service.eligibility(updated['version_id'])['qualification'] == 'undetermined'
        approve(db, service, updated)
        replacement = method(service, contract, updated, 'new-method')
        saved_author(db, replacement, identity='saved-method')
        current = science.advance_research_tree()
        assert current['active_branch_id'] == tree.branch_for(db.conn, replacement['version_id'])
        assert [x['version_id'] for x in _active_unreviewed(db.conn, service)] == [replacement['version_id']]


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
        assert [x['version_id'] for x in _active_unreviewed(db.conn, service)] == [replacement['version_id']]


def test_active_plan_navigation_does_not_depend_on_proposal_qualification(research):
    with authorized(research) as (db, service, contract, science, _, _):
        plan, _ = chain(db, service, contract, science)
        with db.conn:
            data = json.loads(db.fetchone("SELECT data_json FROM policy_science_mandates ORDER BY rowid DESC LIMIT 1")['data_json'])
            data.pop('plan_proposal_version_id', None)
        view = tree.view(db.conn)
        assert tree.action_errors(view, {'action': 'focus_candidate', 'parameters': {'tree_operation': 'backtrack'},
            'target_version': plan['version_id']}) == []
        assert tree.action_errors(view, {'action': 'focus_candidate', 'operation': 'activate_path',
            'target_version': plan['version_id']}) == ['research_tree_path_active']


@pytest.mark.parametrize('transport_status', ['sending', 'dispatching', 'outcome_unknown'])
def test_repair_preserves_original_uncertain_operation_and_path(research, transport_status):
    import hashlib
    from edara.framework.execution.context import inherited_execution_context
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeControlError, RuntimeService
    from edara.framework.execution.store import canonical, digest, transaction
    from edara.framework.p1a.db import now
    from edara.framework.policy import tree_store
    from edara.framework.policy.tree_engine import (
        TreePipelineEngine,
        build_world_state_summary,
        compute_stage_dependency_digest,
    )
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.models import ExecutionContext
    from edara.framework.research.policy import LIGHT_POLICY
    from edara.framework.research.reviews import Reviewer
    from tests.framework.test_execution_operations import _prepared

    db, service, contract = research
    ws = db.path.parent
    RuntimeService(db.conn).initialize()
    tree_store.ensure_tree_schema(db.conn)
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light',
        execution_context={'source': 'test', 'actor': 'bootstrap'},
    )
    reviewers = [
        Reviewer(
            f'rev-unc-{idx}',
            fam,
            hashlib.sha256(f'rev-unc-{fam}'.encode()).hexdigest(),
            FakeStageClient(db),
        )
        for idx, fam in enumerate(('reviewer-claude', 'reviewer-gemini', 'reviewer-gpt'))
    ]
    eng = TreePipelineEngine(
        ws,
        db=db,
        mode='fake',
        config={'execution_profile': 'tree_research', 'authorization_scope': 'research_plan'},
        reviewers=reviewers,
    )
    ex = eng._ensure_execution(idempotency_key=f'uncertain-{transport_status}')
    eid = ex['execution_id']
    owner = eng.runtime.claim_owner('uncertain-owner', ttl_seconds=120)
    eng._owner_token = owner
    eng.runtime.start(eid, owner)
    try:
        ectx = ExecutionContext(source='test', actor='dfs-uncertain', execution_id=eid)
        with inherited_execution_context(
            {
                'database': str((ws / 'research.db').resolve()),
                'execution_id': eid,
                'owner_token': owner,
                'control_revision': ex['control_revision'],
            }
        ):
            idea_v1 = service.create_version(idea_request(contract, artifact='art-unc-idea', key='unc-idea-v1'))
            eng._review_version(idea_v1, stage='stage_3', exec_ctx=ectx)
            meth_v1 = method(service, contract, idea_v1, 'art-unc-method')

            summary = build_world_state_summary(topic_contract_version=contract['version_id'], admitted_evidence_ids=['e1'])
            dep = compute_stage_dependency_digest(contract['version_id'], digest(['unc']))
            br_idea = tree_store.insert_branch(
                db.conn, branch_id='br-idea', execution_id=eid, artifact_id='art-unc-idea', kind='idea', fork_reason='initial'
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-unc-idea',
                execution_id=eid,
                branch_id='br-idea',
                stage='stage_3',
                stage_status='active',
                version_id=idea_v1['version_id'],
                evidence_bundle_sha256='sha-unc',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_method = tree_store.insert_branch(
                db.conn,
                branch_id='br-method',
                execution_id=eid,
                parent_branch_id=br_idea['branch_id'],
                artifact_id='art-unc-method',
                kind='method',
                fork_reason='review_finding',
            )
            ckpt_meth = tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-unc-meth',
                execution_id=eid,
                branch_id='br-method',
                stage='stage_4',
                stage_status='active',
                version_id=meth_v1['version_id'],
                evidence_bundle_sha256='sha-unc',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            br_sib = tree_store.insert_branch(
                db.conn,
                branch_id='br-sib',
                execution_id=eid,
                artifact_id='art-unc-sib',
                kind='idea',
                fork_reason='divergent_candidate',
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id='ckpt-unc-sib',
                execution_id=eid,
                branch_id='br-sib',
                stage='stage_3',
                stage_status='active',
                evidence_bundle_sha256='sha-unc',
                stage_dependency_digest=dep,
                world_state_summary=summary,
            )
            eng.runtime.update_tree_cursor(
                eid,
                active_branch_id=br_method['branch_id'],
                active_checkpoint_id=ckpt_meth['checkpoint_id'],
            )

            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ('job-uncertain', 'research', 'author', 'p2', 'running', canonical({'branch_id': 'br-method'}), now()),
                )
            eng.runtime.bind_job('job-uncertain', eid, parent_job_id=eid)

            profile, prepared = _prepared('uncertain-repair')
            op_svc = OperationService(db.conn)
            op_svc.initialize()
            op_svc.prepare(
                'op-uncertain',
                job_id='job-uncertain',
                kind='fixture',
                profile=profile,
                prepared=prepared,
                request={'system': 'system', 'user': 'uncertain-repair', 'prepared': prepared.model_dump(mode='json')},
            )
            op_svc.claim('op-uncertain')
            if transport_status == 'sending':
                with transaction(db.conn):
                    db.conn.execute(
                        "UPDATE execution_attempts SET transport_status='sending' WHERE operation_id='op-uncertain'"
                    )
            elif transport_status == 'outcome_unknown':
                op_svc.record_failure('op-uncertain', 1, FrameworkError('outcome_unknown', 'Timed out mid-stream'))
            op_state = op_svc.get('op-uncertain')
            assert op_state['raw'] is None
            assert op_state['attempts'][0]['transport_status'] == transport_status
            assert op_state['attempts'][0]['held_microusd'] > 0

            before = list(db.conn.iterdump())
            with pytest.raises(RuntimeControlError) as error:
                eng.dependency_repair(origin_branch_id='br-idea', origin_version_id=idea_v1['version_id'])
            assert isinstance(error.value, FrameworkError)
            assert error.value.code == 'outcome_unknown'
            assert list(db.conn.iterdump()) == before
            assert 'br-sib' in [c['branch_id'] for c in eng.forward_candidates()]
    finally:
        if eng._owner_token is not None:
            eng.runtime.release(eng._owner_token)
            eng._owner_token = None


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
