"""Shared accounting never grants access to another run's scientific facts."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from edara.framework.domain.contracts import FrameworkError, WorkerDraft
from edara.framework.domain.workspace import AccountLimits, DecisionDraft, Result
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace


def workspace_at(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 100000)
    workspace.configure_account("fake", AccountLimits())
    return workspace


def invoke(calls, operation_id, task, messages, draft):
    async def send():
        return AIMessage(content=draft.model_dump_json())
    return asyncio.run(calls.invoke(operation_id, task, messages, [], send))


def authorize(repo, *, role="evidence", targets=None, round_index=0):
    calls = AsyncCalls(repo)
    root = repo.root_task()
    observation = repo.observe()
    targets = targets or tuple(target.target_id for target in observation.targets)
    draft = DecisionDraft(action="dispatch", role=role, targets=targets,
                          reason="Inspect the authorized material independently.")
    messages = [HumanMessage(content=json.dumps({
        "role": "policy", "goal": root.goal, "round_index": round_index,
        "observation": observation.model_dump(mode="json"),
        "legal_actions": repo.legal_actions(observation),
    }))]
    operation_id = f"{repo.run_id}:policy:{round_index}"
    invoke(calls, operation_id, root, messages, draft)
    decision = repo.decide(round_index, draft, observation, operation_id)
    return tuple(repo.task(task_id) for task_id in decision.task_ids)


def sourced_result(repo, task, *, condition=None, read_all=True):
    calls = AsyncCalls(repo)
    materials = repo.list_materials(task)
    conditions = set()
    for material in materials if read_all else materials[:1]:
        conditions.add(repo.read_material(task, material["source_id"])["condition"])
    reads = repo.read_set(task.task_id)
    if condition is None:
        condition = "contradicted" if "contradicted" in conditions else "supported" if "supported" in conditions else "unknown"
    draft = WorkerDraft(kind=task.role, condition=condition,
                        text="Synthetic, sourced finding.",
                        source_ids=tuple(material.source_id for material in reads))
    operation_id = f"{task.task_id}:result"
    invoke(calls, operation_id, task, [HumanMessage(content="Return the sourced finding.")], draft)
    return Result(draft=draft, read_set=reads, call_ids=(operation_id,))


def test_known_foreign_id_does_not_grant_task_call_or_blob_access(tmp_path):
    workspace = workspace_at(tmp_path)
    first = workspace.create_run("supplement_supported", "campaign")
    second = workspace.create_run("supplement_supported", "campaign")
    task = authorize(first)[0]
    result = sourced_result(first, task)
    receipt = first.submit(task, result)
    original = ResourceLedger(first).rows()

    forbidden = (
        lambda: second.task(task.task_id),
        lambda: second.read_material(task, task.materials[0].source_id),
        lambda: second.blobs.get(receipt.content),
        lambda: ResourceLedger(second).claim(result.call_ids[0]),
        lambda: ResourceLedger(second).receive(result.call_ids[0], {"altered": True}, 1),
        lambda: second.submit(task, result),
    )
    for action in forbidden:
        with pytest.raises(FrameworkError):
            action()
    assert ResourceLedger(second).rows() == []
    assert ResourceLedger(first).rows() == original
    assert first.receipt(task.task_id) == receipt


def test_foreign_response_cannot_be_consumed_by_local_task(tmp_path):
    workspace = workspace_at(tmp_path)
    first = workspace.create_run("supplement_supported", "campaign")
    second = workspace.create_run("supplement_supported", "campaign")
    a, b = authorize(first)[0], authorize(second)[0]
    foreign = sourced_result(first, a)
    local = sourced_result(second, b)
    forged = local.model_copy(update={"call_ids": foreign.call_ids})
    with pytest.raises(FrameworkError):
        second.submit(b, forged)
    assert second.receipt(b.task_id) is None
    assert all(not row["consumed_by"] for row in ResourceLedger(first).rows()
               if row["task_id"] == a.task_id)
    assert second.submit(b, local).status == "recorded"


@pytest.mark.parametrize("violation", ("foreign_reads", "invented_reads", "altered_draft"))
def test_scientific_submission_binds_actual_reads_and_model_response(tmp_path, violation):
    workspace = workspace_at(tmp_path)
    first = workspace.create_run("supplement_supported", "campaign")
    task = authorize(first)[0]
    result = sourced_result(first, task, read_all=False)
    if violation == "foreign_reads":
        other = workspace.create_run("supplement_supported", "campaign")
        remote = authorize(other)[0]
        forged = result.model_copy(update={"read_set": remote.materials})
    elif violation == "invented_reads":
        forged = result.model_copy(update={"read_set": task.materials})
        assert forged.read_set != result.read_set
    else:
        forged = result.model_copy(update={"draft": result.draft.model_copy(
            update={"text": "A replacement claim never returned by the model."})})
    try:
        receipt = first.submit(task, forged)
    except FrameworkError:
        assert first.receipt(task.task_id) is None
    else:
        assert receipt.status == "rejected"
    assert not any(target.design_ready for target in first.observe().targets)


@pytest.mark.parametrize("update_read_material,expected", ((True, "stale"), (False, "recorded")))
def test_only_actual_dependencies_are_invalidated(tmp_path, update_read_material, expected):
    workspace = workspace_at(tmp_path)
    repo = workspace.create_run("supplement_supported", "campaign")
    task = authorize(repo)[0]
    result = sourced_result(repo, task, read_all=False)
    read_ids = {material.source_id for material in result.read_set}
    all_ids = {material["source_id"] for material in repo.list_materials(task)}
    source = next(iter(read_ids if update_read_material else all_ids - read_ids))
    repo.put_material(source, "contradicted", "A revised source version.")
    receipt = repo.submit(task, result)
    assert receipt.status == expected
    assert receipt.dependencies == result.read_set
    assert repo.submit(task, result) == receipt
    assert receipt.review_status == "not_reviewed"


def test_targets_and_same_role_worker_contexts_are_independent(tmp_path):
    workspace = workspace_at(tmp_path)
    repo = workspace.create_run("concurrent_contradiction", "campaign")
    tasks = authorize(repo)
    assert len(tasks) == 2
    assert tasks[0].role == tasks[1].role == "evidence"
    assert tasks[0].task_id != tasks[1].task_id
    first = sourced_result(repo, tasks[0], condition="supported")
    second = sourced_result(repo, tasks[1], condition="contradicted")
    assert {item.source_id for item in first.read_set}.isdisjoint(
        {item.source_id for item in second.read_set})
    repo.submit(tasks[0], first)
    repo.submit(tasks[1], second)
    targets = {target.target_id: target for target in repo.observe().targets}
    assert targets[tasks[0].target_id].condition == "supported"
    assert targets[tasks[1].target_id].condition == "contradicted"
    for task in tasks:
        rows = [row for row in ResourceLedger(repo).rows() if row["task_id"] == task.task_id]
        assert len(rows) == 1
        assert all(material in task.materials for material in repo.read_set(task.task_id))


def test_existing_source_cannot_move_into_another_targets_authorization(tmp_path):
    workspace = workspace_at(tmp_path)
    repo = workspace.create_run("concurrent_evidence", "campaign")
    before = repo.observe()
    first, second = before.targets
    source = first.materials[0].source_id
    with pytest.raises(FrameworkError):
        repo.put_material(source, "supported", "A revision mislabeled for another target.",
                          target_id=second.target_id)
    assert repo.observe() == before


def test_dependency_check_and_science_write_exclude_a_competing_writer(tmp_path, monkeypatch):
    workspace = workspace_at(tmp_path)
    repo = workspace.create_run("supplement_supported", "campaign")
    task = authorize(repo)[0]
    result = sourced_result(repo, task)
    checked = threading.Event()
    finish_commit = threading.Event()
    original_current = repo._current

    def pause_after_check(db, refs):
        valid = original_current(db, refs)
        if tuple(refs) == result.read_set and not checked.is_set():
            checked.set()
            assert finish_commit.wait(15), "test failed to release the scientific commit"
        return valid

    monkeypatch.setattr(repo, "_current", pause_after_check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        submission = pool.submit(repo.submit, task, result)
        try:
            assert checked.wait(10)
            with workspace.connection() as competing:
                competing.execute("PRAGMA busy_timeout=0")
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    competing.execute("BEGIN IMMEDIATE")
        finally:
            finish_commit.set()
        assert submission.result(timeout=10).status == "recorded"
    # Once the commit ends, the same material can be updated normally; an old
    # result remains historical evidence rather than overwriting the new source.
    changed = repo.put_material(result.read_set[0].source_id, "contradicted", "Later source revision.")
    assert changed.version > result.read_set[0].version
    assert repo.receipt(task.task_id).dependencies == result.read_set


def test_policy_cannot_consume_call_bound_to_another_observation(tmp_path):
    workspace = workspace_at(tmp_path)
    repo = workspace.create_run("supplement_supported", "campaign")
    calls, task = AsyncCalls(repo), repo.root_task()
    old = repo.observe()
    draft = DecisionDraft(action="dispatch", role="evidence",
                          targets=(old.targets[0].target_id,), reason="Inspect missing conditions.")
    messages = [HumanMessage(content=json.dumps({
        "role": "policy", "goal": task.goal, "round_index": 0,
        "observation": old.model_dump(mode="json"),
        "legal_actions": repo.legal_actions(old),
    }))]
    invoke(calls, "policy:0", task, messages, draft)
    source = old.targets[0].materials[0].source_id
    repo.put_material(source, "unknown", "Updated applicability conditions.")
    with pytest.raises(FrameworkError):
        repo.decide(0, draft, repo.observe(), "policy:0")
    assert not ResourceLedger(repo).rows()[0]["consumed_by"]
