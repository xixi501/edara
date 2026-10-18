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
from ..domain.policy_output import PolicyOutputContract
from ..providers.concurrent_recorded import ConcurrentRecordedModel
from ..providers.live import _json


class ControlState(TypedDict, total=False):
    round_index: int
    observation: dict
    legal_actions: list[dict]
    decision: dict


def _policy_shape_eligible(response) -> bool:
    """A complete Policy JSON object; parse/truncation/tool-call defects stay elsewhere."""
    if response.invalid_tool_calls or response.tool_calls:
        return False
    if response.response_metadata.get("finish_reason") not in {"stop", "tool_calls"}:
        return False
    if not isinstance(response.content, str):
        return False
    try:
        value = _json(response.content.strip())
    except (ValueError, TypeError):
        return False
    return isinstance(value, dict)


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
        contract = (PolicyOutputContract(state["legal_actions"], Observation.model_validate(state["observation"]))
                    if isinstance(backend, LiveModelDescriptor) else None)
        messages = ([SystemMessage(content=policy_instructions() + "\nCurrent action output schema: " +
                    json.dumps(contract.schema, sort_keys=True))] if contract else []) + [prompt]

        def parse(response):
            if not isinstance(response.content, str) or response.tool_calls or response.invalid_tool_calls:
                raise FrameworkError("invalid_model_output", "Policy must return one JSON object, without tool calls")
            try:
                value = _json(response.content)
            except (ValueError, TypeError) as exc:
                raise FrameworkError("invalid_model_output", "Policy JSON parsing failed: " + str(exc)) from exc
            if contract:
                return contract.validate(value)
            try:
                return DecisionDraft.model_validate(value)
            except ValidationError as exc:
                raise FrameworkError("invalid_model_output", "Policy returned an invalid decision") from exc

        response = await model.ainvoke(messages)
        decision_call_id = model.operation_id(messages)
        while True:
            try:
                draft = parse(response)
                break
            except FrameworkError as error:
                if contract and error.code == "illegal_action" and repo.runtime_settings().get("review_loop_contract"):
                    from ..storage.policy_feedback import correct
                    response, decision_call_id, messages = await correct(calls,decision_call_id,root,messages,error,
                        model_identity=backend._llm_type)
                    continue
                if contract and error.code == "invalid_model_output" and repo.runtime_settings().get("review_loop_contract"):
                    if _policy_shape_eligible(response):
                        from ..storage.policy_feedback import correct
                        signature = contract.structural_defects(_json(response.content.strip()))
                        response, decision_call_id, messages = await correct(calls, decision_call_id, root, messages, error,
                            model_identity=backend._llm_type, shape_signature=signature)
                        continue
                    from ..storage.policy_feedback import shape_history_exists
                    if shape_history_exists(repo, messages):
                        raise FrameworkError("format_repair_ineligible",
                            "Policy structural feedback was already used for this observation; malformed output cannot buy a format repair")
                if not contract or error.code != "invalid_model_output":
                    raise
                try:
                    response, decision_call_id = await calls.repair_format(decision_call_id, root, messages, [], response, error,
                        model_identity=backend._llm_type, output_limit=backend.model_profile.parameters.get("max_tokens"),
                        parameters={}, validator=contract.validate if contract else None)
                except FrameworkError as repaired_error:
                    if (contract and repaired_error.code == "illegal_action"
                            and repo.runtime_settings().get("review_loop_contract")):
                        from ..storage.policy_feedback import correct
                        from langchain_core.messages import messages_from_dict
                        from ..domain.workspace import ScopedBlob
                        failed_operation = getattr(repaired_error, "failed_operation_id", decision_call_id)
                        with repo.workspace.connection() as db:
                            operation = repo._operation(db, failed_operation, root.task_id)
                            saved = repo.blobs.get(ScopedBlob.model_validate_json(operation["request_ref"]))
                        response, decision_call_id, messages = await correct(
                            calls, failed_operation, root, messages_from_dict(saved["messages"]),
                            repaired_error, model_identity=backend._llm_type)
                        continue
                    raise
                # The corrected shape may still choose an unavailable action.
                # Re-enter the same selection feedback path with its exact
                # saved request prefix, without replaying the original send.
                from langchain_core.messages import messages_from_dict
                from ..domain.workspace import ScopedBlob
                with repo.workspace.connection() as db:
                    operation = repo._operation(db, decision_call_id, root.task_id)
                    saved = repo.blobs.get(ScopedBlob.model_validate_json(operation["request_ref"]))
                messages = messages_from_dict(saved["messages"])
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
