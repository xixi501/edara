"""Calibration cannot waive current scientific gaps or reuse old approvals."""
from copy import deepcopy
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.research import rubrics
from edara.framework.research.reviews import _validate_output
from tests.framework.test_research_versions import research, approve
from tests.framework.test_stage_rubrics import adopt, review
from tests.framework.test_stage_rubrics_v2 import seed, gap


@pytest.mark.parametrize('criterion', ['rubric:res-01', 'rubric:mea-01', 'rubric:dat-02'])
@pytest.mark.parametrize('protocol', [rubrics.EXPLAINED_PROTOCOL, rubrics.TIMED_PROTOCOL, rubrics.INTEGRITY_PROTOCOL])
def test_v4_retains_scientific_blockers_and_requires_fresh_review(research, criterion, protocol):
    from tests.framework.test_research_dfs import method
    db, service, idea = seed(research)
    adopt(service, key='v3', protocol=rubrics.CALIBRATED_PROTOCOL)
    approve(db, service, idea, key='v3-idea')
    old = [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles')]
    budget = RuntimeService(db.conn).budget()
    adopted = adopt(service, key='candidate', protocol=protocol)
    assert adopted['requires_new_bound_reviews']
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles')] == old
    assert RuntimeService(db.conn).budget() == budget
    approve(db, service, idea, key='v4-idea')
    candidate = method(service, service.current_contract(), idea, 'method')
    bundle, result, _ = review(db, service, candidate, lambda raw, packet: gap(raw, packet, criterion))
    assert result['blocking_reasons'] == [criterion]
    assert service.eligibility(candidate['version_id'])['qualification'] != 'eligible'
    raw = deepcopy(bundle['attempts'][0]['result'])
    raw['items'][criterion]['rubric']['applicability'] = 'future'
    with pytest.raises(FrameworkError):
        _validate_output(raw, bundle['packet']['required_criteria'], bundle['packet'], arbiter=False)


def test_v4_stage_projection_keeps_exact_existing_criteria():
    before = rubrics.descriptor(rubrics.CALIBRATED_PROTOCOL)
    after = rubrics.descriptor(rubrics.EXPLAINED_PROTOCOL)
    assert before['stage_criterion_ids'] == after['stage_criterion_ids']
    assert [len(after['stage_criterion_ids'][s]) for s in ['idea','method','proposal','experiment_plan']] == [5,8,4,8]
    assert before['spec_sha256'] != after['spec_sha256']
