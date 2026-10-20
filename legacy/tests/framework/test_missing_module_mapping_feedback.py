"""Missing module declarations return to their author without weakening the Gate."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.storage import execution_maintenance as maintenance
from edara.framework.storage import science_submission
from edara.framework.storage.run_repository import dump
from test_catalog_feedback_maintenance import protected_state, last_worker
from test_execution_maintenance import specification
from test_execution_source_proof import frozen_specification
from test_source_read_feedback import SourceReadFixture


FAILURE = "Every newly extracted scientific object needs an explicit module mapping"
KEYS = {"atom": "a", "statement": "s", "relation": "r"}


class MappingFixture(SourceReadFixture):
    def __init__(self, tmp_path, monkeypatch, *, missing="relation", defect=None):
        self.missing, self.defect = missing, defect
        super().__init__(tmp_path, monkeypatch, scientific=True)
        self.catalogue = "module-mapping"

    def catalogue_response(self, step):
        if step == 0:
            return "read_span", {"span_id": self.span_ids[0]}
        value = self.draft(1)
        if step == 1:
            value["extraction_coverage"][0][self.missing + "_keys"] = []
            if self.defect == "foreign_span":
                value["atoms"][0]["span_ids"] = ["foreign-document:foreign-span"]
            elif self.defect == "unknown_endpoint":
                value["relations"][0]["atom_key"] = "unsubmitted-atom"
            elif self.defect == "unknown_mapping_key":
                value["extraction_coverage"][0]["atom_keys"] = ["unsubmitted-atom"]
            elif self.defect == "foreign_document":
                value["extraction_coverage"][0]["document_id"] = "foreign-document"
            elif self.defect == "duplicate_module":
                value["extraction_coverage"].append(deepcopy(value["extraction_coverage"][0]))
            elif self.defect == "duplicate_span":
                value["extraction_coverage"][0]["span_ids"] *= 2
            elif self.defect == "blank_reason":
                value["extraction_coverage"][0]["reason"] = " "
            elif self.defect == "omitted_required_module":
                value["extraction_coverage"].pop()
        else:
            assert step == 2, "The fake author corrects only the reported declaration in its original task"
            feedback = "\n".join(str(message.content) for message in self.feedback_messages)
            assert '"code": "missing_module_mapping"' in feedback
            assert '"object_kind": "' + self.missing + '"' in feedback
            assert '"object_id": "' + KEYS[self.missing] + '"' in feedback
        return "ScienceDraft", value


def failed_mapping(tmp_path, monkeypatch, *, recovered=False):
    fixture = MappingFixture(tmp_path, monkeypatch)
    if recovered:
        fixture.repo.report_failure(fixture.task.task_id, "outcome_unknown", "An earlier closed transfer remains in history")
        with fixture.repo.workspace.transaction() as db:
            db.execute("INSERT INTO metadata VALUES (?,?)", (maintenance.PREFIX + "task:" + fixture.task.task_id,
                dump({"receipt": "fixture-prior-maintenance", "task_id": fixture.task.task_id})))
    original = science_submission.extraction_mapping_diagnostics
    with monkeypatch.context() as old_execution:
        old_execution.setattr(science_submission, "extraction_mapping_diagnostics", lambda *args, **kwargs: [
            item for item in original(*args, **kwargs) if item["code"] != "missing_module_mapping"])
        with pytest.raises(FrameworkError) as caught:
            fixture.execute()
    assert caught.value.code == "unbound_artifact" and str(caught.value) == FAILURE
    fixture.repo.report_failure(fixture.task.task_id, caught.value.code, str(caught.value))
    fixture.repo.pause(True)
    return fixture


def guard_spec(repo, task_id):
    spec = specification(repo)
    spec.update(module_mapping_guards=[task_id],
        reason="A complete settled extraction draft lacked feedback for omitted module declarations.",
        repair_evidence="Fake actual-wire feedback, original response replay and unchanged final Gate verified.")
    return spec


@pytest.mark.parametrize("missing", ["atom", "statement", "relation"])
def test_missing_mapping_reaches_next_worker_wire_and_author_corrects_it(tmp_path, monkeypatch, missing):
    fixture = MappingFixture(tmp_path, monkeypatch, missing=missing)
    task = fixture.task
    fixture.execute()
    assert fixture.repo.receipt(task.task_id).status == "recorded"
    assert fixture.worker_step == 3
    before = fixture.calls.ledger.row(task.task_id + "/worker/1")
    after = fixture.calls.ledger.row(task.task_id + "/worker/2")
    original = before["response"]["data"]["tool_calls"][0]["args"]
    corrected = after["response"]["data"]["tool_calls"][0]["args"]
    assert original["extraction_coverage"][0][missing + "_keys"] == []
    expected = deepcopy(original)
    expected["extraction_coverage"][0][missing + "_keys"] = [KEYS[missing]]
    assert corrected == expected  # No claim/citation was filled by the program.
    wire = after["request"]["prepared_call"]["body"]["messages"]
    feedback = [message for message in wire if message["role"] == "tool"
        and "missing_module_mapping" in str(message.get("content"))]
    assert len(feedback) == 1 and "extraction_coverage" in feedback[0]["content"]
    assert '"object_kind": "' + missing + '"' in feedback[0]["content"]
    assert '"object_id": "' + KEYS[missing] + '"' in feedback[0]["content"]
    assert {read.span_id for read in fixture.repo.science_reads(task.task_id)} == {fixture.span_ids[0]}
    rows = [row for row in fixture.calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == 3 and all(row["send_count"] == 1 and row["cost_microusd"] == 140 for row in rows)
    with fixture.repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM format_repairs WHERE task_id=?", (task.task_id,)).fetchone()
        assert not db.execute("SELECT 1 FROM metadata WHERE key=?", (maintenance.PREFIX + "task:" + task.task_id,)).fetchone()
        modules = science_submission.extraction_modules(fixture.repo, db, task.target_id)
        extracted = next(module for module in modules if module["status"] == "extracted")
        assert all(extracted[kind + "_ids"] for kind in KEYS)
        assert not db.execute("SELECT 1 FROM science_reviews WHERE run_id=?", (fixture.repo.run_id,)).fetchone()


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_worker_result"])
def test_mapping_feedback_checkpoint_reuses_saved_response_and_original_task(tmp_path, monkeypatch, boundary):
    fixture = MappingFixture(tmp_path, monkeypatch)
    task, interrupted = fixture.task, []

    def fault(point, identity):
        if boundary == "after_response_saved" and point == boundary and not interrupted and identity == task.task_id + "/worker/1":
            interrupted.append(identity)
            raise RuntimeError("mapping feedback fixture interruption")

    async def hook(point, identity):
        if boundary == "after_worker_result" and point == boundary and not interrupted:
            interrupted.append(identity)
            raise RuntimeError("mapping feedback fixture interruption")

    fixture.calls.fault = fault
    with pytest.raises(RuntimeError, match="mapping feedback fixture interruption"):
        fixture.execute(hook)
    original = deepcopy(fixture.calls.ledger.row(task.task_id + "/worker/1"))
    sends, tasks = len(fixture.sent), fixture.repo.tasks()
    fixture.reopen()
    fixture.execute()
    assert fixture.repo.receipt(task.task_id).status == "recorded" and fixture.repo.tasks() == tasks
    row = fixture.calls.ledger.row(task.task_id + "/worker/1")
    assert row["send_count"] == original["send_count"] == 1 and row["request"] == original["request"]
    assert row["raw_response"] == original["raw_response"]
    if boundary == "after_worker_result":
        assert len(fixture.sent) == sends
    state, sends = fixture.facts(), len(fixture.sent)
    fixture.reopen()
    fixture.execute()
    assert fixture.facts() == state and len(fixture.sent) == sends


@pytest.mark.parametrize("defect", ["foreign_span", "unknown_endpoint", "unknown_mapping_key", "foreign_document"])
def test_missing_mapping_does_not_soften_other_scope_or_endpoint_errors(tmp_path, monkeypatch, defect):
    fixture = MappingFixture(tmp_path, monkeypatch, defect=defect)
    with pytest.raises(FrameworkError) as caught:
        fixture.execute()
    assert caught.value.code in {"scope_violation", "unbound_source", "unbound_artifact"}
    assert fixture.repo.receipt(fixture.task.task_id) is None and fixture.worker_step == 2
    assert not fixture.feedback_messages


def test_missing_mapping_diagnostics_preserve_unread_obligations(tmp_path, monkeypatch):
    fixture = MappingFixture(tmp_path, monkeypatch, missing="atom")
    value = fixture.draft(1)
    value["extraction_coverage"][0]["atom_keys"] = []
    draft = ScienceDraft.model_validate(value)
    with fixture.repo.workspace.connection() as db:
        diagnostics = science_submission.extraction_mapping_diagnostics(fixture.repo, db, fixture.task,
            fixture.repo._package(db, fixture.task), draft, fixture.repo._science_reads(db, fixture.task.task_id))
    assert any(item["code"] == "missing_module_mapping" and item["object_kind"] == "atom" and item["object_id"] == "a"
        for item in diagnostics)
    assert any(item["code"] == "unread_source" and fixture.span_ids[0] in item["required_span_ids"] for item in diagnostics)
    assert not fixture.repo.science_reads(fixture.task.task_id)


@pytest.mark.parametrize("recovered", [False, True])
def test_module_mapping_guard_changes_source_only_and_keeps_failed_history(tmp_path, monkeypatch, recovered):
    fixture = failed_mapping(tmp_path, monkeypatch, recovered=recovered)
    repo, task = fixture.repo, fixture.task
    spec = frozen_specification(repo, fixture.calls, tmp_path, changed="framework/runtime/science.py")
    spec.update(unsent_operations=[], module_mapping_guards=[task.task_id])
    before, calls, sends = protected_state(repo), deepcopy(fixture.calls.rows()), len(fixture.sent)
    plan = maintenance.preview(repo, spec)
    assert protected_state(repo) == before
    assert not plan["grants"] and not plan["replay"] and not plan.get("unknown_recovery")
    assert plan["module_mapping_guards"][0]["task_id"] == task.task_id
    receipt = maintenance.apply(repo, plan)
    assert maintenance.apply(repo, plan) == receipt and protected_state(repo) == before
    assert fixture.calls.rows() == calls and len(fixture.sent) == sends
    assert task.task_id not in repo.observe().pending_task_ids and repo.receipt(task.task_id) is None
    with repo.workspace.connection() as db:
        assert not maintenance.recovered_task(db, task.task_id)
        state = maintenance.failure_state(db, repo.run_id, task.task_id)
        assert state["current_failure"] == {"code": "unbound_artifact", "message": FAILURE}
        assert state["original_failure"]["code"] == ("outcome_unknown" if recovered else "unbound_artifact")
    repo.verify_source_version()


def test_module_guard_preserves_pending_successor_checkpoint_and_never_replays_failed_task(tmp_path, monkeypatch):
    fixture = failed_mapping(tmp_path, monkeypatch)
    repo, failed_task = fixture.repo, fixture.task
    repo.pause(False)
    fixture.task = fixture.dispatch()
    successor = fixture.task
    fixture.worker_step = 0

    async def pause_after_worker(point, identity):
        if point == "after_worker_result":
            raise RuntimeError("successor worker result saved before maintenance")

    with pytest.raises(RuntimeError, match="successor worker result"):
        fixture.execute(pause_after_worker)
    repo.pause(True)
    before, rows, sends = protected_state(repo), deepcopy(fixture.calls.rows()), len(fixture.sent)
    plan = maintenance.preview(repo, guard_spec(repo, failed_task.task_id))
    maintenance.apply(repo, plan)
    assert protected_state(repo) == before
    assert successor.task_id in repo.observe().pending_task_ids and failed_task.task_id not in repo.observe().pending_task_ids
    repo.pause(False)
    fixture.reopen()
    fixture.execute()
    assert fixture.repo.receipt(successor.task_id).status == "recorded"
    assert fixture.repo.receipt(failed_task.task_id) is None and len(fixture.sent) == sends
    assert [{key: value for key, value in row.items() if key != "consumed_by"} for row in fixture.calls.rows()] == [
        {key: value for key, value in row.items() if key != "consumed_by"} for row in rows]


@pytest.mark.parametrize("defect", ["wrong_failure", "unknown", "unsettled", "wrong_task", "duplicate", "missing_wire",
    "tampered_wire", "missing_raw", "summary", "tampered_normalized_response"])
def test_module_guard_rejects_unproved_or_ineligible_original_draft(tmp_path, monkeypatch, defect):
    fixture = failed_mapping(tmp_path, monkeypatch)
    repo, task = fixture.repo, fixture.task
    spec = guard_spec(repo, task.task_id)
    row = last_worker(fixture)
    with repo.workspace.transaction() as db:
        if defect == "wrong_failure":
            db.execute("UPDATE failures SET message='A different unbound artifact' WHERE task_id=?", (task.task_id,))
        elif defect in {"unknown", "unsettled"}:
            db.execute("UPDATE operations SET phase=? WHERE operation_id=?",
                ("outcome_unknown" if defect == "unknown" else "received_unsettled", row["operation_id"]))
        elif defect == "missing_raw":
            db.execute("DELETE FROM operation_raw_responses WHERE operation_id=?", (row["operation_id"],))
        elif defect == "summary":
            db.execute("UPDATE operations SET kind='summary' WHERE operation_id=?", (row["operation_id"],))
        elif defect == "tampered_normalized_response":
            response = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
            response["data"]["tool_calls"][0]["args"]["text"] += " This replacement text was never returned by the provider."
            db.execute("UPDATE operations SET response_ref=? WHERE operation_id=?", (dump(repo.blobs.put(response)), row["operation_id"]))
        elif defect in {"missing_wire", "tampered_wire"}:
            request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
            if defect == "missing_wire":
                del request["prepared_call"]
            else:
                request["prepared_call"]["body"]["messages"][-1]["content"] = "Unsent replacement draft"
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(repo.blobs.put(request)), row["operation_id"]))
    if defect == "wrong_task":
        spec["module_mapping_guards"] = [repo.root_task().task_id]
    elif defect == "duplicate":
        spec["module_mapping_guards"].append(task.task_id)
    before, sends = protected_state(repo), len(fixture.sent)
    with pytest.raises(FrameworkError):
        maintenance.preview(repo, spec)
    assert protected_state(repo) == before and len(fixture.sent) == sends


@pytest.mark.parametrize("defect,code", [
    ("duplicate_module", "unbound_source"), ("duplicate_span", "unread_source"),
    ("blank_reason", "invalid_model_output"), ("uncertain_module", "uncertain_source"),
    ("omitted_required_module", "invalid_model_output"),
])
def test_module_guard_checks_complete_raw_draft_beyond_its_failure_label(tmp_path, monkeypatch, defect, code):
    import test_native_policy_schema as setup_module
    parser = setup_module.Parser

    class UncertainParser(parser):
        def parse(self, raw):
            result = super().parse(raw)
            return result.model_copy(update={"spans": tuple(span.model_copy(update={"uncertain": True}) for span in result.spans)})

    with monkeypatch.context() as setup_patch:
        if defect == "uncertain_module":
            setup_patch.setattr(setup_module, "Parser", UncertainParser)
        fixture = MappingFixture(tmp_path, monkeypatch, defect=defect)
    original = science_submission.extraction_mapping_diagnostics
    with monkeypatch.context() as old_execution:
        old_execution.setattr(science_submission, "extraction_mapping_diagnostics", lambda *args, **kwargs: [
            item for item in original(*args, **kwargs) if item["code"] != "missing_module_mapping"])
        with pytest.raises(FrameworkError) as actual_failure:
            fixture.execute()
    assert actual_failure.value.code == code and fixture.repo.receipt(fixture.task.task_id) is None
    row = last_worker(fixture)
    operation = fixture.calls.ledger.row(row["operation_id"])
    assert operation["phase"] == "received" and operation["send_count"] == 1 and operation["raw_response"]
    # The request, original raw and normalized draft agree. An incorrect old
    # diagnostic cannot hide another structural/source defect from maintenance.
    fixture.repo.report_failure(fixture.task.task_id, "unbound_artifact", FAILURE)
    fixture.repo.pause(True)
    before, sends = protected_state(fixture.repo), len(fixture.sent)
    with pytest.raises(FrameworkError) as refused:
        maintenance.preview(fixture.repo, guard_spec(fixture.repo, fixture.task.task_id))
    assert refused.value.code == code
    assert protected_state(fixture.repo) == before and len(fixture.sent) == sends
