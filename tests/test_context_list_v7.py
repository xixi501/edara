import json
from types import SimpleNamespace

import pytest
from edara.agent import context_management as management
from edara.agent import context_list_batches as batches
from edara.agent import model_recovery, policy_input_context
from edara.agent.research_memory import context_query
from test_agent_context_list_batches import capacity_plan, capacity_view


@pytest.mark.parametrize('version', ['context-manager/v3', 'context-manager/v7'])
def test_same_partitions_and_complete_scientific_input(monkeypatch, version):
    plan = capacity_plan(8, shared_size=200, item_size=100)
    view, ref = capacity_view(monkeypatch, plan)
    old_routes = management.management_routes(view, ref, plan)
    monkeypatch.setattr(management, 'document', lambda _: {'required_sources': []})
    old = batches.request_context(view, ref, plan, 'context.continue_batch')
    plan['implementation'] = version
    plan['snapshot'] = {'wire_encoding': 'utf8-structured/v1'}
    monkeypatch.setattr(management, 'document', lambda _: {'required_sources': []})
    assert management.management_routes(view, ref, plan) == old_routes
    new = batches.request_context(view, ref, plan, 'context.continue_batch')
    assert json.loads(context_query(old)) == json.loads(context_query(new))
    if version == 'context-manager/v7':
        assert new['wire_encoding'] == plan['snapshot']['wire_encoding']
        assert len(new['messages'][1]['content']) < len(old['messages'][1]['content'])


@pytest.mark.parametrize('version', ['v4', 'v5'])
def test_old_prepared_skill_retains_original_management(version):
    prepared = {'invocation': {'capability_id': 'evidence.relation.review'}, 'skill_spec': {'skill_version': version}}
    assert management.list_implementation(prepared) == ('context-manager/v7' if version == 'v5' else 'context-manager/v3')


def test_auto_only_unique_mechanical_action_and_no_pending_policy(monkeypatch):
    monkeypatch.setattr(policy_input_context, 'pending_catalogues', lambda _: [])
    monkeypatch.setattr(model_recovery, 'active_calls', lambda _: [])
    plan = {'implementation': 'context-manager/v7'}
    split = {'capability_id': 'context.split', 'action_type': 'context_management'}
    view = SimpleNamespace()
    assert management.mechanical_action(view, plan, [split]) == split
    assert management.mechanical_action(view, plan, [split, split]) is None
    for cap in ['context.list_compact', 'context.summarize', 'evidence.relation.review']:
        assert management.mechanical_action(view, plan, [split | {'capability_id': cap}]) is None
    assert management.mechanical_action(view, {'implementation': 'context-manager/v3'}, [split]) is None
    monkeypatch.setattr(policy_input_context, 'pending_catalogues', lambda _: [{'saved': 'policy'}])
    assert management.mechanical_action(view, plan, [split]) is None


@pytest.mark.parametrize('phase', ['prepared', 'dispatched', 'received', 'unknown'])
def test_pending_policy_call_cannot_be_bypassed(monkeypatch, phase):
    monkeypatch.setattr(policy_input_context, 'pending_catalogues', lambda _: [])
    monkeypatch.setattr(model_recovery, 'active_calls', lambda _: [('call', {'phase': phase, 'request_ref': {}})])
    monkeypatch.setattr(management.ObjectRef, 'parse', staticmethod(lambda value: value))
    view = SimpleNamespace(read_object=lambda _: {'context_ref': {}, 'role': 'policy'})
    assert management.mechanical_action(view, {'implementation': 'context-manager/v7'}, [{'capability_id': 'context.continue_batch'}]) is None
