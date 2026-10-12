from copy import deepcopy
from types import SimpleNamespace

import pytest

from edara.agent import candidate_id_delivery as delivery
from edara.agent.proposal_condition_runtime import CANDIDATE_FIELDS, build_candidates
from edara.errors import ArtifactValidationError
from test_condition_aware_runtime import authored
from test_proposal_conditions import bundle


def materials():
    anchor, evidence, candidates = bundle()
    answer = dict(candidates=[authored({k: v for k, v in c.items() if k in CANDIDATE_FIELDS})
                              for c in candidates['candidates']])
    for candidate in answer['candidates']:
        use = candidate['payload']['material_uses'][0]
        use['atom_id'] = 'atom:' + use['atom_id']
        use['use_id'] = 'DUPLICATE ID'
        candidate['payload']['material_uses'].append(deepcopy(use))
    return anchor, evidence, answer


def test_only_ids_change_and_full_original_validation_still_runs():
    anchor, evidence, answer = materials()
    before = deepcopy(answer)
    with pytest.raises(ArtifactValidationError):
        build_candidates(answer, anchor=anchor, view=evidence)
    normalized, mapping, candidates = delivery.normalize(answer, anchor=anchor, evidence=evidence)
    assert len(mapping) == 4 and len(candidates['candidates']) == 2
    for row in mapping:
        use = normalized['candidates'][row['candidate_index']]['payload']['material_uses'][row['use_index']]
        assert use['use_id'] == 'material-use-' + str(row['use_index'] + 1)
        use.update(use_id=row['old_use_id'], atom_id=row['old_atom_id'])
    assert normalized == answer == before


@pytest.mark.parametrize('defect', ['evidence', 'atom', 'atom_list', 'atom_object', 'condition', 'interactions', 'claims', 'semantic_field'])
def test_never_repairs_other_fields_or_scientific_bindings(defect):
    anchor, evidence, answer = materials()
    candidate = answer['candidates'][0]
    use = candidate['payload']['material_uses'][0]
    if defect == 'evidence': use['evidence_ids'] = ['invented']
    if defect == 'atom': use['atom_id'] = 'atom:another-atom'
    if defect == 'atom_list': use['atom_id'] = []
    if defect == 'atom_object': use['atom_id'] = {}
    if defect == 'condition': use['source_condition'] += ' broader'
    if defect == 'interactions': candidate['payload']['interactions'] = []
    if defect == 'claims': candidate['alignment'][0]['claims'] = [dict(path='/mechanism')]
    if defect == 'semantic_field': candidate['payload']['observable_prediction'] = ''
    before = deepcopy(answer)
    with pytest.raises(ArtifactValidationError):
        delivery.normalize(answer, anchor=anchor, evidence=evidence)
    assert answer == before


def test_completed_deterministic_successor_does_not_reset_author_limit(monkeypatch):
    from edara.agent import output_feedback as feedback
    monkeypatch.setattr('edara.agent.checkpoint_recovery.exhausted_anchor', lambda *_: None)
    monkeypatch.setattr('edara.agent.analysis_work_progress.format_recovery_enabled', lambda *_: False)
    monkeypatch.setattr(feedback, 'research_failure_key', lambda *_args, **_kwargs: 'same-original-work')
    view = SimpleNamespace(reference=lambda collection, key: key,
        get=lambda collection, key: dict(binding=dict(delivery_profile=delivery.PROFILE)) if key == 'successor' else None)
    def attempt(index, *, successor=False):
        return dict(skill_invocation=dict(invocation_id=str(index), capability_id=delivery.CAPABILITY,
            inputs={}, skill_spec_sha256='a'*64, plan_node_id='successor' if successor else str(index)),
            skill_result=dict(status='completed' if successor else 'failed', reason_code='model_output_invalid'))
    history = [attempt(i) for i in range(3)] + [attempt(3, successor=True)]
    assert feedback.exhausted_operation(view, history[0]['skill_invocation'], history=history) == '0'


def test_strategy_identity_does_not_refresh_with_prompt_or_skill_upgrade(monkeypatch):
    monkeypatch.setattr('edara.agent.research_revision.invocation_request', lambda *_: None)
    view = SimpleNamespace(reference=lambda *_: None)
    call = dict(capability_id=delivery.CAPABILITY, inputs=dict(anchor_sha256='a'*64, evidence_view_sha256='b'*64),
                skill_spec_sha256='c'*64, invocation_id='first')
    first = delivery.strategy_key(view, dict(invocation=call))
    call.update(skill_spec_sha256='d'*64, invocation_id='second')
    assert delivery.strategy_key(view, dict(invocation=call)) == first
    call['inputs']['anchor_sha256'] = 'e'*64
    assert delivery.strategy_key(view, dict(invocation=call)) != first


def test_selected_delivery_missing_journal_is_rejected_before_author_fallback():
    from edara.agent.store_v2 import StateStoreError
    with pytest.raises(StateStoreError, match='model fallback is forbidden'):
        delivery.require_consumer(SimpleNamespace(proposer=SimpleNamespace(model=SimpleNamespace())), object())


@pytest.mark.parametrize('candidate', [None, [], {'payload': None}])
def test_invalid_generated_envelope_is_ineligible_not_a_program_error(candidate):
    anchor, evidence, _ = materials()
    with pytest.raises(ArtifactValidationError):
        delivery.normalize(dict(candidates=[candidate, candidate]), anchor=anchor, evidence=evidence)


def test_old_source_binding_preserves_the_exact_old_exclusion(monkeypatch):
    from edara.agent import resume_state, work_successor
    from edara.agent.store_v2 import ObjectRef
    source = dict(schema_version=resume_state.SCHEMA_V2, continuation_contract=resume_state.CONTINUATION_CONTRACT,
                  package_sources={'fixture': 'a'*64})
    monkeypatch.setattr(resume_state, 'current', lambda _: source)
    view = SimpleNamespace(read_object=lambda _: dict(invocation=dict(capability_id=delivery.CAPABILITY)))
    feedback = dict(prepared_ref=ObjectRef('run', 'prepared_skill', 'edara.agent-prepared-skill/v2', 'a'*64, 1).as_dict())
    assert not delivery.enabled(view)
    assert work_successor.eligibility(view, feedback) == (None, 'no_registered_delivery_strategy_for_failure')
    source['package_sources']['agent/candidate_id_delivery.py'] = 'b'*64
    assert delivery.enabled(view)
