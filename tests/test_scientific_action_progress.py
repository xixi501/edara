from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent import scientific_action_progress as progress
from edara.agent.research_work_policy import FULL_POLICY
from edara.agent.proposal_contracts import build_proposal_review_round_v1, build_proposal_review_budget_v2, ZERO_SHA256
from edara.agent.store_v2 import StateRef
from edara.errors import ArtifactValidationError


def test_repeated_action_leaves_policy_alternatives(monkeypatch):
    from edara.agent import execution_state, research_work_policy, proposal_capability_routing as routing
    from test_joint_proposal_control import execution, plan_node
    from edara.agent.proposal_contracts import build_proposal_issue_from_finding, build_proposal_issue_ledger
    from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY
    issue = build_proposal_issue_from_finding(dict(rule_id='experiment_unidentifiable', evidence_ids=[],
        message='The primary contrast remains confounded.'), candidate_sha256='a'*64)
    ledger = build_proposal_issue_ledger(candidate_sha256='a'*64, review_sha256='b'*64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='c'*64, issues=[issue])
    artifacts = {'a'*64:{'claim':'fixed'}, 'b'*64:{'metric':{'threshold':0.5}}, 'c'*64:ledger}
    view = SimpleNamespace(state_ref=StateRef('fixture',1,'a'*64), get=lambda collection,key:artifacts.get(key))
    inputs = dict(candidate_sha256='a'*64, method_sha256='b'*64, ledger_sha256='c'*64, strategy_code=2)
    prior = execution('old', 'proposal.design.revise', {}, inputs)
    review = execution('review', 'proposal.design.review', dict(accepted=False,ledger_sha256='c'*64), {})
    monkeypatch.setattr(progress, 'effective', lambda *_:FULL_POLICY)
    monkeypatch.setattr(research_work_policy, 'effective', lambda *_:FULL_POLICY)
    monkeypatch.setattr(execution_state, 'read_skill_executions', lambda _:[prior,review])
    monkeypatch.setattr(routing, 'execution_history', lambda _:[prior,review])
    assert progress.repeated(view,'proposal.design.revise',inputs)
    assert progress.repeated(view,'proposal.design.revise',dict(inputs,strategy_code=1)) is None
    monkeypatch.setattr('edara.agent.proposal_consumer.joint', lambda _:False)
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.workspace = SimpleNamespace(read_json=lambda _:ledger)
    coordinator.prepare_invocation = lambda ctx,n: dict(inputs,strategy_code=1 if 'method' in n['node_id'] else 0 if 'narrow' in n['node_id'] else 2)
    coordinator.result_cycle_choices = lambda _:[]
    coordinator.progression_choices = lambda _:[]
    context = SimpleNamespace(store=SimpleNamespace(view=view), task_root={'allowed_capabilities':['proposal.design.revise']},
        plan={'nodes':[plan_node('review','proposal.design.review'), plan_node('old','proposal.design.revise'),
            dict(plan_node('blocked','proposal.design.revise',['review']),state='ready'),
            dict(plan_node('child','proposal.design.review',['blocked']),state='pending')]})
    choices = coordinator.joint_review_choices(context)
    assert len(choices) == 2
    assert any('revise-method-' in c['plan_node_id'] for c in choices)
    assert all('revise-experiment-' not in c['plan_node_id'] for c in choices)
    artifacts['b'*64]['metric']['threshold'] = 0.7
    # A new artifact identity carries actual changed method parameters.
    artifacts['d'*64] = {'metric':{'threshold':0.9}}
    assert progress.repeated(view,'proposal.design.revise',dict(inputs,method_sha256='d'*64)) is None


def test_continuing_rounds_preserve_counts_and_legacy_ceiling():
    fields = dict(review_ledger_sha256='1'*64,response_sha256s=['2'*64],candidate_sha256='3'*64,
        purpose='exploration',user_constraints=[],review_scope=['experiment'],dispute_fingerprints=['4'*64],
        source_state_ref=StateRef('fixture',1,'a'*64).as_dict(),round_number=5,cumulative_budget=5,
        revision_sha256='5'*64,reviewer_receipt_sha256='6'*64)
    with pytest.raises(ArtifactValidationError):
        build_proposal_review_round_v1(**fields)
    record = build_proposal_review_round_v1(**fields, work_policy=FULL_POLICY)
    assert record['schema_version'] == 'edara.proposal-review-round/v2' and record['round_number'] == 5
    budget = build_proposal_review_budget_v2(previous_budget_sha256='7'*64,candidate_sha256='3'*64,
        purpose='exploration',user_constraints=[],source_state_ref=fields['source_state_ref'],
        dispute_fingerprint='4'*64,round_sha256='8'*64,paired_round=5,reviewer_response_count=1,
        cumulative_budget=5,ledger_sha256='1'*64,reviewer_receipt_sha256='6'*64,
        reopen_fact_sha256=ZERO_SHA256,work_policy=FULL_POLICY)
    assert budget['paired_round'] == 5 and budget['schema_version'] == 'edara.proposal-review-budget/v3'


def _statement_progress_fixture(monkeypatch):
    from edara.agent import execution_state
    from edara.agent.runtime import package_sources
    gaps = {'old': dict(atom_id='atom', required_relation='extension_transfer', description='transfer',
                       status='open', gap_id='old', graph_sha256='a'*64, exhausted_query_ids=[])}
    gaps['new'] = dict(gaps['old'], gap_id='new', graph_sha256='b'*64, exhausted_query_ids=['q'])
    view = SimpleNamespace(source_manifest={'package_sources':dict(package_sources())},
        get=lambda collection,key:gaps.get(key) if collection == 'research_artifacts' else None)
    inputs = dict(atom_set_sha256='a'*64, evidence_plan_sha256='b'*64,
        parsed_index_sha256='c'*64, parsed_index_sha256s=['c'*64], evidence_gap_sha256='old')
    history = [dict(skill_invocation=dict(invocation_id='prior',capability_id='evidence.statement.extract',inputs=inputs),
                    skill_result=dict(status='completed',outputs={'statement_count':0}))]
    monkeypatch.setattr(progress,'effective',lambda *_:FULL_POLICY)
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda _:history)
    return view, inputs, gaps, history


def test_statement_progress_ignores_only_gap_provenance(monkeypatch):
    view, inputs, gaps, history = _statement_progress_fixture(monkeypatch)
    current = dict(inputs,evidence_gap_sha256='new')
    result = progress.repeated(view,'evidence.statement.extract',current)
    assert result['source_invocation_id'] == 'prior'
    # A changed source pool, plan, atom binding or scientific need is new work.
    for key in ('parsed_index_sha256','atom_set_sha256','evidence_plan_sha256'):
        assert progress.repeated(view,'evidence.statement.extract',dict(current,**{key:'d'*64})) is None
    assert progress.repeated(view,'evidence.statement.extract',dict(current,parsed_index_sha256s=['c'*64,'d'*64])) is None
    gaps['new']['description'] = 'Renamed same need'
    assert progress.repeated(view,'evidence.statement.extract',current) is not None
    for key in ('atom_id','required_relation'):
        original = gaps['new'][key]
        gaps['new'][key] = 'different'
        assert progress.repeated(view,'evidence.statement.extract',current) is None
        gaps['new'][key] = original
    assert progress.repeated(view,'evidence.statement.extract',dict(current,evidence_gap_sha256='0'*64)) is None


def test_statement_progress_preserves_frozen_source_and_failed_attempts(monkeypatch):
    view, inputs, gaps, history = _statement_progress_fixture(monkeypatch)
    current = dict(inputs,evidence_gap_sha256='new')
    saved = deepcopy(history)
    view.source_manifest['package_sources']['agent/scientific_action_progress.py'] = '0'*64
    assert progress.repeated(view,'evidence.statement.extract',current) is None
    from edara.agent.runtime import package_sources
    view.source_manifest['package_sources'] = package_sources()
    history[0]['skill_result']['status'] = 'failed'
    history[0]['skill_result']['reason_code'] = 'model_output_invalid'
    assert progress.repeated(view,'evidence.statement.extract',current) is None
    history[:] = saved
    monkeypatch.setattr(progress,'effective',lambda *_:None)
    assert progress.repeated(view,'evidence.statement.extract',current) is None
    assert history == saved
