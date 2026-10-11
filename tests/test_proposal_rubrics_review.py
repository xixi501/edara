"""Whole-review standards preserve independent disposition and stable issues."""
from copy import deepcopy
import json
import pytest
from edara.agent import proposal_rubrics as r, proposal_rubrics_review as review
from edara.agent.output_feedback import ModelOutputError
from edara.agent.store_v2 import StateStoreError
from test_proposal_rubrics_science import ratings


def fixture():
    from test_final_adjudication import fixture as original, context
    frozen, units, final = original()
    stage = r.stage_view(r.configuration(), 'review')
    frozen.update(proposal_rubrics=stage, author_coverage={name:{'artifact_sha256':'a'*64}
        for name in ('candidate','method','experiment')})
    for unit in units.values(): unit['ratings'] = ratings()
    final['ratings'] = ratings()
    ctx = context()
    ctx.update(schema_version='edara.scientific-dialogue-context/v2', proposal_rubrics=stage)
    return frozen, units, final, ctx


def test_final_same_response_contains_ratings_and_versioned_rule_sources():
    from edara.agent.review_cycle import dialogue_spec
    from test_review_cycle import grant
    frozen, units, final, ctx = fixture()
    assert review.validate_final(final, frozen, units) == final
    body = json.loads(review.messages(frozen, 'final', units, dialogue_context=ctx)['prompt'])
    assert body['output_contract_version'] == review.CONTRACT
    assert body['inputs']['materials'] == frozen
    assert body['inputs']['question_reviews'] == units
    assert body['inputs']['proposal_rubrics'] == frozen['proposal_rubrics']
    assert 'ratings' in body['output_schema']['required']
    assert review.FINDING_FIELDS <= set(body['output_schema']['properties']['issues']['items']['properties'])
    assert dialogue_spec(grant(), rubrics=True)['implementation'] == review.IMPLEMENTATION
    assert dialogue_spec(grant())['implementation'] == 'proposal-review/v14'


def test_whole_review_criterion_is_independent_of_routing_and_prose():
    from edara.agent.proposal_contracts import build_proposal_issue_from_finding, _issue
    finding = dict(rule_id='method_error', evidence_ids=[], message='Conflicting counts.',
        criterion_id='ana-01', locations=['/method/unit'], required_change='Correct the actual count.')
    issue = build_proposal_issue_from_finding(finding, candidate_sha256='a'*64)
    _issue(issue)
    assert issue['rule_id'] == 'method_error'
    changed = build_proposal_issue_from_finding(dict(finding, message='New wording.', criterion_id='ana-02'),
                                               candidate_sha256='b'*64)
    assert changed['issue_id'] == issue['issue_id']
    multi = dict(finding, locations=['/method/unit', '/method/controls'])
    assert review.build_issue(multi, candidate_sha256='a'*64)['issue_id'] == review.build_issue(
        dict(multi, locations=list(reversed(multi['locations']))), candidate_sha256='b'*64)['issue_id']
    with pytest.raises((StateStoreError, ModelOutputError)):
        _issue(dict(issue, required_action='approve'))


def test_prior_findings_keep_criterion_and_requested_source_change():
    from edara.agent.proposal_review_v3 import prior_findings
    finding = dict(rule_id='method_error', evidence_ids=[], message='Explain the count.',
        criterion_id='ana-01', locations=['/method/unit'], required_change='Correct the bound count.')
    issue = review.build_issue(finding, candidate_sha256='a'*64)
    found = prior_findings([dict(path='/review_history/0/issues/0', source_id='original', value=issue)])
    assert len(found) == 1 and found[0]['finding'] == finding


@pytest.mark.parametrize('change', ['criterion', 'location', 'ratings', 'extra'])
def test_review_rejects_unlocated_or_invented_evaluation(change):
    frozen, units, final, _ = fixture()
    finding = dict(rule_id='method_error', evidence_ids=['e1'], message='Concrete scientific issue.',
        criterion_id='ana-01', locations=['/method/unit'], required_change='Correct the bound unit.')
    if change == 'criterion':
        finding['criterion_id'] = 'invented'
        with pytest.raises(ModelOutputError): review.validate_finding(finding, frozen)
    elif change == 'location':
        finding['locations'] = ['/method/absent']
        with pytest.raises(ModelOutputError): review.validate_finding(finding, frozen)
    else:
        if change == 'ratings': final['ratings'].pop()
        if change == 'extra': final['approved'] = True
        with pytest.raises(ModelOutputError): review.validate_final(final, frozen, units)


def test_ledger_assessment_binds_the_actual_reviewer_and_materials():
    from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY
    from edara.agent.proposal_rubrics_native import final_assessment
    from edara.agent.proposal_contracts import validate_proposal_issue_ledger
    frozen, _, final, _ = fixture()
    assessment = final_assessment(frozen, 'c'*64, final['ratings'])
    ledger = review.build_ledger(candidate_sha256='a'*64, review_sha256='b'*64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='c'*64, issues=[], assessment=assessment)
    assert validate_proposal_issue_ledger(ledger) == ledger
    with pytest.raises(StateStoreError):
        review.validate_ledger(dict(ledger, reviewer_receipt_sha256='d'*64))
