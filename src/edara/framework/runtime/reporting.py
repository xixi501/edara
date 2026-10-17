"""Report agents reuse the recorded boundary and framework execution identity."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

import asyncio
from contextvars import Context
from copy import deepcopy
from types import SimpleNamespace

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import Field, ValidationError

from ..context.builder import check_capacity
from ..context.middleware import DurableCallIdentity, RecordedSummarization, ScienceAgentState
from ..context.recorded import ScienceRecordedModel
from ..domain.contracts import Contract, FrameworkError
from ..domain.reporting import REPORT_KINDS, ReportDraft, ReportResult, ReportSnapshot
from ..reporting.catalog import report_directory
from ..storage.blobs import canonical


class ReadBasisInput(Contract):
    key: str = Field(min_length=1)


TOOLS = {"read_claim_basis", "read_quantity"}


def authorize(task, repo, name, arguments):
    if name not in TOOLS or name not in task.allowed_capabilities:
        raise FrameworkError("unavailable_capability", f"Task cannot use capability: {name}")
    try:
        ReadBasisInput.model_validate(arguments)
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Report read arguments violate the contract") from exc
    if repo.task(task.task_id) != task:
        raise FrameworkError("unauthorized", "Task differs from its saved authorization")
    package = repo.report_package(task)
    basis = next((b for b in package["snapshot"]["basis"] if b["key"] == arguments["key"]), None)
    if basis is None or (name == "read_quantity" and basis["kind"] != "quantity"):
        raise FrameworkError("scope_violation", "Report basis lies outside the authorized read capability")


def validate_batch(response: AIMessage, task, repo):
    if response.invalid_tool_calls or len(response.tool_calls) != 1:
        raise FrameworkError("invalid_model_output", "A report worker must return exactly one tool call")
    call = response.tool_calls[0]
    if not call.get("id"):
        raise FrameworkError("invalid_model_output", "A tool call requires a stable identity")
    if call["name"] != "ReportDraft":
        authorize(task, repo, call["name"], call["args"])
        return
    try:
        draft = ReportDraft.model_validate(call["args"])
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Report draft violates the contract") from exc
    if (task.work_kind not in REPORT_KINDS or draft.kind != task.work_kind
            or task.role != ("reviewer" if draft.kind == "review_report" else "design")):
        raise FrameworkError("scope_violation", "Report draft exceeds its authorized work or independent role")


class ReportToolAuthorization(AgentMiddleware):
    def __init__(self, task, repo):
        self.task, self.repo = task, repo

    async def awrap_tool_call(self, request, handler):
        call = request.tool_call
        await asyncio.to_thread(authorize, self.task, self.repo, call["name"], call["args"])
        await asyncio.to_thread(self.repo.record_tool_use, self.task,
            f"{self.task.task_id}/{call['id']}", call["name"], call["args"])
        result = await handler(request)
        if getattr(result, "status", None) == "error":
            raise FrameworkError("tool_failed", str(result.content))
        return result


class ReportContext(AgentMiddleware):
    state_schema = ScienceAgentState

    def __init__(self, task, repo):
        self.task, self.repo = task, repo

    async def abefore_model(self, state, runtime):
        pending = state.get("pending_operation_id")
        if not pending:
            raise FrameworkError("missing_operation", "Report context requires a checkpointed operation")
        if state.get("prepared_context_operation_id") == pending:
            return None
        package = deepcopy(await asyncio.to_thread(self.repo.report_package, self.task))
        snapshot = ReportSnapshot.model_validate(package["snapshot"])
        if snapshot.run_id != self.task.run_id or self.task.target_id not in snapshot.target_ids:
            raise FrameworkError("scope_violation", "Report snapshot belongs to another run or target")
        # Directory metadata is not source reading. Bodies arrive only through
        # authorized tools, which persist their actual read sets in the repository.
        package["snapshot"] = report_directory(snapshot)
        context = {"kind": "report_package", "work_kind": self.task.work_kind, **package}
        return {"prepared_context_operation_id": pending, "prepared_context": context}

    async def awrap_model_call(self, request, handler):
        state = request.state
        pending = state.get("pending_operation_id")
        if not pending or state.get("prepared_context_operation_id") != pending:
            raise FrameworkError("context_coverage", "Report context must bind its pending operation")
        context = state["prepared_context"]
        messages = [HumanMessage(content=canonical(context).decode(), id=f"{pending}/materials"),
                    *request.messages]
        prepared = ([request.system_message] if request.system_message is not None else []) + messages
        limit = context.get("input_token_limit", 200000)
        check_capacity(prepared, request.tools, limit)
        model = request.model.model_copy(update={"operation_id": pending, "input_limit": limit,
            "output_limit": context.get("output_token_limit", 8000)})
        return await handler(request.override(model=model, messages=messages))


class _SummaryPackage:
    """Expose only report capacity to the existing recorded summary middleware."""
    def __init__(self, repo):
        self.repo = repo

    def package(self, task):
        package = self.repo.report_package(task)
        return SimpleNamespace(input_token_limit=package.get("input_token_limit", 200000),
                               output_token_limit=package.get("output_token_limit", 8000))


async def execute_report_worker(task, repo, calls, checkpointer):
    from ..providers.reporting_fake import ReportFakeModel

    if task.work_kind not in REPORT_KINDS:
        raise FrameworkError("scope_violation", "Report worker requires an authorized report task")

    async def read_claim_basis(key: str):
        return await asyncio.to_thread(repo.read_claim_basis, task, key)

    async def read_quantity(key: str):
        return await asyncio.to_thread(repo.read_quantity, task, key)

    tools = [StructuredTool.from_function(coroutine=function, name=name, args_schema=ReadBasisInput,
        description=description) for name, function, description in (
            ("read_claim_basis", read_claim_basis, "Read an exact authorized source, artifact or fact and record its dependency."),
            ("read_quantity", read_quantity, "Read a program-computed quantity with units, analysis identity and verification status."))
        if name in task.allowed_capabilities]
    model = ScienceRecordedModel(task=task, calls=calls, backend=ReportFakeModel(),
        operation_prefix=f"{task.task_id}/worker",
        validate_response=lambda response: validate_batch(response, task, repo))
    settings = repo.runtime_settings()
    middleware = [DurableCallIdentity(task, model.operation_prefix),
        RecordedSummarization(_SummaryPackage(repo), task, calls, model,
            trigger=("messages", settings.get("summary_trigger", 12)),
            keep=("messages", settings.get("summary_keep", 4))),
        ReportContext(task, repo), ReportToolAuthorization(task, repo)]
    agent = create_agent(model, tools=tools,
        system_prompt=("Write or independently review the assigned research report. Read the authorized bases. "
            "Keep source reports, hypotheses, measured observations and interpretations distinct. "
            "Use {{quantity:KEY}} for every reported number; never recalculate. Preserve all required disclosures. "
            "A successful compilation or accepted report does not prove the scientific hypothesis."),
        middleware=middleware, response_format=ToolStrategy(ReportDraft, handle_errors=False),
        checkpointer=checkpointer, name=f"report_{task.work_kind}")
    # A tool iteration also traverses identity, summary, context and after-model
    # nodes. Graph steps are not model calls; the ledger still enforces the
    # unchanged task allowance and no automatic response retry is enabled.
    config = {"configurable": {"thread_id": f"{task.run_id}/worker/{task.task_id}"},
              "recursion_limit": graph_recursion_limit(task.resources, 12, 32)}

    async def invoke():
        with tracing_context(enabled=False):
            saved = await agent.aget_state(config)
            if saved.values and not saved.next:
                return saved.values
            initial = None if saved.values else {"messages": [HumanMessage(
                content="Use the exact report snapshot and preserve its conditions, uncertainty and history.",
                id=f"{task.task_id}/input")]}
            return await agent.ainvoke(initial, config, durability="sync")

    output = await asyncio.create_task(invoke(), context=Context())
    draft = output.get("structured_response")
    if not isinstance(draft, ReportDraft):
        raise FrameworkError("invalid_model_output", "Worker ended without a structured report draft")
    package = await asyncio.to_thread(repo.report_package, task)
    return ReportResult(draft=draft, snapshot_id=package["snapshot"]["snapshot_id"],
        basis_read_keys=await asyncio.to_thread(repo.report_reads, task.task_id),
        read_set=await asyncio.to_thread(repo.science_reads, task.task_id),
        artifact_read_set=await asyncio.to_thread(repo.proposal_reads, task.task_id),
        call_ids=await asyncio.to_thread(calls.ids, task.task_id))
