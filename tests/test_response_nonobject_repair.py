"""A missing complete object cannot be repaired by nonexistent field paths."""
import json

import pytest

from edara.agent.output_feedback import corrected_output_prompt
from edara.agent.proposal_response_protocol import DELIVERY, DELIVERY_V2, VERSION, STAGES


def correction(operation, previous, *, version=DELIVERY_V2):
    prompt = dict(operation=operation, inputs={'source_condition': 'Keep this exact limitation'},
        response_contract={'schema_version': VERSION}, response_delivery={'schema_version': version})
    feedback = dict(feedback_id='saved-feedback', errors={'response': 'Complete response object missing'})
    result = json.loads(corrected_output_prompt(json.dumps(prompt), feedback,
        {'research_intent': 'Preserve source truth'}, 'proposer', previous=previous))
    assert result['inputs'] == prompt['inputs']
    return result['output_correction']


@pytest.mark.parametrize('operation', STAGES)
@pytest.mark.parametrize('previous', [None, '{"incomplete":', []])
def test_all_four_stages_regenerate_only_when_no_complete_object_exists(operation, previous):
    result = correction(operation, previous)
    assert result['mode'] == 'regenerate_no_complete_object'
    assert 'previous_output' not in result
    if previous is not None:
        assert result['previous_invalid_text'] == previous
    assert 'original fixed inputs' in result['instruction']


def test_complete_draft_and_historical_contract_keep_their_repair_semantics():
    result = correction('compare_hypotheses', {'assessments': []})
    assert 'mode' not in result and result['previous_output'] == {'assessments': []}
    assert 'root diagnostics do not authorize' in result['instruction']
    old = correction('design_method', None, version=DELIVERY)
    assert 'mode' not in old
    assert 'root diagnostics do not authorize' in old['instruction']


def test_missing_object_remedy_reaches_actual_preparation_with_explicit_change(monkeypatch):
    from edara.agent import proposal_delivery_admission as admission
    from test_response_request_preview import model_fixture, CapturedSend
    from test_response_recovery_allowance import body
    feedback = dict(feedback_id='saved-feedback', call_ids=['call-0'],
        errors={'response': 'Complete response object missing'}, field=None)
    model, view, writes, sends = model_fixture(monkeypatch, sent=[0], feedback=feedback)
    original = body()
    view.objects['request-0'].update(operation_id='source:model:scientific_reviewer:0',
        prompt=json.dumps(original), parameters=dict(model.parameters))
    view.objects['call-0']['call_id'] = 'call-0'
    monkeypatch.setattr(admission, 'response_progress', lambda v, o, b: b['response_delivery'])
    monkeypatch.setattr('edara.agent.output_composition.reuse_output', lambda *a, **kw: None)
    monkeypatch.setattr('edara.agent.output_feedback.previous_output', lambda *a: None)
    monkeypatch.setattr('edara.agent.model_budget_state.repair_parameters', lambda view, p, **kw: dict(p))
    monkeypatch.setattr('edara.agent.task_state.read_task_root', lambda view: {'budget_capsule': 'budget'})
    view.read_blob = lambda ref: json.dumps({'roles': {'scientific_reviewer':
        {'request_input_token_bound': 96000}}})
    preview = model.preview_call(system='system', prompt=json.dumps(original))
    request = json.loads(preview['prompt'])
    assert request['output_correction']['mode'] == 'regenerate_no_complete_object'
    assert request['response_attempt']['diagnostic_paths'] == ['/']
    assert request['response_task']['attempt'] == 1
    assert writes == sends == []
    with pytest.raises(CapturedSend):
        model.call(system='system', prompt=json.dumps(original))
    assert writes[0]['context'] == preview['context'] and sends == ['sent-call']
