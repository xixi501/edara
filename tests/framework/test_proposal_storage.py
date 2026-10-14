"""Proposal boundaries exercised with recorded framework work and immutable facts."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, message_to_dict, messages_to_dict

from edara.framework.context import ContextBuilder
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import ProposalDraft, ProposalResult
from edara.framework.domain.workspace import DecisionDraft
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace


class BoundaryReached(BaseException):
    pass


def proposal_run(tmp_path, name="proposal_supported", limit=100000):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("proposal", limit)
    workspace.configure_account("fake")
    return workspace.create_run(name, "proposal")


def completed(tmp_path, name="proposal_supported"):
    repo = proposal_run(tmp_path, name)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert output["observation"]["stopped"], output
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    return repo, calls, output


def pending_candidate(tmp_path, work_kind="candidate"):
    """Return an actual completed worker response before its scientific submit."""
    repo = proposal_run(tmp_path)
    calls = AsyncCalls(repo)
    selected = []

    async def exercise():
        hold_second = asyncio.Event()

        async def hook(boundary, task_id):
            task = repo.task(task_id)
            if task.work_kind != work_kind:
                return
            if boundary == "before_worker":
                if not selected:
                    selected.append(task)
                elif task.task_id != selected[0].task_id:
                    await hold_second.wait()
            if boundary == "after_worker_result" and task.task_id == selected[0].task_id:
                raise BoundaryReached()

        with pytest.raises(BoundaryReached):
            await run(repo, calls, hooks=hook)

    asyncio.run(exercise())
    task = selected[0]
    rows = [r for r in calls.rows() if r["task_id"] == task.task_id and r["response"]]
    raw = next(call["args"] for row in reversed(rows)
               for call in row["response"]["data"].get("tool_calls", ())
               if call["name"] == "ProposalDraft")
    result = ProposalResult(draft=ProposalDraft.model_validate(raw),
        read_set=repo.science_reads(task.task_id), artifact_read_set=repo.proposal_reads(task.task_id),
        call_ids=calls.ids(task.task_id))
    assert repo.receipt(task.task_id) is None
    return repo, task, calls, result


def decide_recorded(repo, draft):
    """Record the actual Policy input and response before testing its admission."""
    observation = repo.observe()
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    task = repo.root_task()
    context = {"role": "policy", "goal": task.goal, "round_index": ordinal,
               "observation": observation.model_dump(mode="json"),
               "legal_actions": repo.legal_actions(observation)}
    operation = task.task_id + f"/acceptance-decision/{ordinal}"
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, task, {"messages": messages_to_dict([
        HumanMessage(content=json.dumps(context, sort_keys=True))])})
    assert ledger.claim(operation).status == "granted"
    ledger.receive(operation, message_to_dict(AIMessage(content=draft.model_dump_json(),
        response_metadata={"simulation_cost_microusd": 20})), 20)
    return repo.decide(ordinal, draft, observation, operation)


def record_test_judgment(repo, task, result, draft):
    """An explicit adversarial Reviewer reply uses the real recording boundary."""
    context = ContextBuilder(repo).build(task)
    operation = task.task_id + "/acceptance-judgment"
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, task, {"messages": messages_to_dict([
        HumanMessage(content=json.dumps(context, sort_keys=True))])})
    assert ledger.claim(operation).status == "granted"
    ledger.receive(operation, message_to_dict(AIMessage(content=draft.model_dump_json(),
        response_metadata={"simulation_cost_microusd": 20})), 20)
    return result.model_copy(update={"draft": draft, "call_ids": (*result.call_ids, operation)})


@pytest.mark.parametrize("work_kind", ["candidate", "review_proposal"])
def test_cancel_after_final_response_rejects_submission_and_preserves_cost(tmp_path, work_kind):
    repo, task, calls, result = pending_candidate(tmp_path, work_kind)
    original_calls = [row for row in calls.rows() if row["task_id"] == task.task_id]
    assert original_calls and all(row["response"] and row["cost_microusd"] > 0 for row in original_calls)
    decide_recorded(repo, DecisionDraft(action="cancel", cancel_task_ids=(task.task_id,),
        reason="Cancel this exact task after its final response has been durably received"))
    before = repo.inspect("proposal")
    receipt = repo.submit(task, result)
    assert receipt.status == "rejected"
    assert repo.blobs.get(receipt.content) == result.draft.model_dump(mode="json")
    assert repo.inspect("proposal") == before
    assert repo.submit(task, result) == receipt
    assert repo.inspect("proposal") == before
    for original in original_calls:
        after = ResourceLedger(repo).row(original["operation_id"])
        assert after["response"] == original["response"]
        assert after["send_count"] == original["send_count"] == 1
        assert after["cost_microusd"] == original["cost_microusd"]
        assert after["consumed_by"] == (receipt.commit_id,)


def test_complete_comparison_can_request_source_bound_supplement_after_synthesis(tmp_path):
    repo, task, _, result = pending_candidate(tmp_path, "compare_candidates")
    assert repo.observe().research[0]["synthesis_current"]
    comparison = result.draft.comparison
    affected = comparison.candidate_ids[0]
    finding = {"key": "compare-measurement-gap", "artifact_id": affected,
        "locations": ["material_uses.0.claim"], "reason": "The compared claims lack a common measurement calibration source.",
        "required_change": "Retrieve evidence about whether the score measurement is comparable in the target condition C.",
        "required_action": "supplement", "blocking": True}
    value = result.draft.model_dump(mode="json")
    value["comparison"].update({
        "recommendation": "supplement", "preferred_candidate_id": None,
        "findings": [finding], "reasons": [finding["reason"]]})
    draft = ProposalDraft.model_validate(value)
    submitted = record_test_judgment(repo, task, result, draft)
    assert repo.submit(task, submitted).status == "recorded"
    saved = repo.inspect("comparison")[-1]
    observed = repo.observe()
    assert observed.research[0]["synthesis_current"]
    legal = repo.legal_actions(observed)
    acquisition = next(a for a in legal if a.get("action") == "dispatch" and a.get("work_kind") == "acquire")
    decision = decide_recorded(repo, DecisionDraft.model_validate({**acquisition,
        "reason": "Address the exact jointly reviewed measurement gap"}))
    supplement = repo.task(decision.task_ids[0])
    context = ContextBuilder(repo).build(supplement)
    package = repo.package(supplement)
    assert saved["artifact_id"] in package.context_artifact_ids
    gaps = [g for g in package.gaps if affected in g.affected_ids]
    assert gaps and any(finding["required_change"] in (gap.needed_fact + gap.description) for gap in gaps)
    original = next(a for a in context["related_artifacts"] if a["artifact_id"] == saved["artifact_id"])
    assert original["data"]["findings"][0]["reason"] == finding["reason"]
    assert original["data"]["findings"][0]["required_change"] == finding["required_change"]
    assert saved["artifact_id"] in {reading.artifact_id for reading in repo.proposal_reads(supplement.task_id)}


def test_new_joint_comparison_finding_blocks_only_the_affected_selection(tmp_path):
    repo, task, _, result = pending_candidate(tmp_path, "compare_candidates")
    comparison = result.draft.comparison
    affected, eligible = comparison.candidate_ids
    finding = {"key": "new-comparison-objection", "artifact_id": affected,
        "locations": ["alternative_explanations"], "reason": "The first candidate cannot yet distinguish the stated alternative explanation.",
        "required_change": "Provide a discriminating observation for that candidate before selection.", "blocking": True}
    value = result.draft.model_dump(mode="json")
    value["comparison"].update({"preferred_candidate_id": eligible, "findings": [finding]})
    draft = ProposalDraft.model_validate(value)
    assert repo.submit(task, record_test_judgment(repo, task, result, draft)).status == "recorded"
    saved = repo.inspect("comparison")[-1]
    choices = [a for a in repo.legal_actions(repo.observe()) if a.get("action") == "select"]
    assert any(a["selected_candidate_id"] == eligible for a in choices)
    assert all(a["selected_candidate_id"] != affected for a in choices)
    with pytest.raises(FrameworkError):
        decide_recorded(repo, DecisionDraft(action="select", comparison_id=saved["artifact_id"],
            selected_candidate_id=affected, reason="Attempt to select the newly blocked version"))
    assert repo.inspect("selection") == []


def test_selected_exact_version_and_original_conditions_are_preserved(tmp_path):
    repo, calls, output = completed(tmp_path, "proposal_second_candidate")
    candidates = repo.inspect("candidate")
    assert len(candidates) == 2
    assert len({c["subject_id"] for c in candidates}) == 2
    tasks = [repo.task(c["task_id"]) for c in candidates]
    assert tasks[0].task_id != tasks[1].task_id
    assert repo.package(tasks[0]).evidence_view == repo.package(tasks[1]).evidence_view
    assert repo.package(tasks[0]).design_brief != repo.package(tasks[1]).design_brief
    for candidate, task in zip(candidates, tasks):
        assert repo.proposal_reads(task.task_id)
        for use in candidate["bound_materials"]:
            original = repo.read_artifact(task, use["atom_id"])
            assert use["original_conditions"] == original["data"]["conditions"]
            assert use["original_limitations"] == original["data"]["limitations"]
    selection = repo.inspect("selection")[-1]
    selected = next(c for c in candidates if c["artifact_id"] == selection["data"]["candidate_id"])
    assert selected["subject_id"].endswith(":1")
    comparison = repo.inspect("comparison")[-1]
    assert selection["data"]["comparison_id"] == comparison["artifact_id"]
    assert set(comparison["data"]["candidate_ids"]) == {c["artifact_id"] for c in candidates}
    downstream = [a for a in repo.inspect("proposal") if a["kind"] in {"method", "plan", "proposal_review"}]
    assert downstream and all(a["data"]["candidate_id"] == selected["artifact_id"] for a in downstream)
    manifest = output["observation"]["research"][0]["proposal"]["manifest"]
    assert manifest["status"] == "accepted"
    assert manifest["experiment_status"] == output["experiment_status"] == "not_run"
    assert not output["observation"]["jobs"]
    assert all(row["send_count"] == 1 for row in calls.rows())


def test_author_cannot_self_review_or_claim_an_unread_dependency(tmp_path):
    repo, task, calls, result = pending_candidate(tmp_path)
    before = repo.inspect("proposal")
    forged = result.model_copy(update={"artifact_read_set": ()})
    with pytest.raises(FrameworkError, match="actual delivered material"):
        repo.submit(task, forged)
    review = ProposalDraft(kind="check_candidate", text="Author attempts self-approval", assessment={
        "candidate_id": "invented", "conditions": [], "interactions": [], "reason": "approved"})
    with pytest.raises(FrameworkError, match="independent review responsibilities"):
        repo.submit(task, result.model_copy(update={"draft": review}))
    assert repo.receipt(task.task_id) is None
    assert repo.inspect("proposal") == before
    assert all(not row["consumed_by"] for row in calls.rows() if row["task_id"] == task.task_id)
    receipt = repo.submit(task, result)
    after = repo.inspect("proposal")
    assert receipt.status == "recorded"
    assert repo.submit(task, result) == receipt
    assert repo.inspect("proposal") == after


@pytest.mark.parametrize("tamper", ["artifact_body", "bound_conditions", "span_body", "task_package"])
def test_actual_request_cannot_fake_full_material_coverage(tmp_path, tamper):
    repo, task, calls, result = pending_candidate(tmp_path)
    context = deepcopy(ContextBuilder(repo).build(task))
    if tamper == "artifact_body":
        context["artifacts"][0]["data"] = {"omitted": "Actual content was withheld"}
    elif tamper == "bound_conditions":
        context["artifacts"][0]["bound_materials"] = [{"original_conditions": []}]
    elif tamper == "span_body":
        context["mandatory_spans"][0]["text"] = "Source body was replaced"
    else:
        context["package"]["problem"]["question"] = "An unauthorized replacement question"
    operation = task.task_id + "/tampered-request"
    ledger = ResourceLedger(repo)
    ledger.prepare(operation, task, {"messages": messages_to_dict([
        HumanMessage(content=json.dumps(context, sort_keys=True))])})
    assert ledger.claim(operation).status == "granted"
    ledger.receive(operation, message_to_dict(AIMessage(content=result.draft.model_dump_json(),
        response_metadata={"simulation_cost_microusd": 20})), 20)
    bad_result = result.model_copy(update={"call_ids": (operation,)})
    with pytest.raises(FrameworkError):
        repo.submit(task, bad_result)
    assert repo.receipt(task.task_id) is None
    assert not ledger.row(operation)["consumed_by"]
    assert ledger.row(operation)["cost_microusd"] == 20


def test_known_other_run_ids_cannot_read_or_consume_proposal_material(tmp_path):
    repo, task, calls, result = pending_candidate(tmp_path)
    other = repo.workspace.create_run("proposal_supported", "proposal")
    foreign = other.inspect("proposal")[0]
    before = repo.proposal_reads(task.task_id)
    with pytest.raises(FrameworkError):
        repo.read_artifact(task, foreign["artifact_id"])
    with pytest.raises(FrameworkError):
        other.read_artifact(task, repo.package(task).artifact_ids[0])
    with pytest.raises(FrameworkError):
        other.submit(task, result)
    with pytest.raises(FrameworkError):
        other.inspect("proposal", repo.inspect("proposal")[0]["artifact_id"])
    with pytest.raises(FrameworkError):
        other.proposal_reads(task.task_id)
    assert repo.proposal_reads(task.task_id) == before
    assert repo.receipt(task.task_id) is None


def test_targeted_candidate_revision_preserves_other_candidate_and_original_findings(tmp_path):
    repo, _, output = completed(tmp_path, "proposal_candidate_revision")
    candidates = repo.inspect("candidate")
    families = {c["family_id"] for c in candidates}
    assert len(families) == 2
    changed = next([c for c in candidates if c["family_id"] == f] for f in families
                   if len([c for c in candidates if c["family_id"] == f]) == 2)
    unchanged = [c for c in candidates if c["family_id"] != changed[0]["family_id"]]
    assert len(unchanged) == 1 and unchanged[0]["current"]
    assert not changed[0]["current"] and changed[1]["current"]
    assert changed[0]["data"]["scope"] != changed[1]["data"]["scope"]
    invalidated = {r["artifact_id"] for r in repo.inspect("invalidation")}
    assert changed[0]["artifact_id"] in invalidated
    assert unchanged[0]["artifact_id"] not in invalidated
    reviews = [a for a in repo.inspect("proposal") if a["kind"] == "assessment"]
    assert any(a["data"]["candidate_id"] == unchanged[0]["artifact_id"] and a["current"] for a in reviews)
    assert len(repo.inspect("revision")) == 1
    task = next(t for t in repo.tasks() if t.work_kind == "revise_candidate")
    package = repo.package(task)
    assert package.finding_ids
    original = [a for a in repo.artifacts(task) if a["data"].get("findings")]
    assert original
    assert all(f["reason"] and f["required_change"] and f["locations"] for a in original for f in a["data"]["findings"])
    assert output["observation"]["research"][0]["proposal"]["candidate_revision_used"]


def test_linked_repair_replaces_dependent_plan_but_preserves_selection(tmp_path):
    repo, _, output = completed(tmp_path, "proposal_linked_repair")
    records = repo.inspect("proposal")
    methods = [r for r in records if r["kind"] == "method"]
    plans = [r for r in records if r["kind"] == "plan"]
    assert len(methods) == len(plans) == 2
    assert not methods[0]["current"] and methods[1]["current"]
    assert not plans[0]["current"] and plans[1]["current"]
    assert plans[1]["data"]["method_id"] == methods[1]["artifact_id"]
    assert len(repo.inspect("candidate")) == 2
    assert len(repo.inspect("comparison")) == len(repo.inspect("selection")) == 1
    assert repo.inspect("comparison")[0]["current"] and repo.inspect("selection")[0]["current"]
    reviews = [r for r in records if r["kind"] == "proposal_review"]
    assert len(reviews) == 2
    original_keys = {f["key"] for f in reviews[0]["data"]["findings"] if f["blocking"]}
    assert original_keys and original_keys <= set(reviews[1]["data"]["resolved_finding_keys"])
    assert reviews[1]["data"]["resolution_evidence"]
    state = output["observation"]["research"][0]["proposal"]
    assert state["proposal_revision_used"] and not state["candidate_revision_used"]
    assert state["manifest"]["status"] == "accepted"
