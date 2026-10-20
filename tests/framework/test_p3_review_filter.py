from __future__ import annotations

from edara.framework.p3.agents import filter_rubric_ratings


def test_rubric_rating_filter_drops_provider_placeholders():
    criteria = [{"criterion_id": "a"}, {"criterion_id": "b"}]
    raw = {"rubric_ratings": [
        {"criterion_id": "a"}, {"criterion_id": "placeholder"}, {"criterion_id": "b"}]}
    result = filter_rubric_ratings(raw, criteria)
    assert [item["criterion_id"] for item in result["rubric_ratings"]] == ["a", "b"]
