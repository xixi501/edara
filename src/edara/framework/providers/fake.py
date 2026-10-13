"""Deterministic chat model driven only by the messages it actually receives."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from ..domain.contracts import FrameworkError


def message_content(messages: list[BaseMessage]) -> list[dict]:
    """Stable visible input, without callback-generated message metadata."""
    return [
        {"type": message.type, "content": message.content,
         "name": message.name,
         "tool_calls": getattr(message, "tool_calls", []),
         "tool_call_id": getattr(message, "tool_call_id", None)}
        for message in messages
    ]


class FakeResearchModel(BaseChatModel):
    """A fixture model, not a research evaluator or a simulated paid provider."""

    bound_tools: list[dict] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "edara-framework-fake-v1"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> FakeResearchModel:
        return self.model_copy(update={
            "bound_tools": [convert_to_openai_tool(tool) for tool in tools]})

    def _generate(self, messages: list[BaseMessage], stop=None,
                  run_manager=None, **kwargs: Any) -> ChatResult:
        prompt = next((message for message in messages if isinstance(message, HumanMessage)), None)
        if prompt is None or not isinstance(prompt.content, str):
            raise FrameworkError("invalid_prompt", "Fake model needs an explicit JSON task prompt")
        payload = json.loads(prompt.content)
        digest = hashlib.sha256(json.dumps(
            message_content(messages), sort_keys=True, ensure_ascii=False
        ).encode("utf-8")).hexdigest()[:24]
        if payload["role"] == "policy":
            content = json.dumps(self._decision(payload), sort_keys=True)
            response = AIMessage(content=content, id=f"fake-{digest}")
        else:
            name, arguments = self._worker(payload, messages)
            if name not in {tool["function"]["name"] for tool in self.bound_tools}:
                raise FrameworkError("unavailable_capability", f"Tool is not bound: {name}")
            response = AIMessage(content="", id=f"fake-{digest}", tool_calls=[{
                "name": name, "args": arguments, "id": f"tool-{digest}",
                "type": "tool_call",
            }])
        response.usage_metadata = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        return ChatResult(generations=[ChatGeneration(message=response)])

    @staticmethod
    def _decision(payload: dict) -> dict:
        observation = payload["observation"]
        if observation["design_ready"]:
            action, reason = "stop", "A design draft is recorded and awaits independent review."
        elif observation["no_progress"] >= 2:
            action, reason = "stop", "Two consecutive attempts made no goal-relevant progress."
        elif observation["condition"] == "contradicted":
            action, reason = "stop", "Visible evidence contradicts the required condition."
        elif observation["condition"] == "supported":
            action, reason = "design", "The observed applicability condition supports drafting a design."
        elif "supplement" in payload["legal_actions"]:
            action, reason = "supplement", "The applicability condition is unknown; read authorized evidence."
        else:
            action, reason = "stop", "No authorized action can resolve the remaining evidence gap."
        return {"action": action, "reason": reason}

    @staticmethod
    def _worker(payload: dict, messages: list[BaseMessage]) -> tuple[str, dict]:
        role = payload["role"]
        if role not in {"evidence", "design"}:
            raise FrameworkError("unavailable_capability", f"Unsupported worker role: {role}")
        outputs = [message for message in messages if isinstance(message, ToolMessage)]
        directories = [json.loads(message.content) for message in outputs
                       if message.name == "list_materials"]
        readings = [json.loads(message.content) for message in outputs
                    if message.name == "read_material"]
        if role == "evidence" and not directories:
            return "list_materials", {}
        materials = directories[-1] if directories else payload["materials"]
        read_ids = {material["source_id"] for material in readings}
        for material in materials:
            if material["source_id"] not in read_ids:
                return "read_material", {"source_id": material["source_id"]}
        conditions = {material["condition"] for material in readings}
        condition = ("contradicted" if "contradicted" in conditions else
                     "supported" if "supported" in conditions else "unknown")
        source_ids = sorted(read_ids)
        if role == "evidence":
            text = "Applicability evidence: " + "; ".join(
                f"{material['source_id']}: {material['text']}" for material in readings)
        else:
            text = ("Design draft for method M: compare M with a fixed baseline under the "
                    "observed applicability condition; hold data and evaluation constant. "
                    "This draft requires independent review before any experiment.")
        return "WorkerDraft", {
            "kind": role, "condition": condition,
            "text": text, "source_ids": source_ids,
            "issue": None if condition == "supported" else
                f"The required applicability condition remains {condition}.",
        }
