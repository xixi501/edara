"""One durable Policy turn; the host wakes it only for new durable observations."""
from __future__ import annotations

import asyncio
import json
from typing import TypedDict

from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.workspace import DecisionDraft, Observation
from ..providers.concurrent_recorded import ConcurrentRecordedModel


class ControlState(TypedDict, total=False):
    round_index: int
    observation: dict
    legal_actions: list[dict]
    decision: dict


def control_graph(repo, calls, checkpointer, hook):
    root = repo.root_task()

    async def observe(state):
        observation = await asyncio.to_thread(repo.observe)
        return {"observation": observation.model_dump(mode="json"),
                "legal_actions": await asyncio.to_thread(repo.legal_actions, observation)}

    async def choose(state):
        round_index = state.get("round_index", 0)
        model = ConcurrentRecordedModel(task=root, calls=calls,
            operation_prefix=f"{root.task_id}/policy/{round_index}")
        if getattr(repo, "study", False):
            from ..providers.study_fake import StudyFakeModel
            model = model.model_copy(update={"backend": StudyFakeModel()})
        elif getattr(repo, "proposal", False):
            from ..providers.proposal_fake import ProposalFakeModel
            model = model.model_copy(update={"backend": ProposalFakeModel()})
        elif state["observation"].get("research"):
            from ..providers.science_fake import ScienceFakeModel
            model = model.model_copy(update={"backend": ScienceFakeModel()})
        prompt = HumanMessage(content=json.dumps({"role": "policy", "goal": root.goal,
            "round_index": round_index, "observation": state["observation"],
            "legal_actions": state["legal_actions"]}, sort_keys=True),
            id=f"{root.task_id}/policy/{round_index}/input")
        response = await model.ainvoke([prompt])
        try:
            if not isinstance(response.content, str) or response.tool_calls or response.invalid_tool_calls:
                raise ValueError("Policy must return a JSON decision")
            draft = DecisionDraft.model_validate_json(response.content)
        except (ValidationError, ValueError) as exc:
            raise FrameworkError("invalid_model_output", "Policy returned an invalid decision") from exc
        decision = await asyncio.to_thread(repo.decide, round_index, draft,
            Observation.model_validate(state["observation"]), model.operation_id([prompt]))
        await hook("after_policy_decision", root.task_id)
        return {"round_index": round_index + 1, "decision": decision.model_dump(mode="json")}

    graph = StateGraph(ControlState)
    graph.add_node("observe", observe)
    graph.add_node("choose", choose)
    graph.add_edge(START, "observe")
    graph.add_edge("observe", "choose")
    graph.add_edge("choose", END)
    return graph.compile(checkpointer=checkpointer, name="workspace_control")
