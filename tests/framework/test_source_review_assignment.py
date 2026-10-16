"""Readable endpoints do not gain review authority from an erroneous judgment."""
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ReviewItem, ScienceResult
from edara.framework.storage.async_calls import AsyncCalls

from test_proposal_storage import proposal_run
from test_raw_source_review_rework import (enable_loop, independent_insufficient,
    policy_review, review_request, save_raw)
from test_science_storage import add_document, authorize, candidate, extract, finish, review
from test_single_action_agent import worker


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


@pytest.mark.parametrize("historical_code", [False, True])
def test_readable_extra_gets_policy_rework_without_reviewing_that_endpoint(tmp_path, monkeypatch, historical_code):
    repo, task, complete, extra, spans = endpoint_context(tmp_path)
    assigned = repo.package(task).review_artifact_ids
    original_formal = repo.inspect("review")
    broken = complete.model_copy(update={"reviews": (*complete.reviews,
        ReviewItem(artifact_id=extra, verdict="accepted", reason="This readable endpoint was not assigned.", span_ids=spans))})
    operation, _ = save_raw(repo, task, "overcovered-original", broken.model_dump(mode="json"),
        request=review_request(repo, task))
    result = ScienceResult(draft=broken, read_set=repo.science_reads(task.task_id), call_ids=(operation,))
    with pytest.raises(FrameworkError) as error:
        repo.submit(task, result)
    assert error.value.code == "review_coverage"
    repo.report_failure(task.task_id, "review_scope" if historical_code else error.value.code,
        "A readable context object was mistakenly given an unassigned judgment.")
    assert repo.inspect("review") == original_formal and repo.receipt(task.task_id) is None
    child = policy_review(repo, monkeypatch)
    package = repo.package(child)
    assert package.review_artifact_ids == assigned and extra not in package.review_artifact_ids
    assert child.resources.max_model_calls == task.resources.max_model_calls - 1
    assert any(d.artifact_id == extra and d.code == "review_coverage" and d.error_type == "not_assigned"
        for d in package.submission_feedback.diagnostics)
    before = [row for row in AsyncCalls(repo).rows() if row["task_id"] == task.task_id]
    independent_insufficient(monkeypatch)
    calls = AsyncCalls(repo)
    corrected = worker(repo, child, calls)
    assert {item.artifact_id for item in corrected.draft.reviews} == set(assigned)
    assert repo.submit(child, corrected).status == "recorded"
    after = repo.inspect("review")
    assert [row for row in after if row["artifact_id"] == extra] == [row for row in original_formal if row["artifact_id"] == extra]
    assert [row for row in calls.rows() if row["task_id"] == task.task_id] == before
    raw = repo.blobs.get(package.submission_feedback.original_response)
    assert len(raw["data"]["tool_calls"][0]["args"]["reviews"]) == len(assigned) + 1
    def enums(value):
        if isinstance(value, dict):
            return ([value["enum"]] if "enum" in value else []) + [e for item in value.values() for e in enums(item)]
        if isinstance(value, list):
            return [e for item in value for e in enums(item)]
        return []
    actual_enums = [e for row in calls.rows() if row["task_id"] == child.task_id for e in enums(row["request"].get("tools", []))]
    assert list(assigned) in actual_enums
    assert not any(extra in enum for enum in actual_enums)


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
