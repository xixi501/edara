"""Five operator PDFs exercise the real graphs, not scientific semantic quality.

PDF bytes have a real PDF object/xref structure. FixtureParser explicitly
substitutes known synthetic text; Docling accuracy is tested separately.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from edara.framework.domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from edara.framework.literature.parser import FixtureParser
from edara.framework.profiles.proposal import profile
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible, _readings
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.fulltexts import configure, usage
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.user_materials import prepare_user_materials, public_material_state
from edara.framework.storage.workspace import Workspace

from test_fulltexts import pdf
from test_material_coverage import fixture_reviewer


def supplied_run(tmp_path, *, review_loop=False):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("provided-loop", 100000)
    workspace.configure_account("fake")
    settings = profile("proposal_supported")
    if review_loop:
        from edara.framework.storage.review_corrections import VERSION
        settings["review_loop_contract"] = VERSION
    settings.update(material_coverage_required=True,
        material_protocol={"initial_materials": "user_provided", "supplemental_search": True,
                           "required_reference_ids": [f"paper-{i}" for i in range(5)]})
    repo = create_proposal_run(workspace, "proposal_supported", "provided-loop", settings=settings)
    configure(workspace, "provided-loop", 200, 100)
    documents, items = {}, []
    for index in range(5):
        title = f"Provided synthetic research paper {index}"
        text = (title + "\nMethod M uses adaptive selection. Applicability requires condition C. "
            "The setting satisfies condition C; method M improves the measured score. "
            "The baseline uses the same inputs without adaptive selection. "
            "The source limits its conclusion to controlled condition C. "
            "The reported boundary and comparison do not establish effectiveness outside C.")
        raw = pdf(text.replace("\n", " "))
        path = tmp_path / f"paper-{index}.pdf"
        path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        items.append({"reference_id": f"paper-{index}", "title": title, "path": str(path),
                      "expected_sha256": sha})
        documents[raw] = ParsedDocument(
            parser=ParserIdentity(name="fixture", version="provided-loop/v1", config={}, resources_sha256="a" * 64),
            text=text, structure={"title": title},
            spans=(ParsedSpan(key="body", page=1, start=0, end=len(text), origin="fixture"),))
    return repo, {"schema_version": "edara.user-papers/v1", "documents": items}, FixtureParser(documents)


def reading_and_review_model(monkeypatch):
    # The source-author and independent-review responses consume only the actual
    # immutable package and returned spans. No route label or call count is read.
    fixture_reviewer(monkeypatch)
    original = ProposalFakeModel._science_worker

    def reply(messages):
        name, value = original(messages)
        _, context, tools = visible(messages)
        if name == "ScienceDraft" and value["kind"] == "extract":
            readings = _readings(context, tools)
            source_rows = context["package"]["material_coverage"]["sources"]
            value = deepcopy(value)
            value["source_screenings"] = [{"source_id": source["source_id"], "judgment": "relevant",
                "reason": "The returned original describes the assigned mechanism, premise and bounded observation.",
                "basis": "read_spans", "span_ids": [key for key, body in readings.items()
                    if body["ref"]["document_id"] == source["document_id"]]}
                for source in source_rows if any(body["ref"]["document_id"] == source["document_id"]
                    for body in readings.values())]
        return name, value
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(reply))


@pytest.mark.parametrize("review_loop", [False, True])
def test_five_provided_pdfs_resume_preparation_and_finish_proposal_without_initial_search(tmp_path, monkeypatch, record_property, review_loop):
    reading_and_review_model(monkeypatch)
    repo, manifest, parser = supplied_run(tmp_path, review_loop=review_loop)
    original_run_id = repo.run_id
    boundaries = []

    def crash(point, identity):
        if point == "after_import_document" and not boundaries:
            boundaries.append({"boundary": point, "import_id": identity})
            raise RuntimeError("preparation checkpoint interruption")

    with pytest.raises(RuntimeError, match="preparation checkpoint interruption"):
        prepare_user_materials(repo, manifest, parser, crash)
    assert parser.parse_count == 1
    first_documents = repo.inspect("document")
    assert len(first_documents) == 1
    for item in manifest["documents"]:
        Path(item["path"]).unlink()
    assert not any(Path(item["path"]).exists() for item in manifest["documents"])

    repo = Workspace(repo.workspace.root).run(original_run_id)
    receipt = prepare_user_materials(repo, None, parser)
    assert receipt["status"] == "ready" and parser.parse_count == 5
    assert prepare_user_materials(repo, None, parser) == receipt and parser.parse_count == 5
    assert first_documents[0] in repo.inspect("document")
    assert len(public_material_state(repo)) == 5
    assert all(item["origin"] == "user_import" for item in public_material_state(repo))
    assert repo.run_id == original_run_id
    with repo.workspace.connection() as db:
        for table in ("operations", "searches", "science_reads", "science_reviews"):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
        assert usage(db, "provided-loop")["completed_unique"] == 5
    assert not repo.inspect("artifact") and not repo.inspect("review")
    initial_view = repo.observe().research[0]["material_coverage"]
    assert len(initial_view["sources"]) == 5
    assert all(not s["actual_read_span_ids"] and not s["accepted_artifact_ids"] for s in initial_view["sources"])
    assert all(s["parsed"] for s in initial_view["sources"])

    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert output["observation"]["stopped"]
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    final_view = repo.observe().research[0]
    proposal = final_view["proposal"]["manifest"]
    assert proposal and proposal["status"] == "accepted" and proposal["experiment_status"] == "not_run"
    assert all(proposal[key] for key in ("candidate_id", "comparison_id", "selection_id", "method_id", "plan_id", "review_id"))
    candidates = [a for a in repo.inspect("proposal") if a["kind"] == "candidate"]
    assessments = [a for a in repo.inspect("proposal") if a["kind"] == "assessment"]
    assert len(candidates) == len(assessments) == 2
    assert candidates[0]["task_id"] != candidates[1]["task_id"]
    assert all(len(a["data"]["material_coverage"]["sources"]) == 5 for a in assessments)
    assert all(s["actual_read_span_ids"] for s in final_view["material_coverage"]["sources"])
    with repo.workspace.connection() as db:
        choices = repo._target_artifacts(db, "method")
    choices = [a for a in choices if a["kind"] == "source_screening"]
    assert len(choices) == 5 and all(a["data"]["scientific_approval"] is False for a in choices)
    assert all(a["review_status"] == "not_reviewed" for a in choices)
    rows = calls.rows()
    assert rows and all(r["kind"] in {"model", "summary"} for r in rows)
    assert not [t for t in repo.tasks() if t.work_kind == "acquire"]
    serialized = json.dumps([r["request"] for r in rows])
    assert all(item["path"] not in serialized for item in manifest["documents"])
    assert "source_screenings" in serialized and "material_coverage" in serialized
    before_documents, before_proposal = repo.inspect("document"), repo.inspect("proposal")
    with repo.workspace.connection() as db:
        before_commits = db.execute("SELECT COUNT(*) FROM commits WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    resumed = asyncio.run(run(repo, calls, resume=True))
    assert resumed["observation"]["stopped"]
    assert calls.rows() == rows
    assert repo.inspect("document") == before_documents and repo.inspect("proposal") == before_proposal
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM commits WHERE run_id=?", (repo.run_id,)).fetchone()[0] == before_commits
    diagnostic = {"run_id": repo.run_id, "preparation_fault": boundaries,
        "prepared_sources": 5, "prepared_documents": 5, "parser_invocations": parser.parse_count,
        "original_paths_deleted": True, "search_operations": 0, "fetch_operations": 0,
        "candidate_versions": len(candidates), "independent_candidate_assessments": len(assessments),
        "model_operations": sum(r["kind"] == "model" for r in rows),
        "summary_operations": sum(r["kind"] == "summary" for r in rows),
        "ledger_sends": sum(r["send_count"] for r in rows),
        "simulation_cost_microusd": sum(r["cost_microusd"] or 0 for r in rows),
        "actual_paid_microusd": 0, "proposal_status": proposal["status"], "experiment_status": "not_run",
        "terminal_resume_new_calls": 0, "scientific_semantics": "synthetic fixture only"}
    (tmp_path / "provided-proposal-diagnostic.json").write_text(json.dumps(diagnostic, indent=2) + "\n", encoding="utf-8")
    record_property("provided_proposal_diagnostic", json.dumps(diagnostic, sort_keys=True))
