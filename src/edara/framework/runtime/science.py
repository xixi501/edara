"""Task-local scientific agents with pre-dispatch authorization and saved drafts."""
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
from pydantic import Field, ValidationError, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..domain.science import ScienceResult, ScienceDraft, GapAcquisitionResult
from ..domain.science_output import draft_schema, validate_draft, RULES
from ..literature.directory import document_metadata, DEFAULT_LOCATION_PAGE, MAX_LOCATION_PAGE
from ..storage.readonly_tools import (EmptyInput, ReadSpanInput as ReadInput, LocateInput,
    LOCAL_READ_INPUTS, authorize_read, validate_read_batch)
from ..domain.memory import SearchMemoryInput, ReadMemoryInput, ReadWorkingHistoryInput
from ..context.working_history import authorize_memory_tool, memory_tool_definitions


class SearchInput(Contract):
    provider: str
    query: str = Field(min_length=1)


class AcquireInput(Contract):
    search_id: str = Field(min_length=1)
    candidate_index: int = Field(ge=0)


MEMORY_INPUTS = {"search_memory": SearchMemoryInput, "read_memory": ReadMemoryInput,
                 "read_working_history": ReadWorkingHistoryInput}
TOOL_INPUTS = {"catalog": EmptyInput, "search": SearchInput, "acquire": AcquireInput,
               "locate": LocateInput, "read_span": ReadInput, "artifacts": EmptyInput,
               "rank_evidence": EmptyInput, **MEMORY_INPUTS}


def acquisition_output(task, repo, schema):
    """Incomplete work reports get tool feedback inside the original Agent loop.

    This is not format repair or an independent scientific resampling. Native
    LangChain validation preserves the original reply and task call allowance.
    """
    package = repo.package(task)
    if package.acquisition_intent is None:
        return ToolStrategy(schema, handle_errors=False)
    expected = set(package.acquisition_intent["request"]["gap_ids"])

    class BoundReport(ScienceDraft):
        gap_results: tuple[GapAcquisitionResult, ...]

        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return schema

        @model_validator(mode="after")
        def complete_report(self):
            if len(self.gap_results) != len(expected) or {item.gap_id for item in self.gap_results} != expected:
                raise ValueError("gap_results must cover exactly once every assigned gap_id: " + repr(sorted(expected)))
            with repo.workspace.connection() as db:
                requested = {json.loads(row[0]).get("span_id") for row in db.execute(
                    "SELECT args FROM tools WHERE run_id=? AND task_id=? AND name='read_span'", (repo.run_id,task.task_id))}
                delivered = requested & {r.span_id for r in repo._science_reads(db,task.task_id)}
            if any(not set(item.span_ids) <= delivered for item in self.gap_results):
                raise ValueError("gap_results.span_ids must be explicitly requested and actually delivered; use [] when unable/unresolved without new evidence")
            return self

    BoundReport.__name__ = "ScienceDraft"
    BoundReport.__module__ = ScienceDraft.__module__  # Checkpoints revive the stable public contract.
    return ToolStrategy(BoundReport, handle_errors=lambda error: "This work report was not submitted. Complete the same bound acquisition report within the original task allowance; do not change its Policy method or claim a gap resolved. " + str(error))


def authorize(task, repo, name, arguments):
    if name not in TOOL_INPUTS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use capability: {name}")
    if name in MEMORY_INPUTS:
        authorize_memory_tool(repo, task, name, arguments)
        return
    if name in LOCAL_READ_INPUTS:
        with repo.workspace.connection() as db:
            authorize_read(repo, db, task, name, arguments)
        return
    try:
        TOOL_INPUTS[name].model_validate(arguments)
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Tool arguments violate the contract") from exc
    if repo.task(task.task_id) != task:
        raise FrameworkError("unauthorized", "Task differs from its saved authorization")
    package = repo.package(task)
    if name == "search":
        from ..literature.authorization import authorize_query
        authorize_query(package, arguments["provider"], arguments["query"])
    if name == "acquire":
        rows = repo.searches(task)
        row = next((item for item in rows if arguments["search_id"] in
                    {item.get("search_id"), item.get("operation_id")}), None)
        if row is None or arguments["candidate_index"] >= len(row.get("candidates", [])):
            raise FrameworkError("scope_violation", "Acquisition must reference a returned authorized candidate")


def validate_batch(response: AIMessage, task, repo):
    if response.invalid_tool_calls or not response.tool_calls:
        raise FrameworkError("invalid_model_output", "A science worker must return valid typed tool calls")
    if len(response.tool_calls) > 1:
        validate_read_batch(response, task, repo, TOOL_INPUTS)
        return
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "ScienceDraft":
        authorize(task, repo, call["name"], call["args"])
        return
    package = repo.package(task) if repo is not None else None
    try:
        validate_draft(call["args"], task, material_coverage=bool(package.material_coverage) if package else False,
                       eligible_evidence_ids=package.eligible_evidence_ids if package else None)
    except FrameworkError as error:
        if error.code == "invalid_model_output" and package is not None and package.acquisition_intent is not None:
            # BoundReport supplies a recorded ToolMessage for incomplete report
            # content. Scope/duty violations still fail above; no format call
            # is allowed to invent the missing scientific explanation.
            return
        raise


class ToolAuthorization(AgentMiddleware):
    def __init__(self, task, repo):
        self.task, self.repo = task, repo

    async def awrap_tool_call(self, request, handler):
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


def _unread_screening_context(package, draft, reads):
    """Return exact screen/required spans the worker cited without reading."""

    if draft.source_screenings:
        read_ids = {read.span_id for read in reads}
        missing = []
        authorized = set(package.source_ids)
        for screening in draft.source_screenings:
            if screening.source_id not in authorized:
                missing.append(screening.source_id)
                continue
            missing.extend(span for span in screening.span_ids if span not in read_ids)
        if missing:
            return "Unread source-screening citations: " + ", ".join(sorted(set(missing)))
    read_ids = {read.span_id for read in reads}
    required = sorted(set(package.required_span_ids) - read_ids)
    if required:
        return "Unread required source spans: " + ", ".join(required)
    return None


async def execute_science_worker(task, repo, calls, checkpointer):
    from ..context import science_middleware
    from ..context.recorded import ScienceRecordedModel
    from ..profiles.literature import service
    literature = service(repo, calls)

    async def catalog():
        return {"sources": await asyncio.to_thread(repo.catalog, task),
            "documents": [document_metadata(document) for document in await asyncio.to_thread(repo.documents, task)],
            "searches": await asyncio.to_thread(repo.searches, task),
            "read_ids": [read.span_id for read in await asyncio.to_thread(repo.science_reads, task.task_id)]}

    async def search(provider: str, query: str, runtime: ToolRuntime):
        return await literature.search(task, f"{task.task_id}/{runtime.tool_call_id}/search", provider, query)

    async def acquire(search_id: str, candidate_index: int, runtime: ToolRuntime):
        return await literature.acquire(task, f"{task.task_id}/{runtime.tool_call_id}/acquire", search_id, candidate_index)

    async def locate(runtime: ToolRuntime, query: str = "", document_id: str | None = None,
                     offset: Annotated[int, Field(ge=0, strict=True)] = 0,
                     limit: Annotated[int, Field(ge=1, le=MAX_LOCATION_PAGE, strict=True)] = DEFAULT_LOCATION_PAGE):
        return await literature.locate(task, query, document_id=document_id, offset=offset, limit=limit,
            operation_id=f"{task.task_id}/{runtime.tool_call_id}/locate")

    async def read_span(span_id: str):
        return await asyncio.to_thread(literature.read_span, task, span_id)

    async def artifacts():
        return await asyncio.to_thread(repo.artifacts, task)

    async def rank_evidence(runtime: ToolRuntime):
        from .evidence_selection import rank_evidence as rank
        return await rank(repo, task, calls, f"{task.task_id}/{runtime.tool_call_id}/evidence-pairs")

    definitions = [
        ("catalog", catalog, "List source metadata and document identities/span counts; use locate for paged positions. This is not a source reading."),
        ("search", search, "Search an authorized provider within this task's exact-query or goal-bound query grant."),
        ("acquire", acquire, "Acquire and completely parse a source-bound candidate. Return its document identity/span count, then use locate for positions."),
        ("locate", locate, "Return one metadata-only page of authorized span positions. Use query to rank, optional document_id to scope, and offset/limit (default 16; maximum 32). Follow next_offset while has_more; empty query enumerates all positions across pages, including limitations. No source text is read."),
        ("read_span", read_span, "Read an exact source span and its context, recording actual dependencies."),
        ("artifacts", artifacts, "Read authorized scientific objects and their independent review states; assigned review objects include required_source_span_ids."),
        ("rank_evidence", rank_evidence, "Rank all authorized atom and evidence pairs by relevance; this never changes scientific review or its coverage."),
    ]
    definitions.extend(memory_tool_definitions(repo, task, calls))
    # Inferred schemas retain ToolRuntime as an injected argument; supplying the
    # public-only args_schema here would remove its injection metadata.
    tools = [StructuredTool.from_function(coroutine=function, name=name, description=description,
                **({"args_schema": MEMORY_INPUTS[name]} if name in MEMORY_INPUTS else {}))
             for name, function, description in definitions
             if name in task.allowed_capabilities]
    from ..providers.model_factory import backend_for, LiveModelDescriptor, worker_instructions
    backend = backend_for(repo, task)
    model = ScienceRecordedModel(task=task, calls=calls, backend=backend,
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task, repo))
    settings = repo.runtime_settings()
    middleware = science_middleware(repo, task, calls, model,
        summary_trigger=("messages", settings["summary_trigger"]),
        summary_keep=("messages", settings["summary_keep"]))
    prompt = {"kind": "science_worker", "role": task.role, "work_kind": task.work_kind, "goal": task.goal,
              "instructions": "Use one authorized tool at a time. Cite exact source spans. Author drafts cannot self-approve; independent reviews cover only actually reread sources.",
              "final_output_rules": RULES[task.work_kind]}
    if isinstance(backend, LiveModelDescriptor):
        prompt.update(instructions=worker_instructions(task), prompt_version="live-scientific-role/v1")
    package = repo.package(task)
    output_schema = draft_schema(task.work_kind, material_coverage=bool(package.material_coverage),
        eligible_evidence_ids=package.eligible_evidence_ids,
        review_artifact_ids=package.review_artifact_ids if task.work_kind == "review" else None,
        acquisition_gap_ids=package.acquisition_intent["request"]["gap_ids"] if package.acquisition_intent else None)
    agent = create_agent(model, tools=tools,
        system_prompt=json.dumps(prompt, sort_keys=True),
        middleware=[*middleware, ToolAuthorization(task, repo)],
        response_format=acquisition_output(task, repo, output_schema), checkpointer=checkpointer,
        name=f"science_{task.work_kind}")
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 8, 8)}

    async def invoke(initial=None):
        with tracing_context(enabled=False):
            snapshot = await agent.aget_state(config)
            if initial is None:
                if snapshot.values and not snapshot.next:
                    return snapshot.values
                if not snapshot.values:
                    initial = {"messages": [HumanMessage(
                        content="Work within the supplied scientific task package.", id=f"{task.task_id}/input")]}
            return await agent.ainvoke(initial, config, durability="sync")

    feedback = None
    for correction in (0, 1):
        output = await asyncio.create_task(invoke(feedback), context=Context())
        value = output.get("structured_response")
        if value is None:
            raise FrameworkError("invalid_model_output", "Worker ended without a structured science draft")
        draft = validate_draft(value, task, material_coverage=bool(repo.package(task).material_coverage),
                               eligible_evidence_ids=repo.package(task).eligible_evidence_ids)
        if correction == 0 and task.work_kind in {"acquire", "extract"}:
            reads = await asyncio.to_thread(repo.science_reads, task.task_id)
            problem = _unread_screening_context(package, draft, reads)
            if problem is not None:
                feedback = {"messages": [HumanMessage(
                    content=("Your previous draft was not submitted: it cites source text that was not actually read in this task. "
                             "Use read_span for these exact citations (correct malformed IDs if present), then resubmit the same "
                             "scientific object without adding facts or changing judgments. " + problem),
                    id=f"{task.task_id}/source-read-feedback")]}
                continue
        if correction == 1:
            reads = await asyncio.to_thread(repo.science_reads, task.task_id)
            problem = _unread_screening_context(package, draft, reads)
            if problem is not None:
                raise FrameworkError("unread_source", "Worker did not read the cited source spans after feedback: " + problem)
        return ScienceResult(draft=draft,
            read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
            call_ids=await asyncio.to_thread(calls.ids, task.task_id))
    raise AssertionError("science correction loop exhausted")
