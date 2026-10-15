"""Blind review challenges are recorded science, never replacement approvals."""
import asyncio
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers.proposal_fake import ProposalFakeModel, _obligation
from edara.framework.providers.science_fake import visible
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.review_pairs import binding, obligations, pair, passed, ready
from test_proposal_storage import proposal_run, BoundaryReached, decide_recorded


@pytest.fixture(scope="module")
def challenged(tmp_path_factory):
    repo = proposal_run(tmp_path_factory.mktemp("blind-challenge"), "proposal_unknown")
    calls = AsyncCalls(repo)
    checked = []
    original_worker = ProposalFakeModel._science_worker

    def worker(messages):
        name, draft = original_worker(messages)
        if name != "ProposalDraft":
            return name, draft
        prompt, context, _ = visible(messages)
        kind, package = prompt["work_kind"], context["package"]
        field = {"check_candidate": "assessment", "compare_candidates": "comparison", "review_proposal": "review"}.get(kind)
        if field is None:
            return name, draft
        marker = "UNSEEN_INITIAL_" + kind
        if package["review_phase"] == "initial":
            if field == "assessment": draft[field]["reason"] += marker
            elif field == "comparison": draft[field]["reasons"].append(marker)
            else: draft[field]["rubrics"][0]["reason"] += marker
        else:
            assert marker not in repr(context)
            if field == "assessment":
                use = draft[field]["conditions"][0]["material_key"]
                draft[field]["obligations"].append(_obligation("challenge-extra", [use], "Measure an additional independently identified condition."))
            elif field == "comparison":
                value = draft[field]
                value["preferred_candidate_id"] = next(key for key in value["candidate_ids"] if key != value["preferred_candidate_id"])
                value["candidate_ids"].reverse()
                value["assessment_ids"].reverse()
        return name, draft

    async def witness(boundary, task_id):
        if boundary != "after_science_commit": return
        task = repo.task(task_id)
        if task.work_kind not in {"check_candidate", "compare_candidates", "review_proposal"} or task.challenge_of:
            return
        with repo.workspace.connection() as db:
            record = next(r for r in repo._head_records(db, task.target_id) if r["task_id"] == task.task_id
                          and r["kind"] in {"assessment", "comparison", "proposal_review"})
            assert not ready(repo, db, record)
            checked.append(record["kind"])
        if task.work_kind == "review_proposal":
            assert repo.observe().research[0]["proposal"]["manifest"]["status"] == "review_incomplete"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ProposalFakeModel, "_science_worker", staticmethod(worker))
        result = asyncio.run(run(repo, calls, hooks=witness))
    assert not repo.observe().blocked_task_ids, result.get("failures")
    assert repo.observe().research[0]["proposal"]["manifest"]["status"] == "accepted"
    assert sorted(checked) == ["assessment", "assessment", "comparison", "proposal_review"]
    return repo, calls


def test_all_three_review_gates_require_one_distinct_blind_challenge(challenged):
    repo, calls = challenged
    challenges = [task for task in repo.tasks() if task.challenge_of]
    assert len(challenges) == 4 and len({task.challenge_of for task in challenges}) == 4
    for task in challenges:
        package = repo.package(task)
        assert task.challenge_of not in package.artifact_ids
        with pytest.raises(FrameworkError, match="outside task authorization"):
            repo.read_artifact(task, task.challenge_of)
        with repo.workspace.connection() as db:
            primary = repo._any_artifact(db, task.challenge_of)
            assert not primary["kind"].endswith("_challenge")
            records = pair(repo, db, primary)
            assert len(records) == 2 and passed(repo, db, primary)
            assert records[0]["current"] and records[1]["current"]
            assert records[0]["family_id"] != records[1]["family_id"]
            assert package.challenge_binding == binding(repo, db, primary)
            assert {read["span_id"] for read in primary["source_reads"]} <= set(package.required_span_ids)
            if primary["kind"] == "comparison":
                assert records[0]["data"]["preferred_candidate_id"] != records[1]["data"]["preferred_candidate_id"]
        wire = json.dumps([row["request"] for row in calls.rows() if row["task_id"] == task.task_id])
        assert "UNSEEN_INITIAL_" + task.work_kind not in wire
        assert all(read["span_id"] in wire and read["text_sha256"] in wire for read in primary["source_reads"])


def test_challenge_obligations_reach_plan_and_terminal_replay_adds_no_calls(challenged):
    repo, calls = challenged
    manifest = repo.observe().research[0]["proposal"]["manifest"]
    assert manifest["challenge_id"] and manifest["validation_obligations"]
    keys = {o["key"] for o in manifest["validation_obligations"]}
    assert "challenge-extra" in keys and len(keys) > 1
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before


def test_colliding_local_obligation_keys_preserve_both_original_definitions():
    a = _obligation("same", ["use"], "condition A")
    b = _obligation("same", ["use"], "condition B")
    records = [{"kind": "assessment", "data": {"obligations": [a]}},
               {"kind": "assessment_challenge", "data": {"obligations": [b]}}]
    before = deepcopy(records)
    merged = obligations(records)
    assert len(merged) == len({o.key for o in merged}) == 2
    assert {o.condition for o in merged} == {"condition A", "condition B"}
    assert records == before


@pytest.mark.parametrize("recommendation", ["select", "revise"])
def test_opposing_comparison_blockers_offer_each_candidates_bound_revision(challenged, recommendation):
    from edara.framework.domain.workspace import Observation
    repo, _ = challenged
    snapshot = repo.observe().model_dump(mode="json")
    snapshot["stopped"] = False
    proposal = snapshot["research"][0]["proposal"]
    proposal["selection"] = None
    reviews = [r for r in proposal["artifacts"] if r["kind"] in {"comparison", "comparison_challenge"} and r["current"]]
    initial = next(r for r in reviews if r["kind"] == "comparison")
    candidates = initial["data"]["candidate_ids"]
    for record, affected in zip(reviews, candidates):
        if record["kind"] == "comparison_challenge": record["data"]["recommendation"] = recommendation
        record["data"]["preferred_candidate_id"] = next(key for key in candidates if key != affected)
        record["data"]["findings"] = [{"key": "same-local-key", "artifact_id": affected,
            "locations": ["mechanism"], "reason": "This candidate has a distinct unresolved alternative explanation.",
            "required_change": "Provide a discriminating observation for the affected mechanism.", "blocking": True}]
    actions = repo.legal_actions(Observation.model_validate(snapshot))
    assert not any(a["action"] == "select" for a in actions)
    repairs = [a for action in actions for a in action.get("assignments", ()) if a["work_kind"] == "revise_candidate"]
    assert {a["input_ids"][0] for a in repairs} == set(candidates)
    assert all({r["artifact_id"] for r in reviews} <= set(a["input_ids"]) for a in repairs)


def test_missing_required_challenge_blocks_export_without_new_calls(challenged, monkeypatch):
    from edara.framework.storage import review_pairs
    from edara.framework.evaluation.proposal import project_proposal
    from test_live_profile import public_case
    repo, calls = challenged
    manifest = next(r for r in repo.inspect("proposal") if r["kind"] == "manifest" and r["current"])
    before = calls.rows()
    original = review_pairs.challenge
    monkeypatch.setattr(review_pairs, "challenge", lambda r, db, review:
                        None if review["kind"] == "proposal_review" else original(r, db, review))
    with pytest.raises(FrameworkError, match="blind challenge"):
        project_proposal(repo, manifest["artifact_id"], public_case(repo.observe().research[0]["proposal"]["problem"]["question"]))
    assert calls.rows() == before


@pytest.mark.parametrize("stale", [False, True])
def test_saved_challenge_response_reopens_without_another_send_or_challenge(tmp_path, stale):
    import aiosqlite
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from edara.framework.runtime.proposal import execute_proposal_worker
    from edara.framework.storage.workspace import Workspace
    from edara.framework.storage.review_pairs import challenge_package
    repo = proposal_run(tmp_path)
    calls = AsyncCalls(repo)
    stopped = []

    async def witness(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "after_worker_result" and task.challenge_of:
            stopped.append(task_id)
            raise BoundaryReached()

    with pytest.raises(BoundaryReached): asyncio.run(run(repo, calls, hooks=witness))
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    task = reopened.task(stopped[0])
    before = AsyncCalls(reopened).rows()

    async def recover():
        async with aiosqlite.connect(reopened.root / "checkpoints.sqlite") as connection:
            saver = AsyncSqliteSaver(connection, serde=JsonPlusSerializer(
                allowed_msgpack_modules=[("edara.framework.domain.proposal", "ProposalDraft")]))
            return await execute_proposal_worker(task, reopened, AsyncCalls(reopened), saver)

    result = asyncio.run(recover())
    assert AsyncCalls(reopened).rows() == before
    if stale:
        from test_proposal_storage import reparse_saved_source
        original_package = reopened.package(task)
        reparse_saved_source(reopened, AsyncCalls(reopened))
        assert reopened.package(task) == original_package  # Historical audit remains possible.
        with reopened.workspace.connection() as db:
            with pytest.raises(FrameworkError) as error:
                reopened.check_dispatch_dependencies(db, task)
        assert error.value.code == "stale_dependency"
        reopened.report_failure(task.task_id, error.value.code, str(error.value))
        assert reopened.receipt(task.task_id).status == "stale"
        assert task.task_id not in reopened.observe().blocked_task_ids
        assert reopened.package(task) == original_package
        return
    assert reopened.submit(task, result).status == "recorded"
    assert len([t for t in reopened.tasks() if t.challenge_of == task.challenge_of]) == 1
    with reopened.workspace.connection() as db:
        with pytest.raises(FrameworkError, match="already been assigned"):
            challenge_package(reopened, db, task.model_copy(update={"task_id": "another-challenge"}))


def test_challenge_objection_is_actionable_and_never_overwrites_initial_pass(tmp_path, monkeypatch):
    repo, calls = proposal_run(tmp_path), None
    calls = AsyncCalls(repo)
    original = ProposalFakeModel._science_worker
    observed = []

    def worker(messages):
        name, draft = original(messages)
        _, context, _ = visible(messages)
        if name == "ProposalDraft" and draft["kind"] == "review_proposal":
            value = draft["review"]
            challenged = context["package"]["review_phase"] == "challenge"
            value["findings"].append({"key": "challenge-feedback", "artifact_id": value["plan_id"],
                "locations": ["stopping_rules"], "reason": "Independent fixture identifies a missing stopping condition." if challenged else "Initial fixture regards the limitation as nonblocking.",
                "required_change": "Specify the stopping condition.", "criterion_id": "val-02", "blocking": challenged})
            if challenged: next(r for r in value["rubrics"] if r["criterion_id"] == "val-02")["rating"] = "major_gap"
        return name, draft

    async def witness(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "after_science_commit" and task.work_kind == "review_proposal" and task.challenge_of:
            observed.append(task)
            raise BoundaryReached()

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(worker))
    with pytest.raises(BoundaryReached): asyncio.run(run(repo, calls, hooks=witness))
    task = observed[0]
    view = repo.observe().research[0]["proposal"]
    assert view["manifest"]["status"] == "open_issues"
    assert view["manifest"]["open_findings"] == ["challenge-feedback"]
    records = {r["artifact_id"]: r for r in view["artifacts"]}
    assert not any(f["blocking"] for f in records[task.challenge_of]["data"]["findings"])
    assert any(a["work_kind"] == "revise_proposal" and view["manifest"]["challenge_id"] in a["input_ids"]
               for action in repo.legal_actions(repo.observe()) for a in action.get("assignments", ()))
    assert not repo.observe().blocked_task_ids
    # The Policy remains free to stop with an honestly open, complete review.
    from edara.framework.domain.workspace import DecisionDraft
    from edara.framework.evaluation.proposal import project_proposal
    from test_live_profile import public_case
    revise = next(action for action in repo.legal_actions(repo.observe()) if any(
        a["work_kind"] == "revise_proposal" for a in action.get("assignments", ())))
    decision = decide_recorded(repo, DecisionDraft.model_validate({**revise, "reason": "Address the precise challenge finding"}))
    revision_task = repo.task(decision.task_ids[0])
    package = repo.package(revision_task)
    same_local = [f for f in package.review_findings if package.finding_sources[f.key]["original_key"] == "challenge-feedback"]
    assert len(same_local) == len({f.key for f in same_local}) == 2
    assert {f.blocking for f in same_local} == {True, False}
    assert {key for f in same_local for key in package.finding_sources[f.key]["review_ids"]} == {
        task.challenge_of, view["manifest"]["challenge_id"]}
    decide_recorded(repo, DecisionDraft(action="cancel", cancel_task_ids=(revision_task.task_id,), reason="Stop this fixture with complete unresolved findings"))
    decide_recorded(repo, DecisionDraft(action="stop", reason="Preserve the challenge finding for external evaluation"))
    manifest = next(r for r in repo.inspect("proposal") if r["kind"] == "manifest" and r["current"])
    projection = project_proposal(repo, manifest["artifact_id"], public_case(view["problem"]["question"]))
    assert projection["eligibility"] == {"status": "open_issues", "complete_final_review": True}
    assert "challenge-feedback" not in json.dumps(projection["motivation"])
