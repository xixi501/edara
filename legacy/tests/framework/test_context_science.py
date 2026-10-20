"""Task context survives compression, recording faults, and process reconstruction."""
import asyncio
import json

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.context import ContextBuilder, check_capacity, science_middleware
from edara.framework.context.middleware import RecordedSummarization, WorkingMemoryFakeModel
from edara.framework.context.recorded import ScienceRecordedModel
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import EvidenceGap, TaskPackage
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace


class RepositoryView:
    def __init__(self, task):
        self.task = task
        self.reads = set()
        self.value = TaskPackage(package_id="pack", run_id=task.run_id, task_id=task.task_id,
            target_id=task.target_id, question="Does M apply?", question_revision=1, evidence_revision=1,
            obligations=("Read negative evidence",), conditions=("Only for IID data",),
            counterevidence=("Shifted data disproves benefit",),
            gaps=(EvidenceGap(gap_id="gap", target_id=task.target_id,
                              description="Unknown robustness", needed_fact="Shift performance"),),
            source_ids=("source",), document_ids=("doc",), required_span_ids=("negative",), artifact_ids=(),
            input_token_limit=40000)

    def package(self, task):
        return self.value

    def read_span(self, task, span_id):
        self.reads.update((span_id, "context"))
        return {"text": "M loses under shift.", "ref": {"span_id": span_id},
                "context": [{"text": "Condition: IID only", "ref": {"span_id": "context"}}]}

    def artifacts(self, task):
        return []

    def catalog(self, task):
        return [{"source_id": "source", "title": "Method M"}]


def setup(tmp_path):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("campaign", 10000)
    workspace.configure_account("fake")
    repo = workspace.create_run("supported", "campaign")
    return repo, repo.root_task()


def test_builder_reads_complete_required_material_and_keeps_gaps(tmp_path):
    _, task = setup(tmp_path)
    repo = RepositoryView(task)
    result = ContextBuilder(repo).build(task)
    assert repo.reads == {"negative", "context"}
    assert result["mandatory_spans"][0]["text"] == "M loses under shift."
    assert result["package"]["gaps"][0]["status"] == "open"
    assert result["package"]["conditions"] == ["Only for IID data"]
    repo.value = repo.value.model_copy(update={"run_id": "another-run"})
    with pytest.raises(FrameworkError, match="another task or run"):
        ContextBuilder(repo).build(task)


def test_required_context_deduplicates_bodies_without_dropping_edges(tmp_path):
    _, task = setup(tmp_path)
    repo = RepositoryView(task)
    repo.value = repo.value.model_copy(update={"required_span_ids": ("negative", "condition")})
    bodies = {"negative": {"ref": {"span_id": "negative"}, "text": "Counterevidence: M loses under shift." * 100},
              "condition": {"ref": {"span_id": "condition"}, "text": "Condition: IID data only." * 100}}
    original = []
    def read(_task, identity):
        other = "condition" if identity == "negative" else "negative"
        result = {**bodies[identity], "context": [bodies[other]]}
        original.append(result)
        repo.reads.update((identity, other))
        return result
    repo.read_span = read
    result = ContextBuilder(repo).build(task)
    delivered = {s["ref"]["span_id"]: s for s in result["mandatory_spans"]}
    assert set(delivered) == repo.reads == set(bodies)
    for key, body in bodies.items():
        assert delivered[key]["text"] == body["text"]
        assert delivered[key]["ref"] == body["ref"]
        assert delivered[key]["context_span_ids"] == [other for other in bodies if other != key]
    assert len(json.dumps(result["mandatory_spans"])) < len(json.dumps(original))
    assert result["package"]["counterevidence"] == ["Shifted data disproves benefit"]
    assert result["package"]["gaps"][0]["status"] == "open"


def test_unique_readings_retains_neighbor_only_bodies_and_reconstructs_original_order():
    from copy import deepcopy
    from edara.framework.context.builder import unique_readings
    from edara.framework.storage.blobs import canonical

    bodies = {key: {"ref": {"span_id": key, "uncertain": key == "neighbor",
        "source_view": {"kind": "original", "character_map": list(range(200))}},
        "text": ("Condition and counterevidence " + key) * 100} for key in ("first", "last", "neighbor")}
    readings = [{**bodies["last"], "context": [bodies["neighbor"], bodies["first"]]},
                {**bodies["first"], "context": [bodies["neighbor"]]}]
    before = deepcopy(readings)
    compact = unique_readings(readings)
    pool = {item["ref"]["span_id"]: item for item in compact}
    original_order = [item["ref"]["span_id"] for item in readings]
    body = lambda key: {field: pool[key][field] for field in ("ref", "text")}
    restored = [{**body(key), "context": [body(other) for other in pool[key]["context_span_ids"]]}
                for key in original_order]
    assert restored == before == readings
    assert set(pool) == set(bodies) and original_order == ["last", "first"]
    assert len(canonical(compact)) < len(canonical(readings))


@pytest.mark.parametrize("conflict", ["body", "reference", "neighbors"])
def test_unique_readings_rejects_conflicting_immutable_delivery(conflict):
    from copy import deepcopy
    from edara.framework.context.builder import unique_readings

    first = {"ref": {"span_id": "same", "uncertain": True}, "text": "Original source", "context": []}
    second = deepcopy(first)
    if conflict == "body":
        second["text"] = "Changed source"
    elif conflict == "reference":
        second["ref"]["uncertain"] = False
    else:
        second["context"] = [{"ref": {"span_id": "neighbor"}, "text": "Original neighbor"}]
    with pytest.raises(FrameworkError, match="conflicting"):
        unique_readings([first, second])


def test_capacity_counts_tools_and_does_not_truncate():
    messages = [HumanMessage(content="counterevidence " * 100)]
    original = messages[0].content
    with pytest.raises(FrameworkError, match="no material was trimmed"):
        check_capacity(messages, [], 256)
    assert messages[0].content == original
    schema = {"type": "function", "function": {"name": "result", "parameters": {
        "type": "object", "description": "schema " * 1000}}}
    with pytest.raises(FrameworkError, match="capacity"):
        check_capacity([HumanMessage(content="x")], [schema], 2000)


def test_shared_provenance_is_lossless_and_preserves_scientific_context(tmp_path):
    from copy import deepcopy
    import hashlib
    from edara.framework.storage.blobs import canonical

    _, task = setup(tmp_path)
    repo = RepositoryView(task)
    repo.value = repo.value.model_copy(update={"artifact_ids": ("a", "b", "c"),
                                              "context_artifact_ids": ("d",)})
    provenance = [{"run_id": task.run_id, "task_id": "original-author", "span_id": f"span-{i}",
                   "text_sha256": "a" * 64, "document_id": "paper"} for i in range(20)]
    records = [{"artifact_id": key, "dependencies": deepcopy(provenance),
                "data": {"claim": "Only under IID conditions", "counterevidence": "Shift fails"},
                "review_status": "insufficient", "review_ids": ["original-review"]}
               for key in ("a", "b", "c", "d")]
    # Distinct task provenance must not be merged just because spans match.
    records[2]["dependencies"][0]["task_id"] = "different-author"
    original = deepcopy(records)
    repo.artifacts = lambda _: records[:3]
    repo.context_artifacts = lambda _: records[3:]
    result = ContextBuilder(repo).build(task)
    assert records == original
    assert len(result["dependency_sets"]) == 1
    restored = []
    for record in [*result["artifacts"], *result["related_artifacts"]]:
        value = deepcopy(record)
        if "dependencies_ref" in value:
            key = value.pop("dependencies_ref")
            value["dependencies"] = result["dependency_sets"][key]
            assert hashlib.sha256(canonical(value["dependencies"])).hexdigest() == key
        restored.append(value)
    assert restored == original
    assert result["package"] == repo.value.model_dump(mode="json")
    assert result["mandatory_spans"][0]["text"] == "M loses under shift."
    assert len(canonical(result["artifacts"]) + canonical(result["related_artifacts"]) +
               canonical(result["dependency_sets"])) < len(canonical(original))


class ProgressFake(BaseChatModel):
    @property
    def _llm_type(self):
        return "progress-fixture"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        raise AssertionError("async only")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        done = set()
        for message in messages:
            if isinstance(message, ToolMessage):
                done.add(message.tool_call_id)
            if isinstance(message, HumanMessage):
                marker = message.text.find('{"kind":"working_memory"')
                if marker >= 0:
                    memory, _ = json.JSONDecoder().raw_decode(message.text[marker:])
                    done.update(row["tool_call_id"] for row in memory["tool_results"])
        response = AIMessage(content="completed" if len(done) >= 3 else "", tool_calls=[] if len(done) >= 3 else [
            {"name": "look", "args": {"index": len(done)}, "id": f"look-{len(done)}", "type": "tool_call"}],
            response_metadata={"simulation_cost_microusd": 20})
        return ChatResult(generations=[ChatGeneration(message=response)])


@pytest.mark.parametrize("fault_window", ["worker", "summary"])
def test_real_framework_summary_identity_and_response_recovery(tmp_path, fault_window):
    repo, task = setup(tmp_path)
    view = RepositoryView(task)
    view.value = view.value.model_copy(update={"context_artifact_ids": ("rejected-evidence",)})
    view.context_artifacts = lambda _: [{"artifact_id": "rejected-evidence", "review_status": "rejected",
        "original_review": "Original reviewer: the shifted-data objection remains unresolved."}]
    calls = AsyncCalls(repo)
    provider_sends = []
    original = calls.invoke

    async def counted(operation, task, messages, tools, send, quote=None, **kwargs):
        async def record_send():
            provider_sends.append(operation)
            return await send()
        return await original(operation, task, messages, tools, record_send, quote, **kwargs)

    calls.invoke = counted
    crash = {"fired": False}

    def fault(boundary, operation):
        selected = operation.endswith("worker/1") if fault_window == "worker" else "/summary/" in operation
        if boundary == "after_response_saved" and selected and not crash["fired"]:
            crash["fired"] = True
            raise RuntimeError("saved-response crash")

    calls.fault = fault

    @tool
    async def look(index: int) -> dict:
        """Read another authorized section."""
        return {"index": index, "text": "Source result", "span_id": f"span-{index}"}

    def build(checkpointer):
        model = ScienceRecordedModel(task=task, calls=calls, backend=ProgressFake(),
                                     operation_prefix=f"{task.task_id}/worker")
        middleware = science_middleware(view, task, calls, model,
                            summary_trigger=("messages", 4), summary_keep=("messages", 2))
        # This synthetic policy-role fixture tests checkpoint identity, not scientific delivery.
        next(item for item in middleware if isinstance(item, RecordedSummarization))._delivered_history_cutoff = (
            lambda state, previous: len(state["messages"]))
        return create_agent(model, tools=[look], middleware=middleware,
                            checkpointer=checkpointer)

    async def run():
        config = {"configurable": {"thread_id": "science-test"}}
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "checkpoint.sqlite")) as saver:
            with pytest.raises(RuntimeError, match="saved-response"):
                await build(saver).ainvoke({"messages": [HumanMessage(content="Read three source sections")]},
                                           config, durability="sync")
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "checkpoint.sqlite")) as saver:
            # Fresh graph and saver reconstruct execution from persisted checkpoints.
            result = await build(saver).ainvoke(None, config, durability="sync")
            assert result["messages"][-1].content == "completed"
            assert result["call_sequence"] == 4
            assert result["pending_operation_id"] is None
            assert result["summary_operation_ids"]
            assert "look-0" in {row["tool_call_id"] for row in result["summary_tool_results"]}
            assert sum(isinstance(m, AIMessage) for m in result["messages"]) < 4

    asyncio.run(run())
    assert len(provider_sends) == len(set(provider_sends))
    rows = calls.rows()
    worker_rows = [r for r in rows if "/summary/" not in r["operation_id"]]
    assert len(worker_rows) == 4
    assert all(r["send_count"] == 1 for r in rows)
    assert all(r["cost_microusd"] == 20 for r in rows)
    for row in worker_rows:
        content = row["request"]["messages"][0]["data"]["content"]
        assert "Shifted data disproves benefit" in content
        assert "M loses under shift" in content
        assert "Original reviewer: the shifted-data objection remains unresolved." in content
        assert '"status":"open"' in content
    assert view.reads == {"negative", "context"}


def test_summary_failure_has_no_retry_or_trim(tmp_path):
    _, task = setup(tmp_path)
    view = RepositoryView(task)
    calls = []

    class FailingCalls:
        async def invoke(self, operation_id, task, messages, tools, send, **kwargs):
            calls.append(messages)
            raise RuntimeError("summary failed")

    middleware = RecordedSummarization(view, task, FailingCalls(), WorkingMemoryFakeModel(),
                                       trigger=("messages", 2), keep=("messages", 1))
    # Summary transport failure unit test starts with already delivered history.
    middleware._delivered_history_cutoff = lambda state, previous: len(state["messages"])
    assert middleware.trim_tokens_to_summarize is None
    messages = [HumanMessage(content="complete history " * 200, id="h1"),
                AIMessage(content="intermediate", id="a1"), HumanMessage(content="next", id="h2")]
    with pytest.raises(RuntimeError, match="summary failed"):
        asyncio.run(middleware.abefore_model({"messages": messages, "pending_operation_id": "step/0"}, None))
    assert len(calls) == 1
    history = json.loads(calls[0][1].content)
    assert history["kind"] == "quoted_working_history"
    assert history["messages"][0]["data"]["content"] == messages[0].content
