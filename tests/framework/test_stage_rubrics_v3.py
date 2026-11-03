"""Explicit calibration keeps old opinions, gates and frozen projections intact."""
from copy import deepcopy
import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.research import rubrics
from edara.framework.research.policy import PLAN_POLICY
from edara.framework.research.reviews import get_bundle, _validate_output
from tests.framework.test_research_versions import research, approve
from tests.framework.test_stage_rubrics import adopt, review
from tests.framework.test_stage_rubrics_v2 import seed, gap


def test_v3_adoption_preserves_v2_and_requires_new_reviews(research):
    db, service, idea = seed(research)
    old, result, _ = review(db, service, idea, key='v2-review')
    assert result['status'] == 'pass'
    before = {table:[dict(r) for r in db.fetchall('SELECT * FROM '+table)]
              for table in ('research_review_bundles','research_review_attempts','calls')}
    budget = RuntimeService(db.conn).budget()
    adopted = adopt(service, key='v3-adoption', protocol=rubrics.CALIBRATED_PROTOCOL)
    assert adopted['requires_new_bound_reviews'] and adopted['assessments'] == []
    assert service.eligibility(idea['version_id'])['qualification'] != 'eligible'
    assert RuntimeService(db.conn).budget() == budget
    for table, records in before.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM '+table)] == records
    packet = service.review_packet(idea['version_id'])
    assert packet['canonical_rubrics']['protocol'] == rubrics.CALIBRATED_PROTOCOL
    assert set(packet['canonical_rubrics']['spec']['stage_policy']['calibration_examples']) == {'idea'}
    new, result, _ = review(db, service, idea, key='v3-review')
    assert result['status'] == 'pass'
    assert new['policy']['prompts'] != old['policy']['prompts']
    assert get_bundle(db.conn, old['bundle_id'])['attempts'] == old['attempts']
    for target in (rubrics.LEGACY_PROTOCOL, rubrics.PROTOCOL):
        preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=target)
        assert 'rubric_policy_downgrade_forbidden' in preview['blocking_reasons']


@pytest.mark.parametrize('criterion', ['rubric:mea-01', 'rubric:res-01'])
def test_v3_keeps_measurement_and_resource_gaps_blocking(research, criterion):
    from tests.framework.test_research_dfs import method
    db, service, idea = seed(research)
    adopt(service, key='v3-adoption', protocol=rubrics.CALIBRATED_PROTOCOL)
    approve(db, service, idea)
    candidate = method(service, service.current_contract(), idea, 'method')
    bundle, result, _ = review(db, service, candidate,
        lambda raw, packet: gap(raw, packet, criterion))
    assert result['blocking_reasons'] == [criterion]
    assert service.eligibility(candidate['version_id'])['qualification'] != 'eligible'
    # A calibration example cannot reclassify an assigned current defect as future.
    raw = deepcopy(bundle['attempts'][0]['result'])
    raw['items'][criterion]['rubric']['applicability'] = 'future'
    with pytest.raises(FrameworkError):
        _validate_output(raw, bundle['packet']['required_criteria'], bundle['packet'], arbiter=False)


def test_v2_library_and_system_are_unchanged():
    assert rubrics.descriptor(rubrics.PROTOCOL)['spec_sha256'] == '6d8ff1b949ecce84c073c83b48fd245bee286aac979c366a6c85202efc84690c'
    assert hashlib.sha256(rubrics.STAGE_SYSTEM.encode()).hexdigest() == '9265f2058ee2d4d154ba96eff7c3305f271a10f371b48b50fe3acf6d2962e792'
    assert rubrics.descriptor()['protocol'] == rubrics.PROTOCOL
