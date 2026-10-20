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
from ..context.middleware import ScienceAgentState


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
    """Incomplete reports and unread citations get original-Agent tool feedback.

    This is not format repair or an independent scientific resampling. Native
    LangChain validation preserves the original reply and task call allowance.
    """
    package = repo.package(task)
    reading_feedback = task.work_kind in {"acquire", "extract"}
    if package.acquisition_intent is None and not reading_feedback:
        return ToolStrategy(schema, handle_errors=False)
    expected = (set(package.acquisition_intent["request"]["gap_ids"])
                if package.acquisition_intent is not None else None)

    class BoundReport(ScienceDraft):
        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return schema

        @model_validator(mode="after")
        def complete_report(self):
            if package.scientific_coverage_contract and task.work_kind == "extract" and not self.extraction_coverage:
                raise ValueError("extraction_coverage must declare the relevant source modules and their current extraction status")
            if expected is not None and (len(self.gap_results) != len(expected)
                    or {item.gap_id for item in self.gap_results} != expected):
                raise ValueError("gap_results must cover exactly once every assigned gap_id: " + repr(sorted(expected)))
            if expected is not None:
                with repo.workspace.connection() as db:
                    requested = {json.loads(row[0]).get("span_id") for row in db.execute(
                        "SELECT args FROM tools WHERE run_id=? AND task_id=? AND name='read_span'", (repo.run_id,task.task_id))}
                    delivered = requested & {r.span_id for r in repo._science_reads(db,task.task_id)}
                if any(not set(item.span_ids) <= delivered for item in self.gap_results):
                    raise ValueError("gap_results.span_ids must be explicitly requested and actually delivered; use [] when unable/unresolved without new evidence")
            if reading_feedback:
                problem, _ = _source_read_problem(task, repo, self)
                catalogue = _catalog_screening_instruction(
                    _catalog_screening_ids(task, package, self, repo.documents(task)))
                mappings = _module_mapping_problem(task, repo, self)
                if problem or catalogue or mappings:
                    raise ValueError("\n".join(item for item in (
                        _source_read_instruction(problem) if problem else None, catalogue, mappings) if item))
            return self

    def feedback(error):
        # LangChain wraps schema validation exceptions. Only Pydantic output
        # defects are feedback; authorization/storage failures remain failures.
        original = error
        validation = False
        while original is not None:
            if isinstance(original, FrameworkError):
                raise original
            validation |= isinstance(original, ValidationError)
            cause = getattr(original, "source", None) or original.__cause__
            if cause is None:
                break
            original = cause
        if not validation:
            raise original
        return ("This draft was not submitted. Correct the exact reported defect in this same task, "
            "using authorized source tools and the original budget. Keep scientific claims source-bound; "
            "do not treat a run-wide coverage directory as this task's actual readings. " + str(error))

    if expected is not None:
        class BoundAcquisition(BoundReport):
            gap_results: tuple[GapAcquisitionResult, ...]
        BoundReport = BoundAcquisition
    BoundReport.__name__ = "ScienceDraft"
    BoundReport.__module__ = ScienceDraft.__module__  # Checkpoints revive the stable public contract.
    return ToolStrategy(BoundReport, handle_errors=feedback)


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
                       scientific_coverage=bool(package.scientific_coverage_contract) if package else False,
                       eligible_evidence_ids=package.eligible_evidence_ids if package else None)
    except FrameworkError as error:
        if error.code == "invalid_model_output" and package is not None and (
                package.acquisition_intent is not None or package.scientific_coverage_contract and task.work_kind == "extract"):
            # BoundReport supplies a recorded ToolMessage for incomplete report
            # content. Scope/duty violations still fail above; no format call
            # is allowed to invent the missing scientific explanation.
            return
        raise


def _local_read_names(task, repo):
    names = set(LOCAL_READ_INPUTS)
    # A single locate may use a remote selector. Only lexical locations share
    # the local receipt queue; remote cancellation and transport stay native.
    if "locate" in task.allowed_capabilities and repo.package(task).selector != "lexical":
        names.remove("locate")
    return names


async def _serialized_local_read(lock, invoke):
    async with lock:
        pending = asyncio.create_task(invoke())
        cancelled = False
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                # Cancelling to_thread does not stop its SQLite thread. Drain
                # this local operation before another tool can acquire the lock.
                cancelled = True
            except BaseException:
                if not cancelled:
                    raise
        if cancelled:
            if not pending.cancelled():
                pending.exception()  # Consume a concurrent failure before cancellation propagates.
            raise asyncio.CancelledError
        return pending.result()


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


def _catalog_screening_ids(task, package, draft, documents):
    """Recognize only frozen, unavailable metadata; never grant scientific reads."""
    if task.work_kind not in {"acquire", "extract"} or not package.material_coverage:
        return ()
    parsed = {document.source_id for document in documents}
    unavailable = {source["source_id"] for source in package.material_coverage.get("sources", ())
                   if source.get("parsed") is False and "document_id" in source
                   and source["document_id"] is None and source["source_id"] not in parsed}
    return tuple(sorted({screening.source_id for screening in draft.source_screenings
                         if screening.source_id in unavailable and screening.basis == "catalog"
                         and not screening.span_ids}))


def _catalog_screening_instruction(source_ids):
    if not source_ids:
        return None
    return ("These frozen catalogue entries have no authorized parsed document: " + ", ".join(source_ids)
            + ". Author source_screenings require a parsed source; metadata alone cannot be submitted as an author "
            "reading choice. Correct those declarations in this same draft and preserve unavailable material as an "
            "unresolved limitation or gap. Do not invent spans, treat missing fulltext as scientific exclusion, or "
            "change the independent Reviewer's coverage judgment. Already delivered source text need not be read "
            "again merely to correct these catalogue declarations.")


def _unread_screening_context(package, draft, reads, *, catalogue_ids=()):
    """Return exact screen/required spans the worker cited without reading."""

    citations = (*(screening for screening in draft.source_screenings
                   if not (screening.source_id in catalogue_ids and screening.basis == "catalog"
                           and not screening.span_ids)), *(draft.extraction_coverage or ()))
    if citations:
        read_ids = {read.span_id for read in reads}
        missing = []
        authorized = set(package.source_ids)
        for screening in citations:
            if screening.source_id not in authorized:
                missing.append(screening.source_id)
                continue
            missing.extend(span for span in screening.span_ids if span not in read_ids)
        if missing:
            return "Unread source-screening or module citations: " + ", ".join(sorted(set(missing)))
    read_ids = {read.span_id for read in reads}
    required = sorted(set(package.required_span_ids) - read_ids)
    if required:
        return "Unread required source spans: " + ", ".join(required)
    return None


def _source_read_instruction(problem):
    return ("Your draft was not submitted because it cites source text not actually read by this task. "
        "Use read_span for the exact missing citations, then reconsider and resubmit your source-bound draft. "
        "The package's run-wide actual_read_span_ids is a coverage directory, not this task's reading receipt. "
        + problem)


def _source_read_problem(task, repo, draft):
    """Use the task's actual delivery records; coverage/history cannot grant reads."""
    with repo.workspace.connection() as db:
        package = repo._package(db, task)  # Also checks exact saved task identity.
        documents = repo._documents(db, task)
        authorized = set(package.source_ids) | {doc.source_id for doc in documents}
        catalogue_ids = _catalog_screening_ids(task, package, draft, documents)
        citations = (*draft.source_screenings, *(draft.extraction_coverage or ()))
        if (any(item.source_id not in authorized and not (item.source_id in catalogue_ids
                and item.basis == "catalog" and not item.span_ids) for item in draft.source_screenings)
                or any(item.source_id not in authorized for item in draft.extraction_coverage or ())):
            raise FrameworkError("scope_violation", "Source screening exceeds this task's source grant")
        owners = {span.span_id: doc.source_id for doc in documents for span in doc.spans}
        if any(span in owners and owners[span] != item.source_id
               for item in citations for span in item.span_ids):
            raise FrameworkError("scope_violation", "Source screening cites a different source")
        revisions = {span.span_id: doc.document_id for doc in documents for span in doc.spans}
        if any(span in revisions and revisions[span] != item.document_id
               for item in draft.extraction_coverage or () for span in item.span_ids):
            raise FrameworkError("scope_violation", "Module citation belongs to another document revision")
        reads = repo._science_reads(db, task.task_id)
        # An acquire task can gain source grants through its recorded fetches.
        package = package.model_copy(update={"source_ids": tuple(sorted(authorized))})
        problem = _unread_screening_context(package, draft, reads, catalogue_ids=catalogue_ids)
        from ..storage.science_submission import extraction_mapping_diagnostics
        mappings = extraction_mapping_diagnostics(repo, db, task, package, draft, reads)
        missing = sorted({span for item in mappings if item["code"] == "unread_source"
                          for span in item["required_span_ids"]})
        if missing:
            problem = (problem + "; " if problem else "") + "Unread mapped-object source spans: " + ", ".join(missing)
        return problem, sorted(read.span_id for read in reads)


def _module_mapping_problem(task, repo, draft):
    from ..storage.science_submission import extraction_mapping_diagnostics
    with repo.workspace.connection() as db:
        package = repo._package(db, task)
        mappings = extraction_mapping_diagnostics(repo, db, task, package, draft,
                                                  repo._science_reads(db, task.task_id))
    defects = [item for item in mappings if item["code"] in {"module_mapping", "missing_module_mapping"}]
    if defects:
        return ("Every newly extracted atom, statement and relation needs an explicit module mapping. "
                "Mapped scientific objects must cite at least one of their module's exact source spans. "
                "Correct your module declarations using the authorized objects and original sources; "
                "do not invent citations or reread already delivered text solely to change the read count. "
                + json.dumps(defects, sort_keys=True, ensure_ascii=False))
    return None


class SourceReadFeedbackState(ScienceAgentState):
    source_read_feedback: str | None
    source_read_feedback_reads: list[str]


class SourceReadFeedbackMiddleware(AgentMiddleware):
    """Checkpoint exact unresolved reading duties and their progress baseline."""
    state_schema = SourceReadFeedbackState

    def __init__(self, task, repo):
        self.task, self.repo = task, repo

    async def aafter_model(self, state, runtime):
        response = next((message for message in reversed(state["messages"])
                         if isinstance(message, AIMessage)), None)
        if (response is None or len(response.tool_calls) != 1
                or response.tool_calls[0]["name"] != "ScienceDraft"):
            return None
        package = await asyncio.to_thread(self.repo.package, self.task)
        try:
            draft = validate_draft(response.tool_calls[0]["args"], self.task,
                material_coverage=bool(package.material_coverage),
                scientific_coverage=bool(package.scientific_coverage_contract),
                eligible_evidence_ids=package.eligible_evidence_ids)
        except FrameworkError as error:
            if error.code == "invalid_model_output" and (package.acquisition_intent is not None
                    or package.scientific_coverage_contract and self.task.work_kind == "extract"):
                return None  # Existing incomplete acquisition-report feedback.
            raise
        problem, reads = await asyncio.to_thread(_source_read_problem, self.task, self.repo, draft)
        if problem:
            previous = state.get("source_read_feedback_reads")
            if previous is not None and not set(previous) < set(reads):
                raise FrameworkError("unread_source", "Source-read correction made no new actual readings: " + problem)
            return {"source_read_feedback": _source_read_instruction(problem),
                    "source_read_feedback_reads": reads}
        return {"source_read_feedback": None}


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
        value = await asyncio.to_thread(repo.artifacts, task)
        # An empty Python list is otherwise interpreted by ToolNode as empty
        # content blocks. Keep the same JSON result in the text-only contract.
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

    async def rank_evidence(runtime: ToolRuntime):
        from .evidence_selection import rank_evidence as rank
        value = await rank(repo, task, calls, f"{task.task_id}/{runtime.tool_call_id}/evidence-pairs")
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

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
    if task.work_kind in {"acquire", "extract"} and package.material_coverage:
        prompt["author_screening_scope"] = (
            "The coverage directory also lists unavailable catalogue sources. Author source_screenings require an "
            "authorized parsed document; an unparsed entry remains an unresolved material gap, not an author "
            "exclusion or a reading receipt. The independent Reviewer assesses its coverage separately.")
    output_schema = draft_schema(task.work_kind, material_coverage=bool(package.material_coverage),
        scientific_coverage=bool(package.scientific_coverage_contract),
        eligible_evidence_ids=package.eligible_evidence_ids,
        review_artifact_ids=package.review_artifact_ids if task.work_kind == "review" else None,
        acquisition_gap_ids=package.acquisition_intent["request"]["gap_ids"] if package.acquisition_intent else None)
    read_feedback = ([SourceReadFeedbackMiddleware(task, repo)]
                     if task.work_kind in {"acquire", "extract"} else [])
    agent = create_agent(model, tools=tools,
        system_prompt=json.dumps(prompt, sort_keys=True),
        middleware=[*middleware, *read_feedback, ToolAuthorization(task, repo)],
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

    output = await asyncio.create_task(invoke(), context=Context())
    value = output.get("structured_response")
    if value is None:
        raise FrameworkError("invalid_model_output", "Worker ended without a structured science draft")
    draft = validate_draft(value, task, material_coverage=bool(repo.package(task).material_coverage),
                           scientific_coverage=bool(package.scientific_coverage_contract),
                           eligible_evidence_ids=repo.package(task).eligible_evidence_ids)
    if task.work_kind in {"acquire", "extract"}:
        problem, _ = await asyncio.to_thread(_source_read_problem, task, repo, draft)
        if problem:
            raise FrameworkError("unread_source", "Final draft still cites unread source text: " + problem)
        catalogue = _catalog_screening_instruction(
            _catalog_screening_ids(task, package, draft, await asyncio.to_thread(repo.documents, task)))
        if catalogue:
            raise FrameworkError("invalid_model_output", catalogue)
        mappings = await asyncio.to_thread(_module_mapping_problem, task, repo, draft)
        if mappings:
            raise FrameworkError("invalid_model_output", mappings)
    return ScienceResult(draft=draft,
        read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
        call_ids=await asyncio.to_thread(calls.ids, task.task_id))
