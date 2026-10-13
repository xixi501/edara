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

    @property
    def _llm_type(self):
        return "edara-framework-science-recorded-v3"

    def bind_tools(self, tools: Sequence[Any], **kwargs):
        return self.model_copy(update={"bound_tools": [convert_to_openai_tool(t) for t in tools]})

    def _generate(self, messages, **kwargs):
        raise FrameworkError("async_required", "Scientific model calls require async execution")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if not self.operation_id or not self.operation_id.startswith(self.operation_prefix + "/"):
            raise FrameworkError("missing_operation", "Checkpointed call identity is required")
        # This is after create_agent has bound its structured-output tool schema.
        estimate = check_capacity(messages, self.bound_tools, self.input_limit)
        backend = self.backend.bind_tools(self.bound_tools) if self.bound_tools else self.backend
        response = await self.calls.invoke(self.operation_id, self.task, messages, self.bound_tools,
                                           lambda: backend.ainvoke(messages),
                                           quote=Quote(token_bound=estimate + self.output_limit),
                                           model_identity=self.backend._llm_type)
        if self.validate_response is not None:
            self.validate_response(response)
        return ChatResult(generations=[ChatGeneration(message=response)])
