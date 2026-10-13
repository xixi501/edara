"""Authority, actual dependencies and call identities are checked at the boundary."""
import ast
import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import edara.framework
from edara.framework.domain.contracts import (
    DecisionDraft, FrameworkError, WorkerDraft, WorkerResult,
)
from edara.framework.domain.kernel import Kernel
from edara.framework.runtime.graph import run
from edara.framework.storage.calls import CallJournal
from edara.framework.storage.repository import ResearchStore


def policy_prompt(task, observation, round_index):
    return HumanMessage(content=json.dumps({
        "role": "policy", "goal": task.goal,
        "observation": observation.model_dump(mode="json"),
        "legal_actions": list(Kernel().legal_actions(observation)),
        "round_index": round_index,
    }, sort_keys=True))


def admitted_worker(store, calls, action="supplement", *, prepare_initial=True):
    draft = DecisionDraft(action=action, reason="Inspect the available evidence.")
    root = store.root_task()
    observation = store.observe()
    calls.invoke("policy:0", root, [policy_prompt(root, observation, 0)], [],
                 lambda: AIMessage(content=draft.model_dump_json()))
    decision = store.record_decision(0, draft, observation, calls.ids(root.task_id))
    task = Kernel().admit(decision, store)
    if prepare_initial:
        store.read_material(task, "primary")
    return task


def bound_result(store, calls, task, *, read_supplement=True, source_ids=None):
    if read_supplement:
        for ref in task.materials:
            store.read_material(task, ref.source_id)
    reads = store.read_set(task.task_id)
    draft = WorkerDraft(kind=task.role,
                        condition="supported" if read_supplement else "unknown",
                        text="A sourced synthetic result.",
                        source_ids=tuple(ref.source_id for ref in reads) if source_ids is None else source_ids)
    calls.invoke("worker:0", task, [HumanMessage(content="Return a sourced draft.")], [],
                 lambda: AIMessage(content=draft.model_dump_json()))
    return WorkerResult(draft=draft, read_set=reads, call_ids=calls.ids(task.task_id))


@pytest.mark.parametrize("changed_source,expected", (
    ("primary", "stale"), ("supplement", "stale"), ("unrelated", "recorded"),
))
def test_only_actual_changed_dependencies_make_submission_stale(tmp_path, changed_source, expected):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        result = bound_result(store, calls, task)
        store.put_material(changed_source, "contradicted", "Updated material.")
        receipt = store.submit(task, result)

        assert receipt.status == expected
        assert (receipt.artifact is not None) == (expected == "recorded")
        assert store.submit(task, result) == receipt
        assert len(store.delivery().receipts) == 1


def test_unread_authorized_source_update_does_not_invalidate_submission(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        assert {ref.source_id for ref in store.read_set(task.task_id)} == {"primary"}
        result = bound_result(store, calls, task, read_supplement=False)
        store.put_material("supplement", "contradicted", "Unread revision.")
        receipt = store.submit(task, result)
        assert receipt.status == "recorded"
        assert receipt.artifact.dependencies == result.read_set


def test_listing_does_not_claim_material_content_was_read(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        initial = store.read_set(task.task_id)
        listing = store.list_materials(task)
        assert {item["source_id"] for item in listing} == {"primary", "supplement"}
        assert store.read_set(task.task_id) == initial
        store.read_material(task, "supplement")
        assert {ref.source_id for ref in store.read_set(task.task_id)} == {"primary", "supplement"}


def test_authorization_alone_does_not_record_a_material_read(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls, prepare_initial=False)
        assert store.read_set(task.task_id) == ()
        material = store.read_material(task, "primary")
        assert material["text"]
        assert {ref.source_id for ref in store.read_set(task.task_id)} == {"primary"}


def test_policy_response_cannot_be_consumed_by_another_round(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        admitted_worker(store, calls)
        before = store.delivery()
        first = before.decisions[0]
        draft = DecisionDraft(action=first.action, reason=first.reason)
        with pytest.raises(FrameworkError):
            store.record_decision(1, draft, store.observe(), calls.ids(store.root_task().task_id))
        assert store.delivery() == before
        assert len(calls.rows()) == 1


def test_policy_response_cannot_be_attached_to_a_new_observation(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = store.root_task()
        old_observation = store.observe()
        draft = DecisionDraft(action="supplement", reason="Read the available evidence.")
        calls.invoke("policy:0", task, [policy_prompt(task, old_observation, 0)], [],
                     lambda: AIMessage(content=draft.model_dump_json()))
        store.put_material("primary", "unknown", "New applicability evidence, not seen by Policy.")
        new_observation = store.observe()
        assert new_observation != old_observation
        before = store.delivery()
        with pytest.raises(FrameworkError):
            store.record_decision(0, draft, new_observation, calls.ids(task.task_id))
        assert store.delivery() == before
        assert not store.delivery().decisions
        assert not store.delivery().receipts


@pytest.mark.parametrize("violation", ("unread_source", "false_reads", "other_task_response"))
def test_submission_cannot_forge_provenance(tmp_path, violation):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        result = bound_result(store, calls, task, read_supplement=False,
                              source_ids=("supplement",) if violation == "unread_source" else None)
        if violation == "false_reads":
            result = result.model_copy(update={"read_set": task.materials})
        elif violation == "other_task_response":
            result = result.model_copy(update={"call_ids": calls.ids(store.root_task().task_id)})
        if violation == "other_task_response":
            with pytest.raises(FrameworkError):
                store.submit(task, result)
            assert not store.delivery().receipts
        else:
            assert store.submit(task, result).status == "rejected"
        assert not store.delivery().artifacts


def test_saved_response_cannot_authorize_different_scientific_content(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        result = bound_result(store, calls, task)
        altered = result.model_copy(update={
            "draft": result.draft.model_copy(update={"text": "A different unsupported claim."})
        })
        with pytest.raises(FrameworkError) as error:
            store.submit(task, altered)
        assert error.value.code == "unbound_response"
        assert not store.delivery().artifacts
        assert not store.delivery().receipts


def test_changed_authorization_is_rejected_before_tool_or_model_dispatch(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        forged = task.model_copy(update={"goal": "A different research scope."})
        initial = store.read_set(task.task_id)
        with pytest.raises(FrameworkError):
            store.save_task(forged)
        with pytest.raises(FrameworkError):
            store.read_material(forged, "supplement")
        with pytest.raises(FrameworkError):
            store.record_tool_use(forged, "tool:0", "read_material", {"source_id": "supplement"})

        def forbidden_send():
            pytest.fail("model dispatched under altered authorization")
        with pytest.raises(FrameworkError):
            calls.invoke("forged:0", forged, [HumanMessage(content="test")], [], forbidden_send)
        assert store.read_set(task.task_id) == initial


@pytest.mark.parametrize("tool,arguments", (
    ("review", {}),
    ("run_experiment", {}),
    ("read_material", {"source_id": "private"}),
    ("list_materials", {"scope": "all"}),
))
def test_unavailable_or_out_of_scope_tools_are_explicitly_rejected(tmp_path, tool, arguments):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        task = admitted_worker(store, calls)
        before = store.read_set(task.task_id)
        with pytest.raises(FrameworkError):
            store.record_tool_use(task, "tool:0", tool, arguments)
        assert store.read_set(task.task_id) == before
        assert not store.delivery().artifacts


@pytest.mark.parametrize("tool_calls", (
    [{"name": "read_material", "args": {"source_id": "private"}, "id": "bad"}],
    [{"name": "review", "args": {}, "id": "bad"}],
    [{"name": "list_materials", "args": {"scope": "all"}, "id": "bad"}],
    [{"name": "WorkerDraft", "args": {
        "kind": "evidence", "condition": "supported", "text": "Accepted science.",
        "source_ids": ["primary"], "accepted": True,
    }, "id": "bad"}],
    [
        {"name": "read_material", "args": {"source_id": "supplement"}, "id": "first"},
        {"name": "read_material", "args": {"source_id": "private"}, "id": "second"},
    ],
))
def test_entire_model_tool_batch_is_checked_before_any_tool_runs(tmp_path, monkeypatch, tool_calls):
    with ResearchStore.create(tmp_path / "run", "supplement_supported") as store:
        calls = CallJournal(store)
        original_invoke = calls.invoke

        def invoke(operation_id, task, messages, tools, send):
            if task.role != "policy":
                send = lambda: AIMessage(content="", tool_calls=tool_calls)
            return original_invoke(operation_id, task, messages, tools, send)

        monkeypatch.setattr(calls, "invoke", invoke)
        with pytest.raises(FrameworkError):
            run(store, calls, Kernel())
        worker_rows = [row for row in calls.rows() if row["task_id"] != store.root_task().task_id]
        assert len(worker_rows) == 1  # malformed output must not trigger format-repair calls
        assert worker_rows[0]["send_count"] == 1
        assert {ref.source_id for ref in store.read_set(worker_rows[0]["task_id"])} == {"primary"}
        assert not store.delivery().artifacts


def test_operation_id_cannot_be_reused_for_different_request(tmp_path):
    with ResearchStore.create(tmp_path / "run", "supported") as store:
        calls = CallJournal(store)
        task = store.root_task()
        calls.invoke("stable", task, [HumanMessage(content="first")], [],
                     lambda: AIMessage(content="saved"))

        def forbidden_send():
            pytest.fail("a durable operation was sent again")

        replay = calls.invoke("stable", task, [HumanMessage(content="first")], [], forbidden_send)
        assert replay.content == "saved"
        with pytest.raises(FrameworkError):
            calls.invoke("stable", task, [HumanMessage(content="changed")], [], forbidden_send)
        assert len(calls.rows()) == 1
        assert calls.rows()[0]["send_count"] == 1


def test_framework_does_not_depend_on_legacy_execution_or_credential_loaders():
    root = Path(edara.framework.__file__).parent
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                modules = []
            assert not any(module == "edara.agent" or module.startswith("edara.agent.")
                           for module in modules), path
            assert not any(module == "dotenv" or module.startswith("dotenv.")
                           for module in modules), path
            if isinstance(node, ast.Name):
                assert node.id not in {"NativeLoop", "load_dotenv", "dotenv_values"}, path
