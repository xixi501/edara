"""Versioned author guidance changes delivery, never scientific validation."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.output_correction_context import (
    RUBRIC_PATH_ROOT, BUNDLED_RUBRIC_PATH_ROOT, replay_version,
)
from edara.agent import proposal_rubrics as rubrics
from edara.agent.proposal_model_ports import ProposalModelProposer
from edara.agent.store_v2 import StateStoreError
from edara.errors import ArtifactValidationError
from proposal_fixture import PROPOSER_IDENTITY
from test_condition_aware_runtime import CONFIG, setup, authored
from test_proposal_conditions import bundle


@pytest.mark.parametrize('operation', [
    'synthesize_problem', 'compose_conditioned_hypotheses',
    'revise_conditioned_hypothesis', 'design_method', 'design_research_plan',
])
def test_new_author_guidance_replays_saved_requests_exactly(operation):
    anchor, evidence, _ = bundle()
    port = ProposalModelProposer(SimpleNamespace(), PROPOSER_IDENTITY,
        rubrics=rubrics.configuration(), condition_aware_proposal=CONFIG)
    args = dict(system='fixture', operation=operation, contract={'scope': 'Scientific scope'},
        inputs=dict(anchor=anchor, evidence_view=evidence), instruction='Author the design.', include_context=False)
    modern = port.prepare_call(**args)
    body = json.loads(modern['prompt'])
    guidance = BUNDLED_RUBRIC_PATH_ROOT if operation == 'compose_conditioned_hypotheses' else RUBRIC_PATH_ROOT
    assert guidance in body['instruction']
    assert not port.explicit_rubric_paths and not port.typed_method_parameters
    assert 'method_parameter_binding_contract' not in body
    if operation == 'compose_conditioned_hypotheses':
        assert set(body['output_contract']) == {'candidates', 'count'}
        assert 'two top-level keys payload and alignment' not in body['instruction']
    # This is the exact earlier rendering: only the new guidance was absent.
    old_body = deepcopy(body)
    old_body['instruction'] = old_body['instruction'].replace(guidance, '')
    legacy = dict(modern, prompt=canonical_json_bytes(old_body).decode().rstrip('\n'))
    for saved in (legacy, modern):
        with replay_version(saved['prompt']):
            assert port.prepare_call(**args) == saved
    if operation == 'compose_conditioned_hypotheses':
        # Earlier explicit-path callers used the single-payload wording even
        # for bundles. Replaying preserves that saved text, without endorsing it.
        old_explicit = dict(modern, prompt=modern['prompt'].replace(
            json.dumps(BUNDLED_RUBRIC_PATH_ROOT)[1:-1], json.dumps(RUBRIC_PATH_ROOT)[1:-1]))
        with replay_version(old_explicit['prompt']):
            assert port.prepare_call(**args) == old_explicit
    assert port.prepare_call(**args) == modern
    assert old_body['inputs'] == body['inputs']
    assert old_body['output_contract'] == body['output_contract']


def test_ordinary_legacy_author_request_is_unchanged():
    anchor, evidence, _ = bundle()
    port = ProposalModelProposer(SimpleNamespace(), PROPOSER_IDENTITY, rubrics=rubrics.configuration())
    args = dict(system='fixture', operation='compose_hypothesis', contract={'scope': 'Scientific scope'},
        inputs=dict(anchor=anchor, evidence_view=evidence, parent=None), instruction='Author.', include_context=False)
    saved = port.prepare_call(**args)
    assert RUBRIC_PATH_ROOT not in saved['prompt'] and BUNDLED_RUBRIC_PATH_ROOT not in saved['prompt']
    with replay_version(saved['prompt']):
        assert port.prepare_call(**args) == saved
    assert not port.typed_method_parameters


@pytest.mark.parametrize('version,operation', [
    ('condition-aware-v2', 'synthesize_problem'),
    ('condition-aware-v2', 'compose_conditioned_hypotheses'),
    ('condition-aware-v2', 'design_method'),
    ('research-proposal-v2', 'design_research_plan'),
])
def test_new_native_request_rejects_missing_guidance_but_old_request_keeps_its_contract(monkeypatch, version, operation):
    from edara.agent.proposal_rubrics_native import validate_author_request
    monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda _view, request: request)
    monkeypatch.setattr('edara.agent.proposal_delivery.validate_author_request', lambda *_: True)
    prepared = dict(skill_spec=dict(skill_version=version))
    body = dict(operation=operation, instruction='Author.')
    with pytest.raises(StateStoreError, match='payload-relative'):
        validate_author_request(None, prepared, json.dumps(body))
    old = 'research-proposal-v1' if version == 'research-proposal-v2' else 'condition-aware-v1'
    validate_author_request(None, dict(skill_spec=dict(skill_version=old)), json.dumps(body))
    body['instruction'] += BUNDLED_RUBRIC_PATH_ROOT if operation == 'compose_conditioned_hypotheses' else RUBRIC_PATH_ROOT
    validate_author_request(None, prepared, json.dumps(body))


@pytest.mark.parametrize('defect', ['envelope_path', 'claims_criterion', 'evidence_id'])
def test_each_candidate_alignment_remains_strict_after_guidance(defect):
    from edara.agent.proposal_condition_runtime import build_candidates, CANDIDATE_FIELDS
    anchor, view, candidates = bundle()
    response = dict(candidates=[authored({k: v for k, v in candidate.items() if k in CANDIDATE_FIELDS})
                                for candidate in candidates['candidates']])
    build_candidates(response, anchor=anchor, view=view)
    row = response['candidates'][1]['alignment'][0]
    if defect == 'envelope_path':
        row['paths'] = ['/payload/mechanism']
    elif defect == 'claims_criterion':
        row['claims'] = [dict(path='/mechanism', conditions='Condition', extrapolation='Unknown')]
    else:
        row['evidence_ids'] = ['invented-evidence']
    before = deepcopy(response)
    with pytest.raises(ArtifactValidationError):
        build_candidates(response, anchor=anchor, view=view)
    assert response == before


@pytest.mark.parametrize('version', ['condition-aware-v1', 'condition-aware-v2'])
def test_second_candidate_keeps_native_author_coverage_in_both_versions(version):
    from edara.agent.proposal_rubrics_native import material_coverage
    workspace, _, _, candidates, _, composed = setup()
    candidate_sha = rubrics.digest(candidates['candidates'][1])
    records = {sha: value for sha, value in workspace.values.items()
               if value.get('schema_version') == rubrics.ALIGNMENT}
    from edara.agent.store_v2 import ObjectRef
    refs = {sha: ObjectRef('run-test', 'research_artifact', rubrics.ALIGNMENT, sha, 1) for sha in records}
    view = SimpleNamespace(reference=lambda _, sha: refs.get(sha), read_object=lambda ref: records[ref.sha256])
    history = [dict(skill_spec=dict(skill_version=version),
        skill_invocation=dict(capability_id='proposal.hypothesis.compose'),
        skill_result=dict(status='completed', outputs=composed,
            output_artifact_sha256=[candidate_sha, *records]))]
    result = material_coverage(view, candidate_sha, history=history)
    assert len(result['records']) == 1
    assert result['records'][0]['coverage']['artifact_sha256'] == candidate_sha
