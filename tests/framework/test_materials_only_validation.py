"""Explicit scientific validation reuses sources, never old scientific judgments."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import LiveRunConfig
from edara.framework.providers import live
from edara.framework.providers.science_fake import ScienceFakeModel, visible, _readings
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.continuation_compatibility import (
    _changes, current_source_manifest, current_runtime_identity)
from edara.framework.storage.scientific_continuation import (
    _manifest, activation_counts, apply_continuation, inherited_reads, verify_continuation)
from test_continuation_later_stages import later_stage
from test_scientific_continuation import facts, inputs_for, pause_after_http_error, planned, successor, switch


def _declared_change(path, affects):
    files, runtime = current_source_manifest(), current_runtime_identity()
    before = {**files, path: "0" * 64}
    return ({"predecessor_source_version": "original-frozen-source", "old_files": before, "new_files": files,
             "old_runtime": runtime, "new_runtime": runtime},
            [{"path": path, "before_sha256": before[path], "after_sha256": files[path], "affects": affects,
              "reason": "This fixture isolates an explicitly reviewed eligibility-only change."}])


@pytest.mark.parametrize("name", ["review_diagnostics", "worker_delivery", "scientific_validation"])
def test_delivery_and_activation_changes_require_explicit_impact(name):
    path = "edara/framework/storage/" + name + ".py"
    with pytest.raises(FrameworkError) as undeclared:
        _changes(*_declared_change(path, []))
    assert undeclared.value.code == "invalid_continuation_changes"
    assert not any(_changes(*_declared_change(path, ["eligibility"])).values())


def test_parser_changes_still_require_a_concrete_scientific_stage():
    path = "edara/framework/literature/parser.py"
    with pytest.raises(FrameworkError) as unbound:
        _changes(*_declared_change(path, ["eligibility"]))
    assert unbound.value.code == "invalid_continuation_changes"
    assert _changes(*_declared_change(path, ["parsed"]))["parsed"]


def validation_inputs(fixture, inputs):
    from edara.framework.storage.scientific_validation import expected_scope
    with fixture.repo.workspace.connection() as db:
        scope = expected_scope(fixture.repo, db, fixture.repo.run_id)
    config = fixture.config.model_dump(mode="json")
    config.update(scientific_coverage_contract="edara.scientific-coverage/v1",
        scientific_validation={"mode": "materials_only_validation", "origin_run_id": fixture.repo.run_id,
                               "validation_scope": scope})
    fixture.config = LiveRunConfig.model_validate(config)
    return {**inputs, "target_config": fixture.config.model_dump(mode="json")}


def _new_extraction(monkeypatch):
    original = ScienceFakeModel._science_worker
    def respond(messages):
        name, draft = original(messages)
        if name == "ScienceDraft" and draft.get("kind") == "extract":
            draft = deepcopy(draft)
            _, context, tools = visible(messages)
            readings = _readings(context, tools)
            sources = {row["document_id"]: row["source_id"]
                       for row in context["package"]["material_coverage"]["sources"]}
            draft["extraction_coverage"] = []
            for atom in draft["atoms"]:
                document = readings[atom["span_ids"][0]]["ref"]["document_id"]
                draft["extraction_coverage"].append({"source_id": sources[document], "document_id": document,
                    "module_id": "selection-" + atom["key"], "module_kind": "method", "status": "extracted",
                    "reason": "Read and independently extract this source mechanism within the new validation scope.",
                    "span_ids": atom["span_ids"], "atom_keys": [atom["key"]],
                    "statement_keys": [row["key"] for row in draft["statements"]
                        if readings[row["span_ids"][0]]["ref"]["document_id"] == document],
                    "relation_keys": [row["key"] for row in draft["relations"] if row["atom_key"] == atom["key"]]})
        return name, draft
    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(respond))


def test_materials_only_keeps_control_identity(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    inputs = validation_inputs(fixture, inputs)
    original = fixture.repo
    before, budget, sends = facts(original), fixture.calls.ledger.summary(), len(fixture.sent)
    from edara.framework.storage import review_diagnostics
    from edara.framework.storage.proposal_repository import ProposalRepository
    def not_a_new_judgment(*_args, **_kwargs):
        raise AssertionError("Old inactive science must not be rejudged by the new delivery Gate")
    with monkeypatch.context() as historical_checks:
        historical_checks.setattr(ProposalRepository, "_prepared_artifact_coverage", not_a_new_judgment)
        historical_checks.setattr(review_diagnostics, "require_request_package", not_a_new_judgment)
        historical_checks.setattr(review_diagnostics, "require_request_sources", not_a_new_judgment)
        plan = planned(fixture, inputs)
        child = successor(fixture, plan)
    assert plan["activation"]["mode"] == "materials_only_validation"
    assert all(item["status"] == "retained" for item in plan["artifacts"])
    assert all(item["status"] == "retained" for item in plan["reviews"])
    assert any(item["stage"] == "candidate" for item in plan["proposals"])
    counts = activation_counts(plan)
    assert counts["parsed"]["active"] == len(plan["documents"])
    assert counts["problem_anchor"]["active"] == 1
    assert counts["candidate"] == {"active": 0, "historical": 1, "invalidated": 0}
    assert counts["source_review"]["historical"] == len(plan["reviews"])
    assert facts(original) == before
    assert AsyncCalls(child).ledger.summary() == budget and len(fixture.sent) == sends
    with child.workspace.connection() as db:
        db.execute("BEGIN")
        manifest = verify_continuation(child, db, plan)
        assert child._goal(db, "method") == plan["source_state"]["goal"]
        assert {row[0] for row in db.execute("SELECT kind FROM proposal_artifacts WHERE run_id=?", (child.run_id,))} == {"problem_anchor"}
        for table in ("science_artifacts", "science_reviews", "extraction_documents", "science_reads",
                      "proposal_reads", "operations", "consumption", "failures"):
            assert db.execute("SELECT COUNT(*) FROM " + table + " WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        assert not inherited_reads(child, db, "method")
        assert not manifest["invalidated_artifact_ids"]
        assert not manifest["original_reviews"] and not manifest["unsubmitted_tasks"]
        old_docs, new_docs = original._target_documents(db, "method"), child._target_documents(db, "method")
        assert [(d.document_id, d.raw.sha256, d.text.sha256, d.parser) for d in new_docs] == [
            (d.document_id, d.raw.sha256, d.text.sha256, d.parser) for d in old_docs]
        assert all(child._task(db, key).allowed_capabilities == () for key in manifest["actors"])
    with child.workspace.transaction() as db:
        writes = db.total_changes
        assert apply_continuation(child, db, plan) == manifest
        assert db.total_changes == writes
    with pytest.raises(FrameworkError):
        fixture.dispatch("check_candidate")
    assert len(fixture.sent) == sends


def test_materials_only_keeps_unknown_subject_and_hold_as_historical_evidence(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original = fixture.repo
    original.pause(False)
    unknown_task = fixture.dispatch("candidate")
    async def lost(prepared, profile):
        fixture.sent.append(prepared)
        raise FrameworkError("outcome_unknown", "Original candidate B has no confirmed provider outcome.")
    monkeypatch.setattr(live, "send_raw", lost)
    with pytest.raises(FrameworkError):
        fixture.execute(unknown_task)
    original.report_failure(unknown_task.task_id, "outcome_unknown", "Preserve the original unresolved candidate B.")
    with original.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
                   ("Offline terminal fixture retaining its unknown request.", original.run_id))
    inputs = validation_inputs(fixture, inputs)
    before, budget, sends = facts(original), fixture.calls.ledger.summary(), len(fixture.sent)
    child = successor(fixture, planned(fixture, inputs))
    with child.workspace.connection() as db:
        pending = child._unknown_subject_operations(db, "method")
        assert len(pending) == 1 and pending[0]["subject_id"] == unknown_task.subject_id
        assert pending[0]["held_microusd"] > 0 and pending[0]["run_id"] == original.run_id
        assert unknown_task.subject_id in {row["subject_id"] for row in child._goal(db, "method")["subjects"]}
        manifest = _manifest(child, db)
        assert not manifest["unsubmitted_tasks"]
        history = next(row for row in manifest["historical_unsubmitted_tasks"] if row["original_task_id"] == unknown_task.task_id)
        assert history["activation"] == "historical"
        assert history["operation_phases"][0]["phase"] == "outcome_unknown"
    assert facts(original) == before and AsyncCalls(child).ledger.summary() == budget and len(fixture.sent) == sends


def test_materials_only_registration_rolls_back_with_original_handoff(tmp_path, monkeypatch):
    from edara.framework.storage import scientific_validation
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    inputs = validation_inputs(fixture, inputs)
    plan, original = planned(fixture, inputs), fixture.repo
    before, budget = facts(original), fixture.calls.ledger.summary()
    register = scientific_validation.register_activation
    def interrupt(*args, **kwargs):
        register(*args, **kwargs)
        raise RuntimeError("after_validation_registration")
    monkeypatch.setattr(scientific_validation, "register_activation", interrupt)
    with pytest.raises(RuntimeError, match="after_validation_registration"):
        successor(fixture, plan)
    with original.workspace.connection() as db:
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (original.run_id,)).fetchone()[0] == "current"
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert facts(original) == before and fixture.calls.ledger.summary() == budget
    monkeypatch.setattr(scientific_validation, "register_activation", register)
    child = successor(fixture, plan)
    with child.workspace.connection() as db:
        assert _manifest(child, db)["activation"] == plan["activation"]
    assert facts(original) == before
    with pytest.raises(FrameworkError) as repeated:
        planned(fixture, inputs)
    assert repeated.value.code == "invalid_continuation_changes"


def test_validation_engineering_successor_keeps_new_science_and_scope(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    inputs = validation_inputs(fixture, inputs)
    origin = fixture.repo
    first_plan = planned(fixture, inputs)
    child = successor(fixture, first_plan)
    switch(fixture, child)
    _new_extraction(monkeypatch)
    acquire = fixture.dispatch("acquire")
    fixture.execute(acquire)
    extract = fixture.dispatch("extract")
    fixture.execute(extract)
    assert child.receipt(extract.task_id).status == "recorded"
    new_science = child.inspect("artifact")
    assert new_science and child.science_reads(extract.task_id)
    assert {row["artifact_id"] for row in new_science}.isdisjoint(row["artifact_id"] for row in origin.inspect("artifact"))
    pause_after_http_error(fixture, monkeypatch)
    before, budget, sends = facts(child), fixture.calls.ledger.summary(), len(fixture.sent)
    from edara.framework.storage import worker_delivery
    with monkeypatch.context() as missing_delivery:
        missing_delivery.setattr(worker_delivery, "collect_worker_delivery", lambda *_args, **_kwargs: worker_delivery.WorkerDelivery())
        with pytest.raises(FrameworkError) as undelivered:
            planned(fixture, inputs_for(fixture, inputs["target_parser"]))
        assert undelivered.value.code == "unbound_package"
    second_plan = planned(fixture, inputs_for(fixture, inputs["target_parser"]))
    assert second_plan["activation"]["mode"] == "compatible_science"
    assert second_plan["activation"]["validation_scope"] == first_plan["activation"]["validation_scope"]
    assert any(row["table"] == "metadata" and row["key"] == {
        "key": first_plan["activation"]["validation_scope"]} for row in second_plan["provenance_rows"])
    omitted = inputs_for(fixture, inputs["target_parser"])
    omitted["target_config"].pop("scientific_validation")
    with pytest.raises(FrameworkError) as dropped:
        planned(fixture, omitted)
    assert dropped.value.code == "invalid_continuation_changes"
    grandchild = successor(fixture, second_plan)
    assert {row["artifact_id"] for row in grandchild.inspect("artifact")} == {row["artifact_id"] for row in new_science}
    assert facts(child) == before and AsyncCalls(grandchild).ledger.summary() == budget and len(fixture.sent) == sends
    with grandchild.workspace.connection() as db:
        assert grandchild._goal(db, "method")["subjects"] == first_plan["source_state"]["goal"]["subjects"]
        assert db.execute("SELECT COUNT(*) FROM science_reads WHERE run_id=?", (grandchild.run_id,)).fetchone()[0] == 0

