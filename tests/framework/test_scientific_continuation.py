"""Native scientific continuation preserves provenance without new execution."""
import base64
from copy import deepcopy
import hashlib
import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.providers import live
from edara.framework.providers.science_fake import ScienceFakeModel
from edara.framework.runtime.ownership import own_run
from edara.framework.storage import live_repository
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.continuation_compatibility import (
    current_runtime_identity, current_source_manifest, plan_continuation)
from edara.framework.storage.scientific_continuation import (
    _manifest, apply_continuation, inherited_source_review, original_actor, verify_continuation)
from edara.framework.storage.workspace import Workspace, dump
from live_candidate_fixture import LiveCandidateFixture
from test_live_execution import invoke
from test_live_profile import PARSER
import test_live_execution


def pause_after_http_error(fixture, monkeypatch):
    """A real captured fake HTTP error supplies the original handoff proof."""
    async def send(prepared, profile):
        fixture.sent.append(prepared)
        fixture.clock.advance()
        return RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(b'{"error":"offline request-schema failure"}').decode())
    monkeypatch.setattr(live, "send_raw", send)
    operation = fixture.repo.root_task().task_id + "/engineering-stop"
    with pytest.raises(FrameworkError) as failure:
        invoke(fixture.calls, operation)
    assert failure.value.code == "provider_http_error"
    fixture.repo.report_failure(fixture.repo.root_task().task_id, failure.value.code, str(failure.value))
    with own_run(fixture.repo.root):
        pass
    fixture.repo.pause(True)
    monkeypatch.setattr(live, "send_raw", fixture.send)
    return operation


def stage(tmp_path, monkeypatch, *, batch=1, negative=False, reassess=False):
    preview = test_live_execution.preview
    def configured(*args, **kwargs):
        result = preview(*args, **kwargs)
        result["config"]["review_batch_objects"] = batch
        return result
    monkeypatch.setattr(test_live_execution, "preview", configured)
    negative_reply = [negative]
    if negative:
        original = ScienceFakeModel._science_worker
        def review(messages):
            name, payload = original(messages)
            if name == "ScienceDraft" and payload.get("kind") == "review" and negative_reply[0]:
                payload = deepcopy(payload)
                for judgment in payload["reviews"]:
                    judgment.update(verdict="insufficient", reason="The original comparison does not settle this bounded claim.")
            return name, payload
        monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(review))
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    for kind in ("acquire", "extract", "review"):
        fixture.execute(fixture.dispatch(kind))
    if reassess:
        # A historical workspace may contain successive independent verdicts.
        # Seed the second frozen grant explicitly; actual reads, model response
        # and scientific submission still use the production worker and Gate.
        # This fixture does not change today's Policy dispatch permissions.
        original_task = next(task for task in fixture.repo.tasks() if task.work_kind == "review")
        identity = fixture.repo.run_id + ":historical-reassessment"
        task = original_task.model_copy(update={"task_id": identity, "package_id": identity + ":package"})
        package = fixture.repo.package(original_task).model_copy(update={"task_id": identity, "package_id": task.package_id})
        with fixture.repo.workspace.transaction() as db:
            db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (fixture.repo.run_id, identity, dump(task)))
            db.execute("INSERT INTO packages VALUES (?,?,?,?)", (fixture.repo.run_id, task.package_id, identity, dump(package)))
        negative_reply[0] = False
        fixture.execute(task)
    failed_operation = pause_after_http_error(fixture, monkeypatch)
    with fixture.repo.workspace.connection() as db:
        parser = json.loads(db.execute("SELECT data FROM documents WHERE run_id=?", (fixture.repo.run_id,)).fetchone()[0])["parser"]
    validation = live_repository.validate_live_configuration
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda config, settings: {
        **validation(config, settings), "parser_identity": parser})
    return fixture, inputs_for(fixture, parser), failed_operation


def inputs_for(fixture, parser):
    manifest, runtime = current_source_manifest(), current_runtime_identity()
    with fixture.repo.workspace.connection() as db:
        version = fixture.repo._info(db)["source_version"]
    return {"target_config": fixture.config.model_dump(mode="json"), "target_parser": parser, "target_sources": [],
        "source_identity": {"predecessor_source_version": version, "old_files": manifest,
            "new_files": deepcopy(manifest), "old_runtime": runtime, "new_runtime": deepcopy(runtime)}, "changes": []}


def planned(fixture, inputs):
    with fixture.repo.workspace.connection() as db:
        db.execute("BEGIN")
        return plan_continuation(fixture.repo, db, **inputs)


def successor(fixture, plan):
    return live_repository.create_live_run(fixture.repo.workspace, "shared-campaign", fixture.config, PARSER,
        predecessor_run_id=fixture.repo.run_id, handoff_paused_predecessor=True,
        expected_scientific_continuation=plan)


def facts(repo):
    tables = ("runs", "tasks", "packages", "documents", "sources", "science_artifacts", "science_reviews",
              "science_reads", "commits", "science_commits", "operations", "consumption", "failures", "science_gaps")
    with repo.workspace.connection() as db:
        result = {table: [tuple(row) for row in db.execute("SELECT * FROM " + table + " WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
                  for table in tables}
        result["source_work"] = [tuple(row) for row in db.execute("SELECT * FROM metadata WHERE key LIKE 'proposal-source-work:%' ORDER BY key")]
    result["blobs"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                       for path in (repo.root / "blobs").iterdir() if path.is_file()}
    return result


def switch(fixture, repo):
    fixture.repo = repo
    fixture.calls = AsyncCalls(repo)


def test_native_continuation_keeps_extraction_reviews_and_requires_new_reviewer_reads(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch)
    old = fixture.repo
    before, budget, sent = facts(old), fixture.calls.ledger.summary(), len(fixture.sent)
    plan = planned(fixture, inputs)
    original_objects = {row["artifact_id"]: row for row in old.inspect("artifact")}
    original_reviews = old.inspect("review")
    child = successor(fixture, plan)
    assert len(fixture.sent) == sent
    assert facts(old) == before
    assert AsyncCalls(child).ledger.summary() == budget
    view = child.observe().research[0]
    assert not view["unextracted_document_ids"]
    assert view["review_pending"]
    assert not any(action.get("work_kind") == "extract" for action in child.legal_actions(child.observe()))
    assert child.inspect("review") == original_reviews
    for record in child.inspect("artifact"):
        assert record["data"] == original_objects[record["artifact_id"]]["data"]
        assert record["dependencies"] == original_objects[record["artifact_id"]]["dependencies"]
        assert record["continuation_provenance"]["source_run_id"] == old.run_id
    assert [row["artifact_id"] for row in child.inspect("artifact")] == list(original_objects)
    with child.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM science_reads WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM operations WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM consumption WHERE run_id=?", (child.run_id,)).fetchone()[0] == 0
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (old.run_id,)).fetchone()[0] == "historical"
        manifest = _manifest(child, db)
        actors = [child._task(db, identity) for identity in manifest["actors"]]
        assert all(db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (child.run_id, actor.task_id)).fetchone()[0]
                   and not actor.allowed_capabilities for actor in actors)
        for actor in actors:
            origin = original_actor(child, db, actor.task_id)
            assert origin is not None and origin[0].run_id == old.run_id
    # Neither the old execution branch nor a local provenance actor can send.
    with pytest.raises(FrameworkError):
        invoke(fixture.calls, "forbidden-old-branch")
    assert len(fixture.sent) == sent
    switch(fixture, child)
    with pytest.raises(FrameworkError):
        invoke(fixture.calls, "forbidden-inherited-actor", task=actors[0], role=actors[0].role)
    assert len(fixture.sent) == sent
    reviewer = fixture.dispatch("review")
    assert not child.science_reads(reviewer.task_id)
    fixture.execute(reviewer)
    assert child.receipt(reviewer.task_id).status == "recorded"
    assert child.science_reads(reviewer.task_id)
    delivered = [context for context in fixture.contexts if context.get("package", {}).get("task_id") == reviewer.task_id]
    assert delivered and any(context.get("source_author_reports") for context in delivered)
    assert all(report["source_run_id"] == old.run_id for context in delivered
               for report in context.get("source_author_reports", ()))
    assert all(review in child.inspect("review") for review in original_reviews)
    assert facts(old) == before
    with child.workspace.transaction() as db:
        changes = db.total_changes
        assert apply_continuation(child, db, plan) == manifest
        assert verify_continuation(child, db, plan["plan_sha256"]) == manifest
        assert db.total_changes == changes
    rows, sent = fixture.calls.rows(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(reviewer)
    assert fixture.calls.rows() == rows and len(fixture.sent) == sent
    assert facts(old) == before


def test_invalidated_statement_keeps_original_atom_and_reopens_only_affected_work(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, batch=4)
    path = "edara/framework/domain/science.py"
    inputs["source_identity"]["old_files"][path] = "0" * 64
    inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
        "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["statement"],
        "reason": "The offline fixture invalidates statement interpretation only."}]
    plan = planned(fixture, inputs)
    old = fixture.repo
    child = successor(fixture, plan)
    with child.workspace.connection() as db:
        records = child._target_artifacts(db, "method")
        assert all(child._artifact_current(db, row) for row in records if row["kind"] == "atom")
        assert all(not child._artifact_current(db, row) for row in records if row["kind"] in {"statement", "relation"})
        assert all(child._artifact_usable(db, row) for row in records if row["kind"] == "atom")
    assert len(child.inspect("document")) == len(old.inspect("document"))
    assert {item["artifact_id"] for item in child.inspect("artifact")} == {item["artifact_id"] for item in old.inspect("artifact")}
    assert any(action.get("work_kind") == "extract" for action in child.legal_actions(child.observe()))
    assert {row["artifact_id"] for row in child.inspect("review")} == {
        row["artifact_id"] for row in records if row["kind"] == "atom"}
    assert all(item["status"] == "retained" for item in plan["documents"])


def test_invalidated_review_preserves_negative_objection_without_reextracting(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, negative=True)
    path = "edara/framework/storage/review_diagnostics.py"
    inputs["source_identity"]["old_files"][path] = "0" * 64
    inputs["changes"] = [{"path": path, "before_sha256": "0" * 64,
        "after_sha256": inputs["source_identity"]["new_files"][path], "affects": ["source_review"],
        "reason": "The offline fixture requires new independent source-review admission."}]
    plan = planned(fixture, inputs)
    old = fixture.repo
    negative = old.inspect("review")[0]
    child = successor(fixture, plan)
    assert child.inspect("gap") == old.inspect("gap")
    assert not child.inspect("review")
    assert not child.observe().research[0]["unextracted_document_ids"]
    assert not any(action.get("work_kind") == "extract" for action in child.legal_actions(child.observe()))
    with child.workspace.connection() as db:
        original = inherited_source_review(child, db, negative["review_id"])
    assert {key: original[key] for key in negative} == negative
    assert original["verdict"] == "insufficient" and not original["continuation_provenance"]["eligible"]
    switch(fixture, child)
    acquisition = fixture.dispatch("acquire")
    package = child.package(acquisition)
    assert any(row.get("review_id") == negative["review_id"] and row["verdict"] == "insufficient"
               for row in package.acquisition_intent["original_reviews"])
    # A second engineering continuation must retain the expired judgment as
    # an objection, without reviving it as a current verdict or copying reads.
    pause_after_http_error(fixture, monkeypatch)
    next_inputs = inputs_for(fixture, inputs["target_parser"])
    next_plan = planned(fixture, next_inputs)
    assert any(item["original_id"] == negative["review_id"] and item["status"] == "invalidated"
               for item in next_plan["reviews"])
    grandchild = successor(fixture, next_plan)
    assert grandchild.inspect("gap") == old.inspect("gap")
    assert not grandchild.inspect("review")
    with grandchild.workspace.connection() as db:
        assert inherited_source_review(grandchild, db, negative["review_id"])["verdict"] == "insufficient"
        assert db.execute("SELECT COUNT(*) FROM science_reads WHERE run_id=?", (grandchild.run_id,)).fetchone()[0] == 0


def test_projection_failure_rolls_back_binding_and_retries_without_duplicate_facts(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch)
    plan = planned(fixture, inputs)
    old, before = fixture.repo, facts(fixture.repo)
    with old.workspace.transaction() as db:
        count = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        db.execute("CREATE TRIGGER fail_continuation_review BEFORE INSERT ON science_reviews "
            "WHEN NEW.run_id <> '" + old.run_id + "' BEGIN SELECT RAISE(ABORT, 'continuation cut'); END")
    with pytest.raises(sqlite3.IntegrityError, match="continuation cut"):
        successor(fixture, plan)
    with old.workspace.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == count
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (old.run_id,)).fetchone()[0] == "current"
        assert db.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'scientific-continuation:%'").fetchone()[0] == 0
        db.execute("DROP TRIGGER fail_continuation_review")
    assert facts(old) == before
    child = successor(fixture, plan)
    with child.workspace.transaction() as db:
        manifest = _manifest(child, db)
        changes = db.total_changes
        assert apply_continuation(child, db, plan) == manifest
        assert db.total_changes == changes
    assert facts(old) == before


def test_second_continuation_traces_actual_actors_across_projection_and_new_reviews(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch)
    first = fixture.repo
    second = successor(fixture, planned(fixture, inputs))
    switch(fixture, second)
    while second.observe().research[0]["review_pending"]:
        fixture.execute(fixture.dispatch("review"))
    pause_after_http_error(fixture, monkeypatch)
    inputs = inputs_for(fixture, inputs["target_parser"])
    second_plan = planned(fixture, inputs)
    third = successor(fixture, second_plan)
    assert third.inspect("review") == second.inspect("review")
    assert not third.observe().research[0]["review_pending"]
    assert not third.observe().research[0]["unextracted_document_ids"]
    with third.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM science_reads WHERE run_id=?", (third.run_id,)).fetchone()[0] == 0
        manifest = _manifest(third, db)
        roots = {original_actor(third, db, identity)[0].run_id for identity in manifest["actors"]}
    assert roots == {first.run_id, second.run_id}
    assert any(action.get("work_kind") == "synthesize" for action in third.legal_actions(third.observe()))


def test_scientific_order_preserves_latest_verdict_and_earlier_negative_gap(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, negative=True, reassess=True)
    source = fixture.repo
    original = source.inspect("review")
    assert [row["verdict"] for row in original] == ["insufficient", "accepted"]
    assert original[0]["artifact_id"] == original[1]["artifact_id"]
    old_gaps = source.inspect("gap")
    plan = planned(fixture, inputs)
    assert [key["review_id"] for key in plan["row_order"]["science_reviews"]] == [row["review_id"] for row in original]
    child = successor(fixture, plan)
    assert child.inspect("review") == original
    assert child.inspect("gap") == old_gaps
    with child.workspace.connection() as db:
        assert child._artifact(db, original[0]["artifact_id"])["review_status"] == "accepted"
        assert inherited_source_review(child, db, original[0]["review_id"])["verdict"] == "insufficient"


def test_reordered_original_rows_invalidate_the_sealed_plan_without_changing_payloads(tmp_path, monkeypatch):
    fixture, inputs, _ = stage(tmp_path, monkeypatch, negative=True, reassess=True)
    source = fixture.repo
    plan = planned(fixture, inputs)
    with source.workspace.transaction() as db:
        count = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        row = dict(db.execute("SELECT * FROM science_reviews WHERE run_id=? ORDER BY rowid LIMIT 1", (source.run_id,)).fetchone())
        db.execute("DELETE FROM science_reviews WHERE run_id=? AND review_id=?", (source.run_id, row["review_id"]))
        db.execute("INSERT INTO science_reviews(run_id,review_id,artifact_id,task_id,data) VALUES (?,?,?,?,?)",
            tuple(row[key] for key in ("run_id", "review_id", "artifact_id", "task_id", "data")))
    with pytest.raises(FrameworkError) as rejected:
        successor(fixture, plan)
    assert rejected.value.code == "continuation_snapshot_changed"
    with source.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == count
        assert db.execute("SELECT binding_kind FROM research_run_bindings WHERE run_id=?", (source.run_id,)).fetchone()[0] == "current"


@pytest.mark.parametrize("kind", ["artifact", "review"])
def test_continuation_reentry_rejects_changed_inherited_scientific_rows(tmp_path, monkeypatch, kind):
    fixture, inputs, _ = stage(tmp_path, monkeypatch)
    plan = planned(fixture, inputs)
    child = successor(fixture, plan)
    sent = len(fixture.sent)
    with child.workspace.transaction() as db:
        table, key = ("science_artifacts", "artifact_id") if kind == "artifact" else ("science_reviews", "review_id")
        row = dict(db.execute("SELECT * FROM " + table + " WHERE run_id=? ORDER BY rowid LIMIT 1", (child.run_id,)).fetchone())
        value = json.loads(row["data"])
        if kind == "artifact":
            value["data"]["mechanism"] = "Unsaved replacement scientific claim"
        else:
            value["reason"] = "Unsaved replacement scientific review reasoning"
        db.execute("UPDATE " + table + " SET data=? WHERE run_id=? AND " + key + "=?", (dump(value), child.run_id, row[key]))
    for verify in (lambda db: verify_continuation(child, db, plan["plan_sha256"]),
                   lambda db: apply_continuation(child, db, plan)):
        with child.workspace.transaction() as db, pytest.raises(FrameworkError) as rejected:
            verify(db)
        assert rejected.value.code == "continuation_snapshot_changed"
    assert len(fixture.sent) == sent
