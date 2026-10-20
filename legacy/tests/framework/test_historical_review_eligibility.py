"""Historical engineering failures are not scientific verdicts for current work."""
import base64
import hashlib
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, message_to_dict, messages_to_dict

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.workspace import Quote, ScopedBlob
from edara.framework.profiles.proposal import profile
from edara.framework.providers.live import prepare_call
from edara.framework.runtime.science import validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import dump
from test_evidence_acquisition import enable
from test_live_provider import profile as model_profile
from test_proposal_storage import proposal_run
from test_science_storage import authorize, add_document, extract, finish, parsed, review, saved
from test_single_action_agent import worker
from test_source_review_rework import choose, failed_review


def source_objects(repo, *, source=None):
    acquire = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquire, parse=source or parsed())
    finish(repo, acquire)
    extract(repo)
    return document


def historical_failure(tmp_path, *, code="context_capacity", phase="received", report_failure=True):
    repo = proposal_run(tmp_path)
    document = source_objects(repo)
    task, draft = review(repo)
    ledger = ResourceLedger(repo)
    if phase == "received":
        operation = saved(repo, task, "original-uncommitted", draft)
    else:
        operation = task.task_id + "/original-uncommitted"
        ledger.prepare(operation, task, {"task": task.model_dump(mode="json"), "purpose": "review"}, Quote(cost_bound_microusd=200))
        if phase != "prepared":
            assert ledger.claim(operation).status == "granted"
            if phase == "outcome_unknown":
                ledger.unknown(operation, "No response was captured")
            elif phase == "not_sent":
                ledger.not_sent(operation, "Confirmed not sent by the offline fixture")
            else:
                assert phase == "dispatching"
    if report_failure:
        repo.report_failure(task.task_id, code, "The review was not submitted; no scientific verdict exists.")
    else:
        # Explicitly cancelling the task does not cancel a possibly sent call.
        choose(repo, "cancel", child=task)
    choose(repo, "stop")
    return repo, task, document, operation


def next_run(old, *, source=None):
    repo = create_proposal_run(old.workspace, "proposal_supported", "proposal",
        settings=profile("proposal_supported"), predecessor_run_id=old.run_id)
    document = source_objects(repo, source=source)
    enable(repo)
    return repo, document


def old_facts(repo):
    with repo.workspace.connection() as db:
        result = {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
            for table in ("runs", "tasks", "packages", "failures", "operations", "science_reads", "science_artifacts", "science_reviews", "consumption")}
        result["attempts"] = [tuple(row) for row in db.execute("SELECT a.* FROM attempts a JOIN operations o USING(operation_id) WHERE o.run_id=? ORDER BY o.rowid,a.number", (repo.run_id,))]
        result["raw"] = [tuple(row) for row in db.execute("SELECT x.* FROM operation_raw_responses x JOIN operations o USING(operation_id) WHERE o.run_id=? ORDER BY o.rowid", (repo.run_id,))]
        result["source_work"] = [tuple(row) for row in db.execute("SELECT key,value FROM metadata WHERE key LIKE 'proposal-source-work:%' ORDER BY key")]
        result["scopes"] = [tuple(row) for row in db.execute("SELECT * FROM scopes WHERE scope_id LIKE ? OR scope_id=? ORDER BY scope_id", (repo.run_id + "%", "campaign:proposal"))]
    result["blobs"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                       for path in (repo.root / "blobs").iterdir() if path.is_file()}
    return result


@pytest.mark.parametrize("code,phase", [
    ("context_capacity", "prepared"), ("model_output_truncated", "received"),
    ("scientific_change_in_format_repair", "received"), ("review_scope", "received"),
    ("single_action_protocol_error", "received"), ("future_unrecognized_transport_error", "not_sent"),
])
def test_historical_engineering_failure_does_not_lock_current_first_review(tmp_path, code, phase):
    old, failed, old_document, _ = historical_failure(tmp_path, code=code, phase=phase)
    before = old_facts(old)
    campaign_before = ResourceLedger(old).summary()["spent_microusd"]
    repo, document = next_run(old)
    assert old_document.raw.sha256 == document.raw.sha256
    view = repo.observe().research[0]
    assert len(view["review_pending"]) == 3 and not view["unavailable_review_object_ids"]
    assert any(action.get("work_kind") == "review" for action in repo.legal_actions(repo.observe()))
    assert not repo.inspect("review")
    reviewer = authorize(repo, "review")
    assert repo.package(reviewer).submission_feedback is None
    # Real create_agent, reads, recorded fake model calls and formal submit.
    calls = AsyncCalls(repo)
    result = worker(repo, reviewer, calls)
    receipt = repo.submit(reviewer, result)
    assert receipt.status == "recorded"
    assert len(repo.inspect("review")) == 3
    assert {item["artifact_id"]: item["verdict"] for item in repo.inspect("review")} == {
        item.artifact_id: item.verdict for item in result.draft.reviews}
    assert not repo.observe().research[0]["review_pending"]
    assert old_facts(old) == before
    assert failed.task_id in old.observe().blocked_task_ids
    assert not old.inspect("review")
    with repo.workspace.connection() as db:
        current_spent = db.execute("SELECT SUM(cost) FROM operations WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    assert calls.ledger.summary()["spent_microusd"] == campaign_before + current_spent
    rows = calls.rows()
    assert repo.submit(reviewer, worker(repo, reviewer, calls)) == receipt
    assert calls.rows() == rows and old_facts(old) == before


def test_old_whole_batch_failure_does_not_reject_its_reliable_sibling(tmp_path):
    old = proposal_run(tmp_path)
    source_objects(old)
    original, draft = review(old)
    payload = draft.model_dump(mode="json")
    del payload["reviews"][0]["verdict"]
    response = AIMessage(content="", tool_calls=[{"id": "invalid-one-of-three", "name": "ScienceDraft", "args": payload}])
    ledger = ResourceLedger(old)
    operation = original.task_id + "/incomplete-batch"
    ledger.prepare(operation, original, {"fixture": "one missing verdict rejects the complete output schema"})
    assert ledger.claim(operation).status == "granted"
    ledger.receive(operation, message_to_dict(response), 20)
    with pytest.raises(FrameworkError) as invalid:
        validate_batch(response, original, old)
    assert invalid.value.code == "invalid_model_output"
    old.report_failure(original.task_id, invalid.value.code, str(invalid.value))
    choose(old, "stop")
    before = old_facts(old)
    repo, _ = next_run(old)
    view = repo.observe().research[0]
    assert len(view["review_pending"]) == 3
    assert not view["unavailable_review_object_ids"]
    reviewer, draft = review(repo)
    assert finish(repo, reviewer, draft)[0].status == "recorded"
    assert len(repo.inspect("review")) == 3 and old_facts(old) == before
    assert any(action.get("work_kind") == "synthesize" for action in repo.legal_actions(repo.observe()))
    assert original.task_id in old.observe().blocked_task_ids


def test_current_run_failure_keeps_exact_feedback_and_formal_negative_review(tmp_path):
    repo, original, _, _ = failed_review(tmp_path, proposal=True)
    enable(repo)
    view = repo.observe().research[0]
    assert view["unavailable_review_object_ids"] and not view["review_pending"]
    offered = view["source_review_feedback"][0]
    assert offered["status"] == "available"
    child = choose(repo, "review")
    feedback = repo.package(child).submission_feedback
    assert feedback.original_task_id == original.task_id
    result = worker(repo, child, AsyncCalls(repo))
    assert repo.submit(child, result).status == "recorded"
    assert {item["verdict"] for item in repo.inspect("review")} <= {"insufficient", "rejected"}
    assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    assert original.task_id in repo.observe().blocked_task_ids
    assert not repo.observe().research[0]["review_pending"]
    assert not repo.observe().research[0]["accepted_relations"]
    assert not any(action.get("work_kind") == "synthesize" for action in repo.legal_actions(repo.observe()))
    assert all(gap["status"] == "open" for gap in repo.inspect("gap"))


@pytest.mark.parametrize("phase,report_failure", [("dispatching", True), ("outcome_unknown", True), ("outcome_unknown", False)])
def test_unconfirmed_historical_review_cannot_be_bypassed_by_new_object_ids(tmp_path, phase, report_failure):
    old, _, _, operation = historical_failure(tmp_path, phase=phase, report_failure=report_failure)
    before = old_facts(old)
    original = ResourceLedger(old).row(operation)
    repo, _ = next_run(old)
    view = repo.observe().research[0]
    assert not view["review_pending"] and len(view["unavailable_review_object_ids"]) == 3
    assert not any(action.get("work_kind") == "review" for action in repo.legal_actions(repo.observe()))
    assert ResourceLedger(old).row(operation) == original
    assert original["send_count"] == 1 and original["reserved_microusd"] == 200
    assert original["cost_microusd"] is None
    assert old_facts(old) == before


def known_raw_failure(tmp_path):
    old = proposal_run(tmp_path)
    source_objects(old)
    task, _ = review(old)
    profile = model_profile(account_id=task.account_id, rate_group=task.rate_group)
    messages = [HumanMessage(content="Inspect the exact authorized original sources.")]
    prepared = prepare_call(profile, messages, [])
    prepared = prepared.model_copy(update={"quote": prepared.quote.model_copy(update={"mode": "simulation"})})
    operation = task.task_id + "/raw-error"
    ledger = ResourceLedger(old)
    ledger.prepare(operation, task, {"task": task.model_dump(mode="json"), "messages": messages_to_dict(messages),
        "tools": [], "prepared_call": prepared.model_dump(mode="json")}, prepared.quote)
    assert ledger.claim(operation).status == "granted"
    raw = RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(b'{"error":"invalid output request"}').decode())
    ledger.capture_raw(operation, raw.model_dump(mode="json"))
    old.report_failure(task.task_id, "future_provider_error", "The exact response is saved; fee remains unknown.")
    choose(old, "stop")
    return old, task, operation


def test_bound_raw_response_allows_first_review_while_unknown_fee_hold_is_preserved(tmp_path):
    old, _, operation = known_raw_failure(tmp_path)
    before, row = old_facts(old), ResourceLedger(old).row(operation)
    assert row["phase"] == "received_unsettled" and row["reserved_microusd"] > 0
    repo, _ = next_run(old)
    assert len(repo.observe().research[0]["review_pending"]) == 3
    reviewer, draft = review(repo)
    assert finish(repo, reviewer, draft)[0].status == "recorded"
    assert ResourceLedger(old).row(operation) == row
    assert ResourceLedger(repo).summary()["held_microusd"] == row["reserved_microusd"]
    assert old_facts(old) == before


@pytest.mark.parametrize("tamper", ["fingerprint", "task", "wire"])
def test_fake_raw_capture_cannot_release_historical_review_scope(tmp_path, tamper):
    old, _, operation = known_raw_failure(tmp_path)
    with old.workspace.transaction() as db:
        row = db.execute("SELECT request_ref FROM operations WHERE operation_id=?", (operation,)).fetchone()
        request = old.blobs.get(ScopedBlob.model_validate_json(row[0]))
        if tamper == "fingerprint":
            ref = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation,)).fetchone()[0]
            raw = old.blobs.get(ScopedBlob.model_validate_json(ref))
            raw["request_fingerprint"] = "wrong-request"
            db.execute("UPDATE operation_raw_responses SET reference=? WHERE operation_id=?", (dump(old.blobs.put(raw)), operation))
        else:
            if tamper == "task":
                request["task"]["goal"] = "A different authorization"
            else:
                request["prepared_call"]["wire_base64"] = base64.b64encode(b'{}').decode()
            db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(old.blobs.put(request)), operation))
    # The history is checked when the new run's enabled scientific view is
    # projected, rather than when its source-import fixture is prepared.
    with pytest.raises(FrameworkError) as failure:
        next_run(old)[0].observe()
    assert failure.value.code == "identity_conflict"


def test_live_known_response_uses_original_frozen_wire_validation(tmp_path, monkeypatch):
    from edara.framework.providers import live
    from edara.framework.storage.evidence_work import _unconfirmed_review
    from live_candidate_fixture import LiveCandidateFixture
    from test_live_execution import invoke

    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    for kind in ("acquire", "extract"):
        fixture.execute(fixture.dispatch(kind))
    task = fixture.dispatch("review")
    operation = task.task_id + "/provider-schema-failure"

    async def raw_error(prepared, profile):
        fixture.clock.advance()
        return RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(b'{"error":"provider rejected the request schema"}').decode())

    monkeypatch.setattr(live, "send_raw", raw_error)
    with pytest.raises(FrameworkError) as failed:
        invoke(fixture.calls, operation, task=task, role="reviewer")
    assert failed.value.code == "provider_http_error"
    before = fixture.calls.ledger.row(operation)
    with fixture.repo.workspace.connection() as db:
        assert not _unconfirmed_review(fixture.repo, db, fixture.repo.run_id, task.task_id)
    assert fixture.calls.ledger.row(operation) == before
    assert before["phase"] == "received_unsettled" and before["reserved_microusd"] > 0
    with fixture.repo.workspace.transaction() as db:
        row = db.execute("SELECT request_ref FROM operations WHERE operation_id=?", (operation,)).fetchone()
        request = fixture.repo.blobs.get(ScopedBlob.model_validate_json(row[0]))
        # The raw fingerprint and prepared wire still agree with each other;
        # the common verifier must additionally catch changed logical input.
        request["messages"][0]["data"]["content"] = "Unbound changed logical request"
        db.execute("UPDATE operations SET request_ref=? WHERE operation_id=?", (dump(fixture.repo.blobs.put(request)), operation))
    with fixture.repo.workspace.connection() as db, pytest.raises(FrameworkError):
        _unconfirmed_review(fixture.repo, db, fixture.repo.run_id, task.task_id)
