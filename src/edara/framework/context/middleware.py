"""LangChain middleware; no second execution state or unrecorded summary calls."""
from __future__ import annotations

import asyncio
import hashlib
import json

from langchain.agents.middleware import AgentMiddleware, SummarizationMiddleware
from langchain.agents.middleware.types import AgentState
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult

from ..domain.contracts import FrameworkError
from ..domain.workspace import Quote
from ..storage.blobs import canonical
from .builder import ContextBuilder, check_capacity


class ScienceAgentState(AgentState):
    call_sequence: int
    pending_operation_id: str | None
    prepared_context_operation_id: str
    prepared_context: dict
    summary_operation_ids: list[str]


class DurableCallIdentity(AgentMiddleware):
    state_schema = ScienceAgentState

    def __init__(self, task, operation_prefix):
        self.task, self.operation_prefix = task, operation_prefix

    async def abefore_model(self, state, runtime):
        ordinal = state.get("call_sequence", 0)
        expected = f"{self.operation_prefix}/{ordinal}"
        pending = state.get("pending_operation_id")
        if pending is not None and pending != expected:
            raise FrameworkError("operation_conflict", "Pending model operation differs from its sequence")
        if ordinal >= self.task.resources.max_model_calls:
            raise FrameworkError("resource_limit", "Task model-call limit reached")
        return {"call_sequence": ordinal, "pending_operation_id": expected}

    async def aafter_model(self, state, runtime):
        if not state.get("pending_operation_id"):
            raise FrameworkError("missing_operation", "Model returned without a pending operation")
        return {"call_sequence": state["call_sequence"] + 1, "pending_operation_id": None}


class WorkingMemoryFakeModel(BaseChatModel):
    """Retains tool receipts as working notes without inventing scientific facts."""
    @property
    def _llm_type(self):
        return "edara-working-memory-fake-v3"

    def _generate(self, messages, **kwargs):
        raise FrameworkError("async_required", "Summary calls require async execution")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        rows = {}
        for message in messages:
            if isinstance(message, ToolMessage):
                try:
                    content = json.loads(message.content)
                except (TypeError, ValueError):
                    content = message.content
                rows[message.tool_call_id] = {"name": message.name, "tool_call_id": message.tool_call_id,
                                               "content": content}
            elif isinstance(message, HumanMessage):
                # Previous framework summaries are prefixed prose, followed by JSON.
                text = message.text
                marker = text.find('{"kind":"working_memory"')
                if marker >= 0:
                    try:
                        prior, _ = json.JSONDecoder().raw_decode(text[marker:])
                        for row in prior.get("tool_results", []):
                            rows[row["tool_call_id"]] = row
                    except (ValueError, KeyError, TypeError):
                        raise FrameworkError("invalid_summary", "Saved working memory is malformed")
        content = json.dumps({"kind": "working_memory", "tool_results": list(rows.values()),
                              "notes": "Tool execution index only; not scientific evidence. Re-read task material."},
                             ensure_ascii=False, separators=(",", ":"))
        response = AIMessage(content=content, response_metadata={"simulation_cost_microusd": 20})
        return ChatResult(generations=[ChatGeneration(message=response)])


class RecordedSummarization(SummarizationMiddleware):
    state_schema = ScienceAgentState

    def __init__(self, repo, task, calls, model, summary_backend=None,
                 trigger=("messages", 12), keep=("messages", 4)):
        self.repo, self.task, self.calls = repo, task, calls
        from ..providers.model_factory import backend_for
        self.backend = summary_backend or backend_for(repo, task, purpose="summary")
        # The custom callable branch avoids default retry/overflow trimming paths.
        super().__init__(model, trigger=trigger, keep=keep, trim_tokens_to_summarize=None,
                         summarizer=self._unused_summarizer)
        self._summary_model = self.backend  # Never retain a with_retry wrapper.

    async def _unused_summarizer(self, messages):
        raise FrameworkError("missing_operation", "Summary must be bound to checkpointed state")

    async def abefore_model(self, state, runtime):
        pending = state.get("pending_operation_id")
        if pending is None:
            raise FrameworkError("missing_operation", "Identity middleware must run before summarization")
        # Reuse framework selection and AI/tool-pair boundaries, not its transport.
        messages = state["messages"]
        if not self._should_summarize(messages, self.token_counter(messages)):
            return None
        cutoff = self._determine_cutoff_index(messages)
        if cutoff <= 0:
            return None
        selected, preserved = self._partition_messages(messages, cutoff)
        digest = hashlib.sha256(canonical(messages_to_dict(selected))).hexdigest()
        operation_id = f"{pending}/summary/{digest}"
        summary_messages = [SystemMessage(content=("Summarize working history only. Preserve the complete tool "
                            "receipt index. This summary is not scientific evidence; task material is reinjected.")),
                            *selected]
        package = self.repo.package(self.task)
        estimate = check_capacity(summary_messages, (), package.input_token_limit)
        from ..providers.model_factory import live_options
        summary_profile = getattr(self.backend, "model_profile", None)
        summary_output = min(package.output_token_limit, summary_profile.parameters["max_tokens"]) if summary_profile is not None else package.output_token_limit
        response = await self.calls.invoke(operation_id, self.task, summary_messages, [],
                                           lambda: self.backend.ainvoke(summary_messages),
                                           quote=Quote(token_bound=estimate + package.output_token_limit),
                                           model_identity=self.backend._llm_type,
                                           **live_options(self.backend, output_limit=summary_output))
        if not isinstance(response.content, str) or not response.content.strip() or response.tool_calls:
            raise FrameworkError("invalid_summary", "Summary must be nonempty text without tool calls")
        from langchain_core.messages import RemoveMessage
        from langgraph.graph.message import REMOVE_ALL_MESSAGES
        known = state.get("summary_operation_ids", [])
        return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES),
                              *self._build_new_messages(response.content), *preserved],
                "summary_operation_ids": [*known, operation_id] if operation_id not in known else known}


class MandatoryContext(AgentMiddleware):
    state_schema = ScienceAgentState

    def __init__(self, repo, task):
        self.builder, self.task = ContextBuilder(repo), task

    async def abefore_model(self, state, runtime):
        pending = state.get("pending_operation_id")
        if not pending:
            raise FrameworkError("missing_operation", "Identity middleware must run before context preparation")
        if state.get("prepared_context_operation_id") == pending:
            return None
        context = await asyncio.to_thread(self.builder.build, self.task)
        return {"prepared_context_operation_id": pending, "prepared_context": context}

    async def awrap_model_call(self, request, handler):
        state = request.state
        pending = state.get("pending_operation_id")
        if state.get("prepared_context_operation_id") != pending or not pending:
            raise FrameworkError("context_coverage", "Prepared context must bind the pending operation")
        context = state["prepared_context"]
        mandatory = HumanMessage(content=canonical(context).decode(), id=f"{pending}/materials")
        messages = [mandatory, *request.messages]
        prepared = ([request.system_message] if request.system_message is not None else []) + messages
        limit = context["package"]["input_token_limit"]
        check_capacity(prepared, request.tools, limit)
        model = request.model.model_copy(update={"operation_id": pending, "input_limit": limit,
                                                 "output_limit": context["package"]["output_token_limit"]})
        return await handler(request.override(model=model, messages=messages))


def science_middleware(repo, task, calls, model, summary_backend=None, *,
                       summary_trigger=("messages", 12), summary_keep=("messages", 4)):
    return [DurableCallIdentity(task, model.operation_prefix),
            RecordedSummarization(repo, task, calls, model, summary_backend, summary_trigger, summary_keep),
            MandatoryContext(repo, task)]
