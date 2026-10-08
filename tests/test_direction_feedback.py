import json
import pytest

from edara.agent.direction_feedback import SCHEMA, validate_assessment, history
from edara.errors import ArtifactValidationError


def assessment(basis='engineering_or_budget'):
    return dict(schema_version=SCHEMA, decision_basis=basis,
        rationale='The execution prerequisite is unavailable; no scientific outcome is inferred.',
        reopen_conditions=['The execution prerequisite is available and independently checked.'])


def test_engineering_failure_cannot_be_promoted_to_scientific_negative():
    assert validate_assessment(assessment(), has_review=False)['decision_basis'] == 'engineering_or_budget'
    with pytest.raises(ArtifactValidationError, match='independent result review'):
        validate_assessment(assessment('reviewed_result'), has_review=False)
    with pytest.raises(ArtifactValidationError, match='reopening conditions'):
        validate_assessment(assessment() | {'reopen_conditions': []}, has_review=False)


def test_successor_executes_new_scientific_material_and_consumes_feedback(tmp_path, monkeypatch):
    import native_proposal_fixture as f
    from test_agent_proposal_composition_native import configure_root
    from test_agent_task_control import _install_control_menu
    from test_agent_native_proposal import advance_to
    from edara.agent.task_control import active_direction
    from edara.agent.plan_state import read_plan
    from edara.agent.proposal_skills import HYPOTHESIS_COMPOSE_CAPABILITY
    from edara.agent.execution_state import read_skill_executions
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    configure_root(monkeypatch, allocation=True)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        # Complete scientific material before switching, so retiring verified
        # nodes is exercised through the actual control transition validator.
        for _ in range(8):
            loop.step(created_at=f.NOW, policy_model=policy)
            if any(e['skill_invocation']['capability_id'] == 'literature.query.plan'
                    for e in read_skill_executions(store.view())):
                break
        preserved_state = store.head()
        assert any(n['state'] == 'verified' for n in read_plan(store.view())['nodes'])
        original_direction = active_direction(store.view())['direction_id']
        real_kernel = native_module.native_kernel
        control_start = store.head().sequence
        with monkeypatch.context() as menu:
            _install_control_menu(store, menu)
            control_kernel = native_module.native_kernel(store.view())
            policy.transport.choose_action = lambda view, selected: next(a for a in view['legal_actions']
                if a.get('control_kind') == 'switch_direction')
            policy.transport.decision_transform = lambda view, selected, decision: decision | {'direction_assessment': assessment()}
            turn = loop.select_next(created_at=f.NOW, policy_model=policy)
            control_boundary = store.head().sequence
            loop.step(created_at=f.NOW, policy_model=policy)
        # The test supplies one explicit control menu; every successor action
        # uses the real Kernel. Historical verification retains that exact menu.
        kernel = lambda view: control_kernel if control_start <= view.state_ref.sequence <= control_boundary else real_kernel(view)
        monkeypatch.setattr(native_module, 'native_kernel', kernel)
        monkeypatch.setattr(kernel_module, 'native_kernel', kernel)
        policy.transport.choose_action = policy.transport.decision_transform = None
        assert any(n['state'] == 'verified' for n in read_plan(store.view(preserved_state))['nodes'])
        replacement = active_direction(store.view())
        assert replacement['parent_direction_ref'] == original_direction
        assert replacement['evidence_and_feedback_refs']
        recorded = history(store.view())
        assert recorded[0]['scientific_evidence'] is None
        assert recorded[0]['assessment']['decision_basis'] == 'engineering_or_budget'

        frame_skill = loop.registry.resolve('research.topic.frame')
        old_frame = frame_skill.proposer.frame
        frame_contexts = []
        def frame(topic, *, request_context=None):
            frame_contexts.append(request_context)
            return old_frame(topic)
        monkeypatch.setattr(frame_skill.proposer, 'frame', frame)
        proposal_requests = []
        original_response = transports[0].response
        def response(prompt):
            proposal_requests.append(json.loads(prompt))
            return original_response(prompt)
        monkeypatch.setattr(transports[0], 'response', response)
        advance_to(loop, policy, HYPOTHESIS_COMPOSE_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert frame_contexts[0]['direction_feedback'] == recorded
        assert frame_contexts[0]['request']['direction_id'] == replacement['direction_id']
        assert any(row.get('direction_feedback') == recorded for row in proposal_requests)
        produced = [e for e in read_skill_executions(store.view())
                    if e['skill_invocation']['capability_id'] == HYPOTHESIS_COMPOSE_CAPABILITY]
        assert len(produced) == 1 and produced[0]['skill_result']['status'] == 'completed'
        from evaluation.direction_checkpoint import capture, payload_for
        from edara.agent.store_v2 import StateRef, StateStoreError
        candidate_sha = produced[0]['skill_result']['outputs']['candidate_sha256']
        refs = [dict(candidate_sha256=candidate_sha)]
        snapshot = capture(store.view(), checkpoint_kind='candidate_selection', candidates=refs)
        assert snapshot['provenance']['c1']['candidate_sha256'] == candidate_sha
        assert 'direction_feedback' not in snapshot['model_state']
        assert set(payload_for(snapshot)[0]['questions']) <= {
            'c1_uncertainty_reduction', 'c1_feasibility', 'c1_new_information', 'c1_evidence_support'}
        before_candidate = store.view(StateRef.parse(produced[0]['skill_invocation']['source_state_ref']))
        with pytest.raises(StateStoreError, match='absent at the captured StateRef'):
            capture(before_candidate, checkpoint_kind='candidate_selection', candidates=refs)
        with pytest.raises(StateStoreError, match='lacks its required'):
            capture(store.view(), checkpoint_kind='result_review', candidates=refs)
        assert all(n['state'] == 'superseded' for n in read_plan(store.view())['nodes']
                   if n['capability_id'] == 'agent.plan.extend')
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_reconsider_retires_failed_dependents_and_preserves_failure_history(tmp_path, monkeypatch):
    import native_proposal_fixture as f
    from test_agent_proposal_composition_native import configure_root
    from test_agent_task_control import _install_control_menu
    from test_agent_native_proposal import advance_to
    from edara.agent.plan_state import read_plan
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.skill_contracts import build_skill_result
    from edara.agent.task_control import active_direction
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    configure_root(monkeypatch, allocation=True)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        advance_to(loop, policy, 'literature.query.plan')
        skill = loop.registry.resolve('literature.query.plan')
        execute = skill.execute
        def fail(invocation):
            completed = execute(invocation)
            return build_skill_result(skill_spec=skill.skill_spec, invocation=invocation,
                status='failed', outcome='not_assessed', failure_class='plan_error',
                reason_code='model_output_invalid', outputs={}, output_artifact_sha256=[],
                usage=completed['usage'], created_at=f.NOW)
        monkeypatch.setattr(skill, 'execute', fail)
        loop.step(created_at=f.NOW, policy_model=policy)
        before = store.head()
        failed = next(n for n in read_plan(store.view())['nodes'] if n['state']=='failed')
        assert failed['dependencies']
        history_before = read_skill_executions(store.view())
        direction_id = active_direction(store.view())['direction_id']
        real_kernel = native_module.native_kernel
        start = store.head().sequence
        with monkeypatch.context() as menu:
            _install_control_menu(store, menu)
            control_kernel = native_module.native_kernel(store.view())
            policy.transport.choose_action = lambda view, selected: next(a for a in view['legal_actions']
                if a.get('control_kind') == 'reconsider_direction')
            policy.transport.decision_transform = lambda view, selected, decision: decision | {'direction_assessment': assessment()}
            loop.select_next(created_at=f.NOW, policy_model=policy)
            boundary = store.head().sequence
            loop.step(created_at=f.NOW, policy_model=policy)
        kernel = lambda view: control_kernel if start <= view.state_ref.sequence <= boundary else real_kernel(view)
        monkeypatch.setattr(native_module, 'native_kernel', kernel)
        monkeypatch.setattr(kernel_module, 'native_kernel', kernel)
        nodes = {n['node_id']:n for n in read_plan(store.view())['nodes']}
        assert nodes[failed['node_id']]['state'] == 'superseded'
        assert any(n['state']=='failed' for n in read_plan(store.view(before))['nodes'])
        assert read_skill_executions(store.view()) == history_before
        assert active_direction(store.view())['direction_id'] == direction_id
        assert len([n for n in nodes.values() if n['state']=='ready' and n['capability_id']=='agent.plan.extend']) == 1
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_direction_retirement_preserves_unrelated_failures_and_invalidations():
    from edara.agent.task_control import direction_retired_nodes
    nodes = [dict(node_id='parent', state='verified', dependencies=[]),
             dict(node_id='failed', state='failed', dependencies=['parent']),
             dict(node_id='child', state='failed', dependencies=['failed']),
             dict(node_id='unrelated', state='failed', dependencies=[]),
             dict(node_id='invalid', state='invalidated', dependencies=['parent'])]
    assert direction_retired_nodes(dict(nodes=nodes), retire_verified=True) == {'parent','failed','child'}
    assert direction_retired_nodes(dict(nodes=nodes), retire_verified=False) == set()
