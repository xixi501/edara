"""Author correction preserves source judgments, frozen grants and cumulative work."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.science_output import draft_schema, validate_draft
from edara.framework.domain.workspace import DecisionDraft, Quote
from edara.framework.runtime.science import validate_batch
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_sources import digest
from edara.framework.storage.workspace import Workspace, dump
from test_proposal_storage import proposal_run
from test_science_storage import authorize, add_document, candidate, parsed, finish, extract, review, saved, policy_request
from test_single_action_agent import worker


def failed_synthesis(tmp_path=None, *, repo=None, wording="Rejected source mechanism is adopted as supported."):
    repo = repo or proposal_run(tmp_path)
    acquisition = authorize(repo, "acquire")
    _, good, _, _ = add_document(repo, acquisition, candidate("good"), label="good")
    _, bad, _, _ = add_document(repo, acquisition, candidate("bad"), label="bad", parse=parsed(uncertain=True))
    finish(repo, acquisition)
    extract(repo, document=good)
    extract(repo, document=bad)
    uncertain = {span.span_id for span in bad.spans}
    blocked = set()
    while repo.observe().research[0]["review_pending"]:
        reviewer, draft = review(repo)
        with repo.workspace.connection() as db:
            blocked.update(item.artifact_id for item in draft.reviews if repo._artifact_spans(db, item.artifact_id) & uncertain)
        draft = draft.model_copy(update={"reviews": tuple(item.model_copy(update={
            "verdict": "insufficient" if item.artifact_id in blocked else "accepted",
            "reason": "Original source positions remain uncertain" if item.artifact_id in blocked else "Independent reliable source support"})
            for item in draft.reviews)})
        finish(repo, reviewer, draft)
    original = authorize(repo, "synthesize")
    ContextBuilder(repo).build(original)
    bad_draft = ScienceDraft(kind="synthesize", text=wording,
        artifact_ids=repo.package(original).artifact_ids, conclusion="supported")
    with pytest.raises(FrameworkError) as failure:
        finish(repo, original, bad_draft)
    assert failure.value.code == "unreviewed_evidence"
    repo.report_failure(original.task_id, failure.value.code, str(failure.value))
    return repo, original, bad_draft, blocked


def decide(repo, action, child=None):
    observed = repo.observe()
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    draft = (DecisionDraft(action="dispatch", role="evidence", work_kind="synthesize", targets=("method",),
        reason="Rewrite the author draft against its original independent objections.") if action == "synthesize" else
        DecisionDraft(action="cancel", cancel_task_ids=(child.task_id,), reason="Preserve the unused correction.") if action == "cancel" else
        DecisionDraft(action="stop", reason="Preserve unresolved source-quality gaps."))
    call = saved(repo, repo.root_task(), f"correction-policy/{ordinal}", draft, request=policy_request(repo, ordinal, observed))
    result = repo.decide(ordinal, draft, observed, call)
    return repo.task(result.task_ids[0]) if result.task_ids else result


@pytest.mark.parametrize("action", ["synthesize", "stop"])
def test_policy_can_choose_bound_author_correction_or_stop(tmp_path, action):
    repo, original, draft, blocked = failed_synthesis(tmp_path)
    menu = repo.legal_actions(repo.observe())
    assert {item["action"] for item in menu} == {"dispatch", "stop"}
    assert all(item.get("work_kind") in {None, "synthesize"} for item in menu)
    result = decide(repo, action)
    assert original.task_id in repo.observe().blocked_task_ids
    if action == "synthesize":
        package = repo.package(result)
        assert result.role == "evidence" and result.work_kind == "synthesize"
        assert package.author_feedback.original_payload == draft.model_dump(mode="json")
        assert set(package.author_feedback.ineligible_artifact_ids) == blocked
        assert package.author_feedback.original_reviews
        assert package.synthesis_feedback is None
        assert package.submission_feedback is None
        assert set(package.eligible_evidence_ids) < set(package.artifact_ids)
        with repo.workspace.connection() as db:
            original_json = json.loads(db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?",
                (repo.run_id, original.task_id)).fetchone()[0])
        assert package.author_feedback.original_package_sha256 == digest(original_json)
    else:
        assert repo.observe().stopped


@pytest.mark.parametrize("kind", ["synthesize", "resolve_gap"])
def test_output_contract_separates_read_permission_from_adoptable_evidence(tmp_path, kind):
    repo, original, draft, blocked = failed_synthesis(tmp_path)
    package = repo.package(original)
    task = original.model_copy(update={"work_kind": kind})
    schema = draft_schema(kind, eligible_evidence_ids=package.eligible_evidence_ids)
    assert set(schema["properties"]["artifact_ids"]["items"]["enum"]) == set(package.eligible_evidence_ids)
    with pytest.raises(FrameworkError) as error:
        validate_draft(draft.model_copy(update={"kind": kind}), task, eligible_evidence_ids=package.eligible_evidence_ids)
    assert error.value.code == "unreviewed_evidence"
    if kind == "synthesize":
        with pytest.raises(FrameworkError) as runtime_error:
            validate_batch(AIMessage(content="", tool_calls=[{"id": "bad", "name": "ScienceDraft",
                "args": draft.model_dump(mode="json")}]), original, repo)
        assert runtime_error.value.code == "unreviewed_evidence"
    assert blocked <= {item["artifact_id"] for item in repo.artifacts(original)}


def test_actual_worker_rewrites_with_original_feedback_and_keeps_gaps_after_summary_and_replay(tmp_path, monkeypatch):
    from edara.framework.providers.proposal_fake import ProposalFakeModel
    from edara.framework.providers.science_fake import visible, _outputs
    original_worker = ProposalFakeModel._science_worker
    def reread_before_writing(messages):
        _, context, tools = visible(messages)
        if context.get("package", {}).get("author_feedback") and not _outputs(tools, "artifacts"):
            return "artifacts", {}
        if context.get("package", {}).get("author_feedback") and not _outputs(tools, "catalog"):
            return "catalog", {}
        return original_worker(messages)
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(reread_before_writing))
    repo, original, draft, blocked = failed_synthesis(tmp_path)
    reviews, gaps = repo.inspect("review"), repo.inspect("gap")
    old_calls = AsyncCalls(repo).rows()
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings.update(summary_trigger=2, summary_keep=1)
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (dump(settings), repo.run_id))
    child = decide(repo, "synthesize")
    calls = AsyncCalls(repo)
    result = worker(repo, child, calls)
    assert result.draft.text != draft.text
    assert set(result.draft.artifact_ids) <= set(repo.package(child).eligible_evidence_ids)
    receipt = repo.submit(child, result)
    assert receipt.status == "recorded"
    assert repo.inspect("review") == reviews and repo.inspect("gap") == gaps
    assert repo.observe().research[0]["author_feedback"][0]["status"] == "handled"
    assert original.task_id in repo.observe().blocked_task_ids
    assert any(item.get("assignments") or item.get("work_kind") in {"acquire", "resolve_gap"}
               for item in repo.legal_actions(repo.observe()))
    rows = [row for row in calls.rows() if row["task_id"] == child.task_id]
    summaries = [row for row in rows if "/summary/" in row["operation_id"]]
    assert summaries and all(row["request"]["model_identity"] == "edara-working-memory-fake-v4" for row in summaries)
    packets = [json.loads(message["data"]["content"]) for row in rows for message in row["request"].get("messages", ())
        if message["type"] == "human" and message["data"]["content"].startswith('{"artifacts"')]
    assert packets and all(packet["package"]["author_feedback"] == repo.package(child).author_feedback.model_dump(mode="json") for packet in packets)
    assert all(packet["package"]["eligible_evidence_ids"] == list(repo.package(original).eligible_evidence_ids) for packet in packets)
    before = calls.rows()
    assert repo.submit(child, worker(repo, child, AsyncCalls(repo))) == receipt
    assert calls.rows() == before
    assert all(row in calls.rows() for row in old_calls)
    # Historical handling survives unrelated later evidence revisions.
    with repo.workspace.transaction() as db:
        db.execute("UPDATE questions SET evidence_revision=evidence_revision+1 WHERE run_id=?", (repo.run_id,))
    assert repo.observe().research[0]["author_feedback"][0]["status"] == "handled"


def test_repeated_same_defect_in_successor_and_another_run_is_not_another_draw(tmp_path):
    repo, original, draft, _ = failed_synthesis(tmp_path)
    child = decide(repo, "synthesize")
    ContextBuilder(repo).build(child)
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, child, draft.model_copy(update={"text": "New wording does not make this evidence eligible."}))
    repo.report_failure(child.task_id, rejected.value.code, str(rejected.value))
    assert repo.legal_actions(repo.observe()) == [{"action": "stop"}]
    decide(repo, "stop")
    later = repo.workspace.create_run("proposal_supported", "proposal")
    failed_synthesis(repo=later, wording="Another run and another author label retain the same adoption defect.")
    assert later.legal_actions(later.observe()) == [{"action": "stop"}]


@pytest.mark.parametrize("change", ["evidence", "missing_contract", "unknown"])
def test_changed_or_unsettled_inputs_do_not_silently_gain_correction(tmp_path, change):
    repo, original, _, _ = failed_synthesis(tmp_path)
    if change == "unknown":
        ledger = ResourceLedger(repo)
        ledger.prepare(original.task_id + "/unknown", original, {"fixture": True})
        assert ledger.claim(original.task_id + "/unknown").status == "granted"
        before = ledger.rows()
        assert repo.legal_actions(repo.observe()) == [{"action": "stop"}]
        assert ledger.rows() == before
        return
    child = decide(repo, "synthesize")
    with repo.workspace.transaction() as db:
        if change == "evidence":
            db.execute("UPDATE questions SET evidence_revision=evidence_revision+1 WHERE run_id=?", (repo.run_id,))
        else:
            row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, child.task_id)).fetchone()
            package = json.loads(row[0]); package["eligible_evidence_ids"] = None
            db.execute("UPDATE packages SET data=? WHERE run_id=? AND task_id=?", (dump(package), repo.run_id, child.task_id))
    with pytest.raises(FrameworkError) as error:
        ResourceLedger(repo).prepare(child.task_id + "/must-not-send", child, {"fixture": True})
    assert error.value.code == ("stale_dependency" if change == "evidence" else "invalid_evidence_contract")


def test_correction_inherits_calls_tools_money_and_consumed_format_repair(tmp_path, monkeypatch):
    repo, original, _, _ = failed_synthesis(tmp_path)
    ledger = ResourceLedger(repo)
    saved(repo, original, "memory", {"notes": []}, kind="summary")
    repo.record_tool_use(original, original.task_id + "/tool", "artifacts", {})
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO format_repairs VALUES (?,?,?,?,?)", (repo.run_id, original.task_id,
            original.task_id + "/old-repair", original.task_id + "/old-invalid", "{}"))
    child = decide(repo, "synthesize")
    assert child.resources.max_model_calls == original.resources.max_model_calls - 2
    assert child.resources.max_tool_calls == original.resources.max_tool_calls - 1
    with repo.workspace.connection() as db:
        scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()
        assert scope["parent_id"] == original.budget_scope_id
        assert scope["call_limit"] == child.resources.max_model_calls
        parent = db.execute("SELECT limit_microusd FROM scopes WHERE scope_id=?", (original.budget_scope_id,)).fetchone()[0]
        used = db.execute("SELECT COALESCE(SUM(o.cost),0)+COALESCE(SUM(o.hold),0) FROM operations o "
            "JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?", (original.budget_scope_id,)).fetchone()[0]
        assert scope["limit_microusd"] == parent - used
    ledger.prepare(child.task_id + "/over-budget", child, {}, Quote(cost_bound_microusd=scope["limit_microusd"] + 1))
    assert ledger.claim(child.task_id + "/over-budget").status == "waiting"
    response_id = saved(repo, child, "invalid-output", ScienceDraft(kind="synthesize", text="Unchanged saved object"))
    calls = AsyncCalls(repo); before = calls.rows()
    with monkeypatch.context() as context:
        context.setitem(repo.workspace.identity, "mode", "live")
        with pytest.raises(FrameworkError) as error:
            asyncio.run(calls.repair_format(response_id, child, [HumanMessage(content="Original context")], [],
                AIMessage(content="{}"), FrameworkError("invalid_model_output", "invalid fixture"),
                model_identity="unused", output_limit=128, parameters={}))
    assert error.value.code == "format_repair_exhausted" and calls.rows() == before


@pytest.mark.parametrize("other_failure", [False, True])
def test_handled_synthesis_does_not_block_later_source_review_correction(tmp_path, other_failure):
    from test_source_review_rework import prior_failed_task
    repo, original, _, _ = failed_synthesis(tmp_path)
    child = decide(repo, "synthesize")
    ContextBuilder(repo).build(child)
    finish(repo, child, ScienceDraft(kind="synthesize", text="Only the independently accepted evidence supports this bounded anchor; source gaps remain.",
        artifact_ids=repo.package(child).eligible_evidence_ids, conclusion="unknown"))
    # A new source version starts later source work, leaving the successful
    # correction and its old failed draft unchanged as historical records.
    with repo.workspace.transaction() as db:
        db.execute("UPDATE questions SET evidence_revision=evidence_revision+1 WHERE run_id=?", (repo.run_id,))
    acquisition = authorize(repo, "acquire")
    _, document, _, _ = add_document(repo, acquisition, candidate("later"), label="later", parse=parsed(uncertain=True))
    finish(repo, acquisition)
    extract(repo, document=document)
    reviewer, draft = review(repo)
    with pytest.raises(FrameworkError) as rejected:
        finish(repo, reviewer, draft)
    repo.report_failure(reviewer.task_id, rejected.value.code, str(rejected.value))
    assert rejected.value.code == "uncertain_source"
    if other_failure:
        prior_failed_task(repo, reviewer, "extract")
    menu = repo.legal_actions(repo.observe())
    assert any(item.get("work_kind") == "review" for item in menu) is (not other_failure)
    assert repo.observe().research[0]["author_feedback"][0]["status"] == "handled"
    if not other_failure:
        successor = authorize(repo, "review")
        assert repo.package(successor).submission_feedback.original_task_id == reviewer.task_id
        assert repo.package(successor).synthesis_feedback is None
    else:
        assert menu == [{"action": "stop"}]
