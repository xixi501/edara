"""Null call ceilings remove counters, not money, identity or progress gates."""
import asyncio
import math
from typing import TypedDict

import pytest
from langchain_core.messages import HumanMessage
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver

from edara.framework.domain.contracts import ResourceScope, FrameworkError, graph_recursion_limit
from edara.framework.domain.workspace import AccountLimits
from edara.framework.context.middleware import DurableCallIdentity
from edara.framework.storage.run_repository import dump
from edara.framework.storage.source_review_feedback import _remaining
from edara.framework.runtime.host import _config
from test_resources import setup_workspace, prepare, settle
from test_live_execution import live_workspace


def unbounded(repo, task):
    task = task.model_copy(update={"resources": task.resources.model_copy(update={
        "max_model_calls": None, "max_tool_calls": None})})
    with repo.workspace.transaction() as db:
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task), repo.run_id, task.task_id))
    return task


def test_live_tasks_have_no_count_ceiling(tmp_path, monkeypatch):
    repo, _, _ = live_workspace(tmp_path, monkeypatch)
    task = repo.root_task()
    assert task.resources.max_model_calls is None and task.resources.max_tool_calls is None
    assert ResourceScope.model_validate_json(task.resources.model_dump_json()) == task.resources
    with repo.workspace.connection() as db:
        assert all(r[0] == 0 for r in db.execute("SELECT call_limit FROM scopes WHERE scope_id LIKE ?", (repo.run_id+'%',)))


def test_more_than_128_calls_still_obey_money_and_unknown_protection(tmp_path):
    workspace = setup_workspace(tmp_path, budget=200)
    repo = workspace.create_run("supported", "campaign")
    task = unbounded(repo, repo.root_task())
    # An existing ancestor's historical counter must not shadow the new policy.
    with workspace.transaction() as db:
        db.execute("UPDATE scopes SET call_limit=1")
    for index in range(130):
        identity = f"call-{index}"
        ledger = prepare(repo, identity, bound=1, tokens=1, task=task)
        assert ledger.claim(identity).status == "granted"
        settle(ledger, identity, cost=1)
    assert ledger.summary()["spent_microusd"] == 130
    denied = prepare(repo, "over-budget", bound=71, tokens=1, task=task)
    assert denied.claim("over-budget").status == "waiting"
    unknown = prepare(repo, "unknown", bound=1, tokens=1, task=task)
    assert unknown.claim("unknown").status == "granted"
    unknown.unknown("unknown", "Delivery outcome is unknown")
    assert unknown.claim("unknown").status == "unknown"
    assert unknown.row("unknown")["send_count"] == 1


def test_account_rate_is_not_a_task_count_quota(tmp_path):
    workspace = setup_workspace(tmp_path, limits=AccountLimits(requests_per_minute=1))
    repo = workspace.create_run("supported", "campaign")
    task = unbounded(repo, repo.root_task())
    ledger = prepare(repo, "first", task=task)
    assert ledger.claim("first").status == "granted"
    settle(ledger, "first")
    prepare(repo, "second", task=task)
    assert ledger.claim("second").status == "waiting"


def test_correction_inherits_no_count_ceiling_and_remaining_money(tmp_path):
    from test_source_review_rework import failed_review, choose
    repo, original, _, _ = failed_review(tmp_path, accounting=True)
    original = unbounded(repo, original)
    for index in range(130):
        repo.record_tool_use(original, f"extra-tool-{index}", "artifacts", {})
    with repo.workspace.connection() as db:
        before = _remaining(repo, db, original)
    assert before["model_calls"] is None and before["tool_calls"] is None
    assert 0 < before["microusd"] < 100
    child = choose(repo, "review")
    assert child.resources.max_model_calls is None and child.resources.max_tool_calls is None
    with repo.workspace.connection() as db:
        scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()
        assert scope["call_limit"] == 0 and scope["limit_microusd"] == before["microusd"]
        assert scope["parent_id"] == original.budget_scope_id


def test_native_graph_and_middleware_have_no_hidden_step_ceiling():
    from types import SimpleNamespace
    resources = ResourceScope(max_model_calls=None, max_tool_calls=None)
    assert math.isinf(graph_recursion_limit(resources, 12, 32))
    task = SimpleNamespace(resources=resources)
    middleware = DurableCallIdentity(task, "worker")
    result = asyncio.run(middleware.abefore_model({"call_sequence": 10000}, None))
    assert result["pending_operation_id"] == "worker/10000"

    class State(TypedDict):
        count: int
    graph = StateGraph(State)
    graph.add_node("step", lambda state: {"count": state["count"] + 1})
    graph.add_edge(START, "step")
    graph.add_conditional_edges("step", lambda state: END if state["count"] >= 400 else "step")
    app = graph.compile(checkpointer=InMemorySaver())
    assert app.invoke({"count": 0}, _config("unlimited-native", resources))["count"] == 400
    bounded = DurableCallIdentity(SimpleNamespace(resources=ResourceScope(max_model_calls=2)), "bounded")
    with pytest.raises(FrameworkError):
        asyncio.run(bounded.abefore_model({"call_sequence": 2}, None))


def test_capacity_accepts_explicit_null_but_not_missing_call_policy():
    from edara.framework.providers.live import prepare_call
    from edara.framework.providers.capacity import _budget
    from test_maximum_provider_capacity import maximum_profile, budget
    snapshot = budget(task_calls_remaining=None)
    prepared = prepare_call(maximum_profile(), [HumanMessage(content="Complete public input")], [], capacity_budget=snapshot)
    assert prepared.output_limit > 0
    del snapshot["task_calls_remaining"]
    with pytest.raises(FrameworkError, match="explicit versioned"):
        _budget(snapshot)


def test_proposal_correction_keeps_unbounded_resources_in_native_graph(tmp_path, monkeypatch):
    from edara.framework.providers.proposal_fake import ProposalFakeModel
    from edara.framework.providers.science_fake import visible
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    from test_review_loop import loop_run
    repo = loop_run(tmp_path)
    monkeypatch.setattr(repo, "_assignment_resources", lambda _: ResourceScope(max_model_calls=None, max_tool_calls=None))
    worker = ProposalFakeModel._science_worker
    failed, corrected = [], []
    def answer(messages):
        name, draft = worker(messages)
        prompt, context, _ = visible(messages)
        if name == "ProposalDraft" and prompt["work_kind"] == "check_candidate":
            package = context["package"]
            if package.get("review_submission_feedback"):
                task = repo.task(package["task_id"])
                assert task.resources.max_model_calls is None and task.resources.max_tool_calls is None
                corrected.append(task.task_id)
            elif not failed:
                failed.append(package["task_id"])
                del draft["assessment"]["reason"]
        return name, draft
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    output = asyncio.run(run(repo, AsyncCalls(repo)))
    assert corrected and output["observation"]["stopped"]
    assert repo.observe().research[0]["proposal"]["manifest"]["status"] == "accepted"
    assert failed[0] in repo.observe().blocked_task_ids
