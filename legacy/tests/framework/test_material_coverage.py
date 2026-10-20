"""Source breadth, independent coverage and continued supplementation are distinct."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import COVERAGE_DIMENSIONS, MaterialCoverageReview
from edara.framework.domain.proposal import CandidateAssessment
from edara.framework.profiles.proposal import profile
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible, _readings
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.material_coverage import material_state, review_checklist, selectable, validate_coverage
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.workspace import Workspace

from test_proposal_storage import pending_candidate
from test_proposal_rules import candidate
from test_science_storage import setup_science, authorize, add_document, finish
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.coverage import SourceScreening


def strict_run(tmp_path, *, supplemental_search=True):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("coverage", 100000)
    workspace.configure_account("fake")
    settings = profile("proposal_supported")
    settings.update(material_coverage_required=True,
        material_protocol={"initial_materials": "retrieved", "supplemental_search": supplemental_search})
    return create_proposal_run(workspace, "proposal_supported", "coverage", settings=settings)


def coverage_response(context, tools, *, gap=False):
    package = context["package"]
    readings = _readings(context, tools)
    records = context["artifacts"]
    evidence = [a["artifact_id"] for a in records if a["kind"] in {"atom", "statement", "relation"}
                and a.get("review_status") == "accepted"]
    sources = [{"source_id": s["source_id"], "judgment": "relevant", "reason": "Actual source reports the task mechanism and condition.",
        "span_ids": [key for key, r in readings.items() if r["ref"]["document_id"] == s["document_id"]],
        "basis": "read_spans"} for s in package["material_coverage"]["sources"]]
    dimensions = [{"dimension": key, "judgment": "gap" if gap and key == "related_work" else "adequate",
        "reason": "Inspect the reported mechanism and exact evidence for this task.", "evidence_ids": evidence,
        "needed_fact": "Has the candidate adaptation already been evaluated against an independent baseline?" if gap and key == "related_work" else None}
        for key in COVERAGE_DIMENSIONS]
    return {"sources": sources, "dimensions": dimensions}


def fixture_reviewer(monkeypatch, *, gap=False, omit=False):
    original = ProposalFakeModel._science_worker

    def reply(messages):
        name, result = original(messages)
        _, context, tools = visible(messages)
        if name == "ProposalDraft" and result["kind"] == "check_candidate" and not omit:
            result = deepcopy(result)
            result["assessment"]["material_coverage"] = coverage_response(context, tools, gap=gap)
        if name == "ProposalDraft" and result["kind"] == "compare_candidates" and gap:
            result = deepcopy(result)
            result["comparison"].update(recommendation="supplement", preferred_candidate_id=None,
                findings=[{"key": "missing-related-work", "artifact_id": result["comparison"]["candidate_ids"][0],
                    "locations": ["mechanism"], "reason": "Related-work coverage remains insufficient.",
                    "required_change": "Read independent evidence for the proposed adaptation.", "required_action": "supplement"}])
        return name, result
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(reply))


def test_full_independent_coverage_is_saved_and_survives_zero_call_recovery(tmp_path, monkeypatch):
    fixture_reviewer(monkeypatch)
    repo = strict_run(tmp_path)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assessments = [a for a in repo.inspect("proposal") if a["kind"] == "assessment"]
    assert len(assessments) == 2
    assert all(selectable(a["data"]) for a in assessments)
    assert repo.inspect("selection")
    assert repo.snapshot()["proposals"][-1]["data"]["experiment_status"] == "not_run"
    count = len(calls.rows())
    asyncio.run(run(repo, calls, resume=True))
    assert len(calls.rows()) == count
    task = repo.task(assessments[0]["task_id"])
    package = repo.package(task)
    assert package.material_coverage and package.review_checklist["allowed_evidence_ids"]
    request = next(row["request"] for row in calls.rows() if row["task_id"] == task.task_id and row["kind"] == "model")
    serialized = json.dumps(request)
    assert "ordered_pairs" in serialized and "material_coverage" in serialized
    with repo.workspace.connection() as db:
        state = material_state(repo, db, "method")
    assert len(state["sources"]) == 1  # Multiple atoms do not multiply source identity.
    assert len(state["sources"][0]["actual_read_span_ids"]) > 0
    assert len(state["sources"][0]["reviewed_artifact_ids"]) >= 3


def test_missing_independent_material_review_cannot_create_assessment_or_selection(tmp_path):
    repo = strict_run(tmp_path)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert output["observation"]["blocked_task_ids"]
    assert any(f["code"] == "material_coverage" for f in output["failures"])
    assert not repo.inspect("selection")
    assert not [a for a in repo.inspect("proposal") if a["kind"] == "assessment"]
    assert any(r["response"] for r in calls.rows())  # Invalid judgments keep their raw response/fees.


def test_synthesis_and_candidate_keep_concrete_supplementation_open_but_not_repeat_success(tmp_path, monkeypatch):
    fixture_reviewer(monkeypatch, gap=True)
    repo = strict_run(tmp_path)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert not repo.inspect("selection")
    acquisitions = [t for t in repo.tasks() if t.work_kind == "acquire"]
    assert len(acquisitions) >= 2  # Initial literature acquisition plus a candidate-scoped supplement.
    supplements = [t for t in acquisitions if any(g.original_review_ids for g in repo.package(t).gaps)]
    assert supplements
    for task in supplements:
        package = repo.package(task)
        assert package.context_artifact_ids
        assert all(g.needed_fact and g.affected_ids for g in package.gaps)
    # A completed acquisition cannot reopen the same scientific gap forever.
    attempts = {}
    for task in supplements:
        for gap in repo.package(task).gaps:
            key = (gap.gap_id, repo.package(task).material_coverage["progress_fingerprint"])
            attempts[key] = attempts.get(key, 0) + 1
    assert all(n == 1 for n in attempts.values())
    assert not [a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire"]
    # Acquisition alone cannot close a gap. The existing close_gaps route may
    # close it only after a current, independently accepted resolution.
    with repo.workspace.connection() as db:
        closures = [json.loads(row[0])["draft"] for row in db.execute(
            "SELECT data FROM decisions WHERE run_id=?", (repo.run_id,))
            if json.loads(row[0])["draft"]["action"] == "close_gaps"]
        for gap in repo.inspect("gap"):
            if not gap["gap_id"].startswith("gap-coverage-"):
                continue
            assert gap["status"] in {"open", "resolved"}
            if gap["status"] == "resolved":
                resolution = repo._artifact(db, gap["resolution_id"])
                assert resolution["kind"] == "gap_resolution"
                assert resolution["review_status"] == "accepted" and resolution["review_ids"]
                assert repo._artifact_usable(db, resolution)
                assert gap["gap_id"] in resolution["data"]["gap_ids"]
                assert any(gap["gap_id"] in d["resolve_gap_ids"] for d in closures)


def test_explicit_protocol_disables_literature_supplementation(tmp_path):
    repo = strict_run(tmp_path, supplemental_search=False)
    assert not [a for a in repo.legal_actions(repo.observe()) if a.get("work_kind") == "acquire"]


def test_checklist_covers_six_ordered_pairs_without_assigning_judgments():
    record = candidate(third=True)
    result = review_checklist([record], ["evidence-shared", "evidence-independent"], "check_candidate")
    items = result["candidates"][0]
    assert items["candidate_id"] == record["artifact_id"]
    assert len(items["ordered_pairs"]) == 6
    assert {tuple((p["from_key"], p["to_key"])) for p in items["ordered_pairs"]} == {
        (left, right) for left in items["material_keys"] for right in items["material_keys"] if left != right}
    bound = {u["key"]: u for u in record["bound_materials"]}
    assert all(p["receiver_original_conditions"] == bound[p["to_key"]]["original_conditions"] for p in items["ordered_pairs"])
    # Guidance and judgment_key identifiers are allowed; scientific judgments
    # must not be supplied by the program.
    def assert_no_judgment(value):
        if isinstance(value, dict):
            assert "judgment" not in value
            for child in value.values():
                assert_no_judgment(child)
        elif isinstance(value, list):
            for child in value:
                assert_no_judgment(child)
    assert_no_judgment(result)
    assert set(result["rubric_criterion_ids"]) == set() or all("-" in key for key in result["rubric_criterion_ids"])


@pytest.mark.parametrize("defect,code", [("missing_dimension", "material_coverage"), ("unread", "unread_source"),
    ("all_excluded", "material_coverage"), ("defer_baseline", "validation_obligation"), ("wrong_evidence", "material_coverage")])
def test_coverage_rejects_mechanical_or_unbound_sufficiency(tmp_path, defect, code):
    repo, task, _, result = pending_candidate(tmp_path, "check_candidate")
    context = ContextBuilder(repo).build(task)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings["material_coverage_required"] = True
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id='method'", (json.dumps(settings), repo.run_id))
        state = material_state(repo, db, "method")
        package = repo._package(db, task).model_copy(update={"material_coverage": state})
        context["package"]["material_coverage"] = state
        value = coverage_response(context, {})
        if defect == "missing_dimension": value["dimensions"].pop()
        elif defect == "unread": value["sources"][0]["span_ids"] = ["foreign-or-unread-span"]
        elif defect == "all_excluded":
            value["sources"][0].update(judgment="excluded", basis="catalog", span_ids=[])
        elif defect == "defer_baseline":
            value["dimensions"][1].update(judgment="deferred", obligation_keys=["future"])
        elif defect == "wrong_evidence": value["dimensions"][0]["evidence_ids"] = ["foreign-artifact"]
        review = result.draft.assessment.model_copy(update={"material_coverage": MaterialCoverageReview.model_validate(value)})
        records = {r.artifact_id: repo._any_artifact(db, r.artifact_id) for r in result.artifact_read_set}
        with pytest.raises(FrameworkError) as error:
            validate_coverage(repo, db, task, package, review, records, result.read_set)
        assert error.value.code == code


def test_author_catalogue_exclusion_is_reading_choice_not_evidence_or_review(tmp_path):
    repo = setup_science(tmp_path)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings["material_coverage_required"] = True
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
    task = authorize(repo, "acquire")
    source, document, _, _ = add_document(repo, task)
    draft = ScienceDraft(kind="acquire", text="Screened the supplied source catalogue before deciding what to read.",
        source_screenings=(SourceScreening(source_id=source.source_id, judgment="excluded", basis="catalog",
            reason="This source studies a different intervention than the current research question."),))
    receipt, result = finish(repo, task, draft)
    assert receipt.status == "recorded"
    assert repo.submit(task, result) == receipt
    view = repo.observe().research[0]
    assert document.document_id not in view["unextracted_document_ids"]
    assert not view["review_pending"] and not view["accepted_relations"]
    assert not view["material_coverage"]["sources"][0]["actual_read_span_ids"]
    with repo.workspace.connection() as db:
        records = repo._target_artifacts(db, "method")
    assert len(records) == 1 and records[0]["kind"] == "source_screening"
    assert records[0]["data"]["scientific_approval"] is False
    assert records[0]["review_status"] == "not_reviewed"


def test_independent_relevance_reopens_provided_source_without_fetching_it_again(tmp_path, monkeypatch):
    fixture_reviewer(monkeypatch)
    repo = strict_run(tmp_path)
    calls = AsyncCalls(repo)
    # Pause at an actual independent review response so it can override a prior
    # author screening through the normal response-bound submission transaction.
    chosen = []
    class Hold(BaseException): pass
    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "after_worker_result" and task.work_kind == "check_candidate":
            if not chosen:
                chosen.append(task)
            raise Hold()
    with pytest.raises(Hold):
        asyncio.run(run(repo, calls, hooks=hook))
    task = chosen[0]
    source = repo.observe().research[0]["material_coverage"]["sources"][0]
    # Seed only the earlier author's reading choice; the override below is an
    # actual independently generated, response-bound framework result.
    with repo.workspace.transaction() as db:
        repo._put_artifact(db, repo.root_task().model_copy(update={"target_id": "method"}), "source_screening", {"source_id": source["source_id"],
            "document_id": source["document_id"], "judgment": "excluded", "basis": "catalog", "span_ids": [],
            "reason": "Earlier author chose to omit this source", "scientific_approval": False}, ())
        db.execute("DELETE FROM extraction_documents WHERE run_id=? AND document_id=?", (repo.run_id, source["document_id"]))
    assert source["document_id"] not in repo.observe().research[0]["unextracted_document_ids"]
    from edara.framework.domain.proposal import ProposalDraft, ProposalResult
    rows = [r for r in calls.rows() if r["task_id"] == task.task_id and r["response"]]
    raw = next(c["args"] for row in reversed(rows) for c in row["response"]["data"].get("tool_calls", ()) if c["name"] == "ProposalDraft")
    result = ProposalResult(draft=ProposalDraft.model_validate(raw), read_set=repo.science_reads(task.task_id),
        artifact_read_set=repo.proposal_reads(task.task_id), call_ids=calls.ids(task.task_id))
    repo.submit(task, result)
    view = repo.observe().research[0]
    assert source["document_id"] in view["unextracted_document_ids"]
    assert view["material_coverage"]["sources"][0]["screening"]["actor"] == "reviewer"
    assert any(a.get("work_kind") == "extract" for a in repo.legal_actions(repo.observe()))
    assert len([r for r in calls.rows() if r["kind"] == "fetch"]) == 1
