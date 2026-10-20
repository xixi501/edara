"""Independent, checkpointed task execution; scientific writes happen at submit."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

import asyncio
from contextvars import Context
import json
from typing import TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from langsmith import tracing_context
from pydantic import ValidationError

from ..domain.contracts import Contract, FrameworkError, WorkerDraft
from ..domain.proposal import PROPOSAL_KINDS, ProposalResult
from ..domain.study import STUDY_MODEL_KINDS, StudyResult
from ..domain.reporting import REPORT_KINDS, ReportResult
from ..domain.workspace import ExperimentSpec, Result, Task
from ..providers.concurrent_recorded import ConcurrentRecordedModel


class ListMaterialsInput(Contract):
    pass


class ReadMaterialInput(Contract):
    source_id: str


TOOL_INPUTS = {"list_materials": ListMaterialsInput, "read_material": ReadMaterialInput}


def authorize(task: Task, name: str, arguments: dict) -> None:
    if name not in TOOL_INPUTS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use capability: {name}")
    try:
        TOOL_INPUTS[name].model_validate(arguments)
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Tool arguments violate the contract") from exc
    if name == "read_material" and arguments["source_id"] not in {m.source_id for m in task.materials}:
        raise FrameworkError("scope_violation", "Task cannot read material outside its authorization")


def validate_batch(response: AIMessage, task: Task) -> None:
    # Inspect the whole batch before ToolNode is allowed to dispatch anything.
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise FrameworkError("invalid_model_output", "A worker must return exactly one tool call")
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "WorkerDraft":
        authorize(task, call["name"], call["args"])
        return
    try:
        draft = WorkerDraft.model_validate(call["args"])
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Worker draft violates the contract") from exc
    if draft.kind != task.role or not set(draft.source_ids).issubset({m.source_id for m in task.materials}):
        raise FrameworkError("scope_violation", "Worker draft exceeds its role or material authorization")


class ToolAuthorization(AgentMiddleware):
    def __init__(self, task, repo):
        self.task = task
        self.repo = repo

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        authorize(self.task, call["name"], call["args"])
        await asyncio.to_thread(self.repo.record_tool_use, self.task,
            f"{self.task.task_id}/{call['id']}", call["name"], call["args"])
        result = await handler(request)
        if getattr(result, "status", None) == "error":
            raise FrameworkError("tool_failed", str(result.content))
        return result


async def execute_worker(task, repo, calls, checkpointer):
    async def list_materials():
        authorize(task, "list_materials", {})
        return await asyncio.to_thread(repo.list_materials, task)

    async def read_material(source_id: str):
        authorize(task, "read_material", {"source_id": source_id})
        return await asyncio.to_thread(repo.read_material, task, source_id)

    tools = [
        StructuredTool.from_function(coroutine=list_materials, name="list_materials",
            description="List authorized material identities and titles.", args_schema=ListMaterialsInput),
        StructuredTool.from_function(coroutine=read_material, name="read_material",
            description="Read authorized evidence and record its actual version.", args_schema=ReadMaterialInput),
    ]
    model = ConcurrentRecordedModel(task=task, calls=calls,
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task))
    agent = create_agent(model, tools=[tool for tool in tools if tool.name in task.allowed_capabilities],
        system_prompt=("Read the authorized materials using one tool at a time and return WorkerDraft. "
                       "Do not approve scientific review, run experiments, or expand authorization."),
        middleware=[ToolAuthorization(task, repo)],
        response_format=ToolStrategy(WorkerDraft, handle_errors=False),
        checkpointer=checkpointer, name=f"{task.role}_worker")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 4, 4)}

    async def invoke():
        # Neither tracing nor a caller's LangGraph checkpoint namespace may leak
        # into this independent task-local agent graph.
        with tracing_context(enabled=False):
            snapshot = await agent.aget_state(config)
            if snapshot.values and not snapshot.next:
                return snapshot.values
            initial = None
            if not snapshot.values:
                primary = next((m for m in task.materials if m.source_id.endswith("primary")), None)
                initial_materials = ([await asyncio.to_thread(repo.read_material, task, primary.source_id)]
                                     if primary is not None else [])
                prompt = HumanMessage(content=json.dumps({"role": task.role, "goal": task.goal,
                    "target_id": task.target_id, "initial_materials": initial_materials,
                    "materials": [{"source_id": m.source_id, "version": m.version} for m in task.materials]},
                    sort_keys=True), id=f"{task.task_id}/input")
                initial = {"messages": [prompt]}
            return await agent.ainvoke(initial, config, durability="sync")

    output = await asyncio.create_task(invoke(), context=Context())
    draft = output.get("structured_response")
    if not isinstance(draft, WorkerDraft):
        raise FrameworkError("invalid_model_output", "Worker ended without a structured draft")
    return Result(draft=draft, read_set=await asyncio.to_thread(repo.read_set, task.task_id),
                  call_ids=await asyncio.to_thread(calls.ids, task.task_id))


class TaskState(TypedDict, total=False):
    task_id: str
    result: dict
    receipt: dict
    job: dict


def task_graph(task, repo, calls, jobs, checkpointer, hook):
    async def execute(state):
        # If the enclosing node had already submitted before a crash, its receipt
        # is sufficient; the worker never needs to produce a replacement response.
        receipt = await asyncio.to_thread(repo.receipt, task.task_id)
        if receipt is not None:
            return {"receipt": receipt.model_dump(mode="json")}
        await hook("before_worker", task.task_id)
        if task.work_kind in REPORT_KINDS:
            from .reporting import execute_report_worker
            result = await execute_report_worker(task, repo, calls, checkpointer)
        elif task.work_kind in STUDY_MODEL_KINDS:
            from .study import execute_study_worker
            result = await execute_study_worker(task, repo, calls, checkpointer)
        elif task.work_kind in PROPOSAL_KINDS:
            from .proposal import execute_proposal_worker
            result = await execute_proposal_worker(task, repo, calls, checkpointer)
        elif task.work_kind != "synthetic":
            from .science import execute_science_worker
            result = await execute_science_worker(task, repo, calls, checkpointer)
        else:
            result = await execute_worker(task, repo, calls, checkpointer)
        await hook("after_worker_result", task.task_id)
        return {"result": result.model_dump(mode="json")}

    async def submit(state):
        receipt = await asyncio.to_thread(repo.receipt, task.task_id)
        if receipt is None:
            if task.work_kind in REPORT_KINDS:
                result = ReportResult.model_validate(state["result"])
            elif task.work_kind in STUDY_MODEL_KINDS:
                result = StudyResult.model_validate(state["result"])
            elif task.work_kind in PROPOSAL_KINDS:
                result = ProposalResult.model_validate(state["result"])
            elif task.work_kind != "synthetic":
                from ..domain.science import ScienceResult
                result = ScienceResult.model_validate(state["result"])
            else:
                result = Result.model_validate(state["result"])
            receipt = await asyncio.to_thread(repo.submit, task, result)
        await hook("after_science_commit", task.task_id)
        return {"receipt": receipt.model_dump(mode="json")}

    async def submit_job(state):
        receipt = await asyncio.to_thread(repo.receipt, task.task_id)
        if receipt is not None:
            return {"receipt": receipt.model_dump(mode="json")}
        if jobs is None:
            raise FrameworkError("unavailable_capability", "No experiment backend is configured")
        spec = (None if task.work_kind == "execute_experiment" else
            ExperimentSpec(experiment_id=f"{task.task_id}/experiment", run_id=task.run_id,
                task_id=task.task_id, dependencies=task.materials,
                payload=json.dumps({"target_id": task.target_id, "goal": task.goal}, sort_keys=True)))
        observation = await asyncio.to_thread(jobs.submit, task, spec)
        await hook("after_job_submit", task.task_id)
        return {"job": observation.model_dump(mode="json")}

    async def await_job(state):
        if state.get("receipt"): return {}
        observation = await asyncio.to_thread(jobs.status, task)
        if observation is None:
            raise FrameworkError("missing_job", "Authorized experiment has no backend identity")
        if observation.status == "unknown":
            raise FrameworkError("outcome_unknown", "Experiment outcome is unknown; preserve its identity and reservation")
        if observation.status in {"prepared", "created", "running"}:
            interrupt({"kind": "experiment", "job_id": observation.job_id})
            observation = await asyncio.to_thread(jobs.status, task)
            if observation is None or observation.status in {"prepared", "created", "running"}:
                raise FrameworkError("job_not_terminal", "Experiment was resumed before completion")
        return {"job": observation.model_dump(mode="json")}

    async def collect(state):
        if state.get("receipt"): return {}
        receipt = await asyncio.to_thread(jobs.collect, task)
        await hook("after_science_commit", task.task_id)
        return {"receipt": receipt.model_dump(mode="json")}

    graph = StateGraph(TaskState)
    if task.work_kind == "execute_experiment" or (task.work_kind == "synthetic" and task.role == "experiment"):
        for name, node in (("submit_job", submit_job), ("await_job", await_job), ("collect", collect)):
            graph.add_node(name, node)
        graph.add_edge(START, "submit_job")
        graph.add_edge("submit_job", "await_job")
        graph.add_edge("await_job", "collect")
        graph.add_edge("collect", END)
    else:
        graph.add_node("execute", execute)
        graph.add_node("submit", submit)
        graph.add_edge(START, "execute")
        graph.add_edge("execute", "submit")
        graph.add_edge("submit", END)
    return graph.compile(checkpointer=checkpointer, name="workspace_task")
