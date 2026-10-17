"""A model selects a decision from the Kernel's visible legal action set."""
from __future__ import annotations

import json

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from ..domain.contracts import DecisionDraft, FrameworkError, Observation, ResearchTask
from ..ports import Calls
from ..providers.recorded import RecordedChatModel


def choose(task: ResearchTask, observation: Observation, legal_actions: tuple[str, ...],
           round_index: int, calls: Calls) -> tuple[DecisionDraft, tuple[str, ...]]:
    if task.resources.max_model_calls is not None and round_index >= task.resources.max_model_calls:
        raise FrameworkError("resource_limit", "Policy model-call limit reached")
    messages = [
        SystemMessage(content="Choose one legal research action and explain it. Return JSON only.",
                      id="policy-system-v1"),
        HumanMessage(content=json.dumps({
            "role": "policy", "goal": task.goal,
            "observation": observation.model_dump(mode="json"),
            "legal_actions": legal_actions,
            "round_index": round_index,
        }, sort_keys=True), id=f"policy-observation-{round_index}"),
    ]
    model = RecordedChatModel(task=task, calls=calls,
                              operation_prefix=f"{task.task_id}/policy/{round_index}")
    response = model.invoke(messages)
    if response.tool_calls or response.invalid_tool_calls or not isinstance(response.content, str):
        raise FrameworkError("invalid_model_output", "Policy must return one JSON decision")
    try:
        draft = DecisionDraft.model_validate_json(response.content)
    except ValidationError as exc:
        raise FrameworkError("invalid_model_output", "Policy returned an invalid decision") from exc
    if draft.action not in legal_actions:
        raise FrameworkError("illegal_action", "Policy selected an action outside Kernel authorization")
    return draft, (model.operation_id(messages),)
