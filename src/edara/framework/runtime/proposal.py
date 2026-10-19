"""Independent proposal agents using the common recorded model and checkpoints."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

import asyncio
from contextvars import Context
import json
from typing import Annotated

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import Field

from ..domain.contracts import FrameworkError
from ..domain.proposal import ProposalResult
from ..domain.proposal_output import draft_schema, output_rules, validate_draft, REVIEW_KINDS
from ..literature.directory import DEFAULT_LOCATION_PAGE, MAX_LOCATION_PAGE
from ..storage.readonly_tools import (ReadArtifactInput, ReadSpanInput, LocateInput,
    authorize_read, validate_read_batch)
from ..domain.memory import SearchMemoryInput, ReadMemoryInput, ReadWorkingHistoryInput
from ..context.working_history import authorize_memory_tool, memory_tool_definitions
from .science import _local_read_names, _serialized_local_read


MEMORY_INPUTS = {"search_memory": SearchMemoryInput, "read_memory": ReadMemoryInput,
                 "read_working_history": ReadWorkingHistoryInput}
TOOL_INPUTS = {"read_artifact": ReadArtifactInput, "locate": LocateInput, "read_span": ReadSpanInput,
               **MEMORY_INPUTS}


def authorize(task, repo, name, arguments):
    if name not in TOOL_INPUTS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use capability: {name}")
    if name in MEMORY_INPUTS:
        authorize_memory_tool(repo, task, name, arguments)
        return
    with repo.workspace.connection() as db:
        authorize_read(repo, db, task, name, arguments)


def validate_batch(response: AIMessage, task, repo, *, material_ids=None):
    if response.invalid_tool_calls or not response.tool_calls:
        raise FrameworkError("invalid_model_output", "A proposal worker must return valid typed tool calls")
    if len(response.tool_calls) > 1:
        validate_read_batch(response, task, repo, TOOL_INPUTS)
        return
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "ProposalDraft":
        authorize(task, repo, call["name"], call["args"])
        return
    package = repo.package(task) if repo is not None else None
    draft = validate_draft(call["args"], task, material_ids=material_ids,
        scientific_coverage=bool(package.scientific_coverage_contract) if package else False)
    if repo is not None and repo.runtime_settings().get("review_loop_contract"):
        from ..design.rules import require_actionable_review
        require_actionable_review(draft)


class ToolAuthorization(AgentMiddleware):
    def __init__(self, task, repo):
        self.task, self.repo = task, repo
        self._local_reads = asyncio.Lock()
        self._local_names = _local_read_names(task, repo)

    async def awrap_tool_call(self, request, handler):
        if request.tool_call["name"] in self._local_names:
            return await _serialized_local_read(self._local_reads, lambda: self._execute(request, handler))
        return await self._execute(request, handler)

    async def _execute(self, request, handler):
        from ..storage.readonly_tools import rejected_span_message
        rejected = await asyncio.to_thread(rejected_span_message, request, self.task, self.repo)
        if rejected is not None:
            return rejected
        call = request.tool_call
        authorize(self.task, self.repo, call["name"], call["args"])
        await asyncio.to_thread(self.repo.record_tool_use, self.task,
            f"{self.task.task_id}/{call['id']}", call["name"], call["args"])
        result = await handler(request)
        if getattr(result, "status", None) == "error":
            raise FrameworkError("tool_failed", str(result.content))
        return result


def _revision_scope_problem(task, draft, repo):
    """Return the exact authorized candidate set when a revision misses it."""

    if task.work_kind != "revise_candidate":
        return None
    candidates = [
        item for item in repo.inspect("candidate")
        if item.get("artifact_id") in task.input_artifact_ids
    ]
    if len(candidates) != 1:
        return "Candidate revision scope could not be resolved to one authorized candidate"
    allowed = candidates[0]["artifact_id"]
    actual = tuple(draft.revision.original_ids) if draft.revision is not None else ()
    if set(actual) != {allowed}:
        return ("Candidate revision must target exactly the authorized original candidate "
                f"{allowed}; received original_ids={list(actual)}. Do not revise or replace another candidate.")
    return None


async def execute_proposal_worker(task, repo, calls, checkpointer):
    from ..context import science_middleware
    from ..context.recorded import ScienceRecordedModel
    from ..providers.model_factory import backend_for, LiveModelDescriptor, worker_instructions
    material_ids = repo.candidate_material_ids(task)
    package = await asyncio.to_thread(repo.package, task)

    async def read_artifact(artifact_id: str):
        return await asyncio.to_thread(repo.read_artifact, task, artifact_id)

    literature = None

    async def locate(runtime: ToolRuntime, query: str = "", document_id: str | None = None,
                     offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                     limit: Annotated[int, Field(ge=1, le=MAX_LOCATION_PAGE, strict=True)] = DEFAULT_LOCATION_PAGE):
        nonlocal literature
        if literature is None:
            from ..profiles.literature import service
            literature = service(repo, calls)
        return await literature.locate(task, query, document_id=document_id, offset=offset, limit=limit,
            operation_id=f"{task.task_id}/{runtime.tool_call_id}/locate")

    async def read_span(span_id: str):
        return await asyncio.to_thread(repo.read_span, task, span_id)

    definitions = [
                 ("read_artifact", read_artifact, "Read the exact authorized immutable artifact and its bound conditions."),
                 ("locate", locate, "List one metadata-only page of authorized source positions. Optional document_id scopes a known document; empty query enumerates it. Use next_offset while has_more, with limit at most 32. This does not read source text or approve an author's relevance choice; use read_span to inspect the original."),
                 ("read_span", read_span, "Read exact source text and context, preserving source dependencies.")]
    definitions.extend(memory_tool_definitions(repo, task, calls))
    tools = [StructuredTool.from_function(coroutine=function, name=name, description=description,
                **({"args_schema": MEMORY_INPUTS[name]} if name in MEMORY_INPUTS else {}))
             for name, function, description in definitions
             if name in task.allowed_capabilities]
    backend = backend_for(repo, task)
    model = ScienceRecordedModel(task=task, calls=calls, backend=backend,
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task, repo, material_ids=material_ids))
    settings = repo.runtime_settings()
    middleware = science_middleware(repo, task, calls, model,
        summary_trigger=("messages", settings["summary_trigger"]),
        summary_keep=("messages", settings["summary_keep"]))
    prompt = {"kind": "science_worker", "role": task.role, "work_kind": task.work_kind, "subject_id": task.subject_id,
              "final_output_rules": output_rules(task.work_kind)}
    if task.challenge_of:
        prompt["review_phase"] = "challenge"
        prompt["challenge_instruction"] = ("Independently review the complete supplied scientific snapshot. "
            "The other review is unavailable: do not infer, retrieve or reproduce it. Return your own complete "
            "assigned assessment, comparison or fourteen-criterion review, with sourced objections and obligations.")
    prompt["obligation_instruction"] = ("Method and Plan must retain every package.review_obligations item. "
        "These are the combined independent review obligations, including program-qualified colliding local keys. "
        "When upstream challenge artifacts are supplied, retain their concrete objections and obligations alongside "
        "the initial reviews. A positive initial assessment does not cancel an independent challenge finding. "
        "Use package.review_findings keys for replies, revisions and resolved_finding_keys; finding_sources maps "
        "these keys to immutable original review IDs and original local keys. Distinct opinions are never merged. "
        "For comparisons, assessment_ids must identify the two original assessment artifacts; assessment_challenge "
        "artifacts supply additional independent constraints, not replacement assessment IDs.")
    if isinstance(backend, LiveModelDescriptor):
        prompt.update(instructions=worker_instructions(task), prompt_version="live-scientific-role/v1")
    agent = create_agent(model, tools=tools,
        system_prompt=json.dumps(prompt),
        middleware=[*middleware, ToolAuthorization(task, repo)],
        response_format=ToolStrategy(draft_schema(task.work_kind, material_ids=material_ids,
            scientific_coverage=bool(package.scientific_coverage_contract)), handle_errors=False),
        checkpointer=checkpointer, name=f"proposal_{task.work_kind}")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 12, 32)}

    async def invoke(initial=None):
        with tracing_context(enabled=False):
            snapshot = await agent.aget_state(config)
            if initial is None:
                if snapshot.values and not snapshot.next:
                    return snapshot.values
                if not snapshot.values:
                    initial = {"messages": [HumanMessage(
                        content="Use the supplied proposal task package and return only your assigned scientific content.",
                        id=f"{task.task_id}/input")]}
            return await agent.ainvoke(initial, config, durability="sync")

    feedback = None
    for correction in (0, 1):
        output = await asyncio.create_task(invoke(feedback), context=Context())
        value = output.get("structured_response")
        if value is None:
            raise FrameworkError("invalid_model_output", "Worker ended without a structured proposal draft")
        draft = validate_draft(value, task, material_ids=material_ids,
            scientific_coverage=bool(package.scientific_coverage_contract))
        problem = _revision_scope_problem(task, draft, repo)
        if correction == 0 and problem is not None:
            feedback = {"messages": [HumanMessage(
                content=("Your previous proposal draft was not submitted because its revision scope was invalid. "
                         + problem + " Resubmit the same scientific revision with the exact authorized original_ids; "
                         "do not add facts or change the review findings."),
                id=f"{task.task_id}/revision-scope-feedback")]}
            continue
        if correction == 1 and problem is not None:
            raise FrameworkError("revision_scope", problem)
        return ProposalResult(draft=draft,
            read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
            artifact_read_set=await asyncio.to_thread(repo.proposal_reads, task.task_id),
            call_ids=await asyncio.to_thread(calls.ids, task.task_id))
    raise AssertionError("proposal correction loop exhausted")
