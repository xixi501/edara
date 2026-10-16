"""A rejected source review stays visible while Policy owns one bounded rework."""
import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.workspace import DecisionDraft, Quote
from edara.framework.providers.science_fake import ScienceFakeModel
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.run_repository import dump
from test_science_storage import setup_science, authorize, add_document, parsed, finish, extract, review, saved, policy_request
from test_proposal_storage import proposal_run
from test_single_action_agent import worker


def failed_review(tmp_path, *, proposal=False, accounting=False):
    repo = proposal_run(tmp_path) if proposal else setup_science(tmp_path)
    acquire = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquire, parse=parsed(uncertain=True))
    finish(repo, acquire)
    extract(repo)
    original, draft = review(repo)
    if accounting:
        original = original.model_copy(update={"resources": original.resources.model_copy(update={"budget_usd": .0001})})
        with repo.workspace.transaction() as db:
            db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(original), repo.run_id, original.task_id))
        ledger = ResourceLedger(repo)
        for name, kind, phase in (("memory", "summary", "received"), ("confirmed-unsent", "model", "not_sent"),
                                  ("old-format-repair", "model", "received")):
            identity = original.task_id + "/" + name
            ledger.prepare(identity, original, {"fixture": name}, kind=kind)
            assert ledger.claim(identity).status == "granted"
            if phase == "not_sent":
                ledger.not_sent(identity, "Confirmed pre-send connection failure")
            else:
                ledger.receive(identity, {"data": {"content": "{}"}}, 20)
        repo.record_tool_use(original, original.task_id + "/old-tool", "artifacts", {})
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, original, draft, "original-review")
    assert rejected.value.code == "uncertain_source"
    repo.report_failure(original.task_id, rejected.value.code, str(rejected.value))
    return repo, original, draft, document


def choose(repo, action, *, child=None):
    observation = repo.observe()
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    draft = (DecisionDraft(action="dispatch", role="reviewer", work_kind="review", targets=("method",), reason="Reassess the rejected source review.")
        if action == "review" else DecisionDraft(action="cancel", cancel_task_ids=(child.task_id,), reason="Cancel the authorized rework.")
        if action == "cancel" else DecisionDraft(action="stop", reason="Preserve the source uncertainty and stop."))
    call = saved(repo, repo.root_task(), f"feedback-policy/{ordinal}", draft,
        request=policy_request(repo, ordinal, observation))
    decision = repo.decide(ordinal, draft, observation, call)
    assert repo.decide(ordinal, draft, observation, call) == decision
    return repo.task(decision.task_ids[0]) if decision.task_ids else decision


def has_rework(repo):
    return any(a.get("work_kind") == "review" for a in repo.legal_actions(repo.observe()))


def test_duplicate_assigned_review_keeps_sound_items_and_reworks_only_the_missing_object(tmp_path):
    repo = proposal_run(tmp_path)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    original, complete = review(repo)
    first = complete.reviews[0]
    missing = complete.reviews[1].artifact_id
    broken = complete.model_copy(update={"reviews": (first, first, *complete.reviews[2:])})
    receipt, _ = finish(repo, original, broken, "duplicate-review")
    assert receipt.status == "partial"
    committed = repo.inspect("review")
    assert {r["artifact_id"] for r in committed} == {item.artifact_id for item in complete.reviews} - {missing}
    assert {r["task_id"] for r in committed} == {original.task_id}
    assert {item.key for item in receipt.items if item.status == "rejected"} == {first.artifact_id, missing}
    assert original.task_id in repo.observe().blocked_task_ids
    feedback = repo.observe().research[0]["source_review_feedback"][0]["feedback"]
    assert any(d["duplicate_indices"] == [0, 1] and d["artifact_id"] == first.artifact_id for d in feedback["diagnostics"])
    assert any(d["artifact_id"] == missing and not d["duplicate_indices"] for d in feedback["diagnostics"])
    assert [binding["artifact_id"] for binding in feedback["artifact_bindings"]] == [missing]
    child = choose(repo, "review")
    result = worker(repo, child, AsyncCalls(repo))
    repo.submit(child, result)
    assert {r["artifact_id"] for r in repo.inspect("review")} == {r.artifact_id for r in complete.reviews}
    assert [r["task_id"] for r in repo.inspect("review") if r["artifact_id"] == missing] == [child.task_id]
    assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    assert original.task_id in repo.observe().blocked_task_ids


def test_foreign_review_object_is_not_coverage_correction(tmp_path):
    repo = proposal_run(tmp_path)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    original, complete = review(repo)
    broken = complete.model_copy(update={"reviews": (complete.reviews[0].model_copy(update={"artifact_id": "foreign"}), *complete.reviews[1:])})
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, original, broken)
    assert rejected.value.code == "review_scope"
    repo.report_failure(original.task_id, rejected.value.code, str(rejected.value))
    assert not repo.observe().research[0].get("source_review_feedback")
    assert repo.legal_actions(repo.observe()) == [{"action": "stop"}]


def test_gap_assessment_can_precede_synthesis_but_requires_reviewed_evidence(tmp_path):
    repo = proposal_run(tmp_path)
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire)
    finish(repo, acquire)
    extract(repo)
    assert not any(a.get("work_kind") == "resolve_gap" for a in repo.legal_actions(repo.observe()))
    reviewer, draft = review(repo)
    finish(repo, reviewer, draft)
    observed = repo.observe()
    assert not observed.research[0]["synthesis_current"]
    assert {"synthesize", "resolve_gap"} <= {a.get("work_kind") for a in repo.legal_actions(observed)}
    assessment = authorize(repo, "resolve_gap")
    assert repo.package(assessment).eligible_evidence_ids
    assert all(gap["status"] == "open" for gap in repo.inspect("gap"))


@pytest.mark.parametrize("action", ["review", "stop"])
@pytest.mark.parametrize("proposal", [False, True])
def test_policy_can_choose_rework_or_stop(tmp_path, monkeypatch, action, proposal):
    repo, original, _, _ = failed_review(tmp_path, proposal=proposal)
    legal = repo.legal_actions(repo.observe())
    assert {a["action"] for a in legal} == {"dispatch", "stop"}
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]

    def decide(payload):
        assert payload["observation"]["research"][0]["source_review_feedback"][0]["status"] == "available"
        selected = next(a for a in payload["legal_actions"] if a["action"] == ("dispatch" if action == "review" else "stop"))
        return {**selected, "reason": "The visible source rejection warrants this explicit choice."}

    monkeypatch.setattr(ProposalFakeModel if proposal else ScienceFakeModel, "_decision", staticmethod(decide))
    async def no_hook(*_): pass
    async def turn():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, AsyncCalls(repo), saver, no_hook)
            return await graph.ainvoke({"round_index": ordinal}, {"configurable": {"thread_id": "feedback-choice"}})
    output = asyncio.run(turn())
    assert original.task_id in repo.observe().blocked_task_ids
    assert (len(output["decision"]["task_ids"]) == 1) == (action == "review")
    assert repo.observe().stopped == (action == "stop")


def test_real_worker_receives_feedback_and_insufficient_review_opens_existing_gap_route(tmp_path):
    repo, original, _, document = failed_review(tmp_path, proposal=True)
    old_calls = [r for r in AsyncCalls(repo).rows() if r["task_id"] == original.task_id]
    child = choose(repo, "review")
    package = repo.package(child)
    assert package.review_artifact_ids == repo.package(original).review_artifact_ids
    assert package.submission_feedback.original_task_id == original.task_id
    calls = AsyncCalls(repo)
    result = worker(repo, child, calls)
    verdicts = {r.verdict for r in result.draft.reviews}
    assert "insufficient" in verdicts and verdicts <= {"insufficient", "rejected"}
    receipt = repo.submit(child, result)
    assert receipt.status == "recorded"
    assert repo.submit(child, worker(repo, child, AsyncCalls(repo))) == receipt
    rows = [r for r in calls.rows() if r["task_id"] == child.task_id]
    packets = [json.loads(m["data"]["content"]) for row in rows for m in row["request"]["messages"]
               if m["type"] == "human" and m["data"]["content"].startswith('{"artifacts"')]
    assert packets and all(p["package"]["submission_feedback"] == package.submission_feedback.model_dump(mode="json") for p in packets)
    original_reply = repo.blobs.get(package.submission_feedback.original_response)
    assert all(p["original_source_review_submission"]["reply"] == original_reply for p in packets)
    assert all(p["original_source_review_submission"]["status"] == "uncommitted_prior_review_not_scientific_evidence" for p in packets)
    expected_spans = {read.span_id for read in repo.science_reads(original.task_id)}
    assert all({r["ref"]["span_id"] for r in p["original_source_review_submission"]["readings"]} == expected_spans for p in packets)
    assert all(row["send_count"] == 1 for row in rows)
    assert [r for r in calls.rows() if r["task_id"] == original.task_id] == old_calls
    assert original.task_id in repo.observe().blocked_task_ids
    assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    assert any(g["original_review_ids"] and g["affected_ids"] for g in repo.inspect("gap"))
    assert any(a.get("work_kind") == "acquire" for a in repo.legal_actions(repo.observe()))
    # A later source revision must not revive a successfully handled old failure.
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire, label="later-source-version", parse=parsed(version="2"))
    finish(repo, acquire)
    assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    extract(repo)
    normal_review = authorize(repo, "review")
    assert repo.package(normal_review).submission_feedback is None
    assert normal_review.budget_scope_id == original.budget_scope_id


def test_rework_again_accepting_uncertain_material_is_rejected_without_another_chance(tmp_path):
    repo, original, draft, _ = failed_review(tmp_path)
    child = choose(repo, "review")
    for span in repo.package(child).required_span_ids: repo.read_span(child, span)
    with pytest.raises(FrameworkError) as rejection:
        finish(repo, child, draft)
    assert rejection.value.code == "uncertain_source"
    repo.report_failure(child.task_id, rejection.value.code, str(rejection.value))
    assert repo.inspect("review") == [] and not has_rework(repo)
    assert repo.legal_actions(repo.observe()) == [{"action": "stop"}]


def test_cancel_and_reopen_keep_the_one_persisted_rework_opportunity_consumed(tmp_path):
    repo, original, _, _ = failed_review(tmp_path)
    child = choose(repo, "review")
    choose(repo, "cancel", child=child)
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    assert not has_rework(reopened)
    assert reopened.observe().research[0]["source_review_feedback"][0]["successor_task_ids"] == [child.task_id]
    with pytest.raises(FrameworkError): choose(reopened, "review")
    assert original.task_id in reopened.observe().blocked_task_ids


@pytest.mark.parametrize("change", ["cancel_original", "question_revision", "artifact_version", "different_failure", "unknown_call"])
def test_unavailable_original_or_other_engineering_failure_never_gains_rework(tmp_path, change):
    repo, original, _, _ = failed_review(tmp_path)
    with repo.workspace.transaction() as db:
        if change == "cancel_original":
            db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (repo.run_id, original.task_id))
        elif change == "question_revision":
            db.execute("UPDATE questions SET revision=revision+1 WHERE run_id=?", (repo.run_id,))
        elif change == "artifact_version":
            db.execute("DELETE FROM document_heads WHERE run_id=?", (repo.run_id,))
        elif change == "different_failure":
            db.execute("UPDATE failures SET code='invalid_model_output' WHERE run_id=? AND task_id=?", (repo.run_id, original.task_id))
        elif change == "unknown_call":
            db.execute("UPDATE operations SET phase='outcome_unknown',cost=NULL,hold=60 WHERE run_id=? AND task_id=?", (repo.run_id, original.task_id))
    assert not has_rework(repo)


def test_old_no_progress_count_does_not_block_bound_submission_correction(tmp_path):
    repo, original, _, _ = failed_review(tmp_path)
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings["material_coverage_required"] = True
        db.execute("UPDATE questions SET no_progress=9,data=? WHERE run_id=?", (dump(settings), repo.run_id))
    assert has_rework(repo)
    child = choose(repo, "review")
    assert child.resources.max_model_calls < original.resources.max_model_calls


@pytest.mark.parametrize("field", ["original_operation_id", "original_response", "artifact_bindings"])
def test_rework_cannot_send_under_changed_original_feedback(tmp_path, field):
    repo, _, _, _ = failed_review(tmp_path)
    child = choose(repo, "review")
    with repo.workspace.transaction() as db:
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, child.task_id)).fetchone()
        package = json.loads(row[0]); feedback = package["submission_feedback"]
        if field == "original_operation_id": feedback[field] = "different-operation"
        elif field == "original_response": feedback[field]["sha256"] = "a" * 64
        else: feedback[field][0]["content_sha256"] = "b" * 64
        db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?", (dump(package), repo.run_id, child.task_id))
    before = AsyncCalls(repo).rows()
    with pytest.raises(FrameworkError) as error:
        ResourceLedger(repo).prepare(child.task_id + "/forged", child, {})
    assert error.value.code == "stale_dependency" and AsyncCalls(repo).rows() == before


def test_rework_scope_counts_old_summaries_repairs_confirmed_unsent_and_money(tmp_path):
    repo, original, _, _ = failed_review(tmp_path, accounting=True)
    child = choose(repo, "review")
    assert child.resources.max_model_calls == original.resources.max_model_calls - 4
    assert child.resources.max_tool_calls == original.resources.max_tool_calls - 1
    assert child.resources.budget_usd == .00004
    with repo.workspace.connection() as db:
        scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()
        assert scope["parent_id"] == original.budget_scope_id and scope["limit_microusd"] == 40
        assert scope["call_limit"] == child.resources.max_model_calls
    ledger = ResourceLedger(repo)
    ledger.prepare(child.task_id + "/too-expensive", child, {}, Quote(cost_bound_microusd=41))
    assert ledger.claim(child.task_id + "/too-expensive").status == "waiting"


def test_original_format_repair_remains_consumed_for_rework(tmp_path, monkeypatch):
    repo, original, _, _ = failed_review(tmp_path)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)", (repo.run_id, original.task_id,
            original.task_id + "/old-repair", original.task_id + "/original-review", "{}"))
    child = choose(repo, "review")
    response_id = saved(repo, child, "invalid-output", ScienceDraft(kind="review", text="Complete fixture response"))
    calls = AsyncCalls(repo); before = calls.rows()
    # Exercise the real format-repair denial before any profile/transport can
    # be reached. Accounting and source-rework admission above remain real fake
    # repository transactions; this does not pretend to send a live request.
    with monkeypatch.context() as context:
        context.setitem(repo.workspace.identity, "mode", "live")
        with pytest.raises(FrameworkError) as error:
            asyncio.run(calls.repair_format(response_id, child, [HumanMessage(content="Unchanged fixture context")], [],
                AIMessage(content="{}"), FrameworkError("invalid_model_output", "Invalid fixture output"),
                model_identity="unused", output_limit=128, parameters={}))
    assert error.value.code == "format_repair_exhausted" and calls.rows() == before


def prior_failed_task(repo, original, kind):
    """Persist the independent branch failure already present in attempt15's observation."""
    subject = repo.observe().research[0]["proposal"]["subjects"][0]["subject_id"] if kind in {"candidate", "check_candidate"} else None
    task = original.model_copy(update={"task_id": repo.run_id + ":prior-failed:" + kind, "work_kind": kind,
        "role": "reviewer" if kind == "check_candidate" else "design" if kind == "candidate" else "evidence",
        "subject_id": subject, "package_id": None})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, task.task_id, dump(task)))
    repo.report_failure(task.task_id, "invalid_model_output", "Independent saved branch failure")
    return task


@pytest.mark.parametrize("failed_kind", ["candidate", "check_candidate"])
def test_proposal_failure_does_not_strip_selected_source_rework_binding(tmp_path, monkeypatch, failed_kind):
    repo, original, _, _ = failed_review(tmp_path, proposal=True, accounting=True)
    other = prior_failed_task(repo, original, failed_kind)
    view = repo.observe().research[0]
    offered = view["source_review_feedback"][0]
    assert offered["status"] == "available" and offered["successor_task_ids"] == []
    assert next(s for s in view["proposal"]["subjects"] if s["subject_id"] == other.subject_id)["blocked"]
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]

    def decide(payload):
        selected = next(a for a in payload["legal_actions"] if a.get("work_kind") == "review")
        assert other.task_id in payload["observation"]["blocked_task_ids"]
        return {**selected, "reason": "Choose the offered bound source rework despite the separate candidate failure."}

    monkeypatch.setattr(ProposalFakeModel, "_decision", staticmethod(decide))
    async def no_hook(*_): pass
    async def turn():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, AsyncCalls(repo), saver, no_hook)
            return await graph.ainvoke({"round_index": ordinal}, {"configurable": {"thread_id": "cross-failure-policy"}})
    result = asyncio.run(turn())
    child = repo.task(result["decision"]["task_ids"][0])
    assert repo.package(child).submission_feedback.model_dump(mode="json") == offered["feedback"]
    assert child.budget_scope_id != original.budget_scope_id
    assert child.resources.max_model_calls == offered["remaining"]["model_calls"] == original.resources.max_model_calls - 4
    assert child.resources.max_tool_calls == offered["remaining"]["tool_calls"]
    assert child.resources.budget_usd == .00004
    with repo.workspace.connection() as db:
        scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()
        assert scope["parent_id"] == original.budget_scope_id and scope["limit_microusd"] == 40
    after = repo.observe()
    assert after.research[0]["source_review_feedback"][0]["successor_task_ids"] == [child.task_id]
    assert after.research[0]["source_review_feedback"][0]["status"] == "used"
    assert {original.task_id, other.task_id} <= set(after.blocked_task_ids)
    assert next(s for s in after.research[0]["proposal"]["subjects"] if s["subject_id"] == other.subject_id)["blocked"]
    assert not has_rework(repo)


def test_other_science_failure_still_blocks_source_rework_with_proposal_failure(tmp_path):
    repo, original, _, _ = failed_review(tmp_path, proposal=True)
    candidate = prior_failed_task(repo, original, "check_candidate")
    science = prior_failed_task(repo, original, "extract")
    assert not has_rework(repo)
    before = {t.task_id for t in repo.observe().tasks}
    with pytest.raises(FrameworkError): choose(repo, "review")
    assert {t.task_id for t in repo.observe().tasks} == before
    assert {original.task_id, candidate.task_id, science.task_id} <= set(repo.observe().blocked_task_ids)
