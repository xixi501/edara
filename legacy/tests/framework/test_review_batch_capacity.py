"""Review tasks are bounded batches; unsent objects remain pending."""

from edara.framework.storage.science_repository import _bounded_review_selection


def artifacts(count):
    return [
        {"artifact_id": f"artifact-{index:02d}", "review_status": "not_reviewed"}
        for index in range(count)
    ]


def test_review_batch_is_deterministic_and_bounded_by_config():
    selected = _bounded_review_selection(artifacts(13), 4)
    assert [item["artifact_id"] for item in selected] == [
        "artifact-00",
        "artifact-01",
        "artifact-02",
        "artifact-03",
    ]


def test_review_batch_can_be_one_and_does_not_drop_the_rest():
    all_objects = artifacts(5)
    selected = _bounded_review_selection(all_objects, 1)
    assert {item["artifact_id"] for item in selected} == {"artifact-00"}
    assert {item["artifact_id"] for item in all_objects} - {
        item["artifact_id"] for item in selected
    } == {item["artifact_id"] for item in all_objects[1:]}


def test_review_batch_respects_the_configured_limit_and_keeps_short_sets():
    assert len(_bounded_review_selection(artifacts(3), 4)) == 3
    assert len(_bounded_review_selection(artifacts(13), 3)) == 3
    assert len(_bounded_review_selection(artifacts(13), 20)) == 13
