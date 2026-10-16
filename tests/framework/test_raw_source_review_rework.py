"""Raw source-review failures reenter the original independent review scope."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

from langchain_core.messages import AIMessage, HumanMessage, message_to_dict, messages_from_dict, messages_to_dict
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.context import ContextBuilder
from edara.framework.context.builder import restore_dependencies
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science_output import draft_schema
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.blobs import canonical
from edara.framework.storage.format_repair import semantic_form
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.review_corrections import VERSION
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import dump

from test_proposal_storage import proposal_run
from test_science_storage import add_document, authorize, extract, finish, parsed, review
from test_single_action_agent import worker


def enable_loop(repo):
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings["review_loop_contract"] = VERSION
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (dump(settings), repo.run_id))


def review_request(repo, task):
    context = ContextBuilder(repo).build(task)
    messages = [HumanMessage(content=canonical(context).decode())]
    return {"task": task.model_dump(mode="json"), "model_identity": "raw-source-review-offline-fixture",
        "messages": messages_to_dict(messages), "tools": [{"type": "function", "function": {
            "name": "ScienceDraft", "parameters": draft_schema("review", material_coverage=bool(repo.package(task).material_coverage),
                review_artifact_ids=repo.package(task).review_artifact_ids)}}],
        "prepared_call": {"body": {"messages": [{"role": "user", "content": message.content} for message in messages]}}}


def native_reply(payload, identity, *, finish_reason="tool_calls"):
    if isinstance(payload, str):
        return AIMessage(content=payload, response_metadata={"finish_reason": "stop", "simulation_cost_microusd": 20})
    return AIMessage(content="", tool_calls=[{"id": identity, "name": "ScienceDraft", "args": deepcopy(payload)}],
        response_metadata={"finish_reason": finish_reason, "simulation_cost_microusd": 20})


def save_raw(repo, task, name, payload, *, request=None, finish_reason="tool_calls"):
    operation = task.task_id + "/" + name
    reply = native_reply(payload, name, finish_reason=finish_reason)
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, task, request or review_request(repo, task))
    assert ledger.claim(operation).status == "granted"
    ledger.receive(operation, message_to_dict(reply), 20)
    return operation, reply


def raw_failure(tmp_path, *, payload=None, accounting=False, format_reply=True, finish_reason="tool_calls",
                delivery="complete", pure_format=False):
    repo = proposal_run(tmp_path)
    enable_loop(repo)
    acquire = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquire, parse=parsed(uncertain=True))
    finish(repo, acquire)
    extract(repo)
    original, complete = review(repo)
    if accounting:
        original = original.model_copy(update={"resources": original.resources.model_copy(update={"budget_usd": .0004})})
        with repo.workspace.transaction() as db:
            db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(original), repo.run_id, original.task_id))
    payload = payload(complete.model_dump(mode="json")) if callable(payload) else payload
    payload = deepcopy(payload if payload is not None else {"text": "RAW_ONLY_TEXT: the source was inspected but no formal judgments were supplied."})
    request = review_request(repo, original)
    if delivery != "complete":
        context = restore_dependencies(json.loads(request["messages"][0]["data"]["content"]))
        if delivery == "missing_sources":
            context["mandatory_spans"] = []
        elif delivery == "missing_artifact":
            context["artifacts"] = context["artifacts"][1:]
        else:
            context = {"kind": "working_notes", "notes": "A blob reference does not deliver the frozen package."}
        request["messages"] = messages_to_dict([HumanMessage(content=canonical(context).decode())])
        request["prepared_call"]["body"]["messages"] = [{"role": "user", "content": canonical(context).decode()}]
    operation, reply = save_raw(repo, original, "original", payload, request=request, finish_reason=finish_reason)
    if pure_format:
        repaired = deepcopy(payload)
        repaired["kind"] = "review"
        assert semantic_form(repaired) == semantic_form(payload)
    else:
        repaired = complete.model_dump(mode="json")
        repaired["text"] = "FAILED_FORMAT_MARKER: these newly invented judgments were never committed."
        # Accepted is deliberately incompatible with the unchanged uncertain source.
        # A real independent insufficient verdict below must not copy this reply.
        for item in repaired["reviews"]:
            item["verdict"] = "accepted"
            item["reason"] = "FAILED_FORMAT_JUDGMENT: cannot become a scientific result."
    repair_operation = None
    if format_reply:
        repair_operation = operation + "/format-repair"
        repaired_request = deepcopy(request)
        repaired_request["messages"].extend([message_to_dict(reply), message_to_dict(HumanMessage(
            content="One explicit format correction; preserve the original scientific content."))])
        from edara.framework.providers.live import _messages
        repaired_request["prepared_call"]["body"]["messages"] = _messages(messages_from_dict(repaired_request["messages"]))
        fixed = native_reply(repaired, "failed-format")
        ledger = ResourceLedger(repo)
        ledger.prepare(repair_operation, original, repaired_request)
        assert ledger.claim(repair_operation).status == "granted"
        ledger.receive(repair_operation, message_to_dict(fixed), 20)
        with repo.workspace.transaction() as db:
            db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)", (repo.run_id, original.task_id,
                repair_operation, operation, dump({"original_operation_id": operation, "operation_id": repair_operation,
                    "content_fingerprint": digest(semantic_form(payload)),
                    "diagnostic": "Missing source-review kind/reviews; scientific judgments cannot be supplied by format repair."})))
    if accounting:
        ledger = ResourceLedger(repo)
        for name, kind in (("prior-summary", "summary"), ("confirmed-unsent", "model")):
            identity = original.task_id + "/" + name
            ledger.prepare(identity, original, {"fixture": name}, kind=kind)
            assert ledger.claim(identity).status == "granted"
            if kind == "summary":
                ledger.receive(identity, {"data": {"content": "Prior working notes; no scientific judgment."}}, 20)
            else:
                ledger.not_sent(identity, "Confirmed before-send failure; its original attempt remains counted.")
        repo.record_tool_use(original, original.task_id + "/prior-artifacts", "artifacts", {})
    repo.report_failure(original.task_id, "format_repair_ineligible" if isinstance(payload, str) else "uncertain_source" if pure_format else
                        "scientific_change_in_format_repair" if format_reply else "invalid_model_output",
                        "The original source review was not committed; raw reply and fees remain preserved.")
    return repo, original, payload, repaired, document, operation, repair_operation


def review_offer(repo):
    return next((action for action in repo.legal_actions(repo.observe()) if action.get("work_kind") == "review"), None)


def policy_review(repo, monkeypatch, *, thread="raw-source-policy"):
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    def decide(packet):
        selected = next(action for action in packet["legal_actions"] if action.get("work_kind") == "review")
        return {**selected, "reason": "Complete the exact raw uncommitted independent source review within its inherited limits."}
    monkeypatch.setattr(ProposalFakeModel, "_decision", staticmethod(decide))
    async def no_hook(*_):
        pass
    async def turn():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, AsyncCalls(repo), saver, no_hook)
            return await graph.ainvoke({"round_index": ordinal}, {"configurable": {"thread_id": thread}})
    result = asyncio.run(turn())
    return repo.task(result["decision"]["task_ids"][0])


def independent_insufficient(monkeypatch):
    original_worker = ProposalFakeModel._science_worker
    def answer(messages):
        name, payload = original_worker(messages)
        _, context, _ = visible(messages)
        if name == "ScienceDraft" and context["package"].get("submission_feedback", {}).get("schema_version"):
            payload = deepcopy(payload)
            payload["text"] = "NEW_INDEPENDENT_REASSESSMENT: preserve the source-quality objection."
            for item in payload["reviews"]:
                item["verdict"] = "insufficient"
                item["reason"] = "The independently reread original source remains uncertain."
        return name, payload
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))


def test_policy_graph_resubmits_raw_review_with_original_limits_and_full_delivery(tmp_path, monkeypatch):
    repo, original, payload, repaired, _, operation, repair_operation = raw_failure(tmp_path, accounting=True)
    assert repo.inspect("review") == [] and repo.receipt(original.task_id) is None
    view = repo.observe().research[0]
    offered = next(item for item in view["source_review_feedback"] if item["original_task_id"] == original.task_id)
    assert offered["status"] == "available" and offered["feedback"]["code"] == "review_shape"
    assert {(item["path"], item["error_type"]) for item in offered["feedback"]["diagnostics"]} == {
        ("kind", "missing"), ("reviews", "missing")}
    assert offered["remaining"]["model_calls"] == original.resources.max_model_calls - 4
    assert offered["remaining"]["tool_calls"] == original.resources.max_tool_calls - 1
    original_calls = [row for row in AsyncCalls(repo).rows() if row["task_id"] == original.task_id]
    child = policy_review(repo, monkeypatch)
    package = repo.package(child)
    feedback = package.submission_feedback
    assert feedback.schema_version == "edara.source-review-submission-feedback/v2"
    assert feedback.original_operation_id == operation and feedback.failed_format_operation_id == repair_operation
    assert child.resources.max_model_calls == original.resources.max_model_calls - 4
    assert child.resources.max_tool_calls == original.resources.max_tool_calls - 1
    assert child.resources.budget_usd == pytest.approx(.00034)
    assert package.review_artifact_ids == repo.package(original).review_artifact_ids
    assert child.allowed_capabilities == original.allowed_capabilities
    assert (child.account_id, child.rate_group) == (original.account_id, original.rate_group)
    with repo.workspace.connection() as db:
        scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()
        assert scope["parent_id"] == original.budget_scope_id
        assert scope["call_limit"] == child.resources.max_model_calls
        assert scope["limit_microusd"] == 340
    independent_insufficient(monkeypatch)
    calls = AsyncCalls(repo)
    result = worker(repo, child, calls)
    assert {item.verdict for item in result.draft.reviews} == {"insufficient"}
    assert all(item["verdict"] == "accepted" for item in repaired["reviews"])
    receipt = repo.submit(child, result)
    assert receipt.status == "recorded"
    original_reply = repo.blobs.get(feedback.original_response)
    failed_format = repo.blobs.get(feedback.failed_format_response)
    assert original_reply["data"]["tool_calls"][0]["args"] == payload
    assert failed_format["data"]["tool_calls"][0]["args"] == repaired
    packets = []
    for row in calls.rows():
        if row["task_id"] != child.task_id:
            continue
        for message in row["request"].get("messages", ()):
            if message["type"] != "human":
                continue
            try:
                value = json.loads(message["data"]["content"])
            except ValueError:
                continue
            if isinstance(value, dict) and value.get("kind") == "task_package":
                packets.append(restore_dependencies(value))
    assert packets
    required_sources = {read.span_id for read in repo.science_reads(original.task_id)}
    for packet in packets:
        assert packet["package"] == package.model_dump(mode="json")
        delivered = packet["original_source_review_submission"]
        assert delivered["reply"] == original_reply
        assert delivered["failed_format"]["reply"] == failed_format
        assert delivered["expected_output_contract"] == draft_schema("review", material_coverage=bool(package.material_coverage),
            review_artifact_ids=package.review_artifact_ids)
        assert delivered["status"] == delivered["failed_format"]["status"] == "uncommitted_prior_review_not_scientific_evidence"
        assert delivered["original_reading_span_ids"] == [read.span_id for read in repo.science_reads(original.task_id)]
        assert delivered["readings_encoding"].startswith("unique-span-bodies/v1:")
        assert {item["ref"]["span_id"] for item in delivered["readings"]} >= required_sources
        pool = {item["ref"]["span_id"]: item for item in delivered["readings"]}
        body = lambda key: {field: pool[key][field] for field in ("ref", "text")}
        assert [{**body(key), "context": [body(other) for other in pool[key]["context_span_ids"]]}
            for key in delivered["original_reading_span_ids"]] == [
                repo.read_span(child, read.span_id) for read in repo.science_reads(original.task_id)]
        assert all(item["text"] for item in delivered["readings"])
        assert {item["artifact_id"] for item in packet["source_review_checklist"]} == set(package.review_artifact_ids)
    assert [row for row in calls.rows() if row["task_id"] == original.task_id] == original_calls
    assert all(row["task_id"] == child.task_id and row["verdict"] == "insufficient" for row in repo.inspect("review"))
    assert original.task_id in repo.observe().blocked_task_ids
    assert next(item for item in repo.observe().research[0]["source_review_feedback"]
                if item["original_task_id"] == original.task_id)["status"] == "handled"
    before = calls.rows()
    assert repo.submit(child, worker(repo, child, calls)) == receipt
    assert calls.rows() == before


def test_repeated_raw_defect_does_not_refresh_opportunity(tmp_path, monkeypatch):
    repo, original, _, _, _, _, _ = raw_failure(tmp_path)
    child = policy_review(repo, monkeypatch)
    save_raw(repo, child, "same-shape-new-wording", {"text": "Different prose does not supply kind or item-level reviews."})
    repo.report_failure(child.task_id, "invalid_model_output", "The same structural defect recurred.")
    assert review_offer(repo) is None
    states = repo.observe().research[0]["source_review_feedback"]
    blocked = next(item for item in states if item["original_task_id"] == child.task_id)
    assert blocked["status"] == "unavailable" and blocked["remaining"]["model_calls"] > 0
    assert blocked["feedback"]["ancestor_task_ids"] == [original.task_id]
    before = AsyncCalls(repo).rows()
    assert review_offer(repo) is None
    assert AsyncCalls(repo).rows() == before
    assert repo.inspect("review") == []


def test_plain_prose_is_quoted_for_full_review_without_parsing_judgments(tmp_path, monkeypatch):
    prose = "Narrative only: the original review has no structured judgments. Expressions in this text are never executed."
    repo, original, _, _, _, operation, _ = raw_failure(tmp_path, payload=prose, format_reply=False)
    child = policy_review(repo, monkeypatch)
    package = repo.package(child)
    assert package.submission_feedback.original_operation_id == operation
    assert package.submission_feedback.failed_format_response is None
    assert [(d.path, d.error_type) for d in package.submission_feedback.diagnostics] == [("response", "model_type")]
    context = restore_dependencies(ContextBuilder(repo).build(child))
    assert context["original_source_review_submission"]["reply"]["data"]["content"] == prose
    assert child.resources.max_model_calls == original.resources.max_model_calls - 1
    assert repo.inspect("review") == []
    independent_insufficient(monkeypatch)
    assert repo.submit(child, worker(repo, child, AsyncCalls(repo))).status == "recorded"
    assert {item["verdict"] for item in repo.inspect("review")} == {"insufficient"}


def test_strictly_smaller_raw_defect_keeps_original_lineage_and_can_complete(tmp_path, monkeypatch):
    repo, original, _, _, _, _, _ = raw_failure(tmp_path)
    first = policy_review(repo, monkeypatch)
    save_raw(repo, first, "kind-now-present", {"kind": "review", "text": "The item-level review list is still missing."})
    repo.report_failure(first.task_id, "invalid_model_output", "Only the remaining missing reviews field needs completion.")
    feedback = next(item for item in repo.observe().research[0]["source_review_feedback"]
                    if item["original_task_id"] == first.task_id)
    assert feedback["status"] == "available"
    assert {(item["path"], item["error_type"]) for item in feedback["feedback"]["diagnostics"]} == {("reviews", "missing")}
    second = policy_review(repo, monkeypatch, thread="raw-source-second-policy")
    assert second.resources.max_model_calls == first.resources.max_model_calls - 1
    assert repo.package(second).submission_feedback.ancestor_task_ids == (original.task_id,)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT parent_id FROM scopes WHERE scope_id=?", (second.budget_scope_id,)).fetchone()[0] == first.budget_scope_id
    independent_insufficient(monkeypatch)
    result = worker(repo, second, AsyncCalls(repo))
    assert repo.submit(second, result).status == "recorded"
    states = repo.observe().research[0]["source_review_feedback"]
    assert all(item["status"] == "handled" for item in states)
    assert {original.task_id, first.task_id} <= set(repo.observe().blocked_task_ids)


def test_reordered_missing_item_field_is_the_same_raw_defect(tmp_path, monkeypatch):
    def incomplete(complete):
        del complete["reviews"][0]["reason"]
        return complete
    repo, _, payload, _, _, _, _ = raw_failure(tmp_path, payload=incomplete)
    child = policy_review(repo, monkeypatch)
    shifted = deepcopy(payload)
    shifted["reviews"] = [*shifted["reviews"][1:], shifted["reviews"][0]]
    save_raw(repo, child, "same-missing-field-other-position", shifted)
    repo.report_failure(child.task_id, "invalid_model_output", "The same required field is still missing on an assigned review item.")
    state = next(item for item in repo.observe().research[0]["source_review_feedback"]
                 if item["original_task_id"] == child.task_id)
    assert state["status"] == "unavailable" and state["remaining"]["model_calls"] > 0
    assert review_offer(repo) is None and repo.inspect("review") == []


def test_pure_format_source_failure_keeps_root_reply_and_both_versions(tmp_path, monkeypatch):
    def uppercase(complete):
        complete["kind"] = "REVIEW"
        return complete
    repo, original, payload, repaired, _, operation, repair_operation = raw_failure(
        tmp_path, payload=uppercase, pure_format=True)
    assert payload["kind"] == "REVIEW" and repaired["kind"] == "review"
    assert semantic_form(payload) == semantic_form(repaired)
    child = policy_review(repo, monkeypatch)
    package = repo.package(child)
    feedback = package.submission_feedback
    assert feedback.code == "uncertain_source"
    assert feedback.original_operation_id == operation and feedback.failed_format_operation_id == repair_operation
    context = restore_dependencies(ContextBuilder(repo).build(child))
    delivered = context["original_source_review_submission"]
    assert delivered["reply"]["data"]["tool_calls"][0]["args"] == payload
    assert delivered["failed_format"]["reply"]["data"]["tool_calls"][0]["args"] == repaired
    assert repo.inspect("review") == [] and repo.receipt(original.task_id) is None
    independent_insufficient(monkeypatch)
    result = worker(repo, child, AsyncCalls(repo))
    assert repo.submit(child, result).status == "recorded"
    assert {item.verdict for item in result.draft.reviews} == {"insufficient"}


@pytest.mark.parametrize("change", ["unknown", "cancelled", "stale", "foreign_object", "foreign_span", "foreign_object_container", "foreign_span_container", "ambiguous", "disabled",
                                    "missing_package", "missing_sources", "missing_artifact"])
def test_unavailable_or_out_of_scope_raw_submission_never_gains_rework(tmp_path, change):
    payload = None
    if change == "foreign_object":
        payload = {"text": "Raw partial submission", "reviews": [{"artifact_id": "foreign-object"}]}
    elif change == "foreign_span":
        payload = {"text": "Raw partial submission", "reviews": [{"span_ids": ["foreign-span"]}]}
    elif change == "foreign_object_container":
        payload = {"text": "A malformed container still declares a foreign object.", "reviews": {"artifact_id": "foreign-object"}}
    elif change == "foreign_span_container":
        payload = {"text": "A malformed container still declares a foreign span.", "reviews": [{"span_ids": "foreign-span"}]}
    repo, original, _, _, _, _, _ = raw_failure(tmp_path, payload=payload, format_reply=change != "ambiguous",
        delivery=change if change.startswith("missing_") else "complete")
    if change == "unknown":
        ledger = ResourceLedger(repo)
        identity = original.task_id + "/unknown-extra-request"
        ledger.prepare(identity, original, review_request(repo, original))
        assert ledger.claim(identity).status == "granted"
        ledger.unknown(identity, "The response is unknown; no request or reserve may be refreshed.")
    elif change == "ambiguous":
        save_raw(repo, original, "another-unbound-original", {"text": "A second plausible original creates ambiguity."})
    elif change in {"cancelled", "stale", "disabled"}:
        with repo.workspace.transaction() as db:
            if change == "cancelled":
                db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (repo.run_id, original.task_id))
            elif change == "stale":
                db.execute("UPDATE questions SET revision=revision+1 WHERE run_id=?", (repo.run_id,))
            else:
                settings = json.loads(repo._question(db, "method")["data"])
                settings.pop("review_loop_contract", None)
                db.execute("UPDATE questions SET data=? WHERE run_id=?", (dump(settings), repo.run_id))
    before = AsyncCalls(repo).rows()
    assert review_offer(repo) is None
    assert AsyncCalls(repo).rows() == before and repo.inspect("review") == []


def test_formal_source_verdict_is_not_reopened_by_a_late_shape_failure(tmp_path):
    repo = proposal_run(tmp_path)
    enable_loop(repo)
    acquisition = authorize(repo, "acquire")
    add_document(repo, acquisition)
    finish(repo, acquisition)
    extract(repo)
    task, judgment = review(repo, verdict="insufficient")
    receipt, _ = finish(repo, task, judgment)
    formal = repo.inspect("review")
    repo.report_failure(task.task_id, "invalid_model_output", "A late execution diagnostic cannot resample a recorded review.")
    assert repo.receipt(task.task_id) == receipt and repo.inspect("review") == formal
    assert review_offer(repo) is None
    assert not repo.observe().research[0].get("source_review_feedback")
