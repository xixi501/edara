"""Mapped source changes admit review; unrelated additions never refresh it."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import AtomDraft, ScienceDraft

from test_evidence_acquisition import dispatch_acquire, enable, explicit_read, report
from test_science_storage import add_document, authorize, candidate, finish, parsed
from test_source_review_rework import choose, failed_review


def exhausted_review(tmp_path):
    repo, original, draft, old_doc = failed_review(tmp_path)
    correction = choose(repo, "review")
    for key in repo.package(correction).required_span_ids:
        repo.read_span(correction, key)
    with pytest.raises(FrameworkError) as error:
        finish(repo, correction, draft)
    assert error.value.code == "uncertain_source"
    repo.report_failure(correction.task_id, error.value.code, str(error.value))
    enable(repo)
    return repo, old_doc


@pytest.mark.parametrize("inherited", [False, True])
def test_mapped_new_necessary_citation_does_not_inherit_unrelated_subset_failure(tmp_path, inherited):
    repo, old_doc = exhausted_review(tmp_path)
    acquisition, _ = dispatch_acquire(repo, method="external_search")
    _, new_doc, _, _ = add_document(repo, acquisition, candidate("new-architecture"),
        label="new-architecture", parse=parsed(finding="New architecture requires independently aligned features."))
    mapped, unrelated = new_doc.spans[:2]
    gap_id = repo.package(acquisition).gaps[0].gap_id
    explicit_read(repo, acquisition, mapped.span_id)
    report(repo, acquisition, {gap_id: (mapped.span_id,)})
    if inherited:
        # Earned evidence is historical authority, not a fresh opportunity
        # obtained merely by changing run or span identities.
        choose(repo, "stop")
        repo = repo.workspace.create_run("literature_supported", "science")
        with repo.workspace.transaction() as db:
            settings = json.loads(repo._question(db, "method")["data"])
            settings["providers"] = ["crossref", "arxiv"]
            db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
        loader = authorize(repo, "acquire")
        _, old_doc, _, _ = add_document(repo, loader, parse=parsed(uncertain=True))
        _, new_doc, _, _ = add_document(repo, loader, candidate("new-architecture"),
            label="new-architecture", parse=parsed(finding="New architecture requires independently aligned features."))
        finish(repo, loader)
        enable(repo)
        mapped, unrelated = new_doc.spans[:2]
    author = authorize(repo, "extract")
    base = old_doc.spans[0].span_id
    for key in (base, mapped.span_id, unrelated.span_id):
        repo.read_span(author, key)
    atom = AtomDraft(key="mapped-source-change", mechanism="The architecture requires aligned features",
        conditions=("condition C",), effect="changes the measured score", span_ids=(base, mapped.span_id))
    unchanged = atom.model_copy(update={"key": "renamed-old-object", "span_ids": (base,)})
    unbound = atom.model_copy(update={"key": "unmapped-extra-citation", "span_ids": (base, unrelated.span_id)})
    finish(repo, author, ScienceDraft(kind="extract", text="Use the specifically acquired source; preserve all old drafts.",
        atoms=(atom, unchanged, unbound)))
    records = {a["data"]["key"]: a for a in repo.inspect("artifact") if a["kind"] == "atom"}
    state = repo.observe().research[0]
    assert records["mapped-source-change"]["artifact_id"] in state["review_pending"]
    for key in ("renamed-old-object", "unmapped-extra-citation"):
        assert records[key]["artifact_id"] in state["unavailable_review_object_ids"]
    reviewer = authorize(repo, "review")
    assert repo.package(reviewer).review_artifact_ids == (records["mapped-source-change"]["artifact_id"],)
    assert repo.inspect("review") == []  # Eligibility does not approve either the claim or its uncertain citation.
    for key in repo.package(reviewer).required_span_ids:
        repo.read_span(reviewer, key)
    from edara.framework.domain.science import ReviewItem
    invalid = ScienceDraft(kind="review", text="Try to bypass the original quality constraint.", reviews=(ReviewItem(
        artifact_id=records["mapped-source-change"]["artifact_id"], verdict="accepted", reason="Unsupported acceptance",
        span_ids=(base, mapped.span_id)),))
    with pytest.raises(FrameworkError) as error:
        finish(repo, reviewer, invalid)
    assert error.value.code == "uncertain_source"
    repo.report_failure(reviewer.task_id, error.value.code, str(error.value))
    with repo.workspace.connection() as db:
        from edara.framework.storage.evidence_work import reviewable
        # Even earned evidence cannot renew a second failed identical scope.
        assert reviewable(repo, db, "method", [records["mapped-source-change"]]) == []


def test_deduplicated_object_can_use_a_later_actual_authors_frozen_evidence_map(tmp_path):
    repo, old_doc = exhausted_review(tmp_path)
    acquisition, _ = dispatch_acquire(repo, method="external_search")
    _, new_doc, _, _ = add_document(repo, acquisition, candidate("later-mapped-source"), label="later-mapped-source")
    gap_id = repo.package(acquisition).gaps[0].gap_id
    report(repo, acquisition, {gap_id: ()}, status="unresolved")
    spans = (old_doc.spans[0].span_id, new_doc.spans[0].span_id)
    atom = AtomDraft(key="unchanged-object", mechanism="A source-bound mechanism",
        conditions=("condition C",), effect="A conditional effect", span_ids=spans)
    first = authorize(repo, "extract")
    for key in spans:
        repo.read_span(first, key)
    finish(repo, first, ScienceDraft(kind="extract", text="These sources have not yet earned a gap mapping.", atoms=(atom,)))
    original = next(a for a in repo.inspect("artifact") if a["kind"] == "atom" and a["data"]["key"] == atom.key)
    assert original["artifact_id"] in repo.observe().research[0]["unavailable_review_object_ids"]
    acquisition, _ = dispatch_acquire(repo, gaps=(gap_id,), method="reread")
    explicit_read(repo, acquisition, spans[-1])
    report(repo, acquisition, {gap_id: (spans[-1],)})
    # Merely adding a global outcome cannot unlock an old submitted object.
    assert original["artifact_id"] in repo.observe().research[0]["unavailable_review_object_ids"]
    second = authorize(repo, "extract")
    for key in spans:
        repo.read_span(second, key)
    finish(repo, second, ScienceDraft(kind="extract", text="Actually adopt the now mapped evidence in a frozen author task.", atoms=(atom,)))
    duplicate = [a for a in repo.inspect("artifact") if a["kind"] == "atom" and a["data"]["key"] == atom.key]
    assert duplicate == [original] and duplicate[0]["task_id"] == first.task_id
    reviewer = authorize(repo, "review")
    assert repo.package(reviewer).review_artifact_ids == (original["artifact_id"],)
    assert repo.inspect("review") == []
