from copy import deepcopy

import pytest

from edara.agent import proposal_conditions as c, proposal_rubrics as r, proposal_delivery as d
from edara.agent.condition_aware_proposal import CONFIG_V2
from edara.agent.proposal_condition_runtime import (ConditionedComposeSkill, ConditionedSelectSkill,
    CANDIDATE_FIELDS, COMPARISON_FIELDS, ZERO, build_candidates)
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
from edara.agent.proposal_skills import MethodDesignSkill
from edara.agent.proposal_delivery_skills import ResearchProposalPlanSkill
from edara.agent.runtime_config import template, validate_config
from edara.agent.runtime import skill_specs
from edara.agent.store_v2 import StateStoreError
from edara.errors import ArtifactValidationError
from proposal_fixture import MemoryWorkspace, PROPOSER_IDENTITY, REVIEWER_IDENTITY, FakeProposer, _execute
from test_condition_aware_runtime import CONFIG, Model, authored
from test_proposal_interactions import composition_bundle, composition_comparison_fields
from test_proposal_delivery import plan_for

COMPOSITION_CONFIG = dict(CONFIG, schema_version=CONFIG_V2)


def setup_composition():
    anchor, view, choices = composition_bundle()
    workspace = MemoryWorkspace()
    for value in (anchor, view): workspace.write_json(value)
    answer = dict(candidates=[authored({k: v for k, v in candidate.items() if k in CANDIDATE_FIELDS | {'interactions'}})
                             for candidate in choices['candidates']])
    proposer = ProposalModelProposer(Model(PROPOSER_IDENTITY, answer), PROPOSER_IDENTITY,
        rubrics=r.configuration(), condition_aware_proposal=COMPOSITION_CONFIG)
    output = _execute(ConditionedComposeSkill(workspace, proposer), dict(anchor_sha256=c.pc._digest(anchor),
        evidence_view_sha256=c.pc._digest(view), hypothesis_set_sha256=ZERO, comparison_sha256=ZERO))['outputs']
    return workspace, anchor, view, workspace.read_json(output['hypothesis_set_sha256']), proposer


def test_new_spec_versions_and_parent_input_are_explicit():
    config = template('proposal-prefix', proposal_rubrics=True)
    config['network']['mode'] = 'offline'
    config['condition_aware_proposal'] = COMPOSITION_CONFIG
    validate_config(config)
    specs = {s['capability_id']: s for s in skill_specs(config)}
    for capability in ('problem.anchor', 'hypothesis.compose', 'hypothesis.select', 'method.design'):
        assert specs['proposal.' + capability]['skill_version'] == 'condition-aware-v3'
    assert specs['proposal.experiment.design']['skill_version'] == 'research-proposal-v3'
    assert specs['proposal.design.review']['skill_version'] == 'research-proposal-review-v2'
    assert specs['proposal.hypothesis.select']['input_schema']['previous_comparison_sha256'] == 'sha256'


def test_second_candidate_comparison_reaches_method_and_plan_without_new_calls():
    workspace, anchor, view, choices, proposer = setup_composition()
    fields = composition_comparison_fields(anchor, view, choices)
    reviewer = ProposalModelReviewer(Model(REVIEWER_IDENTITY, {k: v for k, v in fields.items() if k in COMPARISON_FIELDS}),
        REVIEWER_IDENTITY, rubrics=r.configuration(), condition_aware_proposal=COMPOSITION_CONFIG)
    selected = _execute(ConditionedSelectSkill(workspace, reviewer), dict(anchor_sha256=c.pc._digest(anchor),
        evidence_view_sha256=c.pc._digest(view), hypothesis_set_sha256=c.pc._digest(choices), previous_comparison_sha256=ZERO))['outputs']
    candidate = workspace.read_json(selected['selected_candidate_sha256'])
    assert candidate['parent_candidate_id'] == choices['candidates'][1]['candidate_id']
    proposer.model.answer = authored(FakeProposer().design_method()[0])
    method_out = _execute(MethodDesignSkill(workspace, proposer), dict(candidate_sha256=c.pc._digest(candidate),
        evidence_view_sha256=c.pc._digest(view), hypothesis_set_sha256=selected['selected_hypothesis_set_sha256'],
        comparison_sha256=selected['comparison_sha256']))['outputs']
    method = workspace.read_json(method_out['method_sha256'])
    old_plan = plan_for(candidate, method, view)
    payload = {k: v for k, v in old_plan.items() if k in d.PAYLOAD_FIELDS}
    test = payload['condition_tests'][0]
    payload['condition_tests'] = [dict(test, use_id=u['use_id']) for u in candidate['material_uses']]
    payload['interaction_tests'] = [dict(from_use_id=a, to_use_id=b, **{k: v for k, v in test.items() if k != 'use_id'})
                                    for a, b in sorted(c.ordered_pairs(candidate['material_uses']))]
    answer = authored(payload)
    for row in answer['alignment']: row['paths'] = ['/research_question']
    proposer.model.answer = answer
    plan = _execute(ResearchProposalPlanSkill(workspace, proposer), dict(candidate_sha256=c.pc._digest(candidate),
        evidence_view_sha256=c.pc._digest(view), method_sha256=method_out['method_sha256'],
        comparison_sha256=selected['comparison_sha256'], experiment_scope='complete', scope_reason='Design only',
        policy_view_sha256='a' * 64, scope_state_ref_sha256='b' * 64))['outputs']
    artifact = workspace.read_json(plan['experiment_plan_sha256'])
    assert artifact['schema_version'] == d.PLAN_V2 and artifact['comparison_sha256'] == selected['comparison_sha256']
    for body in proposer.model.calls[1:]:
        assert body['inputs']['candidate'] == candidate
        assert body['inputs']['comparison'] == workspace.read_json(selected['comparison_sha256'])
    assert len(proposer.model.calls) == 3 and len(reviewer.model.calls) == 1
    assert not proposer.typed_method_parameters


def test_bundled_generated_alignment_failure_is_repairable_only_in_new_contract():
    anchor, view, choices = composition_bundle()
    values = [authored({k: v for k, v in candidate.items() if k in CANDIDATE_FIELDS | {'interactions'}})
              for candidate in choices['candidates']]
    bad = next(row for row in values[0]['alignment'] if row['criterion_id'] not in {'att-01', 'dat-01'})
    bad['claims'] = [dict(claim_path='/mechanism', evidence_ids=[], explanation='Invalid detailed mapping')]
    with pytest.raises(ArtifactValidationError, match='Detailed claim mappings'):
        build_candidates(dict(candidates=values), anchor=anchor, view=view, composition=True)
    from types import SimpleNamespace
    from edara.agent.output_feedback import validate_generated, ModelOutputError
    before = deepcopy(values)
    with pytest.raises(ModelOutputError, match='Detailed claim mappings'):
        validate_generated(SimpleNamespace(call_ids=['saved-call']),
            lambda: build_candidates(dict(candidates=values), anchor=anchor, view=view, composition=True))
    assert values == before
    for value in values: value['payload'].pop('interactions')
    with pytest.raises(StateStoreError, match='Detailed claim mappings'):
        build_candidates(dict(candidates=values), anchor=anchor, view=view)


def test_independent_select_does_not_require_author_paths(monkeypatch):
    import json
    from edara.agent.proposal_rubrics_native import validate_author_request
    monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda _, value: value)
    monkeypatch.setattr('edara.agent.proposal_delivery.validate_author_request', lambda *_: False)
    monkeypatch.setattr('edara.agent.proposal_condition_runtime.validate_request', lambda *_: True)
    validate_author_request(None, dict(skill_spec=dict(skill_version='condition-aware-v3')),
                            json.dumps(dict(operation='compare_hypotheses', instruction='Independent comparison.')))


@pytest.mark.parametrize('outcome', ['revise', 'stop'])
def test_native_unselected_attempt_uses_comparison_not_zero(monkeypatch, outcome):
    from types import SimpleNamespace
    from edara.agent import research_execution_state as state
    from edara.agent.store_v2 import ObjectRef, StateRef
    anchor, view, choices = composition_bundle()
    fields = composition_comparison_fields(anchor, view, choices)
    fields.update(outcome=outcome, selected_candidate_id=None,
        revision_target_candidate_id=choices['candidates'][1]['candidate_id'] if outcome == 'revise' else None,
        revision_instructions=['Change shared information'] if outcome == 'revise' else [])
    comparison = c.build_comparison(schema_version=c.COMPARISON_V2, **fields)
    ref = ObjectRef('run', 'research_artifact', c.COMPARISON_V2, c.pc._digest(comparison), 1)
    prepared_ref = ObjectRef('run', 'prepared_skill', 'edara.agent-prepared-skill/v2', 'a' * 64, 1)
    execution_ref = ObjectRef('run', 'skill_execution', 'edara.agent-skill-execution/v2', 'b' * 64, 1)
    call = dict(capability_id='proposal.hypothesis.select', plan_node_id='node-selection',
        source_state_ref=StateRef('run', 0, 'c' * 64).as_dict(), inputs=dict(hypothesis_set_sha256=c.pc._digest(choices)))
    result = dict(status='completed', created_at='2026-09-02T00:00:00Z', failure_class=None,
        outcome='inconclusive', reason_code='conditioned_candidates_compared', output_artifact_sha256=[ref.sha256],
        outputs=dict(outcome=outcome, comparison_sha256=ref.sha256, selected_candidate_sha256=ZERO,
                     selected_hypothesis_set_sha256=ZERO))
    records = {prepared_ref.sha256: dict(invocation=call, skill_spec=dict(skill_version='condition-aware-v3')),
        execution_ref.sha256: dict(prepared_ref=prepared_ref.as_dict(), skill_result=result)}
    source = SimpleNamespace(read_object=lambda ref: records[ref.sha256], get=lambda *_: None, references=lambda *_: [])
    monkeypatch.setattr('edara.agent.condition_aware_proposal.composition_enabled', lambda _: True)
    monkeypatch.setattr(state, 'validate_execution_record', lambda v: v)
    monkeypatch.setattr(state, 'validate_prepared_skill', lambda v: v)
    monkeypatch.setattr(state, 'validate_skill_result', lambda v, **_: v)
    monkeypatch.setattr(state, 'ResearchArtifactReadView', lambda *_args, **_kwargs: SimpleNamespace(read_json=lambda _: comparison))
    monkeypatch.setattr('edara.agent.evidence_scope.validate_result_scope', lambda *_: None)
    monkeypatch.setattr('edara.agent.native_proposal_state.proposal_observations', lambda *_: ())
    attempt = state._derive_attempt(source, execution_ref, [ref])
    assert attempt['verifier']['artifact'] == ref.as_dict()
    assert attempt['result']['outcome'] == 'inconclusive'


def test_recomparison_parent_is_the_actual_author_invocation(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.store_v2 import StateRef
    from edara.agent.proposal_condition_runtime import validate_comparison_parent_source
    call = dict(plan_node_id='node-select', source_state_ref=StateRef('run', 1, 'a' * 64).as_dict(),
        inputs=dict(hypothesis_set_sha256='b' * 64, previous_comparison_sha256='c' * 64))
    source = SimpleNamespace(at=lambda _: source)
    monkeypatch.setattr('edara.agent.plan_state.read_plan', lambda _: dict(nodes=[dict(node_id='node-select', dependencies=['node-author'])]))
    actual = dict(skill_invocation=dict(capability_id='proposal.hypothesis.compose', plan_node_id='node-author',
        inputs=dict(comparison_sha256='c' * 64)), skill_result=dict(status='completed', outputs=dict(hypothesis_set_sha256='b' * 64)))
    unrelated = deepcopy(actual)
    unrelated['skill_invocation']['plan_node_id'] = 'retired-other-author'
    unrelated['skill_invocation']['inputs']['comparison_sha256'] = 'd' * 64
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions', lambda _: [unrelated, actual])
    validate_comparison_parent_source(source, call)
    call['inputs']['previous_comparison_sha256'] = 'd' * 64
    with pytest.raises(StateStoreError, match='actual candidate-author'):
        validate_comparison_parent_source(source, call)
