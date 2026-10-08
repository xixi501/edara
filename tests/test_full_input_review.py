"""Whole review reads all sources and cannot erase historical objections."""
from copy import deepcopy
import pytest
from edara.agent.proposal_review_v3 import ReviewRunner, validate_dossier
from edara.agent.research_work_policy import FULL_POLICY
from edara.errors import ArtifactValidationError
from test_proposal_review_v3 import setup, inputs


def full_review():
    model, port = setup()
    port.review_version = 'v5'
    model.research_work_policy = lambda: deepcopy(FULL_POLICY)
    # The direct request has no invented cross-check records.
    original = model.call_proposal_review
    def respond(**kwargs):
        import json
        from test_proposal_review_v3 import response
        request = json.loads(kwargs['prompt'])
        if request['inputs'].get('input_mode') != 'full':
            return original(**kwargs)
        import proposal_fixture as f
        model.requests.append(request)
        model.call_ids.append('direct-' + str(len(model.call_ids)))
        model.last_receipt = f._model_receipt(f.REVIEWER_IDENTITY, role='research_reviewer', label=model.call_ids[-1])
        model.last_usage = deepcopy(f.USAGE)
        test_request = deepcopy(request)
        test_request['inputs']['cross_checks'] = []
        return response(test_request), model.last_receipt, model.last_usage
    model.call_proposal_review = respond
    return model, port


def test_direct_review_retains_prior_findings():
    model, port = full_review()
    original = inputs()
    original['review_history'][0]['status'] = 'open'
    result = ReviewRunner(port, original).run()
    assert len(model.call_ids) == 1 and result.issues
    assert result.dossier['input_mode'] == 'full'
    assert 'reading_records' not in result.dossier
    assert model.requests[0]['inputs']['sources'] == result.dossier['sources']
    validate_dossier(result.dossier)
    broken = deepcopy(result.dossier)
    broken['final_response']['finding_dispositions'] = []
    with pytest.raises(ArtifactValidationError):
        validate_dossier(broken)
    broken = deepcopy(result.dossier)
    broken['sources'].pop()
    with pytest.raises(ArtifactValidationError):
        validate_dossier(broken)


def test_actual_capacity_selects_existing_batched_review():
    model, port = full_review()
    previous = model.context_fits
    def fits(**kwargs):
        import json
        return not json.loads(kwargs['prompt'])['inputs'].get('input_mode') and previous(**kwargs)
    model.context_fits = fits
    result = ReviewRunner(port, inputs()).run()
    assert result.dossier['input_mode'] == 'batched'
    assert len(model.call_ids) > 1
    validate_dossier(result.dossier)
    replay_model, replay_port = full_review()
    replay = ReviewRunner(replay_port, inputs(), batches=result.dossier['batches'],
        cross_batches=result.dossier['cross_batches'], coverage_batches=result.dossier['coverage_batches']).run()
    assert replay.dossier['input_mode'] == 'batched'
    assert all(not request['inputs'].get('input_mode') for request in replay_model.requests)
