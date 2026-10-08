"""A completed negative discussion remains an immutable dependency, not a failed delivery."""
import json
from copy import deepcopy
import pytest
from edara.agent import discovery_planning as planning, plan_state, execution_state, direction_feedback
from edara.agent.contracts import validate_plan_nodes


def node(key,cap,state,deps=()):
    return dict(node_id=key,capability_id=cap,state=state,dependencies=list(deps),
        compatibility_stage_hint=None,legacy_step_id=None)


def selected(key,cap,deps):
    value=dict(node_id=key,capability_id=cap,state='pending',dependencies=deps)
    return dict(selected_action=dict(description='<node>\n'+json.dumps(value)+'\n</node>'),
        policy_decision=dict(schema_version='edara.agent-policy-decision/v2',add_nodes=[value]))


@pytest.mark.parametrize('cap',['science.respond','science.clarify','science.adjudicate'])
def test_next_dialogue_preserves_completed_negative_dependency_chain(monkeypatch,cap):
    nodes=[node('root','science.define','verified'),node('prior',cap,'failed',['root']),
        node('answer','science.clarify' if cap!='science.clarify' else 'science.respond','failed',['prior'])]
    original=deepcopy(nodes)
    history=[dict(skill_invocation=dict(capability_id=cap,plan_node_id='prior'),
        skill_result=dict(status='completed',outputs=dict(passed=False)))]
    monkeypatch.setattr(plan_state,'read_plan',lambda view:dict(nodes=nodes))
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda view:history)
    monkeypatch.setattr(direction_feedback,'planning_materials',lambda *args:[])
    result=planning.plan_nodes(object(),selected('next',cap,['answer']))
    assert validate_plan_nodes(result)==sorted(result,key=lambda n:n['node_id'])
    assert result[:3]==original and nodes==original
    assert result[-1]['state']=='ready'
    assert history[0]['skill_result']['outputs']['passed'] is False


def test_format_failure_is_still_retired_and_explicit_retirement_is_preserved(monkeypatch):
    cap='science.respond'
    nodes=[node('root','science.define','verified'),node('bad-format',cap,'failed',['root'])]
    monkeypatch.setattr(plan_state,'read_plan',lambda view:dict(nodes=nodes))
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda view:[dict(
        skill_invocation=dict(capability_id=cap,plan_node_id='bad-format'),
        skill_result=dict(status='failed',outputs={}))])
    monkeypatch.setattr(direction_feedback,'planning_materials',lambda *args:[])
    result=planning.plan_nodes(object(),selected('repair',cap,['root']))
    assert result[1]['state']=='superseded'
    assert validate_plan_nodes(result)==sorted(result,key=lambda n:n['node_id'])
    explicit=planning._retire_plan_nodes(nodes,retire={'bad-format'},selected_capability=cap,
        retirable_capabilities=set(),preserve_completed={'bad-format'})
    assert explicit[1]['state']=='superseded'
