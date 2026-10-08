"""Native full-input design, independent verdict, revision and durable stop."""
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.stage_boundary import arm
from edara.agent.execution_state import read_skill_executions


@pytest.mark.parametrize('topic,revise', [('correction',False), ('concentration',True)])
def test_complete_native_design(tmp_path, monkeypatch, request, topic, revise, joint=False):
    with base.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused', monkeypatch,
            topic=topic, revise=revise, full=True, joint=joint)
        request.addfinalizer(loop.research_context.close)
        arm(store, created_at=base.NOW)
        if revise:
            from test_agent_native_proposal import advance_to
            from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
            from edara.agent.plan_state import read_plan, prepare_plan_updates
            from edara.agent.store_v2 import CommitBatch
            advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
            loop.step(created_at=base.NOW, policy_model=policy)
            plan = read_plan(store.view())
            original = next(n for n in plan['nodes'] if n['capability_id'] == DESIGN_REVIEW_CAPABILITY)
            stale = dict(original, node_id='node-stale-unchanged-review', state='ready')
            updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan['plan_id'],
                nodes=[*plan['nodes'], stale], created_at=base.NOW)
            store.commit(store.head(), CommitBatch(updates, reason='fixture_stale_ready_action'))
        status = loop.run(clock=lambda:base.NOW, policy_model=policy)
        assert status['reason_code'] == 'stage_boundary_reached', status
        assert status['stage_boundary']['until'] == 'design_ready'
        assert not subject.calls
        executions = read_skill_executions(store.view())
        assert any(e['skill_invocation']['capability_id'] == 'proposal.execution_card.compile' for e in executions)
        dossiers = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-review-dossier/v3']
        assert len(dossiers) == (2 if revise else 1)
        assert all(d['input_mode'] == 'full' and len(d['attempts']) == 1 for d in dossiers)
        if revise:
            assert any(d['final_response']['issues'] for d in dossiers)
            assert any(d['final_response']['finding_dispositions'] for d in dossiers)
            assert all(e['skill_invocation']['plan_node_id'] != 'node-stale-unchanged-review' for e in executions)
            assert any(e['skill_invocation']['capability_id'] == 'proposal.design.revise' for e in executions)
        assert store.verify()['verdict'] == 'passed'
