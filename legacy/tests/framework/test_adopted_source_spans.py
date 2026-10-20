"""Adopted citations are distinct from the complete contextual source read set."""
import json

import pytest
from langchain_core.messages import HumanMessage, messages_to_dict

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft, ScienceResult
from edara.framework.storage.resources import ResourceLedger
from test_science_storage import setup_science, authorize, add_document, candidate, parsed, finish, extract, review, saved


OBJECTION = "Original source-quality objection: these uncertain paragraphs cannot be accepted as reliable evidence."


def submit_with_context(repo, task, draft, label="submission"):
    context = ContextBuilder(repo).build(task)
    call = saved(repo, task, label, draft, request={"messages": messages_to_dict([
        HumanMessage(content=json.dumps(context, sort_keys=True))])})
    result = ScienceResult(draft=draft, read_set=repo.science_reads(task.task_id), call_ids=(call,))
    return repo.submit(task, result), context, call


def mixed_sources(tmp_path, *, accept_uncertain=False):
    repo = setup_science(tmp_path)
    acquisition = authorize(repo, "acquire")
    _, uncertain, _, _ = add_document(repo, acquisition, candidate("uncertain"), label="uncertain",
        parse=parsed(uncertain=True, finding="OLD_UNCERTAIN_COUNTEREVIDENCE: condition C fails and method M reduces the measured score."))
    _, reliable, _, _ = add_document(repo, acquisition, candidate("reliable"), label="reliable",
        parse=parsed(finding="NEW_RELIABLE_EVIDENCE: the experiment satisfies condition C and method M improves the measured score."))
    finish(repo, acquisition)
    extract(repo, document=uncertain, relation="contradicts")
    extract(repo, document=reliable, relation="supports")
    reviewer, draft = review(repo)
    uncertain_spans = {span.span_id for span in uncertain.spans}
    with repo.workspace.connection() as db:
        bad = {item.artifact_id for item in draft.reviews if repo._artifact_spans(db, item.artifact_id) & uncertain_spans}
        good_relation = next(item["artifact_id"] for item in repo._target_artifacts(db, "method")
            if item["kind"] == "relation" and item["artifact_id"] not in bad)
        bad_relation = next(item["artifact_id"] for item in repo._target_artifacts(db, "method")
            if item["kind"] == "relation" and item["artifact_id"] in bad)
    assessment = draft.model_copy(update={"reviews": tuple(item.model_copy(update={
        "verdict": "accepted" if accept_uncertain or item.artifact_id not in bad else "insufficient",
        "reason": OBJECTION if item.artifact_id in bad else "Independent source-faithfulness check of the reliable report."})
        for item in draft.reviews)})
    if accept_uncertain:
        receipt, _, _ = submit_with_context(repo, reviewer, assessment)
        assert receipt.status == "partial"
        assert {item.code for item in receipt.items if item.status == "rejected"} == {"uncertain_source"}
    else:
        submit_with_context(repo, reviewer, assessment)
    return repo, uncertain, reliable, good_relation, bad_relation


def source_artifact(repo, task, kind):
    with repo.workspace.connection() as db:
        row = db.execute("SELECT a.data FROM science_artifacts a JOIN artifact_tasks t USING(run_id,artifact_id) "
            "WHERE t.run_id=? AND t.task_id=? AND a.kind=?", (repo.run_id, task.task_id, kind)).fetchone()
    return json.loads(row[0])


def adopt(repo, kind, selected):
    task = authorize(repo, kind)
    context = ContextBuilder(repo).build(task)
    draft = ScienceDraft(kind=kind, text="Adopt only the selected reliable report while retaining the original source uncertainty and counterevidence.",
        artifact_ids=(selected,), conclusion="supported", gap_resolved=kind == "resolve_gap",
        span_ids=tuple(item["ref"]["span_id"] for item in context["mandatory_spans"]))
    receipt, context, call = submit_with_context(repo, task, draft)
    assert receipt.status == "recorded"
    return task, source_artifact(repo, task, "anchor" if kind == "synthesize" else "gap_resolution"), context, call


@pytest.mark.parametrize("kind", ["synthesize", "resolve_gap"])
def test_adopted_spans_use_selected_evidence_closure_and_keep_full_context(tmp_path, kind):
    repo, uncertain, _, selected, _ = mixed_sources(tmp_path)
    original_reviews = repo.inspect("review")
    if kind == "resolve_gap":
        adopt(repo, "synthesize", selected)
    task, artifact, context, call = adopt(repo, kind, selected)
    actual_reads = repo.science_reads(task.task_id)
    with repo.workspace.connection() as db:
        selected_spans = repo._artifact_spans(db, selected)
    uncertain_spans = {span.span_id for span in uncertain.spans}
    delivered = {item["ref"]["span_id"] for item in context["mandatory_spans"]}
    assert uncertain_spans <= delivered
    assert any("OLD_UNCERTAIN_COUNTEREVIDENCE" in item["text"] for item in context["mandatory_spans"])
    assert any(OBJECTION in gap["description"] for gap in context["package"]["gaps"])
    recorded = ResourceLedger(repo).row(call)["request"]
    assert json.loads(recorded["messages"][0]["data"]["content"]) == context
    assert artifact["dependencies"] == [read.model_dump(mode="json") for read in actual_reads]
    assert set(artifact["data"]["span_ids"]) == selected_spans
    assert not uncertain_spans & set(artifact["data"]["span_ids"])
    assert set(artifact["data"]["evidence_artifact_ids"]) == {selected}
    assert repo.inspect("review") == original_reviews
    assert all(gap["status"] == "open" for gap in repo.inspect("gap"))


@pytest.mark.parametrize("verdict", ["accepted", "insufficient"])
def test_resolution_gets_independent_review_without_rewriting_prior_objections_or_closing_gaps(tmp_path, verdict):
    repo, uncertain, _, selected, _ = mixed_sources(tmp_path)
    original_reviews = repo.inspect("review")
    original_gap_ids = {gap["gap_id"] for gap in repo.inspect("gap")}
    adopt(repo, "synthesize", selected)
    author, resolution, _, _ = adopt(repo, "resolve_gap", selected)
    assert not repo.observe().research[0]["accepted_resolutions"]
    reviewer, draft = review(repo, verdict=verdict)
    assert reviewer.task_id != author.task_id and reviewer.role == "reviewer"
    receipt, context, _ = submit_with_context(repo, reviewer, draft)
    assert receipt.status == "recorded"
    assert {span.span_id for span in uncertain.spans} <= {item["ref"]["span_id"] for item in context["mandatory_spans"]}
    assert any(OBJECTION in gap["description"] for gap in context["package"]["gaps"])
    assigned = next(item for item in context["artifacts"] if item["artifact_id"] == resolution["artifact_id"])
    assert set(assigned["required_source_span_ids"]) == set(resolution["data"]["span_ids"])
    assert any(item.get("review_status") == "insufficient" for item in context["artifacts"] if item["artifact_id"] != resolution["artifact_id"])
    assert repo.inspect("review")[:len(original_reviews)] == original_reviews
    assert any(item["artifact_id"] == resolution["artifact_id"] and item["verdict"] == verdict for item in repo.inspect("review"))
    assert bool(repo.observe().research[0]["accepted_resolutions"]) == (verdict == "accepted")
    assert all(gap["status"] == "open" for gap in repo.inspect("gap") if gap["gap_id"] in original_gap_ids)


def test_ineligible_uncertain_evidence_still_cannot_be_adopted(tmp_path):
    repo, _, _, _, rejected = mixed_sources(tmp_path)
    task = authorize(repo, "synthesize")
    with pytest.raises(FrameworkError) as error:
        submit_with_context(repo, task, ScienceDraft(kind="synthesize", text="An unsupported adoption attempt",
            artifact_ids=(rejected,), conclusion="supported"))
    assert error.value.code == "unreviewed_evidence"
    assert not any(item["kind"] == "anchor" for item in repo.inspect("artifact"))


def test_source_gate_still_rejects_accepting_truly_uncertain_citations(tmp_path):
    repo, uncertain, _, good_relation, bad_relation = mixed_sources(tmp_path, accept_uncertain=True)
    reviews = repo.inspect("review")
    # The uncertain citation never gains an accepted verdict, while the sound
    # objects are still committed rather than thrown away.
    assert not [row for row in reviews if row["artifact_id"] == bad_relation]
    assert [row["verdict"] for row in reviews if row["artifact_id"] == good_relation] == ["accepted"]
