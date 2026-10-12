"""Shared identities for explicit, bounded Proposal response delivery.

This is an internal response protocol, not provider-side JSON Schema. Scientific
artifact versions and their source gates remain independently authoritative.
"""
from copy import deepcopy

VERSION = 'edara.proposal-response-contract/v1'
DIAGNOSTIC = 'edara.proposal-response-diagnostic/v1'
NORMALIZATION = 'edara.proposal-response-normalization/v1'
DELIVERY = 'edara.proposal-response-delivery/v1'
STAGES = {
    'compare_hypotheses': 'comparison',
    'design_method': 'method',
    'design_research_plan': 'plan',
    'review_research_proposal': 'reviewer',
}
MAX_STAGE_REMEDIES = 1


def normalize_response(operation, value):
    """Return a copy and an exact change list; never infer scientific content."""
    result, changes = deepcopy(value), []
    if operation != 'compare_hypotheses' or not isinstance(result, dict):
        return result, changes
    assessments = result.get('assessments')
    if not isinstance(assessments, list):
        return result, changes
    for index, assessment in enumerate(assessments):
        if not isinstance(assessment, dict) or not isinstance(assessment.get('checks'), list):
            continue
        for number, check in enumerate(assessment['checks']):
            if (isinstance(check, dict) and check.get('status') == 'supported'
                    and 'verification' in check and check['verification'] is None):
                changes.append(dict(path=f'/assessments/{index}/checks/{number}/verification',
                    rule='supported_verification_null_to_empty', before=None, after=''))
                check['verification'] = ''
    return result, changes
