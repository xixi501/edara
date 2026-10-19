"""Actual search receipts, historical reuse and independent coverage boundaries."""
from __future__ import annotations

from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import COVERAGE_DIMENSIONS, MaterialCoverageReview
from edara.framework.domain.proposal import ContributionAssessment, ProposalDraft, ProposalResult
from edara.framework.storage.material_coverage import selectable, record_gaps, validate_coverage, scoped_source_state
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_sources import digest
from edara.framework.storage.scientific_coverage import (
    VERSION, candidate_scope, search_catalog, catalog_current, modules_scope, validate_exploration, validate_modules,
)

from test_science_storage import setup_science, authorize, candidate, search, saved
from test_proposal_storage import pending_candidate


def _ledger(repo):
    with repo.workspace.connection() as db:
        return {table: [tuple(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY rowid")]
                for table in ("operations", "attempts", "consumption", "scopes", "rate_events")}


def _history(tmp_path, *, empty=False):
    repo = setup_science(tmp_path)
    task = authorize(repo, "acquire")
    result = search(repo, task, () if empty else (candidate(),))
    return repo, task, result


def test_exact_search_history_reused_across_runs_without_send_consumption_or_budget_reset(tmp_path):
    original, task, search_result = _history(tmp_path)
    successor = original.workspace.create_run("literature_supported", "science")
    # The new execution may read already authorized historical facts even if it
    # has no authorization to make another network request.
    with successor.workspace.transaction() as db:
        settings = json.loads(successor._question(db, "method")["data"])
        settings["material_protocol"] = {"supplemental_search": False}
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), successor.run_id))
    before = _ledger(original)
    with successor.workspace.connection() as db:
        first = search_catalog(successor, db, "method")
        assert first == search_catalog(successor, db, "method")
    assert len(first["searches"]) == 1
    fact = first["searches"][0]
    assert (fact["run_id"], fact["task_id"], fact["operation_id"]) == (original.run_id, task.task_id, search_result["operation_id"])
    assert fact["status"] == "ok" and fact["search_sha256"] == digest(search_result)
    assert fact["proof_sha256"] == digest({key: value for key, value in fact.items() if key != "proof_sha256"})
    assert fact["executed_at"] is not None
    assert _ledger(original) == before


def test_repeating_identical_query_result_preserves_scope_but_keeps_both_exact_receipts(tmp_path):
    repo, task, first = _history(tmp_path)
    with repo.workspace.connection() as db:
        original = search_catalog(repo, db, "method")
    second = search(repo, task, (candidate(),), label="repeat-same-search")
    with repo.workspace.connection() as db:
        current = search_catalog(repo, db, "method")
    assert {item["operation_id"] for item in current["searches"]} == {first["operation_id"], second["operation_id"]}
    assert current["fingerprint"] != original["fingerprint"]
    assert current["scope_fingerprint"] == original["scope_fingerprint"]
    assert catalog_current(original, current)
    assert all(ResourceLedger(repo).row(key)["send_count"] == 1 for key in (first["operation_id"], second["operation_id"]))


@pytest.mark.parametrize("status", ["failed", "outcome_unknown", "received_unsettled"])
def test_failed_unknown_and_unsettled_searches_cannot_be_exploration_proof(tmp_path, status):
    repo, task, result = _history(tmp_path)
    if status == "failed":
        # A genuinely recorded protocol failure remains a failed attempt, not a
        # successful empty result. Use the production recorder to distinguish it.
        payload = {"provider": "crossref", "query": "method M condition C", "raw": {"broken": True}}
        operation = saved(repo, task, "failed-search", payload, kind="search",
                          request={"provider": "crossref", "query": payload["query"]})
        failed = repo.record_search(task, operation, ())
        assert failed["status"] == "failed"
    else:
        with repo.workspace.transaction() as db:
            db.execute("UPDATE operations SET phase=? WHERE operation_id=?", (status, result["operation_id"]))
    before = _ledger(repo)
    with repo.workspace.connection() as db:
        facts = search_catalog(repo, db, "method")["searches"]
    assert len(facts) == (1 if status == "failed" else 0)
    assert all(item["status"] in {"ok", "empty"} for item in facts)
    assert _ledger(repo) == before


@pytest.mark.parametrize("tamper", ["normalized", "query", "response", "operation", "campaign", "consumption"])
def test_historical_search_exact_bindings_reject_tampering(tmp_path, tamper):
    repo, _, result = _history(tmp_path)
    operation = result["operation_id"]
    with repo.workspace.transaction() as db:
        if tamper == "normalized":
            value = deepcopy(result)
            value["candidates"][0]["title"] = "Unrecorded replacement title"
            db.execute("UPDATE searches SET data=? WHERE operation_id=?", (json.dumps(value), operation))
        elif tamper == "query":
            request = repo.blobs.put({"provider": "crossref", "query": "method M"})
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (request.model_dump_json(), operation))
        elif tamper == "response":
            response = ResourceLedger(repo).row(operation)["response"]
            response["payload"]["raw"]["message"]["items"][0]["title"] = ["Unrecorded replacement title"]
            ref = repo.blobs.put(response)
            db.execute("UPDATE operations SET response_ref=? WHERE operation_id=?", (ref.model_dump_json(), operation))
        elif tamper == "operation":
            db.execute("UPDATE operations SET task_id=? WHERE operation_id=?", (repo.root_task().task_id, operation))
        elif tamper == "campaign":
            db.execute("UPDATE operations SET campaign_id='foreign-campaign' WHERE operation_id=?", (operation,))
        else:
            db.execute("UPDATE consumption SET owner_id='another-search' WHERE operation_id=?", (operation,))
    with repo.workspace.connection() as db, pytest.raises(FrameworkError):
        search_catalog(repo, db, "method")


def test_other_question_and_campaign_searches_are_not_exposed(tmp_path):
    repo, _, _ = _history(tmp_path)
    other = repo.workspace.create_run("literature_supported", "science")
    with other.workspace.transaction() as db:
        settings = json.loads(other._question(db, "method")["data"])
        settings["question"] = "A different scientific question"
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), other.run_id))
    with other.workspace.connection() as db:
        assert search_catalog(other, db, "method")["searches"] == []
    repo.workspace.create_campaign("separate", 100000)
    separate = repo.workspace.create_run("literature_supported", "separate")
    with separate.workspace.connection() as db:
        assert search_catalog(separate, db, "method")["searches"] == []


@pytest.fixture
def assessment_context(tmp_path):
    repo, task, calls, result = pending_candidate(tmp_path, "check_candidate")
    with repo.workspace.connection() as db:
        catalog = search_catalog(repo, db, task.target_id)
        candidate_record = repo._proposal_record(db, result.draft.assessment.candidate_id)
        records = {item.artifact_id: repo._any_artifact(db, item.artifact_id) for item in result.artifact_read_set}
        evidence = next(item for item in records.values() if item["kind"] == "atom")
        document = next(doc for doc in repo._target_documents(db, task.target_id)
                        if doc.document_id in {read["document_id"] for read in evidence["dependencies"]})
    contribution = ContributionAssessment(nearest_work=({"source_id": document.source_id,
        "evidence_ids": [evidence["artifact_id"]], "candidate_locations": ["mechanism"],
        "commonality": "The source tests the same mechanism under condition C.",
        "difference": "The candidate tests the documented boundary in a changed context."},),
        knowledge_gain="Test whether the documented boundary persists in the candidate context.",
        reason="A source-bound comparison; retrieval dates are not publication-coverage guarantees.")
    assessment = result.draft.assessment.model_copy(update={"contribution": contribution})
    return repo, task, calls, result, catalog, candidate_record, records, document, assessment


def _coverage(catalog, candidate_record, *, judgment="adequate"):
    return MaterialCoverageReview.model_validate({"sources": [],
        "dimensions": [{"dimension": key, "judgment": "gap" if judgment != "adequate" and key == "related_work" else "adequate",
            "reason": "Independent judgment on inspected evidence.",
            "needed_fact": "Locate prior work testing this exact intervention." if judgment != "adequate" and key == "related_work" else None}
            for key in COVERAGE_DIMENSIONS],
        "exploration": {"candidate_id": candidate_record["artifact_id"], "candidate_version": candidate_record["version"],
            "candidate_content_sha256": digest(candidate_record["data"]), "scope_sha256": candidate_scope(candidate_record, catalog),
            "time_range": "Saved provider results at the recorded send times; publication coverage is limited to returned metadata.",
            "judgment": judgment, "reason": "Queries cover the mechanism and adaptation; nearest-work evidence is independently reread.",
            "needed_fact": "Locate prior work testing this exact intervention." if judgment != "adequate" else None,
            "search_refs": [{"run_id": item["run_id"], "search_id": item["search_id"], "proof_sha256": item["proof_sha256"]}
                            for item in catalog["searches"]],
            "screenings": [{"run_id": item["run_id"], "search_id": item["search_id"], "record_id": record["record_id"],
                "judgment": "relevant", "reason": "This result concerns the specific mechanism and its stated conditions."}
                for item in catalog["searches"] for record in item["candidates"]]}})


@pytest.mark.parametrize("defect", [None, "version", "scope", "proof", "screening", "no_comparison"])
def test_exploration_requires_exact_current_candidate_proof_and_independent_comparison(assessment_context, defect):
    repo, task, _, _, catalog, candidate_record, records, _, assessment = assessment_context
    value = _coverage(catalog, candidate_record).model_dump(mode="json")
    if defect == "version": value["exploration"]["candidate_version"] += 1
    if defect == "scope": value["exploration"]["scope_sha256"] = "0" * 64
    if defect == "proof": value["exploration"]["search_refs"][0]["proof_sha256"] = "0" * 64
    if defect == "screening": value["exploration"]["screenings"] = []
    if defect == "no_comparison": assessment = assessment.model_copy(update={"contribution": None})
    coverage = MaterialCoverageReview.model_validate(value)
    package = SimpleNamespace(material_coverage={"scientific_exploration": catalog})
    before = _ledger(repo)
    with repo.workspace.connection() as db:
        if defect:
            with pytest.raises(FrameworkError) as error:
                validate_exploration(repo, db, task, package, assessment, coverage, records)
            if defect in {"version", "scope"}:
                from edara.framework.domain.review_failures import CORRECTABLE
                assert error.value.code == "version_mismatch" and error.value.code in CORRECTABLE
        else:
            validate_exploration(repo, db, task, package, assessment, coverage, records)
    assert _ledger(repo) == before


def test_missing_exploration_proof_stays_a_real_supplement_gap(assessment_context):
    repo, task, _, _, catalog, candidate_record, records, _, assessment = assessment_context
    value = _coverage(catalog, candidate_record, judgment="gap").model_dump(mode="json")
    value["exploration"].update(search_refs=[], screenings=[])
    coverage = MaterialCoverageReview.model_validate(value)
    assessment = assessment.model_copy(update={"material_coverage": coverage})
    package = SimpleNamespace(material_coverage={"scientific_exploration": catalog})
    with repo.workspace.transaction() as db:
        validate_exploration(repo, db, task, package, assessment, coverage, records)
        settings = json.loads(repo._question(db, task.target_id)["data"])
        settings["scientific_coverage_contract"] = VERSION
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
        record_gaps(repo, db, task, "review-exploration-gap", assessment)
        gaps = [json.loads(row[0]) for row in db.execute("SELECT data FROM science_gaps WHERE run_id=?", (repo.run_id,))]
    assert not selectable(assessment.model_dump(mode="json"))
    gap = next(item for item in gaps if "review-exploration-gap" in item["original_review_ids"])
    assert gap["affected_ids"] == [assessment.candidate_id] and gap["status"] == "open"
    assert gap["needed_fact"] == value["exploration"]["needed_fact"]


@pytest.mark.parametrize("has_comparison", [False, True])
def test_actual_empty_search_requires_independently_read_nearest_work_not_a_result_count(assessment_context, has_comparison):
    repo, task, _, _, _, candidate_record, records, _, assessment = assessment_context
    history = repo.workspace.create_run("literature_supported", "proposal")
    with history.workspace.transaction() as db:
        settings = json.loads(history._question(db, "method")["data"])
        settings.update(question=json.loads(repo._question(db, "method")["data"])["question"],
                        providers=["crossref"])
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), history.run_id))
    history_task = authorize(history, "acquire")
    empty = search(history, history_task, ())
    with repo.workspace.connection() as db:
        catalog = search_catalog(repo, db, task.target_id)
    value = _coverage(catalog, candidate_record).model_dump(mode="json")
    value["exploration"]["search_refs"] = [item for item in value["exploration"]["search_refs"] if item["search_id"] == empty["search_id"]]
    value["exploration"]["screenings"] = []
    assert len(value["exploration"]["search_refs"]) == 1 and empty["status"] == "empty"
    if not has_comparison:
        assessment = assessment.model_copy(update={"contribution": None})
    coverage = MaterialCoverageReview.model_validate(value)
    package = SimpleNamespace(material_coverage={"scientific_exploration": catalog})
    before = _ledger(repo)
    with repo.workspace.connection() as db:
        if has_comparison:
            validate_exploration(repo, db, task, package, assessment, coverage, records)
        else:
            with pytest.raises(FrameworkError, match="nearest-work"):
                validate_exploration(repo, db, task, package, assessment, coverage, records)
    assert _ledger(repo) == before


def test_unread_nearest_work_cannot_make_empty_exploration_adequate(assessment_context):
    repo, task, _, _, catalog, candidate_record, records, _, assessment = assessment_context
    comparison = assessment.contribution.model_copy(update={"nearest_work": tuple(
        item.model_copy(update={"source_id": "unread-source"}) for item in assessment.contribution.nearest_work)})
    assessment = assessment.model_copy(update={"contribution": comparison})
    with repo.workspace.connection() as db, pytest.raises(FrameworkError, match="exact source"):
        validate_exploration(repo, db, task, SimpleNamespace(material_coverage={"scientific_exploration": catalog}),
                             assessment, _coverage(catalog, candidate_record), records)


def test_legacy_coverage_selectability_is_unchanged():
    coverage = {"sources": [], "dimensions": [{"dimension": key, "judgment": "adequate"} for key in COVERAGE_DIMENSIONS]}
    assert selectable({"material_coverage": coverage})
    assert not selectable({"material_coverage": {**coverage, "exploration": {"judgment": "gap"}, "module_coverage": []}})


@pytest.fixture
def strict_assessment(tmp_path, monkeypatch, request):
    from test_scientific_coverage_integration import strict_model, scientific_run
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.runtime.host import run
    strict_model(monkeypatch)
    if getattr(request, "param", None) == "pending_experiments":
        from edara.framework.providers.proposal_fake import ProposalFakeModel
        original = ProposalFakeModel._science_worker
        def response(messages):
            name, draft = original(messages)
            if name == "ScienceDraft" and draft["kind"] == "extract":
                from edara.framework.providers.science_fake import visible
                draft = deepcopy(draft)
                first = draft["extraction_coverage"][0]
                pending = {"source_id": first["source_id"], "document_id": first["document_id"],
                    "module_id": "pending-control-protocol", "module_kind": "experiments", "status": "pending",
                    "reason": "The control protocol is read but its scientific facts have not been extracted.",
                    "span_ids": first["span_ids"]}
                _, context, _ = visible(messages)
                required = {key for item in context["package"].get("extraction_requirements") or () for key in item["module_ids"]}
                if "pending-control-protocol" in required:
                    # The incremental author cannot submit already covered
                    # mechanisms again. It truthfully preserves this one gap.
                    draft.update(atoms=[], statements=[], relations=[], extraction_coverage=[pending])
                else:
                    draft["extraction_coverage"].append(pending)
            return name, draft
        monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(response))
    repo = scientific_run(tmp_path)
    calls = AsyncCalls(repo)
    selected = []
    class ReviewReady(BaseException):
        pass

    async def exercise():
        wait = asyncio.Event()
        async def hook(boundary, task_id):
            task = repo.task(task_id)
            if task.work_kind != "check_candidate" or task.challenge_of:
                return
            if boundary == "before_worker":
                if not selected:
                    selected.append(task)
                elif task.task_id != selected[0].task_id:
                    await wait.wait()
            if boundary == "after_worker_result" and task.task_id == selected[0].task_id:
                raise ReviewReady()
        with pytest.raises(ReviewReady):
            await run(repo, calls, hooks=hook)
    asyncio.run(exercise())
    task = selected[0]
    raw = next(call["args"] for row in reversed(calls.rows()) if row["task_id"] == task.task_id and row["response"]
               for call in row["response"]["data"].get("tool_calls", ()) if call["name"] == "ProposalDraft")
    result = ProposalResult(draft=ProposalDraft.model_validate(raw), read_set=repo.science_reads(task.task_id),
        artifact_read_set=repo.proposal_reads(task.task_id), call_ids=calls.ids(task.task_id))
    return repo, task, result


@pytest.mark.parametrize("defect", [None, "omitted_declared", "wrong_span", "new_support", "deferred_core", "gap_without_fact"])
def test_actual_candidate_review_requires_exact_read_module_coverage(strict_assessment, defect):
    repo, task, result = strict_assessment
    package = repo.package(task)
    assert package.material_coverage["extraction_modules"]
    value = result.draft.assessment.material_coverage.model_dump(mode="json")
    if defect == "omitted_declared": value["module_coverage"] = []
    if defect == "wrong_span": value["module_coverage"][0]["span_ids"] = ["never-read-span"]
    if defect == "new_support":
        value["module_coverage"].append({**value["module_coverage"][0], "module_id": "unextracted-protocol"})
    if defect == "deferred_core":
        value["module_coverage"][0].update(judgment="deferred", obligation_keys=[result.draft.assessment.obligations[0].key])
    if defect == "gap_without_fact": value["module_coverage"][0].update(judgment="gap", needed_fact=None)
    assessment = result.draft.assessment.model_copy(update={"material_coverage": MaterialCoverageReview.model_validate(value)})
    with repo.workspace.connection() as db:
        records = {item.artifact_id: repo._any_artifact(db, item.artifact_id) for item in result.artifact_read_set}
        if defect:
            with pytest.raises(FrameworkError): validate_coverage(repo, db, task, package, assessment, records, result.read_set)
        else:
            validate_coverage(repo, db, task, package, assessment, records, result.read_set)


def test_reviewer_new_module_gap_is_not_hidden_by_complete_author_directory(strict_assessment):
    repo, task, result = strict_assessment
    package = repo.package(task)
    value = result.draft.assessment.material_coverage.model_dump(mode="json")
    original = value["module_coverage"][0]
    value["module_coverage"].append({**original, "module_id": "omitted-control-protocol", "module_kind": "experiments",
        "judgment": "gap", "reason": "The original control protocol is missing from the author's mechanism overview.",
        "needed_fact": "Extract the read control protocol and its actual result."})
    assessment = result.draft.assessment.model_copy(update={"material_coverage": MaterialCoverageReview.model_validate(value)})
    with repo.workspace.transaction() as db:
        records = {item.artifact_id: repo._any_artifact(db, item.artifact_id) for item in result.artifact_read_set}
        validate_coverage(repo, db, task, package, assessment, records, result.read_set)
        record_gaps(repo, db, task, "independent-module-omission", assessment)
        gap = next(json.loads(row[0]) for row in db.execute("SELECT data FROM science_gaps WHERE run_id=?", (repo.run_id,))
                   if "independent-module-omission" in json.loads(row[0])["original_review_ids"])
    assert not selectable(assessment.model_dump(mode="json"))
    assert gap["status"] == "open" and original["source_id"] in gap["affected_ids"]
    assert assessment.candidate_id in gap["affected_ids"]


def test_module_execution_identity_does_not_refresh_scope_but_original_proof_stays_exact(strict_assessment):
    repo, task, result = strict_assessment
    package = repo.package(task)
    original = package.material_coverage["extraction_modules"]
    modified = deepcopy(original)
    for item in modified:
        item.update(author_task_id="different-attempt", receipt_id="different-receipt",
            reason="A rephrased author description of the same source object.", progressed=not item["progressed"])
        item["coverage_sha256"] = digest({key: value for key, value in item.items() if key != "coverage_sha256"})
    assert modules_scope(original) == modules_scope(modified)
    state = {**package.material_coverage, "extraction_modules": modified}
    altered = package.model_copy(update={"material_coverage": state})
    with repo.workspace.connection() as db:
        records = {item.artifact_id: repo._any_artifact(db, item.artifact_id) for item in result.artifact_read_set}
        with pytest.raises(FrameworkError) as error:
            validate_modules(repo, db, task, altered, result.draft.assessment,
                             result.draft.assessment.material_coverage, records, result.read_set)
    assert error.value.code == "identity_conflict"
    modified[0]["status"] = "pending"
    assert modules_scope(original) != modules_scope(modified)


def test_new_search_invalidates_the_old_frozen_candidate_coverage(strict_assessment):
    repo, task, result = strict_assessment
    assessment = {"target_id": task.target_id, "task_id": task.task_id, "data": result.draft.assessment.model_dump(mode="json")}
    with repo.workspace.connection() as db:
        assert scoped_source_state(repo, db, assessment)["current"]
    history = repo.workspace.create_run("literature_supported", "coverage")
    with history.workspace.transaction() as db:
        settings = json.loads(history._question(db, "method")["data"])
        settings.update(question=json.loads(repo._question(db, "method")["data"])["question"], providers=["crossref"])
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), history.run_id))
    history_task = authorize(history, "acquire")
    search(history, history_task, ())
    with repo.workspace.connection() as db:
        state = scoped_source_state(repo, db, assessment)
    assert not state["current"] and state["search_scope_changed"]


@pytest.mark.parametrize("strict_assessment", ["pending_experiments"], indirect=True)
def test_existing_unextracted_experiment_cannot_be_deferred_to_future_candidate_validation(strict_assessment):
    repo, task, result = strict_assessment
    package = repo.package(task)
    assert any(item["module_id"] == "pending-control-protocol" and item["status"] == "pending"
               for item in package.material_coverage["extraction_modules"])
    value = result.draft.assessment.material_coverage.model_dump(mode="json")
    module = next(item for item in value["module_coverage"] if item["module_id"] == "pending-control-protocol")
    module.update(judgment="deferred", evidence_ids=[], obligation_keys=[result.draft.assessment.obligations[0].key])
    coverage = MaterialCoverageReview.model_validate(value)
    before = _ledger(repo)
    with repo.workspace.connection() as db:
        records = {item.artifact_id: repo._any_artifact(db, item.artifact_id) for item in result.artifact_read_set}
        with pytest.raises(FrameworkError) as error:
            validate_modules(repo, db, task, package, result.draft.assessment, coverage, records, result.read_set)
        assert error.value.code == "material_coverage"
    assert _ledger(repo) == before
