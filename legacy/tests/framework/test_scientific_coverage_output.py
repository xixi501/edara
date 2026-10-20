"""Actual output and pre-acceptance contracts share the frozen coverage switch."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from edara.framework.design import rules
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import COVERAGE_DIMENSIONS, SCIENTIFIC_COVERAGE_CONTRACT
from edara.framework.domain.proposal import ProposalDraft
from edara.framework.domain.proposal_output import draft_schema as proposal_schema, validate_draft as validate_proposal
from edara.framework.domain.science import ScienceDraft, TaskPackage
from edara.framework.domain.science_output import draft_schema as science_schema, validate_draft as validate_science
from edara.framework.runtime.proposal import validate_batch as proposal_batch
from edara.framework.runtime.science import acquisition_output, SourceReadFeedbackMiddleware, validate_batch as science_batch
from edara.framework.storage.format_repair import _contract_error
from edara.framework.storage.resources import ResourceLedger
from test_scientific_coverage_rules import scientific_assessment
from test_extraction_module_coverage import setup, module, atom, read_required
from test_science_storage import authorize


def task(kind):
    return SimpleNamespace(work_kind=kind, role="reviewer" if kind == "check_candidate" else "evidence")


def response(name, value):
    return AIMessage(content="", tool_calls=[{"name": name, "args": value, "id": "draft"}])


def package(strict):
    return TaskPackage(package_id="package", run_id="run", task_id="task", target_id="method",
        question="A bounded scientific question", question_revision=1, evidence_revision=0,
        obligations=(), conditions=(), counterevidence=(), gaps=(), source_ids=(), document_ids=(),
        required_span_ids=(), artifact_ids=(), scientific_coverage_contract=SCIENTIFIC_COVERAGE_CONTRACT if strict else None)


def calls_for(strict):
    frozen = package(strict)
    # Only immutable input lookup is supplied here; the production domain and
    # format validators make every judgment. Repository/Gate integration is separate.
    repo = SimpleNamespace(package=lambda _: frozen, runtime_settings=lambda: {})
    return SimpleNamespace(repository=repo)


def negative_assessment():
    record, value = scientific_assessment()
    need = "Inspect the closest controlled combination experiment before approving this candidate."
    value["material_coverage"] = {"sources": [], "dimensions": [{"dimension": key, "judgment": "gap",
        "reason": "This output fixture preserves a missing material judgment.", "needed_fact": need}
        for key in COVERAGE_DIMENSIONS], "module_coverage": [],
        "exploration": {"candidate_id": record["artifact_id"], "candidate_version": 1,
            "candidate_content_sha256": "a" * 64, "scope_sha256": "b" * 64,
            "time_range": "No verified search coverage is claimed.", "judgment": "gap",
            "reason": "The required search evidence is unavailable.", "needed_fact": need,
            "search_refs": [], "screenings": []}}
    value["contribution"].update(nearest_work=[], needed_fact=need)
    next(item for item in value["rubrics"] if item["criterion_id"] == "prb-02")["rating"] = "major_gap"
    value["findings"] = [{"key": "nearest-work", "artifact_id": record["artifact_id"],
        "locations": ["mechanism"], "reason": need, "required_change": need,
        "criterion_id": "prb-02", "required_action": "supplement", "blocking": True}]
    rules.validate_assessment(record, value, strict=True)
    return {"kind": "check_candidate", "text": "Retain the explicit evidence gap; no approval is proposed.", "assessment": value}


@pytest.mark.parametrize("kind,name", [("extract", "ScienceDraft"), ("check_candidate", "ProposalDraft")])
def test_frozen_package_integrity_is_not_model_format_feedback(kind, name):
    def damaged(_):
        raise FrameworkError("identity_conflict", "Frozen package integrity fixture")
    calls = SimpleNamespace(repository=SimpleNamespace(package=damaged))
    value = negative_assessment() if kind == "check_candidate" else {"kind": "extract", "text": "Retain source input."}
    with pytest.raises(FrameworkError) as error:
        _contract_error(calls, task(kind), response(name, value))
    assert error.value.code == "identity_conflict"


@pytest.mark.parametrize("field", ["material_coverage", "rubrics", "claims", "contribution",
                                   "material_coverage.exploration", "material_coverage.module_coverage"])
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "null"])
def test_strict_proposal_fields_are_required_by_schema_runtime_and_format_contract(field, missing):
    value = negative_assessment()
    owner = value["assessment"]
    parts = field.split(".")
    for key in parts[:-1]:
        owner = owner[key]
    if missing:
        owner.pop(parts[-1])
    else:
        owner[parts[-1]] = None
    original = deepcopy(value)
    schema = proposal_schema("check_candidate", scientific_coverage=True)
    definition = schema["$defs"]["MaterialCoverageReview" if len(parts) > 1 else "CandidateAssessment"]
    assert parts[-1] in definition["required"]
    assert all(branch.get("type") != "null" for branch in definition["properties"][parts[-1]]["anyOf"])
    authorized = task("check_candidate")
    with pytest.raises(FrameworkError) as failure:
        validate_proposal(value, authorized, scientific_coverage=True)
    assert failure.value.code == "invalid_model_output"
    with pytest.raises(FrameworkError) as runtime_error:
        proposal_batch(response("ProposalDraft", value), authorized, calls_for(True).repository)
    assert runtime_error.value.code == "invalid_model_output"
    error = _contract_error(calls_for(True), authorized, response("ProposalDraft", value))
    assert error is not None and error.code == "invalid_model_output"
    assert value == original  # No validator fills missing scientific judgments.
    assert validate_proposal(value, authorized) == ProposalDraft.model_validate(value)
    assert _contract_error(calls_for(False), authorized, response("ProposalDraft", value)) is None


def test_complete_negative_assessment_remains_a_valid_output_without_becoming_selectable():
    value = negative_assessment()
    authorized = task("check_candidate")
    assert validate_proposal(value, authorized, scientific_coverage=True).assessment.findings[0].blocking
    assert _contract_error(calls_for(True), authorized, response("ProposalDraft", value)) is None
    assert not rules.assessment_selectable(value["assessment"], strict=True)
    bare = deepcopy(value["assessment"])
    accepted = validate_proposal(bare, authorized, scientific_coverage=True)
    assert accepted.assessment.model_dump(mode="json") == ProposalDraft.model_validate(value).assessment.model_dump(mode="json")
    bare.pop("claims")
    with pytest.raises(FrameworkError) as missing:
        validate_proposal(bare, authorized, scientific_coverage=True)
    assert missing.value.code == "invalid_model_output"


@pytest.mark.parametrize("coverage", ["omit", None, []], ids=["missing", "null", "empty"])
def test_strict_extract_module_receipt_is_checked_before_format_acceptance(coverage):
    authorized = task("extract")
    value = {"kind": "extract", "text": "The source mechanism is faithfully reported."}
    if coverage != "omit":
        value["extraction_coverage"] = coverage
    schema = science_schema("extract", scientific_coverage=True)
    assert "extraction_coverage" in schema["required"]
    assert schema["properties"]["extraction_coverage"]["anyOf"][0]["minItems"] == 1
    with pytest.raises(FrameworkError) as failure:
        validate_science(value, authorized, scientific_coverage=True)
    assert failure.value.code == "invalid_model_output"
    error = _contract_error(calls_for(True), authorized, response("ScienceDraft", value))
    assert error is not None and error.code == "invalid_model_output"
    assert validate_science(value, authorized) == ScienceDraft.model_validate(value)
    assert _contract_error(calls_for(False), authorized, response("ScienceDraft", value)) is None


def test_legacy_output_schema_does_not_advertise_opt_in_fields_or_definitions():
    proposal = proposal_schema("check_candidate")
    assert not {"rubrics", "claims", "contribution"}.intersection(proposal["$defs"]["CandidateAssessment"]["properties"])
    assert not {"ScientificExploration", "ClaimAssessment", "ContributionAssessment"}.intersection(proposal["$defs"])
    source = science_schema("extract")
    assert "extraction_coverage" not in source["properties"]
    assert "ExtractionModuleCoverage" not in source["$defs"]
    for kind in ("acquire", "review", "synthesize", "resolve_gap"):
        scoped = science_schema(kind, scientific_coverage=True)
        assert "extraction_coverage" not in scoped["properties"]
        assert "ExtractionModuleCoverage" not in scoped.get("$defs", {})


def test_module_contract_and_unread_sources_use_native_original_task_feedback(tmp_path):
    repo, source, document = setup(tmp_path)
    authorized = authorize(repo, "extract")
    frozen = repo.package(authorized)
    schema = science_schema("extract", scientific_coverage=True)
    strategy = acquisition_output(authorized, repo, schema)
    calls = SimpleNamespace(repository=repo)
    before = ResourceLedger(repo).rows()
    missing = {"kind": "extract", "text": "The coverage declaration is still missing."}
    # RecordedModel permits the native report validator to return its exact
    # schema feedback; it must not start an independent format/content repair.
    science_batch(response("ScienceDraft", missing), authorized, repo)
    with pytest.raises(ValidationError) as missing_error:
        strategy.schema.model_validate(missing)
    assert "extraction_coverage" in strategy.handle_errors(missing_error.value)
    assert _contract_error(calls, authorized, response("ScienceDraft", missing)).code == "invalid_model_output"
    draft = ScienceDraft(kind="extract", text="Read the module before accepting its citations.", atoms=(atom(document),),
        extraction_coverage=(module(source, document, atom_keys=("a",)),))
    with pytest.raises(ValidationError) as unread:
        strategy.schema.model_validate(draft.model_dump(mode="json"))
    feedback = strategy.handle_errors(unread.value)
    assert "read_span" in feedback and document.spans[0].span_id in feedback
    middleware = SourceReadFeedbackMiddleware(authorized, repo)
    initial = {"messages": [response("ScienceDraft", draft.model_dump(mode="json"))]}
    pending = asyncio.run(middleware.aafter_model(initial, None))
    assert pending["source_read_feedback_reads"] == []
    assert document.spans[0].span_id in pending["source_read_feedback"]
    with pytest.raises(FrameworkError) as stalled:
        asyncio.run(middleware.aafter_model({**initial, **pending}, None))
    assert stalled.value.code == "unread_source"
    read_required(repo, authorized, document.spans[0].span_id)
    accepted = strategy.schema.model_validate(draft.model_dump(mode="json"))
    assert accepted.extraction_coverage == draft.extraction_coverage
    assert asyncio.run(middleware.aafter_model({**initial, **pending}, None)) == {"source_read_feedback": None}
    assert _contract_error(calls, authorized, response("ScienceDraft", draft.model_dump(mode="json"))) is None
    assert repo.package(authorized) == frozen and repo.receipt(authorized.task_id) is None
    assert ResourceLedger(repo).rows() == before
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
