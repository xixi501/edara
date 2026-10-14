"""Independent proposal agents using the common recorded model and checkpoints."""
from __future__ import annotations

import asyncio
from contextvars import Context
import json

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import Field, ValidationError

from ..domain.contracts import Contract, FrameworkError
from ..domain.proposal import ProposalDraft, ProposalResult


class ReadArtifactInput(Contract):
    artifact_id: str = Field(min_length=1)


class ReadSpanInput(Contract):
    span_id: str = Field(min_length=1)


TOOL_INPUTS = {"read_artifact": ReadArtifactInput, "read_span": ReadSpanInput}
REVIEW_KINDS = {"check_candidate", "compare_candidates", "review_proposal"}


def authorize(task, repo, name, arguments):
    if name not in TOOL_INPUTS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use capability: {name}")
    try:
        TOOL_INPUTS[name].model_validate(arguments)
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Tool arguments violate the contract") from exc
    if repo.task(task.task_id) != task:
        raise FrameworkError("unauthorized", "Task differs from its saved authorization")
    package = repo.package(task)
    artifact_ids = (*package.artifact_ids, *getattr(package, "context_artifact_ids", ()))
    if name == "read_artifact" and arguments["artifact_id"] not in artifact_ids:
        raise FrameworkError("scope_violation", "Artifact lies outside the task package")
    if name == "read_span":
        allowed = {span.span_id for document in repo.documents(task) for span in document.spans}
        if arguments["span_id"] not in allowed:
            raise FrameworkError("scope_violation", "Source span lies outside the task package")


def validate_batch(response: AIMessage, task, repo):
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise FrameworkError("invalid_model_output", "A proposal worker must return exactly one tool call")
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "ProposalDraft":
        authorize(task, repo, call["name"], call["args"])
        return
    try:
        draft = ProposalDraft.model_validate(call["args"])
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Proposal draft violates the contract") from exc
    if draft.kind != task.work_kind or (draft.kind in REVIEW_KINDS) != (task.role == "reviewer"):
        raise FrameworkError("scope_violation", "Proposal draft exceeds its authorized role")


class ToolAuthorization(AgentMiddleware):
    def __init__(self, task, repo):
        self.task, self.repo = task, repo

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        authorize(self.task, self.repo, call["name"], call["args"])
        await asyncio.to_thread(self.repo.record_tool_use, self.task,
            f"{self.task.task_id}/{call['id']}", call["name"], call["args"])
        result = await handler(request)
        if getattr(result, "status", None) == "error":
            raise FrameworkError("tool_failed", str(result.content))
        return result


async def execute_proposal_worker(task, repo, calls, checkpointer):
    from ..context import science_middleware
    from ..context.recorded import ScienceRecordedModel
    from ..providers.model_factory import backend_for, LiveModelDescriptor, worker_instructions

    async def read_artifact(artifact_id: str):
        return await asyncio.to_thread(repo.read_artifact, task, artifact_id)

    async def read_span(span_id: str):
        return await asyncio.to_thread(repo.read_span, task, span_id)

    tools = [StructuredTool.from_function(coroutine=function, name=name, description=description)
             for name, function, description in (
                 ("read_artifact", read_artifact, "Read the exact authorized immutable artifact and its bound conditions."),
                 ("read_span", read_span, "Read exact source text and context, preserving source dependencies."))
             if name in task.allowed_capabilities]
    backend = backend_for(repo, task)
    model = ScienceRecordedModel(task=task, calls=calls, backend=backend,
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task, repo))
    settings = repo.runtime_settings()
    middleware = science_middleware(repo, task, calls, model,
        summary_trigger=("messages", settings["summary_trigger"]),
        summary_keep=("messages", settings["summary_keep"]))
    prompt = {"kind": "science_worker", "role": task.role, "work_kind": task.work_kind, "subject_id": task.subject_id}
    if isinstance(backend, LiveModelDescriptor):
        prompt.update(instructions=worker_instructions(task), prompt_version="live-scientific-role/v1")
    agent = create_agent(model, tools=tools,
        system_prompt=json.dumps(prompt),
        middleware=[*middleware, ToolAuthorization(task, repo)],
        response_format=ToolStrategy(ProposalDraft, handle_errors=False),
        checkpointer=checkpointer, name=f"proposal_{task.work_kind}")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": 12 * task.resources.max_model_calls + 32}

    async def invoke():
        with tracing_context(enabled=False):
            snapshot = await agent.aget_state(config)
            if snapshot.values and not snapshot.next:
                return snapshot.values
            initial = None if snapshot.values else {"messages": [HumanMessage(
                content="Use the supplied proposal task package and return only your assigned scientific content.",
                id=f"{task.task_id}/input")]}
            return await agent.ainvoke(initial, config, durability="sync")

    output = await asyncio.create_task(invoke(), context=Context())
    draft = output.get("structured_response")
    if not isinstance(draft, ProposalDraft):
        raise FrameworkError("invalid_model_output", "Worker ended without a structured proposal draft")
    return ProposalResult(draft=draft,
        read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
        artifact_read_set=await asyncio.to_thread(repo.proposal_reads, task.task_id),
        call_ids=await asyncio.to_thread(calls.ids, task.task_id))
