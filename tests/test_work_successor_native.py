"""Policy continuation reaches the native executor and immutable replay."""
import api_research_fixture as base
import development_loop_fixture as fixture
from test_agent_native_proposal import advance_to
from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill
from edara.agent.resume_state import ensure_implementation_binding
from edara.agent.work_successor import COLLECTION, candidates


def test_exhausted_delivery_has_source_bound_successor(tmp_path, monkeypatch, request):
    with base.open_store(tmp_path / 'run') as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path / 'unused', monkeypatch, full=True)
        request.addfinalizer(loop.research_context.close)
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        monkeypatch.setattr(ProposalDesignCoordinator, 'scientific_rejection_exhausted', lambda *a, **kw: False)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        transports[0].content_suffix = ' invalid JSON suffix'
        before = transports[0].sends
        loop.step(created_at=base.NOW, policy_model=policy)
        assert transports[0].sends - before == 2
        old = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        old.proposer.parts_version = 'v10'
        loop.registry._skills[EXPERIMENT_DESIGN_CAPABILITY] = MinimumExperimentDesignSkill(
            old.workspace, old.proposer, composite='v10', dependency_reviewer=old._dependency_reviewer,
            subject_api_catalog=old.subject_api_catalog)
        ensure_implementation_binding(store, sources={'fixture': 'a' * 64},
            skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)], created_at=base.NOW)
        options = candidates(loop.kernel.context)
        assert len(options) == 1
        transports[0].content_suffix = ''
        policy.transport.preferred_prefix = 'node-continuation-'
        if store.view().get('run_control', 'current')['status'] == 'paused':
            loop.resume(created_at=base.NOW, verify=False)
        for _ in range(4):
            status = loop.step(created_at=base.NOW, policy_model=policy)
            if store.view().references(COLLECTION):
                break
        assert len(store.view().references(COLLECTION)) == 1, status
        key, ref = store.view().references(COLLECTION)[0]
        selection = store.read_object(ref)
        assert selection['binding']['source_execution_ref']
        loop.step(created_at=base.NOW, policy_model=policy)
        node = store.view().get('plan_nodes', key)['node']
        assert node['state'] == 'verified', (node, status)
        assert not subject.calls
        assert store.verify()['verdict'] == 'passed'
