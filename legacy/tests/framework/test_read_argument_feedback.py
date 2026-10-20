"""Rejected local-read arguments use native feedback and keep exact accounting."""
import base64
import json

import pytest
from langchain_core.messages import AIMessage, message_to_dict

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import PreparedModelCall, RawModelResponse
from edara.framework.providers import live
from edara.framework.providers.science_fake import visible
from edara.framework.runtime.proposal import validate_batch
from edara.framework.storage.readonly_tools import read_argument_feedback
from edara.framework.storage.review_corrections import original
from live_candidate_fixture import LiveCandidateFixture, wire_messages
from test_live_candidate_recovery import correction_bindings, consumption, operations
from test_readonly_batches import tool_limit, tool_rows
from test_science_storage import setup_science, authorize, add_document, finish
from test_source_review_rework import choose


def raw(prepared, profile, calls):
    body = {"model": profile.model, "choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None, "tool_calls": [{"id": call["id"], "type": "function",
            "function": {"name": call["name"], "arguments": json.dumps(call["args"])}} for call in calls]}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
    return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=base64.b64encode(json.dumps(body).encode()).decode())


def bad_calls(identity, prefix="rejected"):
    return [{"id": f"{prefix}-{index}", "name": "read_artifact", "args": {"artifact_id": identity}}
            for index in range(10)] + [{"id": prefix + "-10", "name": "read_artifact", "args": {}}]


@pytest.mark.parametrize("boundary", ["after_response_saved", "after_worker_result"])
def test_reviewer_read_batch_feedback_submits_and_recovers_without_resending(tmp_path, monkeypatch, boundary):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    task = fixture.prepare_candidate()
    candidate_id = task.input_artifact_ids[0]
    proposals = bad_calls(candidate_id)
    candidate = next(item for item in fixture.repo.inspect("candidate") if item["artifact_id"] == candidate_id)
    targets = (candidate_id, candidate["data"]["material_uses"][0]["atom_id"])
    fixed = [{"id": f"fixed-{i}", "name": "read_artifact", "args": {"artifact_id": candidate_id}}
             for i, candidate_id in enumerate(targets)]
    sender = live.send_raw
    worker_sends, summary_sends, before_reads, seen_feedback = [], [], [], []

    async def send(prepared, profile):
        if profile.profile_id == "summary":
            summary_sends.append(prepared)
            fixture.sent.append(prepared)
            fixture.clock.advance()
            body = {"model": profile.model, "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps({"kind":"working_summary", "notes":
                    "The original read batch had a missing artifact_id and executed no reads. Correct its arguments within the existing source scope."})}}],
                "usage": {"prompt_tokens":100,"completion_tokens":10,"total_tokens":110}}
            return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                body_base64=base64.b64encode(json.dumps(body).encode()).decode())
        messages = wire_messages(prepared.body["messages"])
        _, context, _ = visible(messages)
        if context.get("package", {}).get("task_id") == task.task_id:
            worker_sends.append(prepared)
            index = len(worker_sends)
            if index <= 2:
                fixture.sent.append(prepared)
                fixture.clock.advance()
            if index == 1:
                before_reads.append((fixture.repo.science_reads(task.task_id), fixture.repo.proposal_reads(task.task_id)))
                return raw(prepared, profile, proposals)
            if index == 2:
                replies = [m for m in prepared.body["messages"] if m.get("role") == "tool"
                           and m.get("tool_call_id") in {call["id"] for call in proposals}]
                assert len(replies) == 11
                for reply in replies:
                    feedback = json.loads(reply["content"])
                    assert feedback["error"] == "invalid_local_read_arguments"
                    assert feedback["diagnostics"][0]["path"] == ["tool_calls", 10, "args", "artifact_id"]
                    assert not feedback["batch_executed"] and not feedback["artifact_content_delivered"]
                seen_feedback.extend(replies)
                assert not tool_rows(fixture.repo, task)
                assert (fixture.repo.science_reads(task.task_id), fixture.repo.proposal_reads(task.task_id)) == before_reads[0]
                return raw(prepared, profile, fixed)
        return await sender(prepared, profile)

    monkeypatch.setattr(live, "send_raw", send)
    before_cost = fixture.calls.ledger.summary()["spent_microusd"]
    cut = []

    def fault(actual, identity):
        if boundary == "after_response_saved" and actual == boundary and identity == task.task_id + "/worker/0" and not cut:
            cut.append(identity)
            raise RuntimeError("read batch response saved")

    async def hook(actual, identity):
        if boundary == "after_worker_result" and actual == boundary and identity == task.task_id:
            cut.append(identity)
            raise RuntimeError("read batch result saved")

    fixture.calls.fault = fault
    with pytest.raises(RuntimeError, match="read batch"):
        fixture.execute(task, hook=hook)
    assert len(cut) == 1 and fixture.repo.receipt(task.task_id) is None
    sends_at_cut = len(worker_sends)
    fixture.reopen()
    fixture.execute(task)
    if boundary == "after_worker_result":
        assert len(worker_sends) == sends_at_cut
    assert len(seen_feedback) == 11
    receipt = fixture.repo.receipt(task.task_id)
    assert receipt.status == "recorded"
    rows = operations(fixture.repo, task.task_id)
    assert len(rows) == len(worker_sends) + len(summary_sends)
    assert all(row["send_count"] == 1 and row["cost"] == 140 and row["hold"] == 0 for row in rows)
    assert fixture.calls.ledger.summary()["spent_microusd"] == before_cost + len(rows) * 140
    assert {identity for identity, owner in consumption(fixture.repo) if owner == receipt.commit_id} == {r["operation_id"] for r in rows}
    first = fixture.calls.ledger.row(task.task_id + "/worker/0")
    assert first["response"]["data"]["tool_calls"] == [{**call, "type": "tool_call"} for call in proposals]
    assert not any(row[0].endswith(tuple(call["id"] for call in proposals)) for row in tool_rows(fixture.repo, task))
    assert {row[0] for row in tool_rows(fixture.repo, task)} >= {task.task_id + "/" + call["id"] for call in fixed}
    with fixture.repo.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM failures WHERE run_id=? AND task_id=?", (fixture.repo.run_id, task.task_id)).fetchone()
        assert not db.execute("SELECT 1 FROM format_repairs WHERE run_id=? AND task_id=?", (fixture.repo.run_id, task.task_id)).fetchone()
    saved = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent), consumption(fixture.repo)
    fixture.reopen()
    fixture.execute(task)
    assert fixture.replay_policy()["decision"]["task_ids"] == [task.task_id]
    assert (fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent), consumption(fixture.repo)) == saved


def historical_bad_read_batch(fixture, task, monkeypatch):
    """Record the old validator failure using actual raw capture and validation."""
    proposals = bad_calls(task.input_artifact_ids[0])

    async def send(prepared, profile):
        fixture.sent.append(prepared)
        fixture.clock.advance()
        return raw(prepared, profile, proposals)

    monkeypatch.setattr(live, "send_raw", send)
    def cut(actual, identity):
        if actual == "after_response_saved" and identity == task.task_id + "/worker/0":
            raise RuntimeError("historical raw captured")
    fixture.calls.fault = cut
    with pytest.raises(RuntimeError, match="historical raw"):
        fixture.execute(task)
    fixture.calls.fault = None
    identity = task.task_id + "/worker/0"
    saved = fixture.calls.ledger.row(identity)
    profile = fixture.repo.live_config().models["reviewer"]
    received = RawModelResponse.model_validate(saved["raw_response"])
    fixture.calls.ledger.settle_raw(identity, live.meter_response(received, profile))
    response = live.parse_response(received, prepared=PreparedModelCall.model_validate(saved["request"]["prepared_call"]),
                                   tools=saved["request"]["tools"], operation_id=identity)
    fixture.calls.ledger.capture(identity, message_to_dict(response))
    with pytest.raises(FrameworkError) as failure:
        validate_batch(response, task, fixture.repo)
    assert failure.value.code == "invalid_model_output" and not tool_rows(fixture.repo, task)
    fixture.repo.report_failure(task.task_id, failure.value.code, str(failure.value))
    monkeypatch.setattr(live, "send_raw", fixture.send)
    return identity, proposals


def test_saved_failed_read_batch_retains_one_original_review_opportunity(tmp_path, monkeypatch):
    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    task = fixture.prepare_candidate()
    identity, proposals = historical_bad_read_batch(fixture, task, monkeypatch)
    parent = fixture.calls.ledger.row(identity)
    with fixture.repo.workspace.connection() as db:
        feedback = original(fixture.repo, db, task.task_id)
    assert feedback["original_payload"]["tool_calls"] == [{**call, "type": "tool_call"} for call in proposals]
    assert feedback["original_operation_id"] == identity
    assert feedback["read_argument_feedback"]["batch_executed"] is False
    offered = next(item for item in fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
                   if item["original_task_id"] == task.task_id)
    assert offered["status"] == "available"
    child = fixture.dispatch("check_candidate")
    assert child.correction_of == task.task_id
    with fixture.repo.workspace.connection() as db:
        scope = dict(db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone())
    assert scope["parent_id"] == task.budget_scope_id
    assert scope["limit_microusd"] == offered["remaining"]["microusd"]
    grants = correction_bindings(fixture.repo)
    assert len(grants) == 1
    fixture.execute(child)
    assert fixture.repo.receipt(child.task_id).status == "recorded"
    assert fixture.calls.ledger.row(identity) == parent
    assert correction_bindings(fixture.repo) == grants
    state = next(item for item in fixture.repo.observe().research[0]["proposal"]["review_submission_feedback"]
                 if item["original_task_id"] == task.task_id)
    assert state["status"] == "handled"
    before = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(child)
    assert (fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)) == before


def test_two_continuations_keep_original_review_opportunity_with_current_strict_package(tmp_path, monkeypatch):
    from edara.framework.domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
    from edara.framework.runtime.ownership import own_run
    from edara.framework.storage import live_repository
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.storage.review_corrections import inherited_review_feedback
    from test_scientific_continuation import inputs_for, planned, successor, facts, pause_after_http_error
    from test_scientific_coverage_integration import strict_model

    fixture = LiveCandidateFixture(tmp_path, monkeypatch)
    original_task = fixture.prepare_candidate()
    operation, _ = historical_bad_read_batch(fixture, original_task, monkeypatch)
    ancestor = fixture.repo
    with ancestor.workspace.connection() as db:
        parser = json.loads(db.execute("SELECT data FROM documents WHERE run_id=?", (ancestor.run_id,)).fetchone()[0])["parser"]
    validation = live_repository.validate_live_configuration
    monkeypatch.setattr(live_repository, "validate_live_configuration", lambda config, settings: {
        **validation(config, settings), "parser_identity": parser})
    with own_run(ancestor.root):
        pass
    ancestor.pause(True)
    original_facts = facts(ancestor)
    first_plan = planned(fixture, inputs_for(fixture, parser))
    middle = successor(fixture, first_plan)
    fixture.repo, fixture.calls = middle, AsyncCalls(middle)
    middle_wait = pause_after_http_error(fixture, monkeypatch)
    middle_wait_row = fixture.calls.ledger.row(middle_wait)
    assert middle_wait_row["phase"] == "received_unsettled" and middle_wait_row["reserved_microusd"] > 0
    middle_facts = facts(middle)
    fixture.config = fixture.config.model_copy(update={"scientific_coverage_contract": SCIENTIFIC_COVERAGE_CONTRACT})
    second_plan = planned(fixture, inputs_for(fixture, parser))
    grandchild = successor(fixture, second_plan)
    fixture.repo, fixture.calls = grandchild, AsyncCalls(grandchild)
    assert not any(t.task_id == original_task.task_id for t in grandchild.tasks())
    with grandchild.workspace.connection() as db:
        inherited = inherited_review_feedback(grandchild, db, "method")
    original_feedback = next(item for item in inherited if item["original_task_id"] == original_task.task_id)
    assert original_feedback["origin_run_id"] == ancestor.run_id
    assert original_feedback["original_operation_id"] == operation
    view = grandchild.observe().research[0]["proposal"]
    offered = next(item for item in view["review_submission_feedback"] if item["original_task_id"] == original_task.task_id)
    assert offered["status"] == "available"
    alternatives = [assignment for action in grandchild.legal_actions(grandchild.observe())
                    for assignment in action.get("assignments", ())
                    if assignment["subject_id"] == original_task.subject_id and assignment["work_kind"] == "check_candidate"]
    assert len(alternatives) == 1 and alternatives[0]["correction_of"] == original_task.task_id
    child = fixture.dispatch("check_candidate")
    assert child.correction_of == original_task.task_id and child.subject_id == original_task.subject_id
    package = grandchild.package(child)
    assert package.run_id == grandchild.run_id and package.scientific_coverage_contract == SCIENTIFIC_COVERAGE_CONTRACT
    assert package.review_submission_feedback["origin_run_id"] == ancestor.run_id
    assert package.review_submission_feedback["continuation_package_sha256"]
    assert {read["span_id"] for read in original_feedback["original_source_reads"]} <= set(package.required_span_ids)
    assert not grandchild.science_reads(child.task_id) and not grandchild.proposal_reads(child.task_id)
    with grandchild.workspace.connection() as db:
        scope = dict(db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone())
    assert scope["parent_id"] == original_task.budget_scope_id
    assert scope["limit_microusd"] == offered["remaining"]["microusd"]
    grants = correction_bindings(grandchild)
    assert len(grants) == 1
    # Legacy extraction has no X41 module receipt. The new independent review
    # must preserve that missing module as a valid scientific gap, not invent it.
    strict_model(monkeypatch, omission=True)
    fixture.execute(child)
    assert grandchild.receipt(child.task_id).status == "recorded"
    assessment = next(row for row in grandchild.inspect("proposal") if row["kind"] == "assessment" and row["task_id"] == child.task_id)
    assert any(item["judgment"] == "gap" for item in assessment["data"]["material_coverage"]["module_coverage"])
    assert not grandchild.inspect("selection")
    assert {r.span_id for r in grandchild.science_reads(child.task_id)} >= set(package.required_span_ids)
    assert correction_bindings(grandchild) == grants
    assert facts(ancestor) == original_facts and facts(middle) == middle_facts
    assert AsyncCalls(middle).ledger.row(middle_wait) == middle_wait_row
    assert next(item for item in grandchild.observe().research[0]["proposal"]["review_submission_feedback"]
                if item["original_task_id"] == original_task.task_id)["status"] == "handled"
    before = fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)
    fixture.reopen()
    fixture.execute(child)
    assert fixture.replay_policy()["decision"]["task_ids"] == [child.task_id]
    assert (fixture.calls.rows(), fixture.calls.ledger.summary(), len(fixture.sent)) == before


@pytest.mark.parametrize("defect", ["foreign_source", "missing_capability", "over_budget", "changed_identity", "cancelled"])
def test_argument_feedback_never_hides_scope_identity_or_resource_failures(tmp_path, defect):
    repo = setup_science(tmp_path)
    acquisition = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquisition)
    finish(repo, acquisition)
    task = authorize(repo, "extract")
    calls = [{"id": "valid", "name": "read_span", "args": {"span_id": document.spans[0].span_id}},
             {"id": "bad", "name": "read_span", "args": {}}]
    if defect == "foreign_source": calls[0]["args"]["span_id"] = "foreign-document:span"
    if defect == "missing_capability": calls[1]["name"] = "read_artifact"
    if defect == "over_budget": task = tool_limit(repo, task, 1)
    if defect == "changed_identity": repo.record_tool_use(task, task.task_id + "/valid", "read_span", {"span_id": "different"})
    if defect == "cancelled": choose(repo, "cancel", child=task)
    response = AIMessage(content="", tool_calls=calls)
    before = tool_rows(repo, task), repo.science_reads(task.task_id)
    if defect in {"foreign_source", "missing_capability"}:
        assert read_argument_feedback(response, task, repo) is None
    else:
        with pytest.raises(FrameworkError) as failure:
            read_argument_feedback(response, task, repo)
        assert failure.value.code == {"over_budget":"resource_limit", "changed_identity":"identity_conflict", "cancelled":"cancelled"}[defect]
    assert (tool_rows(repo, task), repo.science_reads(task.task_id)) == before
