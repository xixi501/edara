"""Readable endpoints do not gain review authority from an erroneous judgment."""
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ReviewItem, ScienceResult

from test_proposal_storage import proposal_run
from test_raw_source_review_rework import enable_loop, review_request, save_raw
from test_science_storage import add_document, authorize, candidate, extract, finish, review


def endpoint_context(tmp_path):
    repo = proposal_run(tmp_path)
    enable_loop(repo)
    acquisition = authorize(repo, "acquire")
    _, original_doc, _, _ = add_document(repo, acquisition)
    finish(repo, acquisition)
    extract(repo)
    first, draft = review(repo)
    finish(repo, first, draft)
    # A separate unread paper makes extraction admissible. The new relation
    # still uses the same current, already reviewed endpoints from paper one.
    acquisition = authorize(repo, "acquire")
    add_document(repo, acquisition, candidate("second-paper"), label="second-paper")
    finish(repo, acquisition)
    extract(repo, document=original_doc, relation="bounds")
    task, complete = review(repo)
    package = repo.package(task)
    extra = next(key for key in package.artifact_ids if key not in package.review_artifact_ids)
    assert len(package.review_artifact_ids) == 1
    with repo.workspace.connection() as db:
        assert repo._artifact(db, extra)["review_status"] == "accepted"
        spans = tuple(sorted(repo._artifact_spans(db, extra)))
    return repo, task, complete, extra, spans


def test_readable_extra_is_recorded_without_gaining_review_authority(tmp_path):
    repo, task, complete, extra, spans = endpoint_context(tmp_path)
    assigned = repo.package(task).review_artifact_ids
    original_formal = repo.inspect("review")
    broken = complete.model_copy(update={"reviews": (*complete.reviews,
        ReviewItem(artifact_id=extra, verdict="accepted", reason="This readable endpoint was not assigned.", span_ids=spans))})
    operation, _ = save_raw(repo, task, "overcovered-original", broken.model_dump(mode="json"),
        request=review_request(repo, task))
    result = ScienceResult(draft=broken, read_set=repo.science_reads(task.task_id), call_ids=(operation,))
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded"
    assert {item.key for item in receipt.items if item.status == "recorded"} == set(assigned)
    assert {item.key for item in receipt.items if item.status == "rejected"} == {extra}
    after = repo.inspect("review")
    # Every assigned object gains its own formal verdict from this task.
    assert {row["artifact_id"] for row in after if row["task_id"] == task.task_id} == set(assigned)
    # The unassigned endpoint keeps exactly its earlier verdicts; nothing new is adopted.
    assert [row for row in after if row["artifact_id"] == extra] == [row for row in original_formal if row["artifact_id"] == extra]
    assert not any(row["task_id"] == task.task_id and row["artifact_id"] == extra for row in after)
    # Nothing is outstanding, so no correction lane and no blocked task remains.
    assert not repo.observe().research[0].get("source_review_feedback")
    assert task.task_id not in repo.observe().blocked_task_ids


def test_readable_extra_with_unread_foreign_span_is_not_a_coverage_remedy(tmp_path):
    repo, task, complete, extra, _ = endpoint_context(tmp_path)
    broken = complete.model_copy(update={"reviews": (*complete.reviews,
        ReviewItem(artifact_id=extra, verdict="accepted", reason="Foreign citations remain unauthorized.", span_ids=("foreign-span",)))})
    operation, _ = save_raw(repo, task, "foreign-extra", broken.model_dump(mode="json"))
    result = ScienceResult(draft=broken, read_set=repo.science_reads(task.task_id), call_ids=(operation,))
    with pytest.raises(FrameworkError) as error:
        repo.submit(task, result)
    assert error.value.code == "unread_source"
    repo.report_failure(task.task_id, error.value.code, str(error.value))
    assert not repo.observe().research[0].get("source_review_feedback")
