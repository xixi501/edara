"""A full review resubmission gets its own single format-correction chance."""

from types import SimpleNamespace

from edara.framework.storage.format_repair import _feedback_lineage_exhausted


def task(*, work_kind="review", correction_of=None):
    return SimpleNamespace(work_kind=work_kind, correction_of=correction_of)


def feedback(*, code="review_shape", original_task_id="original", ancestor_task_ids=()):
    return SimpleNamespace(
        code=code,
        original_task_id=original_task_id,
        ancestor_task_ids=tuple(ancestor_task_ids),
    )


def test_full_review_resubmission_is_not_blocked_by_original_task_correction():
    assert not _feedback_lineage_exhausted(
        task(), feedback(), {"original"}
    )


def test_correction_task_and_non_review_submission_keep_lineage_exhaustion():
    assert _feedback_lineage_exhausted(
        task(correction_of="original"),
        feedback(),
        {"original"},
    )
    assert _feedback_lineage_exhausted(
        task(work_kind="synthesize"),
        feedback(),
        {"original"},
    )
    assert _feedback_lineage_exhausted(
        task(),
        feedback(code="uncertain_source"),
        {"original"},
    )


def test_ancestor_format_repair_still_blocks_the_full_resubmission():
    assert _feedback_lineage_exhausted(
        task(),
        feedback(ancestor_task_ids=("intermediate",)),
        {"intermediate"},
    )


def test_no_feedback_is_not_exhausted():
    assert not _feedback_lineage_exhausted(task(), None, {"anything"})
