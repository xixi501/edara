"""One durable Policy turn; the host wakes it only for new durable observations."""
from __future__ import annotations

import asyncio
import json
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.workspace import DecisionDraft, Observation
from ..providers.concurrent_recorded import ConcurrentRecordedModel
from ..providers.live import _json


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
        from ..providers.model_factory import backend_for, LiveModelDescriptor, policy_instructions
        backend = backend_for(repo, root)
        if getattr(repo, "reporting", False) and repo.workspace.identity["mode"] == "simulation":
            from ..domain.reporting import REPORT_KINDS
            if any(assignment.get("work_kind") in REPORT_KINDS
                   for action in state["legal_actions"] for assignment in action.get("assignments", ())):
                from ..providers.reporting_fake import ReportFakeModel
                backend = ReportFakeModel()
        model = ConcurrentRecordedModel(task=root, calls=calls, backend=backend,
            operation_prefix=f"{root.task_id}/policy/{round_index}")
        prompt = HumanMessage(content=json.dumps({"role": "policy", "goal": root.goal,
            "round_index": round_index, "observation": state["observation"],
            "legal_actions": state["legal_actions"]}, sort_keys=True),
            id=f"{root.task_id}/policy/{round_index}/input")
        messages = ([SystemMessage(content=policy_instructions() + "\nDecisionDraft schema: " +
                    json.dumps(DecisionDraft.model_json_schema(), sort_keys=True))] if isinstance(backend, LiveModelDescriptor) else []) + [prompt]
        response = await model.ainvoke(messages)
        decision_call_id = model.operation_id(messages)
        try:
            if not isinstance(response.content, str) or response.tool_calls or response.invalid_tool_calls:
                raise ValueError("Policy must return a JSON decision")
            draft = DecisionDraft.model_validate(_json(response.content))
        except (ValidationError, ValueError) as exc:
            error = FrameworkError("invalid_model_output", "Policy returned an invalid decision")
            if not isinstance(backend, LiveModelDescriptor): raise error from exc
            response, decision_call_id = await calls.repair_format(decision_call_id, root, messages, [], response, error,
                model_identity=backend._llm_type, output_limit=backend.model_profile.parameters.get("max_tokens"), parameters={})
            try:
                if response.tool_calls or response.invalid_tool_calls or not isinstance(response.content, str): raise ValueError()
                draft = DecisionDraft.model_validate(_json(response.content))
            except (ValidationError, ValueError) as final_error:
                raise FrameworkError("invalid_model_output", "Explicit Policy format correction was invalid") from final_error
        decision = await asyncio.to_thread(repo.decide, round_index, draft,
            Observation.model_validate(state["observation"]), decision_call_id)
        await hook("after_policy_decision", root.task_id)
        return {"round_index": round_index + 1, "decision": decision.model_dump(mode="json")}

    graph = StateGraph(ControlState)
    graph.add_node("observe", observe)
    graph.add_node("choose", choose)
    graph.add_edge(START, "observe")
    graph.add_edge("observe", "choose")
    graph.add_edge("choose", END)
    return graph.compile(checkpointer=checkpointer, name="workspace_control")
