"""Policy-bound evidence work through recorded decisions, tools and agent graphs.

The fixtures assert execution and provenance boundaries, never scientific success.
"""
from __future__ import annotations

import asyncio
import json

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.policy_output import PolicyOutputContract
from edara.framework.domain.science import AtomDraft, ParsedSpan, ReviewItem, ScienceDraft
from edara.framework.providers.science_fake import ScienceFakeModel, visible
from edara.framework.runtime.control import control_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.evidence_work import VERSION
from edara.framework.storage.workspace import Workspace

from test_reread_evidence import rejected_evidence
from test_science_storage import (add_document, authorize, candidate, finish,
    parsed, policy_request, saved, setup_science)
from test_single_action_agent import worker
from test_source_review_rework import choose, failed_review


def enable(repo, *, summarize=False):
    with repo.workspace.transaction() as db:
        settings = json.loads(repo._question(db, "method")["data"])
        settings.update(evidence_work_contract=VERSION, material_coverage_required=True,
            material_protocol={"initial_materials": "retrieved", "supplemental_search": True})
        if summarize:
            settings.update(summary_trigger=4, summary_keep=2)
        db.execute("UPDATE questions SET data=? WHERE run_id=?", (json.dumps(settings), repo.run_id))


def acquire_choice(repo, *, gaps=None, method="reread", targets=()):
    observation = repo.observe()
    action = next(action for action in repo.legal_actions(observation)
                  if action.get("work_kind") == "acquire" and method in action["acquisition_scope"]["methods"])
    gap_ids = list(gaps if gaps is not None else action["acquisition_scope"]["gap_ids"][:1])
    return {"action": "dispatch", "role": action["role"], "work_kind": "acquire",
        "targets": ["method"], "reason": "BOUND_POLICY_PURPOSE: repair the identified source condition.",
        "acquisition": {"gap_ids": gap_ids, "method": method, "target_ids": list(targets),
            "expected_change": "Obtain an independently reviewable source for the exact missing condition."}}


def dispatch_acquire(repo, **kwargs):
    observation = repo.observe()
    value = acquire_choice(repo, **kwargs)
    draft = PolicyOutputContract(repo.legal_actions(observation), observation).validate(value)
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    operation = saved(repo, repo.root_task(), f"evidence-policy/{ordinal}", draft,
                      request=policy_request(repo, ordinal, observation))
    decision = repo.decide(ordinal, draft, observation, operation)
    assert repo.decide(ordinal, draft, observation, operation) == decision
    task = repo.task(decision.task_ids[0])
    if draft.acquisition.method == "external_search":
        assert {"search", "acquire"} <= set(task.allowed_capabilities)
    else:
        assert {"search", "acquire"}.isdisjoint(task.allowed_capabilities)
    return task, decision


def explicit_read(repo, task, span_id, label="reread"):
    repo.record_tool_use(task, task.task_id + "/" + label, "read_span", {"span_id": span_id})
    return repo.read_span(task, span_id)


def report(repo, task, mappings, *, text="The exact evidence gap remains open.", status="evidence_found"):
    return finish(repo, task, ScienceDraft.model_validate({"kind": "acquire", "text": text,
        "gap_results": [{"gap_id": key, "span_ids": list(spans), "status": status,
                         "explanation": "Read these exact passages; independent scientific review is still required."}
                        for key, spans in mappings.items()]}))


def outcome(repo, task):
    return next(row for row in repo.observe().research[0]["acquisition_outcomes"]
                if row["task_id"] == task.task_id)


def assert_review_checklist(repo, task, context):
    package = repo.package(task)
    checklist = context["source_review_checklist"]
    assert len(checklist) == len(package.review_artifact_ids)
    assert {item["artifact_id"] for item in checklist} == set(package.review_artifact_ids)
    artifacts = {item["artifact_id"]: item for item in context["artifacts"]}
    for item in checklist:
        expected = artifacts[item["artifact_id"]]["required_source_span_ids"]
        assert item["required_source_span_ids"] == expected
        assert {source["span_id"] for source in item["source_constraints"]} == set(expected)
        assert len(item["source_constraints"]) == len(expected)
        assert item["rule"]
        for source in item["source_constraints"]:
            original = repo.inspect("span", source["span_id"])["ref"]
            assert source["origin"] == original["origin"]
            assert source["uncertain"] is original["uncertain"]
            assert source["source_view"] == original.get("source_view")
    return checklist


def test_policy_menu_requires_explicit_current_gap_and_method(tmp_path):
    repo = setup_science(tmp_path)
    enable(repo)
    observation = repo.observe()
    actions = repo.legal_actions(observation)
    action = next(action for action in actions if action.get("work_kind") == "acquire")
    assert action["acquisition_scope"]["gap_ids"]
    assert {method for action in actions if action.get("work_kind") == "acquire"
            for method in action["acquisition_scope"]["methods"]} == {"reread", "external_search", "reliable_view"}
    contract = PolicyOutputContract(actions, observation)
    good = acquire_choice(repo, method="external_search")
    assert contract.validate(good).acquisition.method == "external_search"
    missing = {key: value for key, value in good.items() if key != "acquisition"}
    with pytest.raises(FrameworkError) as error:
        contract.validate(missing)
    assert error.value.code == "invalid_model_output"
    foreign = {**good, "acquisition": {**good["acquisition"], "gap_ids": ["foreign-gap"]}}
    with pytest.raises(FrameworkError) as error:
        contract.validate(foreign)
    assert error.value.code == "illegal_action"
    duplicate = {**good, "acquisition": {**good["acquisition"], "gap_ids": good["acquisition"]["gap_ids"] * 2}}
    with pytest.raises(FrameworkError):
        contract.validate(duplicate)


def test_policy_graph_binds_purpose_through_summary_restore_and_actual_requests(tmp_path, monkeypatch):
    repo, doc = rejected_evidence(tmp_path)
    enable(repo, summarize=True)
    gap_id = next(gap["gap_id"] for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"])
    choice = acquire_choice(repo, gaps=(gap_id,), method="external_search", targets=(doc.document_id,))
    monkeypatch.setattr(ScienceFakeModel, "_decision", staticmethod(lambda _: choice))
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]

    async def no_hook(*_):
        pass

    async def turn():
        async with AsyncSqliteSaver.from_conn_string(str(repo.root / "checkpoints.sqlite")) as saver:
            graph = control_graph(repo, AsyncCalls(repo), saver, no_hook)
            return await graph.ainvoke({"round_index": ordinal},
                {"configurable": {"thread_id": "bound-evidence-policy"}})

    selected = asyncio.run(turn())
    task = repo.task(selected["decision"]["task_ids"][0])
    package = repo.package(task)
    intent = package.acquisition_intent
    assert intent["decision_id"] == selected["decision"]["decision_id"]
    assert intent["reason"] == choice["reason"]
    assert intent["request"] == choice["acquisition"]
    assert [gap["gap_id"] for gap in intent["gaps"]] == choice["acquisition"]["gap_ids"]
    assert any(gap["original_review_ids"] for gap in intent["gaps"])
    span_id = doc.spans[0].span_id
    seen = []

    def answer(messages):
        _, context, tools = visible(messages)
        assert context["package"]["acquisition_intent"] == intent
        seen.append(context)
        names = [item["name"] for item in tools]
        if "catalog" not in names:
            return "catalog", {}
        if "read_span" not in names:
            return "read_span", {"span_id": span_id}
        if "locate" not in names:
            return "locate", {"query": "condition"}
        if "artifacts" not in names:
            return "artifacts", {}
        return "ScienceDraft", {"kind": "acquire", "text": "UNFULFILLED_EXTERNAL_SEARCH: only local text was reread.",
            "gap_results": [{"gap_id": key, "span_ids": [span_id], "status": "unresolved",
                "explanation": "No external search was executed; the assigned search remains unfulfilled."}
                for key in choice["acquisition"]["gap_ids"]]}

    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(answer))
    calls = AsyncCalls(repo)
    result = worker(repo, task, calls)
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded" and len(seen) >= 5
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    summaries = [row for row in rows if "/summary/" in row["operation_id"]]
    assert summaries
    assert all(row["request"]["model_identity"] == "edara-working-memory-fake-v4" for row in summaries)
    assert all(any(message["type"] == "human" and
        json.loads(message["data"]["content"])["kind"] == "quoted_working_history"
        for message in row["request"]["messages"]) for row in summaries)
    packets = [json.loads(message["data"]["content"]) for row in rows if row["kind"] == "model"
        for message in row["request"]["messages"] if message["type"] == "human"
        and message["data"]["content"].startswith('{"artifacts"')]
    assert packets and all(packet["package"]["acquisition_intent"] == intent for packet in packets)
    before = calls.rows()
    restored = Workspace(repo.workspace.root).run(repo.run_id)
    assert restored.package(restored.task(task.task_id)) == package
    assert restored.submit(task, worker(restored, task, AsyncCalls(restored))) == receipt
    assert AsyncCalls(restored).rows() == before
    work = outcome(restored, task)
    assert work["method_fulfilled"] is False
    assert work["searches"] == [] and work["explicit_read_span_ids"] == [span_id]
    assert work["report"] == result.draft.text
    assert not restored.observe().research[0]["pending_extract_span_ids"]
    assert all(gap["status"] == "open" for gap in restored.inspect("gap"))
    # Subsequent Policy and author input receive the full report, as work history.
    observation = restored.observe()
    assert "UNFULFILLED_EXTERNAL_SEARCH" in json.dumps(observation.model_dump(mode="json"))


@pytest.mark.parametrize("bad", ["missing", "duplicate", "foreign", "unread"])
def test_acquisition_requires_exact_gap_coverage_and_actual_explicit_reads(tmp_path, bad):
    repo, doc = rejected_evidence(tmp_path)
    enable(repo)
    task, _ = dispatch_acquire(repo, targets=(doc.document_id,))
    gap_id = repo.package(task).gaps[0].gap_id
    span_id = doc.spans[0].span_id
    if bad != "unread":
        explicit_read(repo, task, span_id)
    else:
        # Automatic mandatory delivery is not the executor's selected evidence.
        ContextBuilder(repo).build(task)
    items = [{"gap_id": gap_id, "span_ids": [span_id], "status": "unresolved",
              "explanation": "The source condition remains unresolved."}]
    if bad == "missing":
        items = []
    elif bad == "duplicate":
        items *= 2
    elif bad == "foreign":
        items[0]["gap_id"] = "foreign-gap"
    with pytest.raises(FrameworkError) as error:
        finish(repo, task, ScienceDraft.model_validate({"kind": "acquire", "text": "Incomplete work report.",
                                                      "gap_results": items}))
    assert error.value.code == ("unread_source" if bad == "unread" else "acquisition_coverage")
    assert repo.receipt(task.task_id) is None
    assert not repo.observe().research[0]["acquisition_outcomes"]


def test_gap_mappings_are_not_cross_copied_and_full_results_reach_next_author(tmp_path):
    repo, _ = rejected_evidence(tmp_path)
    enable(repo)
    gaps = [gap["gap_id"] for gap in repo.observe().research[0]["gaps"]
            if gap["status"] == "open" and gap["original_review_ids"]][:2]
    assert len(gaps) == 2
    task, _ = dispatch_acquire(repo, gaps=gaps, method="external_search")
    _, doc, _, _ = add_document(repo, task, candidate("targeted-supplement"), label="targeted-supplement",
        parse=parsed(finding="New independent measurement establishes condition C within the measured setting."))
    first, second = doc.spans[:2]
    explicit_read(repo, task, first.span_id, "first-gap")
    explicit_read(repo, task, second.span_id, "second-gap")
    report(repo, task, {gaps[0]: (first.span_id,), gaps[1]: (second.span_id,)},
           text="DISTINCT_GAP_REPORT: separate passages answer separate evidence requests.")
    work = outcome(repo, task)
    assert work["method_fulfilled"] is True and work["searches"]
    mapped = {item["gap_id"]: item for item in work["gap_results"]}
    assert mapped[gaps[0]]["eligible_extract_span_ids"] == [first.span_id]
    assert mapped[gaps[1]]["eligible_extract_span_ids"] == [second.span_id]
    assert all(item["evidence_change"] for item in mapped.values())
    author = authorize(repo, "extract")
    package = repo.package(author)
    rereads = package.material_coverage["reread_extractions"]
    assert {row["gap"]["gap_id"]: row["span_ids"] for row in rereads} == {
        gaps[0]: [first.span_id], gaps[1]: [second.span_id]}
    assert next(row for row in package.acquisition_outcomes if row["task_id"] == task.task_id) == work
    context = ContextBuilder(repo).build(author)
    assert "DISTINCT_GAP_REPORT" in json.dumps(context)
    assert not any(gap["status"] == "resolved" for gap in repo.inspect("gap"))


def test_repeated_uncertain_text_cannot_become_source_quality_progress(tmp_path):
    repo = setup_science(tmp_path)
    old = authorize(repo, "acquire")
    _, doc, _, _ = add_document(repo, old, parse=parsed(uncertain=True))
    finish(repo, old)
    from test_science_storage import extract, review
    extract(repo)
    reviewer, draft = review(repo, verdict="insufficient")
    finish(repo, reviewer, draft)
    enable(repo)
    gaps = [gap["gap_id"] for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"]][:1]
    task, _ = dispatch_acquire(repo, gaps=gaps, targets=(doc.document_id,))
    before = repo.inspect("span", doc.spans[0].span_id)
    explicit_read(repo, task, doc.spans[0].span_id)
    report(repo, task, {gaps[0]: (doc.spans[0].span_id,)},
           text="The same source text was reread; its original uncertainty has not changed.")
    work = outcome(repo, task)
    assert work["method_fulfilled"] is True
    assert work["gap_results"][0]["eligible_extract_span_ids"] == []
    assert work["gap_results"][0]["evidence_change"] is False
    assert work["gap_results"][0]["source_quality_improved"] is False
    assert repo.inspect("span", doc.spans[0].span_id) == before
    assert not repo.observe().research[0]["pending_extract_span_ids"]
    # The same failed evidence work cannot be renamed into another paid reread.
    reread_scopes = [action["acquisition_scope"] for action in repo.legal_actions(repo.observe())
        if action.get("work_kind") == "acquire" and "reread" in action["acquisition_scope"]["methods"]]
    assert all(gaps[0] not in scope["gap_ids"] for scope in reread_scopes)
    assert any(action.get("work_kind") == "acquire" and "external_search" in action["acquisition_scope"]["methods"]
        and gaps[0] in action["acquisition_scope"]["gap_ids"] for action in repo.legal_actions(repo.observe()))


@pytest.mark.parametrize("retain_uncertain_citation", [False, True])
def test_reliable_view_requires_actual_adoption_and_new_independent_review(tmp_path, retain_uncertain_citation):
    repo = setup_science(tmp_path)
    acquire = authorize(repo, "acquire")
    original = parsed(uncertain=True)
    original_text = original.text[original.spans[0].start:original.spans[0].end]
    start = len(original.text) + 2
    # The parser's geometric/character proof has separate parser tests. This is
    # an explicit fixture view for testing acquisition and scientific consumers.
    digital = ParsedSpan(key="verified-digital", page=1, start=start, end=start + len(original_text),
        origin="digital", source_view={"kind": "fixture-verified-digital", "original_key": "p0", "cell_indices": [0]})
    parse = original.model_copy(update={"text": original.text + "\n\n" + original_text,
        "spans": (*original.spans, digital)})
    _, doc, _, _ = add_document(repo, acquire, parse=parse)
    finish(repo, acquire)
    author = authorize(repo, "extract")
    old_span, good_span = doc.spans[0].span_id, doc.spans[-1].span_id
    repo.read_span(author, old_span)
    atom = AtomDraft(key="conditional-mechanism", mechanism="Method M uses adaptive selection",
        conditions=("condition C",), effect="changes the measured score", limitations=("one setting",), span_ids=(old_span,))
    finish(repo, author, ScienceDraft(kind="extract", text="The original claim still depends on an uncertain source.", atoms=(atom,)))
    reviewer = authorize(repo, "review")
    initial_context = ContextBuilder(repo).build(reviewer)
    initial_checklist = assert_review_checklist(repo, reviewer, initial_context)
    assert all(source["uncertain"] is True for item in initial_checklist for source in item["source_constraints"])
    finish(repo, reviewer, ScienceDraft(kind="review", text="The original source view does not pass the quality gate.",
        reviews=tuple(ReviewItem(artifact_id=key, verdict="insufficient", reason="The cited source is uncertain.",
                                span_ids=(old_span,)) for key in repo.package(reviewer).review_artifact_ids)))
    enable(repo)
    gap = next(gap for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"])
    task, _ = dispatch_acquire(repo, gaps=(gap["gap_id"],), method="reliable_view", targets=(good_span,))
    explicit_read(repo, task, good_span)
    report(repo, task, {gap["gap_id"]: (good_span,)})
    work = outcome(repo, task)
    assert work["method_fulfilled"] is True
    assert work["reliable_view_span_ids"] == [good_span]
    assert work["gap_results"][0]["source_quality_improved"] is True
    assert repo.inspect("span", old_span)["ref"]["uncertain"] is True
    assert {item["verdict"] for item in repo.inspect("review")} == {"insufficient"}
    author = authorize(repo, "extract")
    ContextBuilder(repo).build(author)
    adopted = (old_span, good_span) if retain_uncertain_citation else (good_span,)
    author_report = "Explicitly identify all source views on which this new claim relies."
    finish(repo, author, ScienceDraft(kind="extract", text=author_report,
        atoms=(atom.model_copy(update={"span_ids": adopted}),)))
    independent = authorize(repo, "review")
    context = ContextBuilder(repo).build(independent)
    checklist = assert_review_checklist(repo, independent, context)
    report_entry = next(item for item in context["source_author_reports"] if item["task_id"] == author.task_id)
    assert report_entry["report"] == author_report
    assert "not independent evidence" in report_entry["meaning"]
    constraints = {source["span_id"]: source for item in checklist for source in item["source_constraints"]}
    assert constraints[good_span]["source_view"] == digital.source_view
    assert constraints[good_span]["uncertain"] is False
    if retain_uncertain_citation:
        assert constraints[old_span]["uncertain"] is True
    else:
        assert old_span not in constraints
    package = repo.package(independent)
    assert package.review_artifact_ids
    judgment = ScienceDraft(kind="review", text="The adopted source view independently supports the bounded claim.",
        reviews=tuple(ReviewItem(artifact_id=key, verdict="accepted", reason="Inspected the exact reliable view and the claim boundary.",
                                span_ids=adopted) for key in package.review_artifact_ids))
    if retain_uncertain_citation:
        with pytest.raises(FrameworkError) as error:
            finish(repo, independent, judgment)
        assert error.value.code == "uncertain_source"
        assert {item["verdict"] for item in repo.inspect("review")} == {"insufficient"}
    else:
        finish(repo, independent, judgment)
        assert {item["verdict"] for item in repo.inspect("review")} == {"insufficient", "accepted"}
    assert all(gap["status"] == "open" for gap in repo.inspect("gap"))


def test_exhausted_old_review_does_not_lock_independent_search_or_new_source_review(tmp_path):
    repo, original, draft, old_doc = failed_review(tmp_path)
    child = choose(repo, "review")
    context = ContextBuilder(repo).build(child)
    checklist = assert_review_checklist(repo, child, context)
    assert all(source["uncertain"] is True for item in checklist for source in item["source_constraints"])
    assert context["original_source_review_submission"]["reply"]
    for span_id in repo.package(child).required_span_ids:
        repo.read_span(child, span_id)
    with pytest.raises(FrameworkError) as error:
        finish(repo, child, draft)
    assert error.value.code == "uncertain_source"
    repo.report_failure(child.task_id, error.value.code, str(error.value))
    assert repo.inspect("review") == []
    enable(repo)
    actions = repo.legal_actions(repo.observe())
    assert any(action.get("work_kind") == "acquire" for action in actions)
    assert not any(action.get("work_kind") == "review" for action in actions)
    task, _ = dispatch_acquire(repo, method="external_search")
    _, new_doc, _, _ = add_document(repo, task, candidate("independent-reliable-source"),
        label="independent-reliable-source", parse=parsed(finding="Independent evidence bounds condition C."))
    gap_id = repo.package(task).gaps[0].gap_id
    explicit_read(repo, task, new_doc.spans[0].span_id)
    report(repo, task, {gap_id: (new_doc.spans[0].span_id,)})
    author = authorize(repo, "extract")
    fresh = AtomDraft(key="fresh-source", mechanism="Method M uses adaptive selection",
        conditions=("condition C",), effect="changes the measured score", limitations=("one setting",),
        span_ids=(new_doc.spans[0].span_id,))
    old_copy = fresh.model_copy(update={"key": "renamed-old-scope", "span_ids": (old_doc.spans[0].span_id,)})
    for span_id in (old_doc.spans[0].span_id, new_doc.spans[0].span_id):
        repo.read_span(author, span_id)
    finish(repo, author, ScienceDraft(kind="extract", text="Preserve old drafts and separately cite new reliable material.",
                                    atoms=(fresh, old_copy)))
    reviewer = authorize(repo, "review")
    package = repo.package(reviewer)
    selected = [row for row in repo.artifacts(reviewer) if row["artifact_id"] in package.review_artifact_ids]
    assert selected and {row["data"]["key"] for row in selected} == {"fresh-source"}
    assert package.submission_feedback is None
    assert {original.task_id, child.task_id} <= set(repo.observe().blocked_task_ids)
    assert repo.inspect("review") == []  # New eligibility is not a scientific verdict.


@pytest.mark.parametrize("invalid_report", ["missing", "duplicate", "missing_explanation"])
def test_worker_corrects_gap_report_in_original_tool_loop_and_keeps_every_charge(tmp_path, monkeypatch, invalid_report):
    repo, _ = rejected_evidence(tmp_path)
    enable(repo)
    task, _ = dispatch_acquire(repo, method="external_search")
    assigned = list(repo.package(task).acquisition_intent["request"]["gap_ids"])
    original_tasks = {item.task_id for item in repo.tasks()}
    original_reviews = repo.inspect("review")
    seen_errors = []
    attempts = []

    def answer(messages):
        _, context, tools = visible(messages)
        assert context["package"]["acquisition_intent"]["request"]["gap_ids"] == assigned
        complete = {"kind": "acquire", "text": "No external search was executed; preserve the exact unresolved request.",
            "gap_results": [{"gap_id": key, "span_ids": [], "status": "unable",
                "explanation": "Cannot execute the requested search in this fixture; no new evidence is claimed."}
                for key in assigned]}
        if not attempts:
            broken = {**complete}
            if invalid_report == "missing":
                broken.pop("gap_results")
            elif invalid_report == "duplicate":
                broken["gap_results"] = complete["gap_results"] * 2
            else:
                broken["gap_results"] = [{key: value for key, value in item.items() if key != "explanation"}
                                         for item in complete["gap_results"]]
            attempts.append(broken)
            return "ScienceDraft", broken
        errors = [item for item in tools if item["name"] == "ScienceDraft"]
        assert errors and "not submitted" in str(errors[-1]["content"])
        assert "gap_results" in str(errors[-1]["content"])
        seen_errors.append(errors[-1]["content"])
        attempts.append(complete)
        return "ScienceDraft", complete

    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(answer))
    calls = AsyncCalls(repo)
    result = worker(repo, task, calls)
    receipt = repo.submit(task, result)
    assert receipt.status == "recorded" and len(attempts) == 2 and seen_errors
    assert {item.task_id for item in repo.tasks()} == original_tasks
    assert repo.task(task.task_id).resources == task.resources
    assert repo.inspect("review") == original_reviews
    assert task.task_id not in repo.observe().blocked_task_ids
    rows = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert len(rows) == 2 and all(row["kind"] == "model" and row["send_count"] == 1 for row in rows)
    assert sum(row["cost_microusd"] for row in rows) == 40
    assert rows[0]["response"]["data"]["tool_calls"][0]["args"] == attempts[0]
    assert rows[1]["response"]["data"]["tool_calls"][0]["args"] == attempts[1]
    assert all(row["consumed_by"] for row in rows)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM format_repairs WHERE run_id=? AND task_id=?",
                          (repo.run_id, task.task_id)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM failures WHERE run_id=? AND task_id=?",
                          (repo.run_id, task.task_id)).fetchone()[0] == 0
    assert outcome(repo, task)["method_fulfilled"] is False
    before = calls.rows()
    assert repo.submit(task, worker(repo, task, calls)) == receipt
    assert calls.rows() == before


def test_other_gap_new_material_does_not_refresh_consumed_old_method(tmp_path):
    repo, doc = rejected_evidence(tmp_path)
    enable(repo)
    gaps = [gap["gap_id"] for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"]][:2]
    assert len(gaps) == 2
    first, _ = dispatch_acquire(repo, gaps=(gaps[0],), method="reread")
    explicit_read(repo, first, doc.spans[0].span_id)
    report(repo, first, {gaps[0]: (doc.spans[0].span_id,)}, status="unresolved")
    second, _ = dispatch_acquire(repo, gaps=(gaps[1],), method="external_search")
    _, extra, _, _ = add_document(repo, second, candidate("other-gap-material"), label="other-gap-material",
        parse=parsed(finding="Independent material relevant only to the second explicit evidence gap."))
    explicit_read(repo, second, extra.spans[0].span_id)
    report(repo, second, {gaps[1]: (extra.spans[0].span_id,)})
    second_work = outcome(repo, second)
    assert second_work["gap_results"][0]["evidence_bindings"]
    author = authorize(repo, "extract")
    ContextBuilder(repo).build(author)
    finish(repo, author, ScienceDraft(kind="extract", text="No additional scientific assertion is justified by these new passages."))
    scopes = [action["acquisition_scope"] for action in repo.legal_actions(repo.observe())
              if action.get("work_kind") == "acquire"]
    assert scopes
    assert not any("reread" in scope["methods"] and gaps[0] in scope["gap_ids"] for scope in scopes)
    assert any("external_search" in scope["methods"] and gaps[0] in scope["gap_ids"] for scope in scopes)
    assert outcome(repo, first)["gap_results"][0]["evidence_bindings"] == []


def test_consumed_reliable_view_cannot_count_again_under_another_method(tmp_path):
    repo, _ = rejected_evidence(tmp_path)
    enable(repo)
    gap = next(gap["gap_id"] for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"])
    first, _ = dispatch_acquire(repo, gaps=(gap,), method="external_search")
    base = parsed(finding="A separate reliable view records the explicit source boundary.")
    view = base.spans[0].model_copy(update={"origin": "digital", "source_view": {
        "kind": "fixture-verified-digital", "original_key": "original-p0", "cell_indices": [0]}})
    parse = base.model_copy(update={"spans": (view, *base.spans[1:])})
    _, doc, _, _ = add_document(repo, first, candidate("reliable-view-once"), label="reliable-view-once", parse=parse)
    span_id = doc.spans[0].span_id
    explicit_read(repo, first, span_id)
    report(repo, first, {gap: (span_id,)})
    first_work = outcome(repo, first)
    assert first_work["gap_results"][0]["eligible_extract_span_ids"] == [span_id]
    assert len(first_work["gap_results"][0]["evidence_bindings"]) == 1
    author = authorize(repo, "extract")
    ContextBuilder(repo).build(author)
    finish(repo, author, ScienceDraft(kind="extract", text="The recorded passage is insufficient for a further scientific claim."))
    second, _ = dispatch_acquire(repo, gaps=(gap,), method="reliable_view", targets=(span_id,))
    explicit_read(repo, second, span_id)
    report(repo, second, {gap: (span_id,)})
    repeated = outcome(repo, second)
    assert repeated["method_fulfilled"] is True
    assert repeated["reliable_view_span_ids"] == [span_id]
    assert repeated["gap_results"][0]["eligible_extract_span_ids"] == []
    assert repeated["gap_results"][0]["evidence_bindings"] == []
    assert repeated["gap_results"][0]["evidence_change"] is False
    assert repeated["gap_results"][0]["source_quality_improved"] is False
    assert not repo.observe().research[0]["pending_extract_span_ids"]
    assert all(item["status"] == "open" for item in repo.inspect("gap"))


def test_proposal_context_objects_are_valid_bound_acquisition_targets(tmp_path, monkeypatch):
    from edara.framework.domain.workspace import DecisionDraft
    from edara.framework.providers.proposal_fake import ProposalFakeModel
    from test_proposal_storage import decide_recorded
    from test_scoped_material_coverage import pending_scoped_supplement

    repo, calls, old_grant, candidate_id, _, _ = pending_scoped_supplement(tmp_path, monkeypatch)
    previous = repo.package(old_grant)
    gap = next(gap for gap in previous.gaps if candidate_id in gap.affected_ids and gap.original_review_ids)
    review_id = gap.original_review_ids[0]
    targets = (candidate_id, review_id)
    assert set(targets) <= set(previous.context_artifact_ids)
    assert set(targets).isdisjoint(previous.artifact_ids)
    # Preserve the already-admitted historical task, then let the new contract
    # bind a fresh explicit Policy assignment to the same scientific objects.
    decide_recorded(repo, DecisionDraft(action="cancel", cancel_task_ids=(old_grant.task_id,),
                                       reason="Replace the legacy unstarted grant with an explicit gap-bound assignment."))
    enable(repo)
    task, _ = dispatch_acquire(repo, gaps=(gap.gap_id,), method="external_search", targets=targets)
    package = repo.package(task)
    assert package.acquisition_intent["request"]["target_ids"] == list(targets)
    assert set(targets) <= set(package.context_artifact_ids)
    captured = []

    def answer(messages):
        prompt, context, _ = visible(messages)
        assert prompt["work_kind"] == "acquire"
        assert context["package"]["acquisition_intent"] == package.acquisition_intent
        assert set(targets) <= {record["artifact_id"] for record in context["related_artifacts"]}
        assert all(record["data"] for record in context["related_artifacts"] if record["artifact_id"] in targets)
        captured.append(context)
        return "ScienceDraft", {"kind": "acquire", "text": "The requested external evidence is unavailable in this fixture.",
            "gap_results": [{"gap_id": gap.gap_id, "span_ids": [], "status": "unable",
                "explanation": "Retain the original candidate and comparison question; no new evidence is claimed."}]}

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    result = worker(repo, task, calls)
    assert repo.submit(task, result).status == "recorded"
    assert captured
    assert outcome(repo, task)["method_fulfilled"] is False
    assert repo.task(old_grant.task_id) == old_grant


def test_formal_successor_review_releases_old_invalid_submission_scope(tmp_path):
    repo, original, _, doc = failed_review(tmp_path)
    child = choose(repo, "review")
    result = worker(repo, child, AsyncCalls(repo))
    assert repo.submit(child, result).status == "recorded"
    assert {item.verdict for item in result.draft.reviews} <= {"insufficient", "rejected"}
    formal_reviews = repo.inspect("review")
    assert repo.observe().research[0]["source_review_feedback"][0]["status"] == "handled"
    enable(repo)
    gap_id = next(gap["gap_id"] for gap in repo.observe().research[0]["gaps"] if gap["original_review_ids"])
    supplement, _ = dispatch_acquire(repo, gaps=(gap_id,), method="external_search")
    _, extra, _, _ = add_document(repo, supplement, candidate("formal-review-followup"), label="formal-review-followup")
    explicit_read(repo, supplement, extra.spans[0].span_id)
    report(repo, supplement, {gap_id: (extra.spans[0].span_id,)})
    author = authorize(repo, "extract")
    ContextBuilder(repo).build(author)
    # The selected reviewed gap may belong to another object; this revision
    # deliberately adopts the original atom's citation and must read it too.
    repo.read_span(author, doc.spans[0].span_id)
    revision = AtomDraft(key="old-source-limited-revision", mechanism="Method M uses adaptive selection",
        conditions=("condition C",), effect="The original report describes a conditional effect only",
        limitations=("The original source quality remains insufficient; no stronger claim is justified.",),
        span_ids=(doc.spans[0].span_id,))
    finish(repo, author, ScienceDraft(kind="extract", text="Record a more limited claim while preserving the source-quality objection.",
                                    atoms=(revision,)))
    reviewer = authorize(repo, "review")
    selected = [row for row in repo.artifacts(reviewer) if row["artifact_id"] in repo.package(reviewer).review_artifact_ids]
    assert {row["data"]["key"] for row in selected} == {"old-source-limited-revision"}
    assert repo.package(reviewer).submission_feedback is None
    assert original.task_id in repo.observe().blocked_task_ids
    context = ContextBuilder(repo).build(reviewer)
    checklist = assert_review_checklist(repo, reviewer, context)
    assert all(source["uncertain"] for item in checklist for source in item["source_constraints"])
    # Eligibility for a new independent judgment does not make this source good.
    assert repo.inspect("review") == formal_reviews


def test_historical_failed_review_allows_first_review_without_resetting_source_work(tmp_path):
    from edara.framework.profiles.proposal import profile
    from edara.framework.storage.evidence_work import span_binding
    from edara.framework.storage.proposal_repository import create_proposal_run
    from edara.framework.storage.research_progress import lineage_for

    old, original, _, old_doc = failed_review(tmp_path, proposal=True)
    base = parsed(uncertain=True, version="2")
    body = base.text[base.spans[0].start:base.spans[0].end]
    start = len(base.text) + 2
    view = ParsedSpan(key="new-reliable-view", page=1, start=start, end=start + len(body), origin="digital",
        source_view={"kind": "fixture-verified-digital", "original_key": "p0", "cell_indices": [0]})
    parse = base.model_copy(update={"text": base.text + "\n\n" + body, "spans": (*base.spans, view)})
    enable(old)
    old_gap = next(gap for gap in old.observe().research[0]["gaps"] if not gap["original_review_ids"])
    old_acquire, _ = dispatch_acquire(old, gaps=(old_gap["gap_id"],), method="external_search")
    _, old_view_doc, _, _ = add_document(old, old_acquire, parse=parse)
    explicit_read(old, old_acquire, old_view_doc.spans[-1].span_id)
    report(old, old_acquire, {old_gap["gap_id"]: (old_view_doc.spans[-1].span_id,)})
    old_work = outcome(old, old_acquire)
    assert old_work["gap_results"][0]["evidence_bindings"]
    choose(old, "stop")
    repo = create_proposal_run(old.workspace, "proposal_supported", "proposal",
        settings=profile("proposal_supported"), predecessor_run_id=old.run_id)
    acquire = authorize(repo, "acquire")
    _, doc, _, _ = add_document(repo, acquire, parse=parse)
    finish(repo, acquire)
    assert old_doc.raw.sha256 == doc.raw.sha256
    assert old_doc.spans[0].span_id != doc.spans[0].span_id
    assert span_binding(old_doc, old_doc.spans[0]) == span_binding(doc, doc.spans[0])
    assert span_binding(doc, doc.spans[-1]) != span_binding(old_doc, old_doc.spans[0])
    with repo.workspace.connection() as db:
        assert lineage_for(old, db, "method") == lineage_for(repo, db, "method")
    enable(repo)
    author = authorize(repo, "extract")
    for span_id in (doc.spans[0].span_id, doc.spans[-1].span_id):
        repo.read_span(author, span_id)
    unchanged = AtomDraft(key="renamed-old-source", mechanism="Method M uses adaptive selection",
        conditions=("condition C",), effect="changes the measured score", limitations=("one setting",),
        span_ids=(doc.spans[0].span_id,))
    reliable = unchanged.model_copy(update={"key": "new-reliable-view", "span_ids": (doc.spans[-1].span_id,)})
    finish(repo, author, ScienceDraft(kind="extract", text="Distinguish unchanged uncertain source content from a new reliable view.",
                                    atoms=(unchanged, reliable)))
    records = {row["data"]["key"]: row for row in repo.inspect("artifact") if row["kind"] == "atom"}
    view_state = repo.observe().research[0]
    assert not view_state["unavailable_review_object_ids"]
    reviewer = authorize(repo, "review")
    selected = repo.package(reviewer).review_artifact_ids
    assert set(selected) == {records[key]["artifact_id"] for key in ("renamed-old-source", "new-reliable-view")}
    # First independent review is possible; the original uncertain citation
    # still cannot be accepted merely because a new run was authorized.
    for span_id in repo.package(reviewer).required_span_ids:
        repo.read_span(reviewer, span_id)
    with repo.workspace.connection() as db:
        judgments = tuple(ReviewItem(artifact_id=key, verdict="accepted", reason="Inspect original source quality.",
            span_ids=tuple(repo._artifact_spans(db, key))) for key in selected)
    accepted = ScienceDraft(kind="review", text="Attempt acceptance without changing the source.", reviews=judgments)
    receipt, _ = finish(repo, reviewer, accepted)
    assert receipt.status == "partial"
    assert {row["artifact_id"] for row in repo.inspect("review")} == {records["new-reliable-view"]["artifact_id"]}
    new_gap = next(gap for gap in repo.observe().research[0]["gaps"] if not gap["original_review_ids"])
    reread, _ = dispatch_acquire(repo, gaps=(new_gap["gap_id"],), method="reread", targets=(doc.spans[-1].span_id,))
    package = repo.package(reread)
    history_entry = next(item for item in package.acquisition_intent["previous_attempts"]
                         if item["task_id"] == old_work["task_id"])
    assert history_entry["request"] == old_work["intent"]["request"]
    assert history_entry["method_fulfilled"] == old_work["method_fulfilled"]
    assert history_entry["complete_record"] == "package.acquisition_outcomes by task_id"
    assert old_work in package.acquisition_outcomes
    explicit_read(repo, reread, doc.spans[-1].span_id)
    report(repo, reread, {new_gap["gap_id"]: (doc.spans[-1].span_id,)})
    repeated = outcome(repo, reread)["gap_results"][0]
    assert repeated["gap_binding"] == old_work["gap_results"][0]["gap_binding"]
    assert repeated["eligible_extract_span_ids"] == [] and repeated["evidence_bindings"] == []
    assert repeated["evidence_change"] is False
    assert original.task_id in old.observe().blocked_task_ids
    assert old.inspect("review") == []


def test_host_checkpoints_bound_acquisition_and_replays_without_calls(tmp_path, monkeypatch):
    from edara.framework.runtime.host import run

    repo = setup_science(tmp_path)
    enable(repo)
    choice = acquire_choice(repo, method="external_search")

    def decide(payload):
        observation = payload["observation"]
        if observation["pending_task_ids"]:
            return {"action": "wait", "reason": "Wait for the original bound evidence task."}
        if observation["research"][0].get("acquisition_outcomes"):
            return {"action": "stop", "reason": "This fixture records inability without claiming a complete scientific result."}
        return choice

    def answer(messages):
        prompt, context, _ = visible(messages)
        assert prompt["work_kind"] == "acquire"
        intent = context["package"]["acquisition_intent"]
        assert intent["request"] == choice["acquisition"]
        return "ScienceDraft", {"kind": "acquire", "text": "HOST_BOUND_REPORT: no external evidence is available in this fixture.",
            "gap_results": [{"gap_id": key, "span_ids": [], "status": "unable",
                "explanation": "Retain the original request and unresolved scientific question."}
                for key in intent["request"]["gap_ids"]]}

    monkeypatch.setattr(ScienceFakeModel, "_decision", staticmethod(decide))
    monkeypatch.setattr(ScienceFakeModel, "_science_worker", staticmethod(answer))
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert output["observation"]["stopped"]
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    tasks = [task for task in repo.tasks() if task.work_kind == "acquire"]
    assert len(tasks) == 1
    task = tasks[0]
    assert repo.receipt(task.task_id).status == "recorded"
    work = outcome(repo, task)
    assert work["report"].startswith("HOST_BOUND_REPORT") and work["method_fulfilled"] is False
    assert all(gap["status"] == "open" for gap in repo.inspect("gap"))
    assert repo.inspect("review") == []
    before = calls.rows()
    restored = Workspace(repo.workspace.root).run(repo.run_id)
    replay = asyncio.run(run(restored, AsyncCalls(restored), resume=True))
    assert replay["observation"]["stopped"]
    assert AsyncCalls(restored).rows() == before
    assert restored.package(restored.task(task.task_id)).acquisition_intent == repo.package(task).acquisition_intent
    assert outcome(restored, task) == work
