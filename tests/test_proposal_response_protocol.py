from copy import deepcopy
from edara.agent.proposal_response_protocol import normalize_response


def test_only_explicit_supported_null_is_equivalent():
    original = dict(assessments=[dict(checks=[
        dict(status='supported', verification=None),
        dict(status='unknown', verification=None),
        dict(status='contradicted', verification=None),
        dict(status='supported'),
    ])])
    before = deepcopy(original)
    value, changes = normalize_response('compare_hypotheses', original)
    assert original == before
    assert value['assessments'][0]['checks'][0]['verification'] == ''
    assert value['assessments'][0]['checks'][1:] == original['assessments'][0]['checks'][1:]
    assert changes == [dict(path='/assessments/0/checks/0/verification',
        rule='supported_verification_null_to_empty', before=None, after='')]
    assert normalize_response('design_method', original) == (original, [])
