"""Synthetic model requests: test actual consumers, never scientific quality."""
from copy import deepcopy
import json

import pytest

from edara.agent import proposal_conditions as c, proposal_rubrics as r
from edara.agent.proposal_condition_runtime import (ConditionedComposeSkill, ConditionedSelectSkill,
    CANDIDATE_FIELDS, COMPARISON_FIELDS, ZERO)
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
from edara.agent.proposal_skills import MethodDesignSkill
from edara.agent.runtime_config import template, validate_config
from edara.agent.runtime import skill_specs
from edara.agent.store_v2 import StateStoreError
from edara.errors import ArtifactValidationError
from proposal_fixture import (MemoryWorkspace, PROPOSER_IDENTITY, REVIEWER_IDENTITY,
    FakeProposer, _model_receipt, _execute, USAGE)
from test_proposal_conditions import bundle, comparison_fields
from test_proposal_rubrics import rows

CONFIG = dict(schema_version='edara.condition-aware-proposal-config/v1',
              delivery='research_proposal', requirements=['Write a falsifiable research proposal'])


def authored(payload):
    alignment = rows()
    for row in alignment:
        row['paths'] = ['/mechanism']
    return dict(payload=deepcopy(payload), alignment=alignment)


class Model:
    def __init__(self, identity, answer):
        self.identity, self.answer, self.calls = identity, answer, []

    def call(self, *, system, prompt):
        request = json.loads(prompt)
        self.calls.append(request)
        payload = self.answer(request) if callable(self.answer) else deepcopy(self.answer)
        return payload, _model_receipt(self.identity,
            role='research_proposer' if self.identity == PROPOSER_IDENTITY else 'research_reviewer',
            label=request['operation']), dict(USAGE)


def setup():
    anchor, view, original = bundle()
    workspace = MemoryWorkspace()
    anchor_sha, view_sha = [workspace.write_json(v)['sha256'] for v in (anchor, view)]
    answer = dict(candidates=[authored({k:v for k,v in candidate.items() if k in CANDIDATE_FIELDS})
                              for candidate in original['candidates']])
    model = Model(PROPOSER_IDENTITY, answer)
    proposer = ProposalModelProposer(model, PROPOSER_IDENTITY, rubrics=r.configuration(), condition_aware_proposal=CONFIG)
    inputs = dict(anchor_sha256=anchor_sha, evidence_view_sha256=view_sha,
                  hypothesis_set_sha256=ZERO, comparison_sha256=ZERO)
    composed = _execute(ConditionedComposeSkill(workspace, proposer), inputs)['outputs']
    candidates = workspace.read_json(composed['hypothesis_set_sha256'])
    return workspace, anchor, view, candidates, proposer, composed


def test_saved_old_profile_alignment_response_reaches_feedback_without_resend(tmp_path, monkeypatch):
    """Journal reuse plus the real compose validator; no scientific prefix is rerun."""
    import test_agent_model_transport as journal_fixture
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.output_feedback import ModelOutputError
    from edara.llm.budget import LLMBudgetLedger
    from edara.llm.client import LLMClient
    from budget_fixture import _policy

    anchor, view, choices = bundle()
    answer = dict(candidates=[authored({k: v for k, v in candidate.items() if k in CANDIDATE_FIELDS})
                              for candidate in choices['candidates']])
    row = next(row for row in answer['candidates'][0]['alignment']
               if row['criterion_id'] not in {'att-01', 'dat-01'})
    row['claims'] = [dict(claim_path='/mechanism', evidence_ids=[], explanation='Invalid detailed mapping')]
    raw = json.loads(journal_fixture.response_bytes())
    raw['choices'][0]['message']['content'] = json.dumps(answer)
    requests = []
    journal_fixture.fake_http(monkeypatch, json.dumps(raw).encode(), requests)
    ledger = LLMBudgetLedger(_policy(), tmp_path / 'billing.json')
    try:
        with journal_fixture.create(tmp_path, config={'condition_aware_proposal': CONFIG}) as store:
            call_id, _ = journal_fixture.prepare(store)
            text, usage = journal_fixture.transport(store, ledger).obtain(call_id)
            record = ModelCallJournal(store).record(call_id)
            assert record['phase'] == 'received'
            saved = ModelCallJournal(store).saved_response(call_id)
            head, paid = store.head(), deepcopy(ledger.receipt())
        with journal_fixture.reopen(tmp_path) as store:
            assert journal_fixture.transport(store, ledger).obtain(call_id) == (text, usage)
            workspace = MemoryWorkspace()
            anchor_sha, view_sha = [workspace.write_json(v)['sha256'] for v in (anchor, view)]
            model = Model(PROPOSER_IDENTITY, json.loads(text))
            model.call_ids = [call_id]
            proposer = ProposalModelProposer(model, PROPOSER_IDENTITY,
                rubrics=r.configuration(), condition_aware_proposal=CONFIG)
            with pytest.raises(ModelOutputError, match='Detailed claim mappings'):
                _execute(ConditionedComposeSkill(workspace, proposer), dict(anchor_sha256=anchor_sha,
                    evidence_view_sha256=view_sha, hypothesis_set_sha256=ZERO, comparison_sha256=ZERO))
            assert model.answer == answer  # Invalid scientific mappings are retained, not sanitized.
            assert len(requests) == 1 and ledger.receipt() == paid
            assert store.head() == head and ModelCallJournal(store).record(call_id) == record
            assert ModelCallJournal(store).saved_response(call_id) == saved
    finally:
        LLMClient.clear_budget()


def compare(workspace, anchor, view, candidates, *, outcome='selected', status='unknown', selected_index=1):
    fields = comparison_fields(anchor, view, candidates, status)
    fields['selected_candidate_id'] = candidates['candidates'][selected_index]['candidate_id']
    if outcome != 'selected':
        fields.update(outcome=outcome, selected_candidate_id=None,
            revision_target_candidate_id=candidates['candidates'][0]['candidate_id'] if outcome=='revise' else None,
            revision_instructions=['Restrict the target population'] if outcome=='revise' else [])
    answer = {k:v for k,v in fields.items() if k in COMPARISON_FIELDS}
    model = Model(REVIEWER_IDENTITY, answer)
    reviewer = ProposalModelReviewer(model, REVIEWER_IDENTITY, rubrics=r.configuration(), condition_aware_proposal=CONFIG)
    inputs = dict(anchor_sha256=workspace.write_json(anchor)['sha256'],
                  evidence_view_sha256=workspace.write_json(view)['sha256'],
                  hypothesis_set_sha256=workspace.write_json(candidates)['sha256'])
    return _execute(ConditionedSelectSkill(workspace, reviewer), inputs)['outputs'], reviewer


def test_second_candidate_and_independent_conditions_reach_method():
    workspace, anchor, view, candidates, proposer, _ = setup()
    outputs, reviewer = compare(workspace, anchor, view, candidates)
    selected = workspace.read_json(outputs['selected_candidate_sha256'])
    assert selected['parent_candidate_id'] == candidates['candidates'][1]['candidate_id']
    assert len(proposer.model.calls) == 1
    assert len(reviewer.model.calls) == 1
    assert reviewer.model.calls[0]['inputs']['candidates'] == candidates
    assert reviewer.model.calls[0]['inputs']['candidate_refs'] == {
        item['candidate_id']: c.pc._digest(item) for item in candidates['candidates']}
    payload = FakeProposer().design_method()[0]
    method_model = Model(PROPOSER_IDENTITY, authored(payload))
    method_proposer = ProposalModelProposer(method_model, PROPOSER_IDENTITY,
        rubrics=r.configuration(), condition_aware_proposal=CONFIG)
    _execute(MethodDesignSkill(workspace, method_proposer), dict(
        candidate_sha256=outputs['selected_candidate_sha256'], evidence_view_sha256=c.pc._digest(view),
        hypothesis_set_sha256=outputs['selected_hypothesis_set_sha256'], comparison_sha256=outputs['comparison_sha256']))
    sent = method_model.calls[0]['inputs']
    assert sent['candidate']['material_uses'] == candidates['candidates'][1]['material_uses']
    assert sent['comparison'] == workspace.read_json(outputs['comparison_sha256'])
    assert 'Unknown is allowed' in reviewer.model.calls[0]['instruction']
    assert not method_proposer.typed_method_parameters
    assert 'method_parameter_binding_contract' not in method_model.calls[0]


def test_conflict_cannot_be_selected_and_stop_has_no_fake_candidate():
    workspace, anchor, view, candidates, _, _ = setup()
    with pytest.raises(ArtifactValidationError, match='unresolved contradicted'):
        compare(workspace, anchor, view, candidates, status='contradicted')
    outputs, _ = compare(workspace, anchor, view, candidates, outcome='stop', status='contradicted')
    assert outputs['selected_candidate_sha256'] == ZERO
    assert ZERO not in workspace.values


def test_single_targeted_revision_preserves_other_candidate_and_rechecks():
    workspace, anchor, view, candidates, proposer, composed = setup()
    outputs, _ = compare(workspace, anchor, view, candidates, outcome='revise', status='contradicted')
    payload = {k:deepcopy(v) for k,v in candidates['candidates'][0].items() if k in CANDIDATE_FIELDS}
    payload['scope'] = 'Mild distribution shift only.'
    payload['material_uses'][0]['target_context'] = 'Mild shift only'
    proposer.model.answer = authored(payload)
    revised = _execute(ConditionedComposeSkill(workspace, proposer), dict(
        anchor_sha256=c.pc._digest(anchor), evidence_view_sha256=c.pc._digest(view),
        hypothesis_set_sha256=composed['hypothesis_set_sha256'], comparison_sha256=outputs['comparison_sha256']))['outputs']
    updated = workspace.read_json(revised['hypothesis_set_sha256'])
    assert updated['candidates'][1] == candidates['candidates'][1]
    assert updated['revision_round'] == 1
    assert proposer.model.calls[-1]['inputs']['comparison']['revision_target_candidate_id'] == candidates['candidates'][0]['candidate_id']
    with pytest.raises(ArtifactValidationError, match='exhausted'):
        compare(workspace, anchor, view, updated, outcome='revise')
    selected, _ = compare(workspace, anchor, view, updated, selected_index=0)
    method_model = Model(PROPOSER_IDENTITY, authored(FakeProposer().design_method()[0]))
    method_proposer = ProposalModelProposer(method_model, PROPOSER_IDENTITY,
        rubrics=r.configuration(), condition_aware_proposal=CONFIG)
    _execute(MethodDesignSkill(workspace, method_proposer), dict(
        candidate_sha256=selected['selected_candidate_sha256'], evidence_view_sha256=c.pc._digest(view),
        hypothesis_set_sha256=selected['selected_hypothesis_set_sha256'], comparison_sha256=selected['comparison_sha256']))
    assert method_model.calls[0]['inputs']['candidate']['material_uses'][0]['target_context'] == 'Mild shift only'
    assert not method_proposer.typed_method_parameters
    assert 'method_parameter_binding_contract' not in method_model.calls[0]


def test_explicit_profile_replaces_only_new_native_skills():
    old = template('proposal-prefix', proposal_rubrics=True)
    old['network']['mode'] = 'offline'
    old_specs = {s['capability_id']:s for s in skill_specs(old)}
    config = dict(old, condition_aware_proposal=CONFIG)
    assert validate_config(config)['condition_aware_proposal'] == CONFIG
    specs = {s['capability_id']:s for s in skill_specs(config)}
    assert old_specs['proposal.problem.anchor']['skill_version'] == 'v1'
    assert specs['proposal.problem.anchor']['skill_version'] == 'condition-aware-v2'
    assert specs['proposal.method.design']['skill_version'] == 'condition-aware-v2'
    assert specs['proposal.hypothesis.select']['skill_version'] == 'condition-aware-v1'
    assert specs['proposal.design.review']['skill_version'] == 'research-proposal-v1'
    assert specs['proposal.hypothesis.select']['input_schema'] == dict(anchor_sha256='sha256', evidence_view_sha256='sha256', hypothesis_set_sha256='sha256')
    assert 'proposal.hypothesis.rival.expand' not in specs
    assert specs['proposal.experiment.design']['skill_version'] == 'research-proposal-v2'
    assert 'comparison_sha256' in specs['proposal.method.design']['input_schema']
    from edara.agent.scientific_authority import CAPABILITIES as science
    from edara.agent.scientific_dialogue import CAPABILITIES as dialogue
    assert set(science + dialogue) <= set(old_specs)
    assert not set(science + dialogue) & set(specs)
    assert {key for key in specs if key.startswith('proposal.')} == {
        'proposal.evidence.bind', 'proposal.problem.anchor', 'proposal.hypothesis.compose',
        'proposal.hypothesis.select', 'proposal.method.design', 'proposal.experiment.design',
        'proposal.design.review'}
    invalid = deepcopy(config); invalid['control']['target'] = 'exploratory-experiment'
    with pytest.raises(StateStoreError, match='proposal-prefix'):
        validate_config(invalid)


def test_fixed_literature_requires_explicit_proposal_profile(tmp_path):
    from test_fixed_literature import config as fixed_config
    config = template('proposal-prefix', proposal_rubrics=True)
    config['network']['mode'] = 'offline'
    config['fixed_literature'] = fixed_config(tmp_path)
    with pytest.raises(StateStoreError, match='explicit research-proposal'):
        validate_config(config)
    config['condition_aware_proposal'] = CONFIG
    assert validate_config(config)['fixed_literature']['entries'] == config['fixed_literature']['entries']


@pytest.mark.parametrize('defect', [None, 'identity', 'endpoint', 'credential'])
def test_research_proposal_autodl_identity_stays_explicit(defect):
    config = template('proposal-prefix', proposal_rubrics=True)
    config['network']['mode'] = 'offline'
    config['condition_aware_proposal'] = CONFIG
    role = config['roles']['scientific_reviewer']
    role.update(base_url='https://www.autodl.art/api/v1', api_key_env='AUTODL_API_KEY',
        identity=dict(adapter_id='openai-compatible-research-reviewer-v1',
            model_id='GLM-5.3-flash', provider_endpoint_id='autodl-openai'))
    if defect == 'identity': role['identity']['provider_endpoint_id'] = 'other-provider'
    if defect == 'endpoint': role['base_url'] = 'https://example.invalid/api/v1'
    if defect == 'credential': role['api_key_env'] = 'GLM_API_KEY'
    if defect is None:
        assert validate_config(config)['roles']['scientific_reviewer'] == role
    else:
        with pytest.raises(StateStoreError, match='credential names'):
            validate_config(config)
