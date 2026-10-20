"""Recorded implementation and interpretation workers; execution is a separate graph."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

import asyncio
from contextvars import Context
import json

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.study import STUDY_MODEL_KINDS, StudyDraft, StudyResult
from .proposal import authorize, ToolAuthorization


REVIEW_KINDS = {"review_implementation", "review_result"}


def validate_batch(response: AIMessage, task, repo):
    """Inspect the complete returned batch before any tool can produce a side effect."""
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise FrameworkError("invalid_model_output", "A study worker must return exactly one tool call")
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "StudyDraft":
        authorize(task, repo, call["name"], call["args"])
        return
    try:
        draft = StudyDraft.model_validate(call["args"])
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Study draft violates the contract") from exc
    if (task.work_kind not in STUDY_MODEL_KINDS or draft.kind != task.work_kind
            or (draft.kind in REVIEW_KINDS) != (task.role == "reviewer")):
        raise FrameworkError("scope_violation", "Study draft exceeds its authorized work or independent role")


async def execute_study_worker(task, repo, calls, checkpointer):
    from ..context import science_middleware
    from ..context.recorded import ScienceRecordedModel
    from ..providers.model_factory import backend_for, LiveModelDescriptor, worker_instructions

    # Calculations are deterministic, recorded and idempotent. Their immutable
    # reports must exist before the first model input is assembled, including
    # when resuming after the preparation node's external commit.
    if task.work_kind in {"analyze", "reanalyze"}:
        await asyncio.to_thread(repo.prepare_analysis, task)

    async def read_artifact(artifact_id: str):
        return await asyncio.to_thread(repo.read_artifact, task, artifact_id)

    async def read_span(span_id: str):
        return await asyncio.to_thread(repo.read_span, task, span_id)

    tools = [StructuredTool.from_function(coroutine=function, name=name, description=description)
             for name, function, description in (
                 ("read_artifact", read_artifact, "Read an exact authorized code, specification, result or independent report."),
                 ("read_span", read_span, "Read source text and its recorded applicability conditions."))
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
        response_format=ToolStrategy(StudyDraft, handle_errors=False),
        checkpointer=checkpointer, name=f"study_{task.work_kind}")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 12, 32)}

    async def invoke():
        with tracing_context(enabled=False):
            snapshot = await agent.aget_state(config)
            if snapshot.values and not snapshot.next:
                return snapshot.values
            initial = None if snapshot.values else {"messages": [HumanMessage(
                content="Use the supplied exact definitions and recorded reports. Preserve uncertainty and failed results.",
                id=f"{task.task_id}/input")]}
            return await agent.ainvoke(initial, config, durability="sync")

    output = await asyncio.create_task(invoke(), context=Context())
    draft = output.get("structured_response")
    if not isinstance(draft, StudyDraft):
        raise FrameworkError("invalid_model_output", "Worker ended without a structured study draft")
    return StudyResult(draft=draft,
        read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
        artifact_read_set=await asyncio.to_thread(repo.proposal_reads, task.task_id),
        call_ids=await asyncio.to_thread(calls.ids, task.task_id))
