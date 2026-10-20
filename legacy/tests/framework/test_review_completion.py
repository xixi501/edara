"""Recorded corrections preserve scientific meaning and complete reviewer context."""
import json

import pytest

from edara.framework.context import ContextBuilder
from edara.framework.design.rules import rubric_context
from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import dump
from test_source_review_rework import failed_review, choose, has_rework
from test_science_storage import finish, authorize, add_document, parsed, extract
from test_proposal_storage import pending_candidate


def test_changed_source_defect_can_be_corrected_without_resetting_original_allowance(tmp_path):
    repo, original, draft, document = failed_review(tmp_path, proposal=True)
    first = choose(repo, "review")
    for span in repo.package(first).required_span_ids:
        repo.read_span(first, span)
    # The reviewer fixes uncertain acceptance, but misses one relation endpoint.
    items = tuple(item.model_copy(update={"verdict": "insufficient"}) for item in draft.reviews)
    relations = {a["artifact_id"] for a in repo.artifacts(first) if a["kind"] == "relation"}
    relation = next(i for i, item in enumerate(items) if item.artifact_id in relations)
    items = tuple(item.model_copy(update={"span_ids": item.span_ids[:1]}) if i == relation else item
                  for i, item in enumerate(items))
    incomplete = draft.model_copy(update={"reviews": items})
    receipt, _ = finish(repo, first, incomplete)
    assert receipt.status == "partial"
    assert {row["artifact_id"] for row in repo.inspect("review")} == {
        item.artifact_id for item in items} - {items[relation].artifact_id}
    assert [item.code for item in receipt.items if item.status == "rejected"] == ["review_source_declaration"]
    assert has_rework(repo)
    before = [r for r in AsyncCalls(repo).rows() if r["task_id"] in {original.task_id, first.task_id}]
    second = choose(repo, "review")
    feedback = repo.package(second).submission_feedback
    assert feedback.ancestor_task_ids == (original.task_id,)
    assert feedback.diagnostics[0].missing_span_ids
    assert set(feedback.diagnostics[0].required_span_ids) <= set(feedback.diagnostics[0].delivered_span_ids)
    assert second.resources.max_model_calls == first.resources.max_model_calls - 1
    for span in repo.package(second).required_span_ids:
        repo.read_span(second, span)
    corrected = draft.model_copy(update={"reviews": tuple(
        item.model_copy(update={"verdict": "insufficient"}) for item in draft.reviews)})
    assert finish(repo, second, corrected)[0].status == "recorded"
    states = repo.observe().research[0]["source_review_feedback"]
    assert {s["status"] for s in states} == {"handled"}
    assert [r for r in AsyncCalls(repo).rows() if r["task_id"] in {original.task_id, first.task_id}] == before
    assert len(repo.inspect("review")) == len(draft.reviews)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire, label="later-source", parse=parsed(version="2"))
    finish(repo, acquire)
    extract(repo)
    ordinary = authorize(repo, "review")
    assert repo.package(ordinary).submission_feedback is None


def test_repeated_earlier_defect_does_not_authorize_another_correction(tmp_path):
    repo, original, draft, _ = failed_review(tmp_path)
    first = choose(repo, "review")
    for span in repo.package(first).required_span_ids:
        repo.read_span(first, span)
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, first, draft)
    repo.report_failure(first.task_id, rejected.value.code, str(rejected.value))
    assert not has_rework(repo)
    assert repo.inspect("review") == []


def test_new_omission_cannot_hide_an_unfixed_uncertain_source_defect(tmp_path):
    repo, _, draft, _ = failed_review(tmp_path)
    child = choose(repo, "review")
    for span in repo.package(child).required_span_ids:
        repo.read_span(child, span)
    relation_ids = {a["artifact_id"] for a in repo.artifacts(child) if a["kind"] == "relation"}
    changed = draft.model_copy(update={"reviews": tuple(reversed(tuple(
        item.model_copy(update={"span_ids": item.span_ids[:1]}) if item.artifact_id in relation_ids else item
        for item in draft.reviews)))})
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, child, changed)
    repo.report_failure(child.task_id, rejected.value.code, str(rejected.value))
    assert not has_rework(repo)
    assert repo.inspect("review") == []


def test_author_and_policy_receive_complete_frozen_rubrics_in_actual_requests(tmp_path):
    repo, task, calls, _ = pending_candidate(tmp_path)
    expected = rubric_context(task.work_kind)
    assert repo.package(task).rubrics == expected
    assert expected["specification"]["criteria"][0]["anchors"]["stage_adequate"]
    assert expected["specification"]["stage_policy"]["review"]
    actual = [json.loads(m["data"]["content"])["package"]["rubrics"]
        for row in calls.rows() if row["task_id"] == task.task_id
        for m in row["request"].get("messages", ()) if m["type"] == "human"
        and isinstance(m["data"]["content"], str) and m["data"]["content"].startswith('{"artifacts":')]
    assert actual and all(value == expected for value in actual)
    policies = [json.loads(m["data"]["content"])["observation"]["research"][0]["proposal"]["rubrics"]
        for row in calls.rows() if row["task_id"] == repo.root_task().task_id
        for m in row["request"].get("messages", ()) if m["type"] == "human"]
    assert policies and all(value == rubric_context("review_proposal") for value in policies)
    with repo.workspace.transaction() as db:
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
        package = json.loads(row[0])
        package["rubrics"]["specification"]["criteria"][0]["anchors"] = {}
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?", (dump(package), repo.run_id, task.task_id))
    with pytest.raises(FrameworkError, match="complete frozen Rubrics"):
        ContextBuilder(repo).build(task)


@pytest.mark.parametrize("defect", [None, "missing_body", "changed_body", "wire_missing"])
def test_source_declaration_feedback_requires_original_text_in_bound_request(tmp_path, defect):
    from copy import deepcopy
    from edara.framework.storage.review_diagnostics import require_request_sources
    repo, original, _, _ = failed_review(tmp_path)
    package = repo.package(original)
    context = ContextBuilder(repo).build(original)
    if defect == "missing_body":
        context["mandatory_spans"] = []
    if defect == "changed_body":
        context["mandatory_spans"][0]["text"] = "Not the recorded original text"
    content = json.dumps(context)
    request = {"messages": [{"type": "human", "data": {"content": content}}],
               "prepared_call": {"body": {"messages": [{"role": "user", "content": content}]}}}
    if defect == "wire_missing":
        request["prepared_call"]["body"]["messages"] = []
    with repo.workspace.connection() as db:
        row = dict(db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND response_ref IS NOT NULL ORDER BY rowid LIMIT 1",
                              (repo.run_id, original.task_id)).fetchone())
    row["request_ref"] = dump(repo.blobs.put(deepcopy(request)))
    if defect:
        with pytest.raises(FrameworkError) as failure:
            require_request_sources(repo, package, row)
        assert failure.value.code in {"unread_source", "source_delivery"}
    else:
        require_request_sources(repo, package, row)
