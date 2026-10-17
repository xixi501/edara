"""Generic research control graph; observations, not stage order, select actions."""
from __future__ import annotations

from ..domain.contracts import graph_recursion_limit

import sqlite3
from typing import Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from ..domain.contracts import (Decision, DeliveryManifest, FrameworkError,
                                Observation, WorkerResult)
from ..ports import Calls, KernelPort, Repository
from .policy import choose
from .workers import execute


class LoopState(TypedDict, total=False):
    round_index: int
    observation: dict
    legal_actions: tuple[str, ...]
    decision: dict
    task_id: str | None
    worker_result: dict


def run(repository: Repository, calls: Calls, kernel: KernelPort, *,
        resume: bool = False, fault: Callable[[str], None] | None = None) -> DeliveryManifest:
    repository.verify_source_version()
    root_task = repository.root_task()
    connection = sqlite3.connect(repository.root / "checkpoints.sqlite", check_same_thread=False)
    try:
        checkpointer = SqliteSaver(connection, serde=JsonPlusSerializer(
            allowed_msgpack_modules=[("edara.framework.domain.contracts", "WorkerDraft")]))

        def observe(state: LoopState) -> dict:
            observation = repository.observe()
            return {"observation": observation.model_dump(mode="json"),
                    "legal_actions": kernel.legal_actions(observation)}

        def decide(state: LoopState) -> dict:
            observation = Observation.model_validate(state["observation"])
            draft, call_ids = choose(root_task, observation, state["legal_actions"],
                                     state["round_index"], calls)
            decision = repository.record_decision(state["round_index"], draft,
                                                  observation, call_ids)
            return {"decision": decision.model_dump(mode="json")}

        def admit(state: LoopState) -> dict:
            task = kernel.admit(Decision.model_validate(state["decision"]), repository)
            return {"task_id": task.task_id if task is not None else None}

        def work(state: LoopState) -> dict:
            task = repository.task(state["task_id"])
            result = execute(task, repository, calls, kernel, checkpointer)
            return {"worker_result": result.model_dump(mode="json")}

        def submit(state: LoopState) -> dict:
            receipt = repository.submit(repository.task(state["task_id"]),
                WorkerResult.model_validate(state["worker_result"]))
            if fault is not None:
                fault("after_science_commit")
            # A partial admission already committed its sound items inside the
            # same transaction; the outstanding defects stay in the failure
            # record so the existing correction lane can offer them again.
            if receipt.status not in {"recorded", "partial"}:
                raise FrameworkError(receipt.status, receipt.reason or "Scientific submission was rejected")
            return {"round_index": state["round_index"] + 1}

        graph = StateGraph(LoopState)
        for name, node in (("observe", observe), ("choose", decide), ("admit", admit),
                           ("execute", work), ("submit", submit)):
            graph.add_node(name, node)
        graph.add_edge(START, "observe")
        graph.add_edge("observe", "choose")
        graph.add_edge("choose", "admit")
        graph.add_conditional_edges("admit", lambda state: "execute" if state["task_id"] else END)
        graph.add_edge("execute", "submit")
        graph.add_edge("submit", "observe")
        app = graph.compile(checkpointer=checkpointer, name="research_control")
        config = {"configurable": {"thread_id": f"{repository.run_id}/control"},
                  "recursion_limit": graph_recursion_limit(root_task.resources, 6, 4)}
        with tracing_context(enabled=False):
            snapshot = app.get_state(config)
            if resume and not snapshot.values:
                raise FrameworkError("missing_checkpoint", "There is no framework checkpoint to resume")
            if not resume and snapshot.values:
                raise FrameworkError("existing_checkpoint", "Use resume for an existing framework execution")
            if not (resume and not snapshot.next):
                app.invoke(None if resume else {"round_index": 0}, config, durability="sync")
        return repository.delivery()
    finally:
        connection.close()
