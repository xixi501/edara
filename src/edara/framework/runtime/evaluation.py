"""Private external evaluation in its own durable save/submit graph."""
from __future__ import annotations

import asyncio
from contextvars import Context
import hashlib
import json
import re
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..evaluation.proposal import METRICS, validate_score
from ..providers.concurrent_recorded import ConcurrentRecordedModel
from ..providers.model_factory import LiveModelDescriptor
from ..storage.blobs import canonical


class EvaluationState(TypedDict, total=False):
    task_id: str
    packet_sha256: str
    metric: str
    projection_hash: str
    manifest_id: str
    call_id: str
    score: dict
    receipt: dict


async def _packet(task, repo):
    value = await asyncio.to_thread(repo.evaluation_package, task)
    try:
        metric, rows = value["metric"], value["messages"]
        projection, manifest = value["projection_hash"], value["manifest_id"]
        if (metric not in METRICS or not isinstance(rows, list) or not rows
                or not isinstance(projection, str) or not re.fullmatch(r"[0-9a-f]{64}", projection)
                or not isinstance(manifest, str) or not manifest):
            raise ValueError("Invalid evaluation packet")
        profile = ModelProfile.model_validate(value["model_profile"])
        messages = []
        for index, row in enumerate(rows):
            if (not isinstance(row, dict) or set(row) != {"role", "content"}
                    or row["role"] not in {"system", "user"}
                    or not isinstance(row["content"], str) or not row["content"].strip()):
                raise ValueError("Invalid evaluation message")
            cls = SystemMessage if row["role"] == "system" else HumanMessage
            messages.append(cls(content=row["content"], id=f"{task.task_id}/evaluation/input/{index}"))
        binding = {"metric": metric, "projection_hash": projection, "manifest_id": manifest,
                   "model_profile": profile.model_dump(mode="json"), "messages": rows}
        fingerprint = hashlib.sha256(canonical(binding)).hexdigest()
        return {"metric": metric, "projection_hash": projection, "manifest_id": manifest,
                "packet_sha256": fingerprint, "profile": profile, "messages": messages}
    except (ValueError, TypeError, KeyError, AttributeError):
        # Neither a private prompt nor a model-profile dump belongs in an error.
        raise FrameworkError("invalid_evaluation_package", "The authorized evaluation packet is incomplete or invalid") from None


def _bound(state, packet, task):
    if state.get("task_id") != task.task_id or any(state.get(key) != packet[key] for key in
            ("packet_sha256", "metric", "projection_hash", "manifest_id")):
        raise FrameworkError("evaluation_binding", "Saved evaluation belongs to a different frozen packet")


def _score(response, metric):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("Non-finite JSON constant")

    if not isinstance(response.content, str) or response.tool_calls or response.invalid_tool_calls:
        raise FrameworkError("invalid_evaluation_output", "External evaluation requires one complete JSON score without tools")
    try:
        value = json.loads(response.content, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, TypeError):
        raise FrameworkError("invalid_evaluation_output", "External evaluation did not return a complete unambiguous JSON score") from None
    return validate_score(value, metric)


async def evaluate_task(task, repo, calls, checkpointer, *, hooks=None) -> dict:
    """Evaluate once through AsyncCalls; the repository owns idempotent consumption.

    Private messages are local to the save node and the recorded call boundary.
    They are never placed in graph state, tracing, or a generation task context.
    A commit preceding its checkpoint can re-enter submit to obtain its receipt.
    """
    if checkpointer is None:
        raise FrameworkError("evaluation_checkpoint", "Independent evaluation requires a checkpointer")

    async def hook(boundary):
        if hooks is not None:
            await hooks(boundary, task.task_id)

    async def save(state):
        packet = await _packet(task, repo)
        model = ConcurrentRecordedModel(task=task, calls=calls,
            backend=LiveModelDescriptor(model_profile=packet["profile"]),
            operation_prefix=task.task_id + "/evaluation")
        response = await model.ainvoke(packet["messages"])
        await hook("after_evaluation_response")
        score = _score(response, packet["metric"])
        return {"task_id": task.task_id, "call_id": model.operation_id(packet["messages"]), "score": score,
                **{key: packet[key] for key in ("packet_sha256", "metric", "projection_hash", "manifest_id")}}

    async def submit(state):
        packet = await _packet(task, repo)
        _bound(state, packet, task)
        score = validate_score(state["score"], packet["metric"])
        receipt = await asyncio.to_thread(repo.submit_evaluation, task, state["call_id"], score)
        if not isinstance(receipt, dict):
            raise FrameworkError("invalid_evaluation_receipt", "Evaluation submission did not return a receipt")
        await hook("after_evaluation_commit")
        return {"receipt": receipt}

    async def isolated():
        with tracing_context(enabled=False):
            graph = StateGraph(EvaluationState)
            graph.add_node("save", save)
            graph.add_node("submit", submit)
            graph.add_edge(START, "save")
            graph.add_edge("save", "submit")
            graph.add_edge("submit", END)
            app = graph.compile(checkpointer=checkpointer, name="private_proposal_evaluation")
            config = {"configurable": {"thread_id": f"{task.run_id}/evaluation/{task.task_id}"}, "recursion_limit": 4}
            snapshot = await app.aget_state(config)
            if snapshot.values and not snapshot.next:
                _bound(snapshot.values, await _packet(task, repo), task)
                if not isinstance(snapshot.values.get("receipt"), dict):
                    raise FrameworkError("invalid_evaluation_checkpoint", "Completed evaluation lacks its saved receipt")
                return snapshot.values["receipt"]
            initial = None if snapshot.values or snapshot.next else {"task_id": task.task_id}
            result = await app.ainvoke(initial, config, durability="sync")
            if not isinstance(result.get("receipt"), dict):
                raise FrameworkError("invalid_evaluation_checkpoint", "Evaluation graph ended without a submitted receipt")
            return result["receipt"]

    return await asyncio.create_task(isolated(), context=Context())
