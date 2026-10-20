"""Model adapter with operation identities supplied by checkpointed middleware."""
from __future__ import annotations

from typing import Any, Callable, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..domain.workspace import Quote, Task
from .builder import check_capacity


class ScienceRecordedModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    task: Task
    calls: Any = Field(exclude=True)
    backend: BaseChatModel = Field(exclude=True)
    operation_prefix: str
    operation_id: str | None = None
    input_limit: int = 12000
    output_limit: int = 2000
    validate_response: Callable[[AIMessage], None] | None = Field(default=None, exclude=True)
    bound_tools: list[dict] = Field(default_factory=list)
    bound_parameters: dict = Field(default_factory=dict)

    @property
    def _llm_type(self):
        return "edara-framework-science-recorded-v3"

    def bind_tools(self, tools: Sequence[Any], **kwargs):
        from ..providers.model_factory import LiveModelDescriptor
        parameters = {key: value for key, value in kwargs.items() if key in {"tool_choice", "parallel_tool_calls"}}
        # The actual provider request is prepared once by AsyncCalls. Strict or
        # parallel controls must not disappear between the framework and wire.
        if isinstance(self.backend, LiveModelDescriptor) and self.backend.model_profile.tool_protocol == "single_action_json/v1":
            # The frozen wire adapter exposes a single JSON action contract;
            # native tool-choice/parallel settings must not reach the endpoint.
            parameters = {}
        elif isinstance(self.backend, LiveModelDescriptor) and self.backend.model_profile.model_family.casefold() in {"deepseek", "glm"}:
            # LangChain's auto strategy sometimes asks for 'any'. Thinking mode
            # supports auto; the task's single-call guard remains authoritative.
            if isinstance(parameters.get("tool_choice"), str) and parameters["tool_choice"] in {"any", "required"}:
                parameters["tool_choice"] = "auto"
            parameters.pop("parallel_tool_calls", None)
        return self.model_copy(update={"bound_tools": [convert_to_openai_tool(t) for t in tools],
                                       "bound_parameters": parameters})

    def _generate(self, messages, **kwargs):
        raise FrameworkError("async_required", "Scientific model calls require async execution")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if not self.operation_id or not self.operation_id.startswith(self.operation_prefix + "/"):
            raise FrameworkError("missing_operation", "Checkpointed call identity is required")
        # This is after create_agent has bound its structured-output tool schema.
        from ..providers.model_factory import maximum_capacity
        # Maximum live requests are measured after final protocol projection at
        # the shared send boundary; package defaults cannot become another cap.
        estimate = 0 if maximum_capacity(self.backend) else check_capacity(messages, self.bound_tools, self.input_limit)
        backend = self.backend.bind_tools(self.bound_tools) if self.bound_tools else self.backend
        from ..providers.model_factory import live_options
        response = await self.calls.invoke(self.operation_id, self.task, messages, self.bound_tools,
                                           lambda: backend.ainvoke(messages),
                                           quote=Quote(token_bound=estimate + self.output_limit),
                                           model_identity=self.backend._llm_type,
                                           **live_options(self.backend, output_limit=self.output_limit,
                                                          parameters=self.bound_parameters))
        if self.validate_response is not None:
            try:
                self.validate_response(response)
            except FrameworkError as error:
                if error.code in {"scope_violation", "invalid_model_output"}:
                    from ..storage.readonly_tools import missing_span_feedback, read_argument_feedback, remote_batch_feedback
                    if (read_argument_feedback(response, self.task, self.calls.repository) is not None
                            or error.code == "invalid_model_output" and remote_batch_feedback(response, self.task, self.calls.repository) is not None
                            or error.code == "scope_violation" and missing_span_feedback(response, self.task, self.calls.repository) is not None):
                        # ToolNode returns one bound error per original call;
                        # the original provider message and fee remain intact.
                        return ChatResult(generations=[ChatGeneration(message=response)])
                if self.task.role == "reviewer" and self.task.work_kind in {"check_candidate", "compare_candidates", "review_proposal"}:
                    from pydantic import ValidationError
                    settings = self.calls.repository.runtime_settings()
                    if settings.get("review_loop_contract"):
                        # Completing a missing judgment is a new Reviewer
                        # submission, not an allegedly content-preserving edit.
                        errors = error.__cause__.errors() if isinstance(error.__cause__, ValidationError) else []
                        from ..domain.proposal_output import required_fields
                        payload = next((call["args"] for call in response.tool_calls if call["name"] == "ProposalDraft"), None)
                        incomplete = isinstance(payload, dict) and any(payload.get(key) is None for key in required_fields(self.task.work_kind))
                        if incomplete or error.code != "invalid_model_output" or any(item["type"] in {"missing", "model_type", "dict_type"} for item in errors):
                            raise
                from ..providers.model_factory import LiveModelDescriptor
                if not isinstance(self.backend, LiveModelDescriptor): raise
                response, _ = await self.calls.repair_format(self.operation_id, self.task, messages, self.bound_tools, response, error,
                    model_identity=self.backend._llm_type,
                    **live_options(self.backend, output_limit=self.output_limit, parameters=self.bound_parameters))
                self.validate_response(response)
        return ChatResult(generations=[ChatGeneration(message=response)])
