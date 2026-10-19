"""Later scientific work remains exact evidence, never inherited execution."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.providers import live
from edara.framework.providers.science_fake import ScienceFakeModel, visible
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.scientific_continuation import (
    _manifest, apply_continuation, original_actor, verify_continuation)
from test_continuation_later_stages import later_stage
from test_scientific_continuation import facts, inputs_for, pause_after_http_error, planned, successor, switch


def proposal_rows(repo):
    with repo.workspace.connection() as db:
        return {row["artifact_id"]: json.loads(row["data"]) for row in db.execute(
            "SELECT * FROM proposal_artifacts WHERE run_id=? ORDER BY rowid", (repo.run_id,))}


def test_later_projection_retains_exact_candidate_and_new_reviewer_reads(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original = fixture.repo
    before, old_proposals = facts(original), proposal_rows(original)
    plan, budget, sent = planned(fixture, inputs), fixture.calls.ledger.summary(), len(fixture.sent)
    child = successor(fixture, plan)
    assert facts(original) == before and proposal_rows(original) == old_proposals
    assert AsyncCalls(child).ledger.summary() == budget and len(fixture.sent) == sent
    copied = proposal_rows(child)
    assert copied.keys() == old_proposals.keys()
    with child.workspace.connection() as db:
        db.execute("BEGIN")
        manifest = verify_continuation(child, db, plan)
        assert child._goal(db, "method") == plan["source_state"]["goal"]
        for identity, value in copied.items():
            old = old_proposals[identity]
            for key in ("family_id", "version", "subject_id", "data", "content_hash", "bound_materials", "source_reads", "projection_atoms"):
                assert value[key] == old[key]
            assert child._proposal_current(db, value)
            assert child.blobs.get(ScopedBlob.model_validate(value["content"])) == old["data"]
            origin, task_id = original_actor(child, db, value["task_id"])
            assert (origin.run_id, task_id) == (original.run_id, old["task_id"])
            task = child._task(db, value["task_id"])
            assert not task.allowed_capabilities
            assert db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",
                              (child.run_id, task.task_id)).fetchone()[0] == 1
        for table in ("science_reads", "proposal_reads", "operations", "consumption", "failures"):
            assert db.execute("SELECT COUNT(*) FROM " + table + " WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        assert {row[0] for row in db.execute("SELECT kind FROM science_artifacts WHERE run_id=?", (child.run_id,))} >= {"anchor", "gap_resolution"}
        assert child._gaps(db, "method") == original._gaps(db, "method")
    assert not any(value["kind"] in {"assessment", "selection"} for value in copied.values())
    switch(fixture, child)
    reviewer = fixture.dispatch("check_candidate")
    assert not child.science_reads(reviewer.task_id) and not child.proposal_reads(reviewer.task_id)
    fixture.execute(reviewer)
    assert child.receipt(reviewer.task_id).status == "recorded"
    assert child.science_reads(reviewer.task_id) and child.proposal_reads(reviewer.task_id)
    assert facts(original) == before and proposal_rows(original) == old_proposals
    sent, operations = len(fixture.sent), fixture.calls.rows()
    fixture.reopen()
    fixture.execute(reviewer)
    assert len(fixture.sent) == sent and fixture.calls.rows() == operations
    with child.workspace.transaction() as db:
        total = db.total_changes
        assert apply_continuation(child, db, plan) == manifest
        assert db.total_changes == total


def test_invalidated_resolution_reopens_only_child_obligation(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original, before = fixture.repo, facts(fixture.repo)
    path = "edara/framework/domain/science.py"
    inputs["source_identity"]["old_files"][path] = "0" * 64
    inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
        "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["statement"],
        "reason": "Only statement interpretation changes; source documents and atoms remain exact."}]
    plan = planned(fixture, inputs)
    child = successor(fixture, plan)
    assert facts(original) == before
    with child.workspace.connection() as db:
        db.execute("BEGIN")
        verify_continuation(child, db, plan)
        old_gaps, new_gaps = original._gaps(db, "method"), child._gaps(db, "method")
        assert all(gap.status == "resolved" and gap.resolution_id for gap in old_gaps)
        assert {gap.gap_id for gap in old_gaps} == {gap.gap_id for gap in new_gaps}
        assert all(gap.status == "open" and gap.resolution_id is None for gap in new_gaps)
        for row in db.execute("SELECT data FROM science_artifacts WHERE run_id=?", (child.run_id,)):
            value = json.loads(row[0])
            assert child._artifact_current(db, value) == (value["kind"] == "atom")
        candidate = next(value for value in proposal_rows(child).values() if value["kind"] == "candidate")
        assert not child._proposal_current(db, candidate)
        assert child._proposal_record(db, candidate["artifact_id"])["data"] == candidate["data"]


def test_new_coverage_contract_keeps_old_candidate_as_unassessed_content(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original, old_proposals = fixture.repo, proposal_rows(fixture.repo)
    before, sent = facts(original), len(fixture.sent)
    fixture.config = fixture.config.model_copy(update={"scientific_coverage_contract": "edara.scientific-coverage/v1"})
    inputs["target_config"] = fixture.config.model_dump(mode="json")
    child = successor(fixture, planned(fixture, inputs))
    assert facts(original) == before and len(fixture.sent) == sent
    assert child.runtime_settings()["scientific_coverage_contract"] == "edara.scientific-coverage/v1"
    assert all(row["kind"] in {"problem_anchor", "candidate"} for row in proposal_rows(child).values())
    candidate = next(row for row in old_proposals.values() if row["kind"] == "candidate")
    assert proposal_rows(child)[candidate["artifact_id"]]["data"] == candidate["data"]
    switch(fixture, child)
    # The new contract first needs a concrete module directory. Its author
    # maps already-compatible objects after fresh reads, without regenerating
    # atoms or counting a directory as independent scientific acceptance.
    old_science = child.inspect("artifact")
    shared = [row["artifact_id"] for row in old_science if row["kind"] in {"atom", "statement", "relation"}]
    original_model = ScienceFakeModel._science_worker
    def module_directory(messages):
        name, value = original_model(messages)
        if name == "ScienceDraft" and value.get("kind") == "extract":
            _, context, _ = visible(messages)
            package = context["package"]
            requirement = package["extraction_requirements"][0]
            value = {"kind": "extract", "text": "Map the already committed mechanism and measured effect; preserve their original versions.",
                "extraction_coverage": [{"source_id": requirement["source_id"], "document_id": requirement["document_id"],
                    "module_id": "adaptive-selection-and-measured-effect", "module_kind": "method", "status": "extracted",
                    "reason": "The concrete source module is represented by the exact existing mechanism, statement and relation.",
                    "span_ids": package["required_span_ids"], "artifact_ids": shared}]}
        return name, value
    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(module_directory))
    author = fixture.dispatch("extract")
    assert child.package(author).scientific_coverage_contract == "edara.scientific-coverage/v1"
    assert not child.science_reads(author.task_id)
    fixture.execute(author)
    assert child.receipt(author.task_id).status == "recorded" and child.science_reads(author.task_id)
    assert child.inspect("artifact") == old_science
    assert proposal_rows(child)[candidate["artifact_id"]]["data"] == candidate["data"]
    reviewer = fixture.dispatch("check_candidate")
    package = child.package(reviewer)
    assert package.scientific_coverage_contract == "edara.scientific-coverage/v1"
    assert candidate["artifact_id"] in package.artifact_ids
    assert not child.science_reads(reviewer.task_id) and not child.proposal_reads(reviewer.task_id)
    assert not any(row["kind"] in {"assessment", "selection"} for row in proposal_rows(child).values())
    rows, sent = fixture.calls.rows(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(author)
    assert fixture.calls.rows() == rows and len(fixture.sent) == sent
    assert facts(original) == before


def test_projected_candidate_can_be_reverified_and_continued_again(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    first, original_proposals = fixture.repo, proposal_rows(fixture.repo)
    child = successor(fixture, planned(fixture, inputs))
    switch(fixture, child)
    pause_after_http_error(fixture, monkeypatch)
    second_plan = planned(fixture, inputs_for(fixture, inputs["target_parser"]))
    grandchild = successor(fixture, second_plan)
    assert proposal_rows(grandchild).keys() == original_proposals.keys()
    with grandchild.workspace.connection() as db:
        db.execute("BEGIN")
        verify_continuation(grandchild, db, second_plan)
        for record in proposal_rows(grandchild).values():
            origin, task_id = original_actor(grandchild, db, record["task_id"])
            assert origin.run_id == first.run_id and task_id == original_proposals[record["artifact_id"]]["task_id"]
            assert grandchild._proposal_current(db, record)
        assert db.execute("SELECT COUNT(*) FROM proposal_reads WHERE run_id=?", (grandchild.run_id,)).fetchone()[0] == 0
    with grandchild.workspace.transaction() as db:
        row = db.execute("SELECT * FROM proposal_dependencies WHERE run_id=? LIMIT 1", (grandchild.run_id,)).fetchone()
        db.execute("UPDATE proposal_dependencies SET fingerprint=? WHERE run_id=? AND artifact_id=? AND dependency_id=? AND kind=?",
                   ("0" * 64, grandchild.run_id, row["artifact_id"], row["dependency_id"], row["kind"]))
    with grandchild.workspace.connection() as db, pytest.raises(FrameworkError) as rejected:
        verify_continuation(grandchild, db, second_plan)
    assert rejected.value.code == "continuation_snapshot_changed"


def test_unknown_candidate_stays_blocked_in_new_branch_without_copying_cost(tmp_path, monkeypatch):
    fixture, inputs = later_stage(tmp_path, monkeypatch)
    original = fixture.repo
    original.pause(False)
    task = fixture.dispatch("candidate")
    async def lost(prepared, profile):
        fixture.sent.append(prepared)
        raise FrameworkError("outcome_unknown", "Original fake candidate send has no confirmed outcome.")
    monkeypatch.setattr(live, "send_raw", lost)
    with pytest.raises(FrameworkError) as failure:
        fixture.execute(task)
    assert failure.value.code == "outcome_unknown"
    original.report_failure(task.task_id, failure.value.code, str(failure.value))
    # The continuation input is an already-stopped predecessor, matching the
    # actual saved lifecycle boundary. Seed only this fixture's terminal flag;
    # exercise the real unknown send, handoff, projection and future menu. Do
    # not clear its hold/slot or claim this tests how Policy decides to stop.
    with original.workspace.transaction() as db:
        db.execute("UPDATE runs SET stopped=1,paused=0,stop_reason=? WHERE run_id=?",
                   ("Offline fixture of a terminal predecessor with an unresolved candidate send.", original.run_id))
    assert original.observe().stopped
    before, budget = facts(original), fixture.calls.ledger.summary()
    plan = planned(fixture, inputs)
    child = successor(fixture, plan)
    observation = child.observe()
    actions = child.legal_actions(observation)
    assignments = [assignment for action in actions for assignment in action.get("assignments", ())]
    assert any(item["work_kind"] == "check_candidate" and item["subject_id"] != task.subject_id for item in assignments)
    assert not any(item["subject_id"] == task.subject_id and item["work_kind"] in {"candidate", "revise_candidate"} for item in assignments)
    unresolved = observation.research[0]["proposal"]["unresolved_operations"]
    assert any(item["subject_id"] == task.subject_id and item["run_id"] == original.run_id for item in unresolved)
    assert facts(original) == before and AsyncCalls(child).ledger.summary() == budget
    with child.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        pending = next(item for item in _manifest(child, db)["unsubmitted_tasks"] if item["task_id"] == task.task_id)
        assert pending["origin_run_id"] == original.run_id
        assert pending["operation_phases"][0]["phase"] == "outcome_unknown"
        assert pending["operation_phases"][0]["hold_microusd"] > 0
        original_unknown = dict(db.execute("SELECT * FROM operations WHERE run_id=? AND phase='outcome_unknown'",
                                          (original.run_id,)).fetchone())
    from edara.framework.version import source_version
    from tools.framework_live_snapshot import ReadOnlyWorkspace, collect
    snapshot = collect(ReadOnlyWorkspace(child.workspace.root).run(child.run_id), source_version())
    assert snapshot["verified"]
    wait = next(row for row in snapshot["resource_waits"] if row["operation_id"] == original_unknown["operation_id"])
    assert wait["inherited"] and wait["run_id"] == original.run_id and wait["subject_id"] == task.subject_id
    assert wait["code"] == "outcome_unknown" and wait["hold"] == original_unknown["hold"]
    assert any(assignment["work_kind"] == "check_candidate" and assignment["subject_id"] != task.subject_id
               for action in snapshot["legal_actions"] for assignment in action.get("assignments", ()))
    assert facts(original) == before and AsyncCalls(child).ledger.summary() == budget
