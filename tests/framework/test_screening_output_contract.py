"""Screening basis is explicit scientific input, never a format-repair choice."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.coverage import SourceScreening
from edara.framework.domain.proposal_output import draft_schema as proposal_schema, validate_draft as proposal_draft
from edara.framework.domain.science_output import draft_schema as science_schema, validate_draft as science_draft
from edara.framework.providers.model_factory import worker_instructions
from edara.framework.storage.async_calls import AsyncCalls
from test_science_storage import setup_science, authorize, add_document, finish
from test_single_action_agent import setup_agent, worker


def screening(**changes):
    return {"source_id": "source-one", "judgment": "excluded", "reason": "Catalogue identifies a different intervention.",
            "basis": "catalog", "span_ids": [], **changes}


def author(value, kind="extract"):
    return science_draft({"kind": kind, "text": "Source screening outcome", "source_screenings": value},
        SimpleNamespace(work_kind=kind, role="evidence"), material_coverage=True)


def reviewer(value):
    return proposal_draft({"kind": "check_candidate", "text": "Independent source screening", "assessment": {
        "candidate_id": "candidate-one", "conditions": [], "interactions": [], "reason": "Review the exact source scope.",
        "material_coverage": {"sources": value, "dimensions": [{"dimension": "related_work", "judgment": "gap",
            "reason": "Only the catalogue is available.", "needed_fact": "Read the unavailable original before comparison."}]}}},
        SimpleNamespace(work_kind="check_candidate", role="reviewer"))


@pytest.mark.parametrize("kind", ["acquire", "extract", "check_candidate"])
def test_actual_author_and_reviewer_schemas_require_explicit_basis_and_spans(kind):
    schema = proposal_schema(kind) if kind == "check_candidate" else science_schema(kind, material_coverage=True)
    declaration = schema["$defs"]["SourceScreening"]
    assert {"basis", "span_ids"} <= set(declaration["required"])
    assert all("default" not in declaration["properties"][field] for field in ("basis", "span_ids"))
    read, catalogue = [branch["properties"] for branch in declaration["oneOf"]]
    assert read == {"basis": {"const": "read_spans"}, "span_ids": {"minItems": 1}}
    assert catalogue["span_ids"] == {"const": [], "maxItems": 0}
    if kind == "check_candidate":
        assert "judgment" not in catalogue and "no available document" in declaration["description"]
    else:
        assert catalogue["judgment"] == {"const": "excluded"}
    instructions = worker_instructions(SimpleNamespace(work_kind=kind))
    assert "explicitly include basis and span_ids" in instructions
    assert ("needed_fact" in instructions) == (kind == "check_candidate")


def test_attempt12_screening_shape_is_rejected_without_inference_or_mutation():
    # Public failure shape only: three actual-reading declarations and two
    # catalogue exclusions all omitted basis. No real paper or raw run copied.
    value = [screening(source_id=f"source-{i}", judgment="relevant" if i < 3 else "excluded",
        span_ids=[f"span-{i}"] if i < 3 else [], reason="PRIVATE_REASON_MUST_NOT_BE_ECHOED") for i in range(5)]
    for item in value:
        item.pop("basis")
    before = deepcopy(value)
    with pytest.raises(FrameworkError) as failure:
        author(value)
    assert failure.value.code == "invalid_source_screening"
    assert str(failure.value) == "source_screenings.0.basis: explicitly declare read_spans or catalog"
    assert "PRIVATE" not in str(failure.value) and value == before


@pytest.mark.parametrize("consumer,prefix", [(author, "source_screenings"), (reviewer, "assessment.material_coverage.sources")])
@pytest.mark.parametrize("change,field", [
    ({"basis": None}, "basis"),
    ({"basis": "read_spans", "span_ids": []}, "span_ids"),
    ({"basis": "catalog", "span_ids": ["unread-span"]}, "span_ids"),
    ({"span_ids": None}, "span_ids"),
])
def test_incomplete_or_contradictory_declarations_cannot_enter_format_repair(consumer, prefix, change, field):
    value = [screening(**change)]
    before = deepcopy(value)
    with pytest.raises(FrameworkError) as failure:
        consumer(value)
    assert failure.value.code == "invalid_source_screening"
    assert str(failure.value).startswith(f"{prefix}.0.{field}:") and value == before


def test_reviewer_retains_catalogue_relevance_gap_but_author_cannot_claim_it():
    value = [screening(judgment="relevant")]
    assert reviewer(value).assessment.material_coverage.sources[0].basis == "catalog"
    with pytest.raises(FrameworkError) as failure:
        author(value)
    assert failure.value.code == "invalid_source_screening" and ".judgment:" in str(failure.value)
    for consumer in (author, reviewer):
        assert consumer([screening(basis="read_spans", span_ids=["actually-read-span"])])
    legacy = screening()
    legacy.pop("basis")
    assert SourceScreening.model_validate(legacy).basis == "read_spans"
    assert SourceScreening.model_json_schema()["properties"]["basis"]["default"] == "read_spans"


def test_explicit_catalogue_exclusion_passes_the_unchanged_author_submission_gate(tmp_path):
    repo = setup_science(tmp_path)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings["material_coverage_required"] = True
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))
    task = authorize(repo, "acquire")
    source, _, _, _ = add_document(repo, task)
    draft = author([screening(source_id=source.source_id)], kind="acquire")
    receipt, result = finish(repo, task, draft)
    assert receipt.status == "recorded" and repo.submit(task, result) == receipt
    view = repo.observe().research[0]
    assert not view["material_coverage"]["sources"][0]["actual_read_span_ids"]
    assert not view["accepted_relations"] and not view["review_pending"]


def test_live_recorded_missing_basis_keeps_raw_fee_and_never_sends_a_repair(tmp_path, monkeypatch):
    import test_live_execution

    settings = test_live_execution.settings
    monkeypatch.setattr(test_live_execution, "settings", lambda *args, **kwargs:
        {**settings(*args, **kwargs), "material_coverage_required": True})
    omitted = screening()
    omitted.pop("basis")
    original = {"kind": "acquire", "text": "Source catalogue screening", "source_screenings": [omitted]}
    repo, task, _, requests = setup_agent(tmp_path, monkeypatch,
        invalid={"tool": "ScienceDraft", "arguments": deepcopy(original)}, bound_acquisition=True)
    assert repo.package(task).material_coverage
    calls = AsyncCalls(repo)
    with pytest.raises(FrameworkError) as failure:
        worker(repo, task, calls)
    assert failure.value.code == "invalid_source_screening"
    row = calls.ledger.row(task.task_id + "/worker/0")
    assert row["raw_response"] and row["cost_microusd"] == 140 and row["send_count"] == 1
    assert row["response"]["data"]["tool_calls"][0]["args"] == original
    wire = json.loads(row["request"]["prepared_call"]["body"]["messages"][0]["content"])["output_contract"]
    draft = next(branch["properties"]["arguments"] for branch in wire["oneOf"]
        if branch["properties"]["tool"]["const"] == "ScienceDraft")
    screening_schema = draft["properties"]["source_screenings"]["items"]
    assert {"basis", "span_ids"} <= set(screening_schema["required"])
    assert "default" not in screening_schema["properties"]["basis"]
    read_schema, catalog_schema = [branch["properties"] for branch in screening_schema["oneOf"]]
    assert read_schema["basis"]["const"] == "read_spans" and read_schema["span_ids"]["minItems"] == 1
    assert catalog_schema["basis"]["const"] == "catalog" and catalog_schema["span_ids"]["const"] == []
    assert catalog_schema["judgment"]["const"] == "excluded"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM science_artifacts WHERE task_id=?", (task.task_id,)).fetchone()[0] == 0
    assert repo.receipt(task.task_id) is None and len(requests) == 2
    before = calls.rows()
    with pytest.raises(FrameworkError) as replay:
        worker(repo, task, AsyncCalls(repo))
    assert replay.value.code == "invalid_source_screening"
    assert len(requests) == 2 and calls.rows() == before
