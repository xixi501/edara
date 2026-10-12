"""Reuse the existing native prefix once, then stop after independent selection."""
from copy import deepcopy

from edara.agent import candidate_id_delivery as delivery
from edara.agent.output_feedback import feedbacks, exhausted_operation
from edara.agent.store_v2 import ObjectRef
from edara.agent.work_successor import candidates, eligibility, COLLECTION
from test_agent_native_proposal import advance_to
import native_proposal_fixture as f


def test_native_exhausted_candidates_deliver_once_without_model_and_reach_select(tmp_path, monkeypatch):
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, id_delivery=True)


def exercise_delivery(store, loop, policy, transports, monkeypatch):
    advance_to(loop, policy, delivery.CAPABILITY)
    policy.transport.choose_action = lambda view, selected: next(
        (action for action in view['legal_actions'] if action['action_type'] == 'propose_plan_delta'
         and action['plan_node_id'].startswith('node-repair-')), selected)
    for index in range(3):
        loop.step(created_at=f.NOW, policy_model=policy)
        if index < 2:
            policy.transport.preferred_prefix = 'node-repair-'
            advance_to(loop, policy, delivery.CAPABILITY)
    failures = [x for x in feedbacks(store.view()) if x['capability_id'] == delivery.CAPABILITY]
    assert len(failures) == 3
    latest = max(failures, key=lambda x: x['source_state_ref']['sequence'])
    original = store.read_object(ObjectRef.parse(latest['prepared_ref']))['invocation']
    assert exhausted_operation(store.view(), original) is not None
    assert not delivery.enabled(store.view())
    assert not candidates(loop.kernel.context)
    assert eligibility(store.view(), latest)[1] == 'no_registered_delivery_strategy_for_failure'
    from edara.agent.resume_state import ensure_implementation_binding
    ensure_implementation_binding(store, sources={'fixture': 'a' * 64, 'agent/candidate_id_delivery.py': 'b' * 64},
        skill_specs=[loop.registry._skills[k].skill_spec for k in sorted(loop.registry._skills)], created_at=f.NOW)
    assert delivery.enabled(store.view())
    policy.transport.choose_action = None
    assert all(eligibility(store.view(), old)[0] is None for old in failures if old != latest)
    options = candidates(loop.kernel.context)
    assert len(options) == 1
    calls = deepcopy(dict(store.view().references('model_calls')))
    sends = [t.sends for t in transports]
    policy.transport.preferred_prefix = 'node-continuation-'
    advance_to(loop, policy, delivery.CAPABILITY)
    selection_key, selection_ref = store.view().references(COLLECTION)[0]
    selection = store.read_object(selection_ref)
    assert selection['binding']['delivery_profile'] == delivery.PROFILE
    assert not candidates(loop.kernel.context)  # Selection consumes the strategy before execution.
    assert all(eligibility(store.view(), old)[0] is None for old in failures)
    monkeypatch.setattr(loop.registry.resolve(delivery.CAPABILITY).proposer, 'compose_conditioned_hypotheses',
                        lambda **_: (_ for _ in ()).throw(AssertionError('No fourth compose call')))
    loop.step(created_at=f.NOW, policy_model=policy)
    assert store.view().get('plan_nodes', selection_key)['node']['state'] == 'verified'
    assert [t.sends for t in transports] == sends
    assert exhausted_operation(store.view(), original) is not None
    assert len([x for x in feedbacks(store.view()) if x['capability_id'] == delivery.CAPABILITY]) == 3
    for key in latest['call_ids']:
        assert store.view().reference('model_calls', key) == calls[key]
    reuses = [store.read_object(ref) for _, ref in store.view().references('output_reuses')]
    assert len(reuses) == 1 and reuses[0]['schema_version'] == delivery.REUSE
    assert reuses[0]['call_id'] == latest['candidate_source_call_id']
    advance_to(loop, policy, 'proposal.hypothesis.select')
    loop.step(created_at=f.NOW, policy_model=policy)
    assert transports[0].sends == sends[0] and transports[1].sends == sends[1] + 1
    from edara.agent.execution_state import read_skill_executions
    selected = [e for e in read_skill_executions(store.view()) if e['skill_invocation']['capability_id'] == 'proposal.hypothesis.select'][-1]
    assert selected['skill_result']['outputs']['outcome'] == 'selected'
    assert store.verify()['verdict'] == 'passed'
