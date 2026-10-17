"""Async BaseChatModel adapter; every request crosses the shared call ledger."""
from __future__ import annotations

from typing import Any, Callable, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..domain.workspace import Task
from .concurrent_fake import ConcurrentFakeModel


class ConcurrentRecordedModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    task: Task
    calls: Any = Field(exclude=True)
    backend: BaseChatModel = Field(default_factory=ConcurrentFakeModel, exclude=True)
    operation_prefix: str
    validate_response: Callable[[AIMessage], None] | None = Field(default=None, exclude=True)
    bound_tools: list[dict] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "edara-framework-concurrent-recorded-v2"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ConcurrentRecordedModel:
        return self.model_copy(update={"bound_tools": [convert_to_openai_tool(t) for t in tools]})

    def operation_id(self, messages: list[BaseMessage]) -> str:
        return f"{self.operation_prefix}/{sum(isinstance(m, AIMessage) for m in messages)}"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise FrameworkError("async_required", "Workspace model calls require the async runtime")

    async def _agenerate(self, messages: list[BaseMessage], stop=None,
                         run_manager=None, **kwargs: Any) -> ChatResult:
        step = sum(isinstance(message, AIMessage) for message in messages)
        if self.task.resources.max_model_calls is not None and step >= self.task.resources.max_model_calls:
            raise FrameworkError("resource_limit", "Task model-call limit reached")
        model = self.backend.bind_tools(self.bound_tools) if self.bound_tools else self.backend
        from .model_factory import live_options
        response = await self.calls.invoke(self.operation_id(messages), self.task,
            messages, self.bound_tools, lambda: model.ainvoke(messages), model_identity=self.backend._llm_type,
            **live_options(self.backend))
        if self.validate_response is not None:
            self.validate_response(response)
        return ChatResult(generations=[ChatGeneration(message=response)])
