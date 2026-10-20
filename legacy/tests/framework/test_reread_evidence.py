"""Gap-specific rereading is extractable, bounded and never scientific progress."""
from __future__ import annotations

import json

import pytest

from edara.framework.context import ContextBuilder
from edara.framework.domain.science import AtomDraft, ScienceDraft
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.storage.reread_evidence import pending_extractions
from edara.framework.storage.workspace import Workspace

from test_material_coverage import strict_run
from test_science_storage import (setup_science, authorize, add_document, finish, extract,
                                 review, reviewed_evidence, saved, policy_request)


def rejected_evidence(tmp_path, strict=True):
    repo = setup_science(tmp_path)
    if strict:
        with repo.workspace.transaction() as db:
            settings = json.loads(repo._question(db, "method")["data"])
            settings["material_coverage_required"] = True
            db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
    acquire = authorize(repo, "acquire")
    _, doc, _, _ = add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    reviewer, draft = review(repo, verdict="insufficient")
    draft = draft.model_copy(update={"reviews": tuple(item.model_copy(update={
        "reason": "The original source may state a missing boundary condition in the same paragraph."}) for item in draft.reviews)})
    finish(repo, reviewer, draft)
    return repo, doc


def reread(repo, doc, *, read=True):
    task = authorize(repo, "acquire")
    if read:
        repo.record_tool_use(task, task.task_id + "/reread-original", "read_span", {"span_id": doc.spans[0].span_id})
        repo.read_span(task, doc.spans[0].span_id)
    receipt, result = finish(repo, task)
    return task, receipt, result


def test_old_cited_paragraph_reopens_for_a_concrete_rejected_gap(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    assert not repo.observe().research[0]["unextracted_document_ids"]
    task, receipt, result = reread(repo, doc)
    view = repo.observe().research[0]
    assert view["pending_extract_span_ids"] == [doc.spans[0].span_id]
    assert view["no_progress"] == 1  # A reread and its receipt do not change science.
    assert all(g["status"] == "open" for g in view["gaps"])
    author = authorize(repo, "extract")
    package = repo.package(author)
    assert package.material_coverage["reread_extractions"]
    assert all(g.affected_ids and g.original_review_ids for g in package.gaps)
    assert doc.spans[0].span_id in package.required_span_ids
    context = ContextBuilder(repo).build(author)
    assert "missing boundary condition" in json.dumps(context)
    assert doc.spans[0].span_id in {r.span_id for r in repo.science_reads(author.task_id)}
    assert any(g.original_review_ids for g in package.gaps)
    # This is a source draft, not an accepted design judgment or closed issue.
    new = AtomDraft(key="specific-boundary", mechanism="A boundary condition applies within the measured setting",
        conditions=("the measured setting",), effect="limits generalization", span_ids=(doc.spans[0].span_id,))
    finish(repo, author, ScienceDraft(kind="extract", text="Record the previously omitted boundary.", atoms=(new,)))
    with repo.workspace.connection() as db:
        assert pending_extractions(repo, db, "method") == []
        artifacts = repo._target_artifacts(db, "method")
        assert next(a for a in artifacts if a["data"].get("key") == "specific-boundary")["review_status"] == "not_reviewed"
        assert db.execute("SELECT COUNT(*) FROM extraction_documents WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 1
    assert repo.submit(task, result) == receipt


def test_empty_same_obligation_does_not_reopen_after_restart(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    task, _, result = reread(repo, doc)
    author = authorize(repo, "extract")
    ContextBuilder(repo).build(author)
    receipt, empty = finish(repo, author, ScienceDraft(kind="extract", text="No additional fact supports this gap."))
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    assert reopened.submit(author, empty) == receipt
    assert reopened.observe().research[0]["pending_extract_span_ids"] == []
    assert reopened.observe().research[0]["no_progress"] == 2
    assert not [a for a in reopened.legal_actions(reopened.observe()) if a.get("work_kind") in {"extract", "acquire"}]
    with repo.workspace.connection() as db:
        assert pending_extractions(reopened, db, "method") == []


def test_only_committed_actual_rereads_produce_obligations(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    task = authorize(repo, "acquire")
    repo.record_tool_use(task, task.task_id + "/reread-original", "read_span", {"span_id": doc.spans[0].span_id})
    repo.read_span(task, doc.spans[0].span_id)
    assert repo.observe().research[0]["pending_extract_span_ids"] == []
    finish(repo, task)
    expected = repo.observe().research[0]["pending_extract_span_ids"]
    assert expected
    other = repo.workspace.create_run("literature_supported", "science")
    with repo.workspace.connection() as db:
        assert pending_extractions(other, db, "method") == []
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    assert reopened.observe().research[0]["pending_extract_span_ids"] == expected


def test_catalogue_or_final_text_without_actual_read_cannot_reopen_extraction(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    reread(repo, doc, read=False)
    assert repo.observe().research[0]["pending_extract_span_ids"] == []
    assert not [a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "extract"]


def test_legacy_policy_does_not_gain_reread_extraction(tmp_path):
    repo, doc = rejected_evidence(tmp_path, strict=False)
    reread(repo, doc)
    assert "pending_extract_span_ids" not in repo.observe().research[0]
    assert not [a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "extract"]


def test_proposal_keeps_explicit_resolution_and_independent_closure(tmp_path):
    repo = strict_run(tmp_path)
    reviewed_evidence(repo)
    synthesis = authorize(repo, "synthesize")
    ContextBuilder(repo).build(synthesis)
    ids = tuple(a["artifact_id"] for a in repo.artifacts(synthesis))
    finish(repo, synthesis, ScienceDraft(kind="synthesize", text="Evidence supports the source condition.",
        artifact_ids=ids, conclusion="supported"))
    assert any(a.get("work_kind") == "resolve_gap" for a in repo.legal_actions(repo.observe()))
    resolver = authorize(repo, "resolve_gap")
    ContextBuilder(repo).build(resolver)
    finish(repo, resolver, ScienceDraft(kind="resolve_gap", text="The bound evidence resolves the original condition question.",
        artifact_ids=repo.package(resolver).artifact_ids, conclusion="supported", gap_resolved=True))
    assert all(g["status"] == "open" for g in repo.inspect("gap"))
    reviewer, draft = review(repo)
    finish(repo, reviewer, draft)
    assert all(g["status"] == "open" for g in repo.inspect("gap"))
    observation = repo.observe()
    gaps = tuple(g["gap_id"] for g in repo.inspect("gap"))
    decision = DecisionDraft(action="stop", reason="Stop after independently reviewed explicit resolution.", resolve_gap_ids=gaps)
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    operation = saved(repo, repo.root_task(), "explicit-close", decision, request=policy_request(repo, ordinal, observation))
    repo.decide(ordinal, decision, observation, operation)
    assert all(g["status"] == "resolved" for g in repo.inspect("gap"))


def test_all_provided_sources_excluded_permits_one_bounded_supplement(tmp_path):
    from test_user_materials import setup
    from edara.framework.domain.coverage import SourceScreening
    from edara.framework.storage.user_materials import prepare_user_materials
    repo, manifest, parser = setup(tmp_path, count=1)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings.update(material_coverage_required=True,
            material_protocol={"initial_materials": "user_provided", "supplemental_search": True})
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
    assert prepare_user_materials(repo, manifest, parser)["status"] == "ready"
    task = authorize(repo, "extract")
    source = repo.catalog(task)[0]
    finish(repo, task, ScienceDraft(kind="extract", text="All supplied sources concern a different mechanism.",
        source_screenings=(SourceScreening(source_id=source["source_id"], judgment="excluded", basis="catalog",
            reason="The stated mechanism is outside the current question."),)))
    assert repo.observe().research[0]["excluded_initial_supplement_due"]
    acquire = authorize(repo, "acquire")
    finish(repo, acquire)
    assert not repo.observe().research[0]["excluded_initial_supplement_due"]
    assert not [a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire"]


@pytest.mark.parametrize("explicit", [False, True])
def test_mandatory_context_is_not_targeted_rereading_but_explicit_same_span_is(tmp_path, explicit):
    repo, doc = rejected_evidence(tmp_path)
    task = authorize(repo, "acquire")
    ContextBuilder(repo).build(task)
    span_id = doc.spans[0].span_id
    automatic_reads = repo.science_reads(task.task_id)
    assert span_id in {r.span_id for r in automatic_reads}
    if explicit:
        repo.record_tool_use(task, task.task_id + "/explicit-same-paragraph", "read_span", {"span_id": span_id})
        repo.read_span(task, span_id)
        assert repo.science_reads(task.task_id) == automatic_reads
    finish(repo, task)
    view = repo.observe().research[0]
    assert view["pending_extract_span_ids"] == ([span_id] if explicit else [])
    assert view["no_progress"] == 1
    assert bool([a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "extract"]) is explicit


def test_tool_request_without_successful_delivery_does_not_create_reread_work(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    task = authorize(repo, "acquire")
    repo.record_tool_use(task, task.task_id + "/unexecuted-read", "read_span", {"span_id": doc.spans[0].span_id})
    assert repo.science_reads(task.task_id) == ()
    finish(repo, task)
    assert repo.observe().research[0]["pending_extract_span_ids"] == []
