from __future__ import annotations

from edara.framework.design.rubrics_v2 import spec_v2


def test_v2_keeps_v1_and_adds_six_criteria():
    spec = spec_v2()
    ids = [item["criterion_id"] for item in spec["criteria"]]
    assert len(ids) == 20
    assert len(set(ids)) == 20
    assert {"rq-01", "rq-02", "exp-01", "exp-02", "exp-03", "eth-01"} <= set(ids)
    assert spec["version"] == "v2-candidate"
    assert spec["approval"]["decision"] == "candidate"
