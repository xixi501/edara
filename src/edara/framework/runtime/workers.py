"""Task-local create_agent loops with batch authorization before tool dispatch."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

from contextvars import Context
import json

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.sqlite import SqliteSaver
from langsmith import tracing_context
from pydantic import ValidationError

from ..domain.contracts import (Contract, FrameworkError, ResearchTask,
                                WorkerDraft, WorkerResult)
from ..ports import Calls, KernelPort, Repository
from ..providers.recorded import RecordedChatModel


class ListMaterialsInput(Contract):
    pass


class ReadMaterialInput(Contract):
    source_id: str


TOOL_INPUTS = {"list_materials": ListMaterialsInput, "read_material": ReadMaterialInput}


def validate_batch(response: AIMessage, task: ResearchTask, kernel: KernelPort) -> None:
    """Inspect the entire raw response before create_agent can dispatch any tool."""
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise FrameworkError("invalid_model_output", "A worker response must contain exactly one tool call")
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call needs a stable identity")
    name, arguments = call["name"], call["args"]
    try:
        if name == "WorkerDraft":
            draft = WorkerDraft.model_validate(arguments)
            if draft.kind != task.role:
                raise FrameworkError("scope_violation", "A worker cannot change its artifact role")
            if not set(draft.source_ids).issubset({m.source_id for m in task.materials}):
                raise FrameworkError("scope_violation", "A worker cited an unauthorized material")
        elif name in TOOL_INPUTS:
            TOOL_INPUTS[name].model_validate(arguments)
            kernel.authorize_tool(task, name, arguments)
        else:
            raise FrameworkError("unavailable_capability", f"Worker capability is unavailable: {name}")
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Worker tool arguments violate the contract") from exc


class ToolAuthorization(AgentMiddleware):
    def __init__(self, task: ResearchTask, repository: Repository, kernel: KernelPort):
        self.task = task
        self.repository = repository
        self.kernel = kernel

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        self.kernel.authorize_tool(self.task, call["name"], call["args"])
        self.repository.record_tool_use(self.task, f"{self.task.task_id}/{call['id']}",
                                        call["name"], call["args"])
        result = handler(request)
        if getattr(result, "status", None) == "error":
            raise FrameworkError("tool_failed", str(result.content))
        return result


def execute(task: ResearchTask, repository: Repository, calls: Calls,
            kernel: KernelPort, checkpointer: SqliteSaver) -> WorkerResult:
    if task.role not in {"evidence", "design"}:
        raise FrameworkError("unavailable_capability", f"Worker is unavailable: {task.role}")

    def list_materials() -> list[dict]:
        kernel.authorize_tool(task, "list_materials", {})
        return repository.list_materials(task)

    def read_material(source_id: str) -> dict:
        kernel.authorize_tool(task, "read_material", {"source_id": source_id})
        return repository.read_material(task, source_id)

    available = [
        StructuredTool.from_function(list_materials, name="list_materials",
            description="List authorized source identifiers and versioned titles, without reading evidence.",
            args_schema=ListMaterialsInput),
        StructuredTool.from_function(read_material, name="read_material",
            description="Read one authorized material and record its actual dependency version.",
            args_schema=ReadMaterialInput),
    ]
    tools = [tool for tool in available if tool.name in task.allowed_capabilities]
    model = RecordedChatModel(task=task, calls=calls,
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task, kernel))
    agent = create_agent(model, tools=tools,
        system_prompt=("Read authorized materials using one tool at a time. Return WorkerDraft. "
                       "Do not claim review approval, run experiments, or change task authorization."),
        middleware=[ToolAuthorization(task, repository, kernel)],
        response_format=ToolStrategy(WorkerDraft, handle_errors=False),
        checkpointer=checkpointer, name=f"{task.role}_worker")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 4, 4)}
    prompt = HumanMessage(content=json.dumps({
        "role": task.role, "goal": task.goal,
        "completion_condition": task.completion_condition,
        "initial_materials": [repository.read_material(task, "primary")],
        "materials": [{"source_id": item.source_id, "version": item.version}
                      for item in task.materials],
    }, sort_keys=True), id=f"{task.task_id}/input")

    def invoke_independent_task():
        # Context isolation also removes the caller's tracing setting. Keep the
        # offline contract explicit even when the host enables LangSmith globally.
        with tracing_context(enabled=False):
            snapshot = agent.get_state(config)
            if snapshot.values and not snapshot.next:
                return snapshot.values
            return agent.invoke(None if snapshot.values else {"messages": [prompt]},
                                config, durability="sync")

    # Do not inherit the parent graph's checkpoint namespace or task-local config.
    output = Context().run(invoke_independent_task)
    draft = output.get("structured_response")
    if not isinstance(draft, WorkerDraft):
        raise FrameworkError("invalid_model_output", "Worker ended without a valid structured draft")
    return WorkerResult(draft=draft, read_set=repository.read_set(task.task_id),
                        call_ids=calls.ids(task.task_id))
