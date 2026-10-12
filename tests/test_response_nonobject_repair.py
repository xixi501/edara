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
