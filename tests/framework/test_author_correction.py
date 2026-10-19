"""One bounded author lifecycle for complete extra-shape extraction failures."""
import asyncio
from copy import deepcopy
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, message_to_dict, messages_to_dict

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft, SynthesisSubmissionFeedback, TaskPackage
from edara.framework.domain.science_output import draft_schema
from edara.framework.domain.workspace import DecisionDraft, ScopedBlob
from edara.framework.runtime.science import validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.format_repair import semantic_form
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.review_diagnostics import require_request_sources
from edara.framework.storage.science_sources import digest
from edara.framework.storage.synthesis_feedback import feedback_for
from edara.framework.storage.workspace import dump
from test_proposal_storage import proposal_run, decide_recorded
from test_science_storage import authorize, add_document, candidate, finish, saved
from test_single_action_agent import worker
from test_synthesis_correction import decide, failed_synthesis


PREFIX = "Here is a summary of the conversation to date:\n\n"


def assert_no_author_reentry(repo):
    observation = repo.observe()
    assert not any(item["status"] in {"available", "in_correction"}
                   for view in observation.research for item in view.get("author_feedback", ()))
    before = {task.task_id for task in repo.tasks()}
    # X39 retains independent source-work menus. The admission transaction,
    # rather than a global stop-only menu, enforces this author's exact grant.
    if any(action.get("work_kind") == "extract" for action in repo.legal_actions(observation)):
        decision = decide_recorded(repo, DecisionDraft(action="dispatch", role="evidence", work_kind="extract",
            targets=("method",), reason="Verify that a missing correction grant cannot admit a replacement"))
        assert decision.task_ids == () and decision.admission_status == "stale"
    assert {task.task_id for task in repo.tasks()} == before


def extra_failure(tmp_path=None, *, repo=None, name="author_comment", wording="Preserve source conditions.", more_reads=False, invalid=None, screening=False, invalid_choice=False, missing_endpoint=False):
    repo = repo or proposal_run(tmp_path)
    if screening or invalid in {"screening_source", "screening_span"}:
        with repo.workspace.transaction() as db:
            settings = json.loads(repo._question(db, "method")["data"])
            settings["material_coverage_required"] = True
            db.execute("UPDATE questions SET data=? WHERE run_id=?", (dump(settings), repo.run_id))
    acquisition = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquisition)
    other_document = None
    if invalid in {"screening_source", "screening_span"}:
        _, other_document, _, _ = add_document(repo, acquisition, candidate("other"), label="other")
    finish(repo, acquisition)
    task = authorize(repo, "extract")
    assert not repo.package(task).required_span_ids
    receipts = []
    for index, span in enumerate(document.spans if more_reads else document.spans[:1]):
        tool_id = task.task_id + "/read/" + str(index)
        repo.record_tool_use(task, tool_id, "read_span", {"span_id": span.span_id})
        receipts.append({"name": "read_span", "tool_call_id": tool_id, "status": "success", "content": repo.read_span(task, span.span_id)})
    span_id = document.spans[0].span_id
    known = {"kind": "extract", "text": wording, "atoms": [{"key": "a", "mechanism": "Adaptive selection",
        "conditions": ["condition C"], "effect": "conditional effect", "limitations": [], "span_ids": [span_id]}],
        "statements": [{"key": "s", "statement": "Applicability requires condition C", "conditions": ["condition C"],
                        "limitations": [], "span_ids": [span_id]}],
        "relations": [{"key": "r", "atom_key": "a", "statement_key": "s", "relation": "bounds",
                       "reason": "Retain the original applicability condition", "conditions": ["condition C"]}]}
    if invalid == "nested":
        known["atoms"][0]["nested_extra"] = "not declared"
    if invalid == "other_error":
        del known["atoms"][0]["span_ids"]
    if invalid == "foreign_span":
        known["atoms"][0]["span_ids"] = ["foreign-span"]
    if screening or other_document is not None:
        known["source_screenings"] = [{"source_id": "foreign-source" if invalid == "screening_source" else
            other_document.source_id if invalid == "screening_span" else document.source_id,
            "judgment": "relevant", "reason": "Explicit source scope fixture", "basis": "read_spans", "span_ids": [span_id]}]
    if missing_endpoint:
        known["relations"][0]["statement_key"] = "undefined-statement"
    payload = {**known, name: "" if invalid == "empty_extra" else "This explanatory material must be considered by the author."}
    if invalid_choice:
        if invalid == "type_shift":
            known["gap_resolved"] = False
        payload = deepcopy(known)
        payload["relations"][0]["relation"] = "boounds"
        if invalid == "changed_other_field":
            known["relations"][0]["reason"] = "Unrelated scientific rewrite in the failed format response."
        if invalid == "type_shift":
            known["gap_resolved"] = 0
    memory = {"kind": "working_memory", "tool_results": deepcopy(receipts), "notes": "Preserve unresolved obligations."}
    if invalid == "notes":
        memory["tool_results"] = []; memory["notes"] = dump(receipts)
    elif invalid == "tamper":
        memory["tool_results"][0]["content"]["text"] += " tampered"
    elif invalid == "receipt_failed":
        memory["tool_results"][0]["status"] = "error"
    content = PREFIX + dump(memory)
    messages = [HumanMessage(content=content), HumanMessage(content=dump(ContextBuilder(repo).build(task)))]
    if invalid != "notes":
        actual = memory["tool_results"]
        messages.extend([AIMessage(content="", tool_calls=[{"id": item["tool_call_id"], "name": "read_span",
            "args": {"span_id": item["content"]["ref"]["span_id"]}} for item in actual]),
            *[ToolMessage(content=dump(item["content"]), name="read_span", tool_call_id=item["tool_call_id"],
                          status=item["status"]) for item in actual]])
    from edara.framework.providers.live import _messages
    request = {"messages": messages_to_dict(messages), "tools": [{"type": "function", "function": {
        "name": "ScienceDraft", "parameters": draft_schema("extract", material_coverage=bool(repo.package(task).material_coverage))}}],
        "prepared_call": {"body": {"messages": [] if invalid == "missing_wire" else _messages(messages)}}}
    ledger = ResourceLedger(repo)
    original_id, repair_id = task.task_id + "/original", task.task_id + "/original/format-repair"
    calls = [{"id": "draft", "name": "ScienceDraft", "args": payload}]
    if invalid == "mixed":
        calls.append({"id": "mixed", "name": "catalog", "args": {}})
    response = AIMessage(content="", tool_calls=calls,
        response_metadata={"finish_reason": "length" if invalid == "truncated" else "tool_calls"})
    ledger.prepare(original_id, task, request)
    assert ledger.claim(original_id).status == "granted"
    ledger.receive(original_id, message_to_dict(response), 20)
    diagnostic = "Extra inputs are not permitted"
    if invalid is None:
        with pytest.raises(FrameworkError) as rejected:
            validate_batch(response, task, repo)
        assert rejected.value.code == "invalid_model_output"
        diagnostic = str(rejected.value)
        assert semantic_form(payload) != semantic_form(known)
    with repo.workspace.transaction() as db:
        if invalid != "missing_format":
            db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)", (repo.run_id, task.task_id, repair_id,
                original_id, dump({"original_operation_id": original_id, "operation_id": repair_id,
                    "content_fingerprint": digest(semantic_form(payload)), "diagnostic": diagnostic})))
    ledger.prepare(repair_id, task, request)
    assert ledger.claim(repair_id).status == "granted"
    if invalid != "unknown":
        ledger.receive(repair_id, message_to_dict(AIMessage(content="", tool_calls=[{
            "id": "repair", "name": "ScienceDraft", "args": known}], response_metadata={"finish_reason": "tool_calls"})), 20)
    repo.report_failure(task.task_id, "scientific_change_in_format_repair", "Format correction changed substantive scientific content")
    return repo, task, payload, known


@pytest.mark.parametrize("screening", [False, True])
@pytest.mark.parametrize("invalid_choice", [False, True])
def test_extra_shape_author_rewrites_with_new_real_reads_then_independent_review(tmp_path, monkeypatch, screening, invalid_choice):
    from edara.framework.providers.proposal_fake import ProposalFakeModel
    from edara.framework.providers.science_fake import visible, _outputs
    original_worker = ProposalFakeModel._science_worker
    def author(messages):
        _, context, tools = visible(messages)
        feedback = context.get("package", {}).get("author_feedback")
        if feedback and feedback["category"] in {"extra_shape", "invalid_choice"}:
            if not _outputs(tools, "read_span"):
                return "read_span", {"span_id": feedback["original_read_set"][0]["span_id"]}
            # Explicit fake author response; production does not perform this rewrite.
            draft = {key: value for key, value in feedback["original_payload"].items() if key in ScienceDraft.model_fields}
            if feedback["category"] == "invalid_choice":
                draft = deepcopy(draft)
                draft["relations"][0]["relation"] = "bounds"
                draft["relations"][0]["statement_key"] = "s"
            draft["text"] = "Author reconsidered the original source and preserved its explanatory qualification."
            return "ScienceDraft", draft
        return original_worker(messages)
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(author))
    repo, original, payload, rejected_format = extra_failure(tmp_path, screening=screening,
        invalid_choice=invalid_choice, missing_endpoint=invalid_choice)
    parent_reads = repo.science_reads(original.task_id)
    assert repo.inspect("artifact") == []
    child = authorize(repo, "extract")
    package = repo.package(child)
    feedback = package.author_feedback
    assert feedback.category == ("invalid_choice" if invalid_choice else "extra_shape") and feedback.original_payload == payload
    if invalid_choice:
        assert feedback.field_errors[0]["loc"] == ["relations", 0, "relation"]
        assert "supports" in feedback.field_errors[0]["msg"]
        assert feedback.field_errors[1]["loc"] == ["relations", 0, "statement_key"]
        assert feedback.field_errors[1]["declared_keys"] == ["s"]
        assert feedback.original_payload["relations"][0]["statement_key"] == "undefined-statement"
    assert feedback.failed_format_payload == rejected_format and package.synthesis_feedback is None
    assert set(package.required_span_ids) == {read.span_id for read in parent_reads}
    assert repo.science_reads(child.task_id) == ()
    assert child.resources.max_model_calls == original.resources.max_model_calls - 2
    assert child.resources.max_tool_calls == original.resources.max_tool_calls - 1
    calls = AsyncCalls(repo)
    result = worker(repo, child, calls)
    assert all(read.task_id == child.task_id for read in result.read_set)
    assert {read.span_id for read in parent_reads} <= {read.span_id for read in result.read_set}
    receipt = repo.submit(child, result)
    artifacts = repo.inspect("artifact")
    assert receipt.status == "recorded" and artifacts and repo.inspect("review") == []
    reviewable = {item["artifact_id"] for item in artifacts if item["kind"] != "source_screening"}
    assert reviewable <= set(repo.observe().research[0]["review_pending"])
    assert repo.observe().research[0]["author_feedback"][0]["status"] == "handled"
    assert any(action.get("work_kind") == "review" for action in repo.legal_actions(repo.observe()))
    packets = [json.loads(message["data"]["content"]) for row in calls.rows() if row["task_id"] == child.task_id
        for message in row["request"].get("messages", ()) if message["type"] == "human" and message["data"]["content"].startswith('{"artifacts"')]
    assert packets and all(packet["package"]["author_feedback"] == feedback.model_dump(mode="json") for packet in packets)
    assert all({read.span_id for read in parent_reads} <= {item["ref"]["span_id"] for item in packet["mandatory_spans"]} for packet in packets)
    before = calls.rows()
    assert repo.submit(child, worker(repo, child, AsyncCalls(repo))) == receipt and calls.rows() == before
    assert original.task_id in repo.observe().blocked_task_ids and repo.science_reads(original.task_id) == parent_reads
    if screening:
        reviewer = authorize(repo, "review")
        repo.submit(reviewer, worker(repo, reviewer, calls))
        reviews = repo.inspect("review")
        assert {item["artifact_id"] for item in reviews} == reviewable
        assert all(item["task_id"] == reviewer.task_id != child.task_id for item in reviews)
        assert all(not item["data"]["scientific_approval"] for item in artifacts if item["kind"] == "source_screening")
        assert repo.observe().research[0]["author_feedback"][0]["status"] == "handled"


@pytest.mark.parametrize("invalid", ["nested", "other_error", "foreign_span", "empty_extra", "mixed", "truncated",
    "missing_format", "unknown", "notes", "tamper", "missing_wire", "receipt_failed", "screening_source", "screening_span"])
def test_only_the_observed_complete_extra_shape_failure_can_gain_author_resubmission(tmp_path, invalid):
    repo, _, _, _ = extra_failure(tmp_path, invalid=invalid)
    assert_no_author_reentry(repo)
    assert repo.inspect("artifact") == []


def test_extra_defect_identity_survives_renaming_wording_more_reads_and_a_new_run(tmp_path):
    repo, _, _, _ = extra_failure(tmp_path)
    child = authorize(repo, "extract")
    first_key = repo.package(child).author_feedback.defect_keys
    decide(repo, "cancel", child)
    decide(repo, "stop")
    later = repo.workspace.create_run("proposal_supported", "proposal")
    extra_failure(repo=later, name="another_note_name", wording="Entirely different author wording", more_reads=True)
    state = later.observe().research[0]["author_feedback"][0]
    assert tuple(state["feedback"]["defect_keys"]) == first_key
    assert state["status"] == "unavailable"
    assert_no_author_reentry(later)


@pytest.mark.parametrize("invalid", ["changed_other_field", "type_shift", "foreign_span", "other_error", "mixed", "truncated", "unknown", "notes", "missing_wire"])
def test_invalid_choice_correction_does_not_admit_other_changes_or_missing_bindings(tmp_path, invalid):
    repo, _, _, _ = extra_failure(tmp_path, invalid_choice=True, invalid=invalid)
    assert_no_author_reentry(repo)
    assert repo.inspect("artifact") == []


def test_invalid_choice_defect_cannot_reset_across_runs(tmp_path):
    repo, _, _, _ = extra_failure(tmp_path, invalid_choice=True)
    child = authorize(repo, "extract")
    first_key = repo.package(child).author_feedback.defect_keys
    decide(repo, "cancel", child)
    decide(repo, "stop")
    later = repo.workspace.create_run("proposal_supported", "proposal")
    extra_failure(repo=later, invalid_choice=True, wording="Reworded draft", more_reads=True)
    state = later.observe().research[0]["author_feedback"][0]
    assert tuple(state["feedback"]["defect_keys"]) == first_key
    assert state["status"] == "unavailable"
    assert_no_author_reentry(later)


def test_extract_resubmission_inherits_exhausted_format_opportunity(tmp_path, monkeypatch):
    repo, _, _, _ = extra_failure(tmp_path)
    child = authorize(repo, "extract")
    response_id = saved(repo, child, "invalid-output", ScienceDraft(kind="extract", text="Complete fixture"))
    calls = AsyncCalls(repo); before = calls.rows()
    with monkeypatch.context() as context:
        context.setitem(repo.workspace.identity, "mode", "live")
        with pytest.raises(FrameworkError) as error:
            asyncio.run(calls.repair_format(response_id, child, [HumanMessage(content="Unchanged input")], [],
                AIMessage(content="{}"), FrameworkError("invalid_model_output", "Extra field again"),
                model_identity="unused", output_limit=128, parameters={}))
    assert error.value.code == "format_repair_exhausted" and calls.rows() == before


def test_old_synthesis_feedback_is_readable_but_new_packages_write_only_author_feedback(tmp_path):
    repo, _, draft, _ = failed_synthesis(tmp_path)
    child = authorize(repo, "synthesize")
    package = repo.package(child)
    value = package.author_feedback.model_dump(mode="json")
    legacy = {key: value[key] for key in SynthesisSubmissionFeedback.model_fields if key in value}
    legacy["original_draft"] = draft.model_dump(mode="json")
    raw = package.model_dump(mode="json")
    raw.pop("author_feedback")
    raw["synthesis_feedback"] = legacy
    old = TaskPackage.model_validate(raw)
    assert old.author_feedback is None
    assert feedback_for(old) == package.author_feedback
    assert package.synthesis_feedback is None


@pytest.mark.parametrize("missing", ["body", "messages"])
def test_simulation_source_checker_rejects_a_contradictory_wire_envelope(tmp_path, monkeypatch, missing):
    repo, task, _, _ = extra_failure(tmp_path)
    package = repo.package(task).model_copy(update={"required_span_ids": tuple(read.span_id for read in repo.science_reads(task.task_id))})
    with repo.workspace.connection() as db:
        row = dict(repo._operation(db, task.task_id + "/original"))
    original = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
    with monkeypatch.context() as context:
        require_request_sources(repo, package, row)  # Exact original worker tool messages, not summary receipts.
        changed = deepcopy(original)
        if missing == "body":
            del changed["prepared_call"]["body"]
        else:
            del changed["prepared_call"]["body"]["messages"]
        row["request_ref"] = dump(repo.blobs.put(changed))
        with pytest.raises(FrameworkError) as error:
            require_request_sources(repo, package, row)
    assert error.value.code == "source_delivery"
