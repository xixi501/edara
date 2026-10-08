"""Known impossible input must pause before buying a Policy or helper call."""
import json
from copy import deepcopy

import pytest

from edara.agent.store_v2 import canonical_bytes


@pytest.mark.parametrize('implementation, policy_delta', [('context-manager/v4', 1), ('context-manager/v5', 0)])
def test_versioned_impossible_menu_preserves_old_replay_and_skips_new_policy(tmp_path, monkeypatch, implementation, policy_delta):
    import control_fixture as f
    from test_agent_context_v5 import _v4_fixture
    from edara.agent import context_management as cm
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))
    monkeypatch.setattr(cm, 'helper_implementation', lambda _: implementation)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True)
        model = loop.model_ports[0]
        document = dict(description='Summarizable. ' * 500,
            inputs={'frozen_conditions': 'Preserve cross-source counterevidence. ' * 1800})
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = lambda _: model.call(
            system='Respect every condition.', prompt=json.dumps(document))
        loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, plan = cm.pending_plans(store.view())[0]
        original = canonical_bytes(plan)
        before = policy.transport.sends
        loop.step(created_at=f.NOW, policy_model=policy)
        assert policy.transport.sends - before == policy_delta
        assert proposer.sends == loop.model_ports[1].transport.sends == 0
        assert canonical_bytes(store.read_object(ref)) == original
        if implementation.endswith('/v5'):
            status = loop.status()
            assert status['status'] == 'paused' and status['reason_code'] == 'context_management_blocked'
            assert not cm.management_results(store.view(), ref)
            assert 'lower_bound' in json.dumps(status)
        else:
            assert cm.management_results(store.view(), ref)[0]['status'] == 'blocked'
        assert store.verify()['verdict'] == 'passed'


def test_shared_proposal_builder_is_the_actual_model_request():
    from edara.agent.proposal_model_ports import ProposalModelProposer
    class Model:
        def direction_feedback(self): return [{'retained': 'negative finding'}]
        def research_goal(self): return [{'item_id': 'g', 'kind': 'objective', 'text': 'Keep every goal'}]
        def call(self, **messages):
            self.sent = deepcopy(messages)
            return {}, {}, {}
    model = Model()
    port = ProposalModelProposer(model, {'model_id': 'fixture'})
    args = dict(system='JSON', operation='fixture', contract={'result': 'object'}, inputs={'source': 'all'}, instruction='Keep sources.')
    expected = port.prepare_call(**args)
    port._call(**args)
    assert model.sent == expected
    minimal = port.prepare_call(**args, include_context=False)
    assert 'direction_feedback' not in json.loads(minimal['prompt'])
    assert 'research_goal' not in json.loads(minimal['prompt'])
    assert json.loads(expected['prompt'])['direction_feedback'] == model.direction_feedback()


def test_composite_preflight_stop_is_durable_without_dispatch_or_format_repair(tmp_path, monkeypatch):
    import control_fixture as f
    from test_agent_context_v5 import _v4_fixture
    from edara.agent.research_memory import CAPSULE_V5_CODEC
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    from edara.agent.proposal_composition import PartCapacityUnavailable
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True)
        def stop(_):
            raise PartCapacityUnavailable('Complete reviewed sources exceed the inherited input allowance.')
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = stop
        loop.step(created_at=f.NOW, policy_model=policy)
        status = loop.status()
        assert status['status'] == 'paused'
        assert status['reason_code'] == 'context_management_blocked'
        assert 'Complete reviewed sources' in json.dumps(status)
        assert proposer.sends == loop.model_ports[1].transport.sends == 0
        assert len(store.view().references('skill_invocations')) == 1
        assert not store.view().references('skill_executions')
        assert not store.view().references('output_feedback')
        assert store.verify()['verdict'] == 'passed'
