"""An explicit source repair remains reachable without approving downstream work."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from edara.agent import scientific_feasibility as science
from edara.agent import research_revision as revision


def setup(monkeypatch, *, historic=False, owner='engineering', target='method', explicit=True):
    from edara.agent import scientific_authority, scientific_dialogue, scientific_revision
    from edara.agent import output_feedback, research_autonomy, runtime
    method = {'sha256': 'a'*64}
    findings = [({'method': method}, None, [dict(owner=owner, code='retained-gap')])]
    request = dict(request_id='requested-method',schema_version=revision.SCHEMA if explicit else revision.SOURCE_SCIENTIFIC_SCHEMA,
                   target_ref=method if target=='method' else {'sha256':'b'*64})
    view = object()
    source = SimpleNamespace(view=view, source_manifest={'package_sources': {
        'agent/scientific_feasibility.py': 'old' if historic else 'current'}})
    from edara.agent.kernel_types import PreparedAgentTurn
    returned = PreparedAgentTurn(plan_node={},
        legal_actions=(dict(action_type='propose_plan_delta',capability_id='proposal.method.design'),),
        materials=(dict(capability_id='proposal.method.design',binding={'material_ids':['revision:requested-method']}),))
    seen = []
    kernel = SimpleNamespace(context=SimpleNamespace(store=source), _legal_id=lambda _: 'pause',
        prepare_revision_turn=lambda plan: seen.append(plan) or returned)
    monkeypatch.setattr(runtime, 'package_sources', lambda: {'agent/scientific_feasibility.py':'current'})
    monkeypatch.setattr(scientific_authority, 'enabled', lambda _: True)
    monkeypatch.setattr(science, 'enabled', lambda _: True)
    monkeypatch.setattr(science, 'candidates', lambda _: [])
    monkeypatch.setattr(output_feedback, 'repair_choices', lambda _: [])
    monkeypatch.setattr(scientific_dialogue, 'stop_findings', lambda _: [])
    monkeypatch.setattr(scientific_revision, 'findings', lambda _: findings)
    monkeypatch.setattr(revision, 'active_requests', lambda _: [request])
    monkeypatch.setattr(research_autonomy, 'derive_research_obligation_state', lambda _: {})
    monkeypatch.setattr(research_autonomy, 'obligation_state_sha256', lambda _: 'c'*64)
    plan = {'nodes':[dict(node_id='root', state='verified', capability_id='proposal.method.design')]}
    return kernel, plan, findings, request, returned, seen


def test_explicit_current_method_revision_uses_existing_route_without_clearing_findings(monkeypatch):
    kernel, plan, findings, request, returned, seen = setup(monkeypatch)
    before = deepcopy((findings, request))
    assert science.prepare_turn(kernel, plan) == returned
    assert seen == [plan] and (findings, request) == before


@pytest.mark.parametrize('options', [dict(historic=True), dict(owner='budget'), dict(target='experiment'), dict(explicit=False)])
def test_old_menu_budget_or_unrelated_revision_keeps_stop(monkeypatch, options):
    kernel, plan, findings, request, returned, seen = setup(monkeypatch, **options)
    turn = science.prepare_turn(kernel, plan)
    assert not seen
    assert turn.diagnostics['scientific_stop_findings'] == findings[0][2]
    assert [a['action_type'] for a in turn.legal_actions] == ['pause']


def test_missing_or_ambiguous_revision_does_not_open_route(monkeypatch):
    kernel, plan, findings, request, _, seen = setup(monkeypatch)
    for requests in ([], [request, request]):
        monkeypatch.setattr(revision, 'active_requests', lambda _: requests)
        assert science.prepare_turn(kernel, plan).diagnostics['scientific_stop_findings'] == findings[0][2]
    assert not seen


@pytest.mark.parametrize('kind', ['none','unrelated_auto','downstream_auto','unrelated_material','downstream_material'])
def test_request_does_not_expose_unrelated_native_work(monkeypatch, kind):
    from dataclasses import replace
    kernel, plan, findings, request, turn, _ = setup(monkeypatch)
    if kind=='none':turn=None
    elif kind.endswith('_auto'):
        capability='subject.api.collect' if kind=='downstream_auto' else 'proposal.method.design'
        turn=replace(turn,auto_action=dict(capability_id=capability,plan_node_id='unrelated'))
        monkeypatch.setattr(revision,'node_request',lambda *_:dict(request_id='someone-else'))
    else:
        capability='proposal.experiment.design' if kind=='downstream_material' else 'proposal.method.design'
        turn=replace(turn,materials=(dict(capability_id=capability,
            binding={'material_ids':['revision:someone-else']}),))
    kernel.prepare_revision_turn=lambda _:turn
    assert science.prepare_turn(kernel, plan).diagnostics['scientific_stop_findings']==findings[0][2]


def test_selected_method_action_keeps_exact_request_owner(monkeypatch):
    from dataclasses import replace
    kernel, plan, _, request, turn, _ = setup(monkeypatch)
    turn=replace(turn,auto_action=dict(capability_id='proposal.method.design',plan_node_id='owned'))
    kernel.prepare_revision_turn=lambda _:turn
    monkeypatch.setattr(revision,'node_request',lambda *_:request)
    assert science.prepare_turn(kernel,plan) is turn


@pytest.mark.parametrize('current,owned', [(True,True),(False,True),(True,False)])
def test_failed_method_uses_only_its_existing_bounded_repair(monkeypatch,current,owned):
    import json
    from edara.agent import output_feedback
    kernel, plan, findings, request, _, _ = setup(monkeypatch)
    kernel.prepare_revision_turn=lambda _:None
    if not current:
        kernel.context.store.source_manifest['package_sources']['agent/scientific_feasibility.py']='6f503eb464dc0c95318ddb0b6c32ed08bd646ff016e0ff8d7ee3dfcddde34676'
    node=dict(node_id='node-repair',capability_id='proposal.method.design',dependencies=[],state='pending')
    draft=dict(action_type='propose_plan_delta',capability_id=node['capability_id'],plan_node_id=node['node_id'],
        description='Existing bounded repair.\n<node>\n'+json.dumps(node)+'\n</node>\n<materials>\n["repair:failed"]\n</materials>')
    monkeypatch.setattr(output_feedback,'repair_choices',lambda _:[draft])
    monkeypatch.setattr(revision,'feedback_request',lambda *_:request if owned else dict(request_id='someone-else'))
    turn=science.prepare_turn(kernel,plan)
    if current and owned:
        assert turn.materials[0]['binding']['material_ids']==['repair:failed']
        assert {a['capability_id'] for a in turn.legal_actions}=={'proposal.method.design','agent.control.pause'}
    else:
        assert turn.diagnostics['scientific_stop_findings']==findings[0][2]


@pytest.mark.parametrize('saved,owned,blocked', [
    ('current',True,False),('current',False,False),('current',True,True),
    ('74b08cd1d3215358ec7655eaae5f4652467c51cc734a1aa4b39c8779a060e068',True,False)])
def test_policy_selected_repair_executes_only_with_current_owned_unblocked_binding(monkeypatch,saved,owned,blocked):
    from edara.agent import preparation_planning
    kernel, plan, findings, request, _, _ = setup(monkeypatch)
    kernel.prepare_revision_turn=lambda _:None
    kernel.context.store.source_manifest['package_sources']['agent/scientific_feasibility.py']=saved
    kernel.context.store.view=SimpleNamespace(get=lambda collection,key:dict(feedback_id='failed'))
    plan['nodes'].append(dict(node_id='node-repair-selected',state='ready',capability_id='proposal.method.design'))
    monkeypatch.setattr(revision,'feedback_request',lambda *_:request if owned else None)
    monkeypatch.setattr(revision,'node_request',lambda *_:request if owned else None)
    monkeypatch.setattr(preparation_planning,'node_blockers',lambda *_:['blocked'] if blocked else [])
    turn=science.prepare_turn(kernel,plan)
    if saved=='current' and owned and not blocked:
        assert turn.auto_action['plan_node_id']=='node-repair-selected'
        assert turn.auto_rule_id=='policy-selected-revision-repair-v1'
        assert not turn.legal_actions
    else:
        assert turn.diagnostics['scientific_stop_findings']==findings[0][2]
