"""One durable Policy turn; the host wakes it only for new durable observations."""
from __future__ import annotations

import asyncio
import json
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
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


def _policy_shape_eligible(response, *, structured_policy=False) -> bool:
    """A complete Policy JSON object; parse/truncation/tool-call defects stay elsewhere."""
    if response.invalid_tool_calls:
        return False
    if response.tool_calls:
        return (structured_policy and len(response.tool_calls) == 1 and
                response.tool_calls[0]["name"] == "DecisionDraft" and
                isinstance(response.tool_calls[0]["args"], dict))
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
        from ..storage.research_memory import enabled as memory_enabled
        memory_reference = None
        if memory_enabled(repo):
            from ..storage.policy_context import prepare
            value, memory_reference = await prepare(repo, root, round_index,
                Observation.model_validate(state["observation"]), state["legal_actions"])
            prompt = HumanMessage(content=json.dumps(value, sort_keys=True), id=prompt.id)
        instructions = policy_instructions()
        if memory_reference is not None:
            instructions += ("\nThis turn provides a compact current observation and an advisory memory directory. "
                "Use search_memory or read_memory when prior facts or exact versions are needed. "
                "You may request several authorized memory reads together; they execute sequentially in your order. "
                "Keep DecisionDraft separate from all memory tool calls. "
                "Authorized research history returned by this workspace's memory tools is permitted historical context, "
                "including this project's earlier generated artifacts. This permission does not include hidden target papers, "
                "external benchmark answers or private evaluation materials. "
                "active_feedback contains the current correction opportunities; handled historical failures are not active blockers. "
                "acquisition_outcomes contains structural work records for open gaps; repeated long author reports are omitted. "
                "Use their actual method, fulfillment, reads and gap outcomes for control, without treating them as scientific evidence. "
                "Memory content and summaries do not grant scientific acceptance or change legal_actions. "
                "The JSON action rules apply to the final decision, not intermediate memory tools. "
                "Finish with DecisionDraft using the current action schema. Further reads during correction retain this same snapshot and budget.")
        messages = ([SystemMessage(content=instructions + "\nCurrent action output schema: " +
                    json.dumps(contract.schema, sort_keys=True))] if contract else []) + [prompt]
        memory_tools = []
        if memory_reference is not None:
            from langchain_core.tools import StructuredTool
            from langgraph.prebuilt import ToolNode
            from ..domain.memory import ReadMemoryInput, SearchMemoryInput
            from ..storage.policy_context import invoke_tool, register_model, record_tool_error
            active_call = {}

            async def search_memory(query="", kind="all", limit=10, offset=0):
                return await invoke_tool(repo, root, calls, active_call["operation_id"],
                    active_call["call"], memory_reference)

            async def read_memory(memory_id, summarize=False):
                return await invoke_tool(repo, root, calls, active_call["operation_id"],
                    active_call["call"], memory_reference)

            memory_tools = [
                StructuredTool.from_function(coroutine=search_memory, name="search_memory",
                    description="Search advisory scientific and engineering memory. Returned IDs grant exact reads, never actions.",
                    args_schema=SearchMemoryInput),
                StructuredTool.from_function(coroutine=read_memory, name="read_memory",
                    description="Read one exact granted memory version; optional recorded summary remains advisory.",
                    args_schema=ReadMemoryInput)]
            final_tool = {"type": "function", "function": {"name": "DecisionDraft",
                "description": "Finish memory retrieval and return a decision from the exact current legal_actions.",
                "parameters": contract.schema if contract else DecisionDraft.model_json_schema()}}
            model = model.bind_tools([*memory_tools, final_tool])
            memory_node = ToolNode(memory_tools, handle_tool_errors=False)

        def parse(response):
            if (memory_reference is not None and len(response.tool_calls) == 1 and
                    response.tool_calls[0]["name"] == "DecisionDraft" and not response.invalid_tool_calls):
                value = response.tool_calls[0]["args"]
                return contract.validate(value) if contract else DecisionDraft.model_validate(value)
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
        if memory_reference is not None:
            register_model(repo, root, decision_call_id, None, memory_reference)
        while True:
            while (memory_reference is not None and response.tool_calls and not response.invalid_tool_calls and
                   not (len(response.tool_calls) == 1 and response.tool_calls[0]["name"] == "DecisionDraft")):
                if any(call["name"] not in {"search_memory", "read_memory"} for call in response.tool_calls):
                    raise FrameworkError("unauthorized", "Policy memory batches cannot mix decisions or unauthorized tools with reads")
                identities = [call.get("id") for call in response.tool_calls]
                if (any(not isinstance(identity, str) or not identity.strip() for identity in identities)
                        or len(set(identities)) != len(identities)):
                    raise FrameworkError("invalid_model_output", "Policy memory calls require unique nonempty identities")
                # BaseChatModel otherwise creates a fresh process-local id on
                # replay, changing the exact next ledger request after restart.
                response = response.model_copy(update={"id": decision_call_id})
                results = []
                for call in response.tool_calls:
                    active_call.update(operation_id=decision_call_id, call=call)
                    try:
                        schema = SearchMemoryInput if call["name"] == "search_memory" else ReadMemoryInput
                        schema.model_validate(call["args"], strict=True)
                    except ValidationError as error:
                        feedback = record_tool_error(repo, root, decision_call_id, call, memory_reference, error)
                        result = {"messages": [ToolMessage(content=feedback, name=call["name"],
                            tool_call_id=call["id"], status="error")]}
                    else:
                        # Dispatch one original call locally through ToolNode;
                        # preserve the complete original AI batch on the wire.
                        # No concurrent tool can overwrite active_call.
                        result = await memory_node.ainvoke([call])
                    for result_message in result["messages"]:
                        result_message.id = decision_call_id + "/tool/" + result_message.tool_call_id
                        results.append(result_message)
                messages = [*messages, response, *results]
                previous = decision_call_id
                response = await model.ainvoke(messages)
                decision_call_id = model.operation_id(messages)
                register_model(repo, root, decision_call_id, previous, memory_reference)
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
                    if _policy_shape_eligible(response, structured_policy=memory_reference is not None):
                        from ..storage.policy_feedback import correct
                        value = response.tool_calls[0]["args"] if response.tool_calls else _json(response.content.strip())
                        signature = contract.structural_defects(value)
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
                    response, decision_call_id = await calls.repair_format(decision_call_id, root, messages, model.bound_tools, response, error,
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
