"""Admission routing regressions; all evidence and model outputs are offline fixtures."""
from types import SimpleNamespace

import pytest

from edara.agent import evidence_planning, execution_state, research_capability_routing, run_control
from edara.agent.discovery_planning import proposal_recovery_nodes
from edara.agent.research_kernel import ResearchEvidenceAgentKernel
from edara.agent.research_evidence_skills import (
    ATOM_FOCUS_CAPABILITY, EVIDENCE_QUERY_CAPABILITY, EVIDENCE_GRAPH_CAPABILITY,
    EVIDENCE_COVERAGE_CAPABILITY, QUERY_PLAN_CAPABILITY,
)
from edara.agent.store_v2 import ObjectRef


@pytest.fixture
def admission(monkeypatch):
    def ref(kind, char):
        return ObjectRef('fixture', kind, 'fixture/v1', char * 64, 1)
    graph_ref, coverage_ref, attempt_ref, execution_ref = [
        ref(kind, char) for kind, char in [('graph', 'a'), ('coverage', 'b'),
                                         ('attempt', 'c'), ('execution', 'd')]]
    def node(name, capability, dependencies=(), state='verified'):
        return dict(node_id=name, capability_id=capability, dependencies=list(dependencies), state=state)
    root = 'node-evidence-supplement-current'
    plan = dict(nodes=[node('focus', ATOM_FOCUS_CAPABILITY), node('query', EVIDENCE_QUERY_CAPABILITY),
        node(root, QUERY_PLAN_CAPABILITY), node('graph', EVIDENCE_GRAPH_CAPABILITY, [root]),
        node('coverage', EVIDENCE_COVERAGE_CAPABILITY, ['graph'], 'invalidated')])
    history = [dict(skill_invocation=dict(plan_node_id=name, capability_id=capability),
                    skill_result=dict(status='completed', outputs={field: sha}))
        for name, capability, field, sha in [('focus', ATOM_FOCUS_CAPABILITY, 'focus_portfolio_sha256', 'e'*64),
            ('query', EVIDENCE_QUERY_CAPABILITY, 'evidence_plan_sha256', 'f'*64)]]
    graph = dict(focus_portfolio_sha256='e'*64)
    execution = dict(skill_invocation=dict(inputs=dict(evidence_graph_sha256='a'*64,
        evidence_plan_sha256='f'*64)), skill_result=dict(status='completed'))
    attempt = dict(plan_node_id='coverage', output_artifacts=[coverage_ref.as_dict()],
        source_state_ref=dict(sequence=10), source_execution=execution_ref.as_dict(),
        result=dict(state='rejected', reason_code='evidence_coverage_gap_requires_plan_revision'))
    objects = {graph_ref.sha256: graph, attempt_ref.sha256: attempt}
    view = SimpleNamespace(read_object=lambda r: objects[r.sha256],
        references=lambda _: [('attempt', attempt_ref)])
    store = SimpleNamespace(view=view)
    context = SimpleNamespace(store=store, plan=plan)
    completion = dict(graph_ref=graph_ref.as_dict(), coverage_ref=coverage_ref.as_dict(),
        verdict=dict(status='accepted_with_open_questions'))
    monkeypatch.setattr(run_control, 'derive_completion', lambda _: completion)
    monkeypatch.setattr(run_control, 'control_config', lambda _: dict(target='design_ready'))
    monkeypatch.setattr(research_capability_routing, 'execution_history', lambda _: history)
    monkeypatch.setattr(execution_state, 'read_skill_execution', lambda *_: execution)
    # Neither bounded counter has triggered. Query revisions remain zero.
    monkeypatch.setattr(evidence_planning, 'supplementation_exhausted', lambda _: False)
    return SimpleNamespace(kernel=ResearchEvidenceAgentKernel(context), plan=plan, graph=graph,
        execution=execution, attempt=attempt, completion=completion, history=history, store=store)


def test_current_gap_admits_before_query_exhaustion(admission):
    assert 'graph' in proposal_recovery_nodes(admission.plan)
    assert 'coverage' not in proposal_recovery_nodes(admission.plan)
    action = admission.kernel._evidence_admission(admission.plan)
    assert action['action_id'] == 'agent.proposal.admit'
    assert action['capability_id'] == 'agent.completion.review'


@pytest.mark.parametrize('mismatch', ['graph', 'focus', 'plan', 'branch', 'reason', 'unfinished'])
def test_unrelated_or_unfinished_coverage_cannot_admit(admission, mismatch):
    if mismatch == 'graph':
        admission.execution['skill_invocation']['inputs']['evidence_graph_sha256'] = '0'*64
    elif mismatch == 'focus':
        admission.graph['focus_portfolio_sha256'] = '0'*64
    elif mismatch == 'plan':
        admission.execution['skill_invocation']['inputs']['evidence_plan_sha256'] = '0'*64
    elif mismatch == 'branch':
        admission.plan['nodes'][3]['dependencies'] = []
    elif mismatch == 'reason':
        admission.attempt['result']['reason_code'] = 'unrelated_failure'
    else:
        admission.execution['skill_result']['status'] = 'failed'
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_missing_active_graph_cannot_admit(admission, monkeypatch):
    def unavailable(_):
        raise run_control.CompletionMaterialsUnavailable('Completion requires one active graph.')
    monkeypatch.setattr(run_control, 'derive_completion', unavailable)
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_human_supplement_must_be_consumed(admission):
    admission.plan['nodes'][2]['node_id'] = 'node-human-supplement-current'
    admission.plan['nodes'][3]['dependencies'] = ['node-human-supplement-current']
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_independent_evidence_rejection_is_not_bypassed(admission):
    admission.completion['verdict']['status'] = 'rejected'
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_query_exhaustion_does_not_admit_an_old_focus(admission, monkeypatch):
    monkeypatch.setattr(evidence_planning, 'supplementation_exhausted', lambda _: True)
    admission.graph['focus_portfolio_sha256'] = '0'*64
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_existing_query_exhaustion_fallback_keeps_current_scope(admission, monkeypatch):
    monkeypatch.setattr(evidence_planning, 'supplementation_exhausted', lambda _: True)
    admission.plan['nodes'][3]['dependencies'] = []
    assert admission.kernel._evidence_admission(admission.plan)['action_id'] == 'agent.proposal.admit'


def test_frozen_kernel_preserves_original_missing_admission(admission):
    admission.store.source_manifest = {'package_sources': {'agent/research_kernel.py': '0'*64}}
    assert admission.kernel._evidence_admission(admission.plan) is None


def test_current_kernel_uses_scoped_admission(admission):
    from edara.agent.runtime import package_sources
    admission.store.source_manifest = {'package_sources': package_sources()}
    assert admission.kernel._evidence_admission(admission.plan)['action_id'] == 'agent.proposal.admit'


@pytest.mark.parametrize('legacy', [False, True])
def test_completed_evidence_menu_with_failed_resource_history(admission, monkeypatch, legacy):
    from edara.agent import (direction_feedback, output_feedback, research_design,
        research_revision, policy_evidence_need, task_control, discovery_planning,
        atomization_planning)
    from edara.agent.runtime import package_sources
    kernel = admission.kernel
    admission.plan['nodes'][2]['node_id'] = 'completed-query'
    admission.plan['nodes'][3]['dependencies'] = ['completed-query']
    admission.plan['nodes'][4]['state'] = 'verified'
    admission.plan['nodes'].append(dict(node_id='failed-resource', capability_id='resource.select',
        dependencies=[], state='failed'))
    admission.plan.update(schema_version='edara.agent-plan-graph/v1', plan_id='admission-plan',
        revision=1, previous_plan=None, authority='agent', created_at='2026-10-10T00:00:00Z')
    for node in admission.plan['nodes']:
        node.update(compatibility_stage_hint=None, legacy_step_id=None)
    admission.completion['verdict']['status'] = 'accepted'
    admission.store.source_manifest = {'package_sources': package_sources() | (
        {'agent/research_kernel.py': 'f4aefe50ca0e7e1383893d0b491e736ede19beaee2b872c73f7229c6616b4e20'}
        if legacy else {})}
    monkeypatch.setattr(kernel, 'prepare_context_management_turn', lambda _: None)
    monkeypatch.setattr(kernel, 'prepare_revision_turn', lambda _: None)
    monkeypatch.setattr(direction_feedback, 'prepare_direction_turn', lambda *_: None)
    monkeypatch.setattr(output_feedback, 'repair_choices', lambda _: [])
    monkeypatch.setattr(research_design, 'choices', lambda _: [])
    monkeypatch.setattr(evidence_planning, 'active_supplementation', lambda _: False)
    monkeypatch.setattr(research_revision, 'supplementing', lambda _: False)
    monkeypatch.setattr(policy_evidence_need, 'feedback', lambda _: [])
    monkeypatch.setattr(discovery_planning, 'active_discovery', lambda _: False)
    monkeypatch.setattr(atomization_planning, 'active_atomization', lambda *_, **__: False)
    monkeypatch.setattr(task_control, 'direction_control_options', lambda *_, **__: [])
    assert kernel._evidence_admission(admission.plan) is not None
    turn = kernel.prepare_turn(plan=admission.plan)
    offered = [a['action_id'] for a in turn.legal_actions]
    assert ('agent.proposal.admit' in offered) is not legacy
    assert admission.plan['nodes'][-1]['state'] == 'failed'
