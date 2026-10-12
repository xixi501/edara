"""Targeted progress and reuse are engineering decisions, not science scores."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from edara.agent import evidence_planning as planning
from edara.agent import scientific_action_progress as progress
from edara.agent.research_evidence_contracts import (
    build_evidence_statement, build_evidence_relation, build_evidence_graph,
    build_evidence_coverage,
)
from edara.agent.skill_contracts import canonical_sha256 as digest
from proposal_fixture import MemoryWorkspace, REVIEWER_IDENTITY


def observation(workspace, *, atom='atom-a', relation='bounds', prose='Source boundary.', receipt='c'*64,
                document='a'*64):
    quote = 'This source establishes a boundary.'
    statement = build_evidence_statement(candidate_id='paper-a', parsed_paper_sha256='b'*64,
        chunk_id='chunk-a', document_text_sha256=document, statement=prose, qualifiers=[],
        exact_quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), char_start=0,
        char_end=len(quote))
    statement_sha = workspace.write_json(statement)['sha256']
    item = build_evidence_relation(target_atom_id=atom, statement_sha256=statement_sha,
        requested_need={'bounds':'boundary_condition', 'extends':'extension_transfer',
            'contradicts':'conflict_failure'}[relation], relation=relation, status='accepted',
        quote_location_accurate=True, proposition_supported=True, condition_mechanism_sufficient=True,
        cross_sentence_complete=True, reason_code='synthetic_observation',
        reviewer_identity=REVIEWER_IDENTITY, reviewer_receipt_sha256=receipt)
    return workspace.write_json(item)['sha256'], statement_sha


def coverage(workspace, rows, *, target=True):
    graph = build_evidence_graph(focus_portfolio_sha256='d'*64,
        statement_sha256=sorted({s for _, s in rows}), accepted_relation_sha256=[r for r, _ in rows])
    graph_sha = workspace.write_json(graph)['sha256']
    relations = sorted({workspace.read_json(r)['relation'] for r, _ in rows
                        if workspace.read_json(r)['target_atom_id'] == ('atom-a' if target else 'atom-b')})
    value = build_evidence_coverage(graph_sha256=graph_sha, items=[dict(
        atom_id='atom-a' if target else 'atom-b', required_relations=['direct_validation'],
        accepted_relations=relations, complete=False)], open_gap_sha256=[])
    return workspace.write_json(value)['sha256']


def targeted_context(monkeypatch):
    from edara.agent import condition_aware_proposal, research_capability_routing, policy_evidence_need
    workspace, history = MemoryWorkspace(), []
    gap = dict(atom_id='atom-a', required_relation='direct_validation')
    monkeypatch.setattr(condition_aware_proposal, 'composition_enabled', lambda _: True)
    monkeypatch.setattr(policy_evidence_need, 'developing_pending', lambda _: False)
    monkeypatch.setattr(planning, 'current_gap', lambda _: gap)
    monkeypatch.setattr(research_capability_routing, 'execution_history', lambda _: history)
    context = SimpleNamespace(store=SimpleNamespace(view=object()), workspace=workspace)

    def inspect(rows, **kwargs):
        sha = coverage(workspace, rows, **kwargs)
        history.append(dict(skill_invocation=dict(capability_id=planning.EVIDENCE_COVERAGE_CAPABILITY),
            skill_result=dict(status='completed', outputs=dict(coverage_sha256=sha))))
        return planning.supplementation_exhausted(context)
    return workspace, gap, inspect


def test_only_target_source_progress_resets_the_supplement_limit(monkeypatch):
    workspace, gap, inspect = targeted_context(monkeypatch)
    bound = observation(workspace)
    assert not inspect([bound])
    # A different atom does not solve this task, even if its source is new.
    other = observation(workspace, atom='atom-b', document='e'*64)
    assert not inspect([bound, other])
    # Nor does transfer evidence answer the target's validation question.
    extension = observation(workspace, relation='extends', document='f'*64)
    assert inspect([bound, other, extension])
    # Counterevidence can change the decision without closing a support gap.
    counter = observation(workspace, relation='contradicts', document='1'*64)
    assert not inspect([bound, counter])
    assert gap['required_relation'] == 'direct_validation'


def test_rewording_and_new_receipts_are_not_new_evidence(monkeypatch):
    workspace, _, inspect = targeted_context(monkeypatch)
    assert not inspect([observation(workspace)])
    assert not inspect([observation(workspace, prose='Same boundary, new wording.', receipt='4'*64)])
    assert inspect([observation(workspace, prose='Rephrased again.', receipt='5'*64)])


def test_inspections_for_other_targets_do_not_exhaust_this_need(monkeypatch):
    workspace, _, inspect = targeted_context(monkeypatch)
    assert not inspect([observation(workspace)])
    for _ in range(3):
        assert not inspect([observation(workspace, atom='atom-b')], target=False)


@pytest.mark.parametrize('boundary', [planning.ATOM_FOCUS_CAPABILITY, planning.EVIDENCE_QUERY_CAPABILITY])
def test_real_replacement_need_starts_new_supplementation_window(monkeypatch, boundary):
    from edara.agent import research_capability_routing
    from edara.agent.research_evidence_contracts import build_evidence_gap
    workspace, gap, inspect = targeted_context(monkeypatch)
    unrelated = [observation(workspace, atom='atom-b')]
    assert not inspect(unrelated)
    assert inspect(unrelated)
    history = research_capability_routing.execution_history(None)
    context = SimpleNamespace(store=SimpleNamespace(view=object()), workspace=workspace)
    for index in range(3):
        value = build_evidence_gap(**gap, description=f'Reworded need {index}', graph_sha256='a'*64, status='open')
        sha = workspace.write_json(value)['sha256']
        history.append(dict(skill_invocation=dict(capability_id=planning.QUERY_PLAN_CAPABILITY,
            inputs=dict(evidence_gap_sha256=sha)), skill_result=dict(status='completed')))
    assert planning.evidence_gap_query_revision_count(context, gap) == 3
    replacement = dict(skill_invocation=dict(capability_id=boundary), skill_result=dict(status='failed'))
    history.append(replacement)
    assert planning.supplementation_exhausted(context)
    replacement['skill_result']['status'] = 'completed'
    assert planning.evidence_gap_query_revision_count(context, gap) == 0
    assert not inspect(unrelated)
    assert inspect(unrelated)


def reuse_fixture(monkeypatch):
    from edara.agent import condition_aware_proposal, plan_state
    from test_scientific_action_progress import _statement_progress_fixture
    view, inputs, gaps, history = _statement_progress_fixture(monkeypatch)
    monkeypatch.setattr(condition_aware_proposal, 'composition_enabled', lambda _: True)
    node = dict(node_id='producer', state='verified', dependencies=['source'])
    source = dict(node_id='source', state='verified', dependencies=[])
    monkeypatch.setattr(plan_state, 'read_plan', lambda _: dict(nodes=[node, source]))
    refs = {'e'*64: object()}
    view.reference = lambda _, sha: refs.get(sha)
    call, result = history[0]['skill_invocation'], history[0]['skill_result']
    call.update(plan_node_id='producer', skill_spec_sha256='f'*64)
    result['output_artifact_sha256'] = ['e'*64]
    invocation = dict(skill_spec_sha256='f'*64)
    return view, inputs, gaps, history, node, source, refs, invocation


@pytest.mark.parametrize('change', ['contract', 'producer', 'dependency', 'artifact', 'need', 'source', 'plan'])
def test_reuse_requires_live_outputs_and_identical_scientific_inputs(monkeypatch, change):
    view, inputs, gaps, history, node, source, refs, invocation = reuse_fixture(monkeypatch)
    current = dict(inputs, evidence_gap_sha256='new')
    before = deepcopy(history)
    assert progress.repeated(view, 'evidence.statement.extract', current, invocation=invocation)
    assert history[0]['skill_result']['outputs']['statement_count'] == 0  # Empty valid output is reusable.
    if change == 'contract': invocation['skill_spec_sha256'] = '1'*64
    elif change == 'producer': node['state'] = 'retired'
    elif change == 'dependency': source['state'] = 'invalidated'
    elif change == 'artifact': refs.clear()
    elif change == 'need': gaps['new']['description'] = 'A different transfer boundary question'
    elif change == 'source': current['parsed_index_sha256'] = '2'*64
    else: current['evidence_plan_sha256'] = '3'*64
    assert progress.repeated(view, 'evidence.statement.extract', current, invocation=invocation) is None
    assert history == before


def test_frozen_statement_guard_identity_remains_enabled():
    view = SimpleNamespace(source_manifest={'package_sources':{
        'agent/scientific_action_progress.py':'d9396bd45228766006fdccc18951248f22794db29b019c2a827d8fb3f68895f6'}})
    assert progress.statement_progress_enabled(view)
