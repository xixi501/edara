"""Candidate-scoped source applications retain unrelated scientific branches."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest
from langchain_core.messages import HumanMessage, messages_to_dict

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import CandidateAssessment, CandidateComparison, ProposalDraft, ProposalResult
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.coverage import SourceScreening, MaterialCoverageReview
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.material_coverage import scoped_source_state

from test_material_coverage import fixture_reviewer, strict_run
from test_proposal_storage import decide_recorded
from test_science_storage import add_document, candidate as source_candidate, search, saved, finish


class Hold(BaseException):
    pass


def pending_scoped_supplement(tmp_path, monkeypatch):
    fixture_reviewer(monkeypatch)
    original = ProposalFakeModel._science_worker
    def reply(messages):
        name, draft = original(messages)
        if name == "ProposalDraft" and draft["kind"] == "compare_candidates":
            draft = deepcopy(draft)
            identity = draft["comparison"]["candidate_ids"][0]
            draft["comparison"].update(recommendation="supplement", preferred_candidate_id=None,
                findings=[{"key": "check-adaptation-prior-work", "artifact_id": identity,
                    "locations": ["mechanism"], "reason": "An additional report could bear on this candidate adaptation.",
                    "required_change": "Inspect the new report for the exact first candidate adaptation.", "required_action": "supplement"}])
        return name, draft
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(reply))
    repo = strict_run(tmp_path)
    calls, held = AsyncCalls(repo), []
    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "before_worker" and task.work_kind == "acquire" and any(g.affected_ids for g in repo.package(task).gaps):
            held.append(task)
            raise Hold()
    with pytest.raises(Hold):
        asyncio.run(run(repo, calls, hooks=hook))
    assert len(held) == 1
    comparison = next(a for a in reversed(repo.inspect("proposal")) if a["kind"] == "comparison")
    a, b = comparison["data"]["candidate_ids"]
    assessments = {r["data"]["candidate_id"]: r for r in repo.inspect("proposal") if r["kind"] == "assessment"}
    return repo, calls, held[0], a, b, assessments


def new_source(repo, grant, name, *, document=True, label=None):
    item = source_candidate(name, title="A report registered for explicit grant scope " + name)
    if document:
        source, doc, _, _ = add_document(repo, grant, item=item, label=label or name)
        return source, doc
    result = search(repo, grant, (item,), label="search/" + name)
    return repo.add_source(grant, item, result["search_id"]), None


def model_result(repo, task, draft, label):
    context = ContextBuilder(repo).build(task)
    call = saved(repo, task, label, draft, request={"messages": messages_to_dict([HumanMessage(content=json.dumps(context))])})
    return ProposalResult(draft=draft, read_set=repo.science_reads(task.task_id),
        artifact_read_set=repo.proposal_reads(task.task_id), call_ids=(call,))


def recheck_task(repo, candidate_id):
    action = next(a for a in repo.legal_actions(repo.observe()) if any(
        x["work_kind"] == "check_candidate" and candidate_id in x["input_ids"] for x in a.get("assignments", ())))
    decision = decide_recorded(repo, DecisionDraft.model_validate({**action, "reason": "Review the exact newly extended candidate material scope"}))
    return repo.task(decision.task_ids[0])


def excluded_review(repo, task, original):
    value = deepcopy(original["data"])
    previous = {s["source_id"] for s in value["material_coverage"]["sources"]}
    for source in repo.package(task).material_coverage["sources"]:
        if source["source_id"] not in previous:
            value["material_coverage"]["sources"].append({"source_id": source["source_id"],
                "judgment": "excluded", "basis": "catalog", "span_ids": [],
                "reason": "Independent catalogue inspection finds a different intervention and no relevance to the assigned adaptation."})
    value["resolved_finding_keys"] = list(repo.package(task).finding_ids)
    value["resolution_evidence"] = ["Independent source-scope inspection found the introduced report addresses another intervention; the original candidate evidence is unchanged."] if value["resolved_finding_keys"] else []
    return ProposalDraft(kind="check_candidate", text="Independent review retains the original candidate and explains the new source exclusion.",
                         assessment=CandidateAssessment.model_validate(value))


def test_scoped_source_invalidates_only_a_review_even_when_author_excluded_it(tmp_path, monkeypatch):
    repo, _, task, a, b, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    source, _ = new_source(repo, task, "new-a")
    context = ContextBuilder(repo).build(task)
    draft = ScienceDraft(kind="acquire", text="Saved the supplemental report and author reading choice.",
        source_screenings=(SourceScreening(source_id=source.source_id, judgment="excluded", basis="catalog",
            reason="The acquiring author considers the report outside the candidate scope."),))
    call = saved(repo, task, "author-exclusion", draft, request={"messages": messages_to_dict([HumanMessage(content=json.dumps(context))])})
    from edara.framework.domain.science import ScienceResult
    repo.submit(task, ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,)))
    records = {r["artifact_id"]: r for r in repo.inspect("proposal")}
    assert records[a]["current"] and records[b]["current"]
    assert not records[assessments[a]["artifact_id"]]["current"]
    assert records[assessments[b]["artifact_id"]]["current"]
    assert not [x for x in repo.legal_actions(repo.observe()) if x["action"] == "select"]
    assert any(x["work_kind"] == "check_candidate" and a in x["input_ids"]
               for item in repo.legal_actions(repo.observe()) for x in item.get("assignments", ()))
    assert not any(x["work_kind"] == "check_candidate" and b in x["input_ids"]
                   for item in repo.legal_actions(repo.observe()) for x in item.get("assignments", ()))
    with repo.workspace.connection() as db:
        scope = scoped_source_state(repo, db, assessments[a])
    assert scope["unreviewed_source_ids"] == [source.source_id]


def test_independent_exclusion_of_new_scoped_source_allows_fresh_comparison_and_selection(tmp_path, monkeypatch):
    repo, _, grant, a, b, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    source, _ = new_source(repo, grant, "new-a")
    # Complete the acquisition with a reading choice, not a scientific verdict.
    context = ContextBuilder(repo).build(grant)
    acquisition = ScienceDraft(kind="acquire", text="Recorded an author exclusion, subject to independent coverage review.",
        source_screenings=(SourceScreening(source_id=source.source_id, judgment="excluded", basis="catalog",
            reason="Author selects other material for scientific extraction."),))
    call = saved(repo, grant, "acquisition", acquisition, request={"messages": messages_to_dict([HumanMessage(content=json.dumps(context))])})
    from edara.framework.domain.science import ScienceResult
    repo.submit(grant, ScienceResult(draft=acquisition, read_set=repo.science_reads(grant.task_id), call_ids=(call,)))
    task = recheck_task(repo, a)
    draft = excluded_review(repo, task, assessments[a])
    receipt = repo.submit(task, model_result(repo, task, draft, "fresh-review"))
    assert receipt.status == "recorded"
    candidates = {r["artifact_id"]: r for r in repo.inspect("proposal") if r["kind"] == "candidate"}
    assert set(candidates) == {a, b} and all(r["current"] for r in candidates.values())
    assert repo.inspect("proposal", assessments[b]["artifact_id"])["current"]
    challenge_task = recheck_task(repo, a)
    assert challenge_task.challenge_of
    assert repo.submit(challenge_task, model_result(repo, challenge_task,
        excluded_review(repo, challenge_task, assessments[a]), "independent-scope-challenge")).status == "recorded"
    action = next(item for item in repo.legal_actions(repo.observe()) if any(x["work_kind"] == "compare_candidates" for x in item.get("assignments", ())))
    admitted = decide_recorded(repo, DecisionDraft.model_validate({**action, "reason": "Compare unchanged candidates with current independent material scope"}))
    comparison_task = repo.task(admitted.task_ids[0])
    new_a = next(r for r in reversed(repo.inspect("proposal")) if r["kind"] == "assessment" and r["data"]["candidate_id"] == a)
    comparison = CandidateComparison(candidate_ids=(a, b), assessment_ids=(new_a["artifact_id"], assessments[b]["artifact_id"]),
        recommendation="select", preferred_candidate_id=a, reasons=("The new report was independently excluded; exact candidate conditions and prior evidence remain adequate.",))
    result = model_result(repo, comparison_task, ProposalDraft(kind="compare_candidates", text="Current independent common comparison.", comparison=comparison), "fresh-comparison")
    assert repo.submit(comparison_task, result).status == "recorded"
    action = next(item for item in repo.legal_actions(repo.observe()) if any(x.get("challenge_of")
        and x["work_kind"] == "compare_candidates" for x in item.get("assignments", ())))
    admitted = decide_recorded(repo, DecisionDraft.model_validate({**action, "reason": "Independently challenge the exact comparison"}))
    challenge_task = repo.task(admitted.task_ids[0])
    independent = model_result(repo, challenge_task, ProposalDraft(kind="compare_candidates",
        text="Independent comparison of the same source scope.", comparison=comparison), "comparison-challenge")
    assert repo.submit(challenge_task, independent).status == "recorded"
    assert any(item["action"] == "select" and item["selected_candidate_id"] == a for item in repo.legal_actions(repo.observe()))
    assert all(g["status"] == "open" for g in repo.inspect("gap"))  # No automatic issue closure.


def test_new_scope_during_review_becomes_stale_without_permanent_failure_or_lost_fees(tmp_path, monkeypatch):
    repo, calls, grant, a, _, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    first, _ = new_source(repo, grant, "first-a", document=False)
    task = recheck_task(repo, a)
    result = model_result(repo, task, excluded_review(repo, task, assessments[a]), "saved-old-scope-response")
    row_before = next(r for r in calls.rows() if r["task_id"] == task.task_id and r["response"])
    second, _ = new_source(repo, grant, "second-a", document=False)
    with pytest.raises(FrameworkError) as error:
        repo.submit(task, result)
    assert error.value.code == "stale_dependency"
    repo.report_failure(task.task_id, error.value.code, str(error.value))
    assert repo.receipt(task.task_id).status == "stale"
    assert task.task_id not in repo.observe().blocked_task_ids
    after = next(r for r in calls.rows() if r["operation_id"] == row_before["operation_id"])
    assert after["send_count"] == row_before["send_count"] == 1
    assert after["cost_microusd"] == row_before["cost_microusd"] > 0 and after["response"] == row_before["response"]
    assert any(x["work_kind"] == "check_candidate" and a in x["input_ids"]
               for item in repo.legal_actions(repo.observe()) for x in item.get("assignments", ()))
    with repo.workspace.connection() as db:
        scope = scoped_source_state(repo, db, {"target_id": task.target_id, "task_id": task.task_id, "data": result.draft.assessment.model_dump(mode="json")})
    assert scope["unreviewed_source_ids"] == [second.source_id]
    assert set(scope["unavailable_source_ids"]) == {first.source_id, second.source_id}
    assert "not scientific counterevidence" in scope["unavailable_meaning"]


def test_ordinary_source_from_unrelated_grant_does_not_invalidate_candidate_assessments(tmp_path, monkeypatch):
    repo, _, _, a, b, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    # The original discovery grant has no candidate affected_ids. Its source
    # metadata is not promoted to a global all-candidates invalidation version.
    original_grant = next(t for t in repo.tasks() if t.work_kind == "acquire" and not any(g.affected_ids for g in repo.package(t).gaps))
    source, _ = new_source(repo, original_grant, "ordinary", document=False)
    assert repo.inspect("proposal", assessments[a]["artifact_id"])["current"]
    assert repo.inspect("proposal", assessments[b]["artifact_id"])["current"]
    with repo.workspace.connection() as db:
        assert source.source_id not in scoped_source_state(repo, db, assessments[a])["source_ids"]
        assert source.source_id not in scoped_source_state(repo, db, assessments[b])["source_ids"]


def test_catalogue_exclusion_needs_no_fulltext_but_later_document_reopens_only_a(tmp_path, monkeypatch):
    repo, _, grant, a, b, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    source, _ = new_source(repo, grant, "catalogue-a", document=False)
    task = recheck_task(repo, a)
    review = excluded_review(repo, task, assessments[a])
    assert repo.submit(task, model_result(repo, task, review, "catalogue-exclusion")).status == "recorded"
    current = next(r for r in reversed(repo.inspect("proposal")) if r["kind"] == "assessment" and r["data"]["candidate_id"] == a)
    with repo.workspace.connection() as db:
        scope = scoped_source_state(repo, db, current)
    assert scope["current"] and scope["selectable"]
    assert scope["unavailable_source_ids"] == scope["independently_excluded_unavailable_ids"] == [source.source_id]
    assert not scope["pending_unavailable_source_ids"]
    challenge_task = recheck_task(repo, a)
    assert challenge_task.challenge_of
    assert repo.submit(challenge_task, model_result(repo, challenge_task,
        excluded_review(repo, challenge_task, assessments[a]), "catalogue-challenge")).status == "recorded"
    assert any(x["work_kind"] == "compare_candidates" for action in repo.legal_actions(repo.observe()) for x in action.get("assignments", ()))
    # New original information is a new scope snapshot even though the source
    # identity stays unchanged; the earlier metadata judgment is preserved.
    same, document = new_source(repo, grant, "catalogue-a", document=True, label="catalogue-a-arrival")
    assert same.source_id == source.source_id and document
    assert not repo.inspect("proposal", current["artifact_id"])["current"]
    assert repo.inspect("proposal", assessments[b]["artifact_id"])["current"]
    assert repo.inspect("proposal", a)["current"] and repo.inspect("proposal", b)["current"]
    with repo.workspace.connection() as db:
        scope = scoped_source_state(repo, db, current)
    assert scope["changed_source_ids"] == [source.source_id]


def test_relevant_unavailable_material_is_a_gap_not_scientific_denial_or_failed_review(tmp_path, monkeypatch):
    repo, _, grant, a, b, assessments = pending_scoped_supplement(tmp_path, monkeypatch)
    source, _ = new_source(repo, grant, "unavailable-a", document=False)
    task = recheck_task(repo, a)
    review = excluded_review(repo, task, assessments[a])
    value = review.assessment.model_dump(mode="json")
    for item in value["material_coverage"]["sources"]:
        if item["source_id"] == source.source_id:
            item.update(judgment="relevant", basis="catalog", span_ids=[],
                reason="The approved source catalogue addresses the exact adaptation, but its original is unavailable.")
    for dimension in value["material_coverage"]["dimensions"]:
        if dimension["dimension"] == "related_work":
            dimension.update(judgment="gap", evidence_ids=[], needed_fact="Read this scoped report before deciding what it establishes.",
                reason="Metadata suggests relevance; unavailable original text supplies no scientific conclusion.")
    value["resolved_finding_keys"], value["resolution_evidence"] = [], []
    value["findings"] = [finding for identity in repo.package(task).historical_artifact_ids
        for finding in repo.inspect("proposal", identity)["data"].get("findings", ())
        if finding["key"] in repo.package(task).finding_ids]
    review = review.model_copy(update={"assessment": CandidateAssessment.model_validate(value)})
    assert repo.submit(task, model_result(repo, task, review, "unavailable-gap")).status == "recorded"
    assert task.task_id not in repo.observe().blocked_task_ids
    current = next(r for r in reversed(repo.inspect("proposal")) if r["kind"] == "assessment" and r["data"]["candidate_id"] == a)
    assert current["current"]
    with repo.workspace.connection() as db:
        scope = scoped_source_state(repo, db, current)
    assert not scope["selectable"] and scope["pending_unavailable_source_ids"] == [source.source_id]
    assert any(g["status"] == "open" and g["affected_ids"] == [a] for g in repo.inspect("gap"))
    assert not any(x["action"] == "select" and x["selected_candidate_id"] == a for x in repo.legal_actions(repo.observe()))
    assert repo.inspect("proposal", assessments[b]["artifact_id"])["current"]
    assert all(item["judgment"] != "contradicted" for item in current["data"]["conditions"])
