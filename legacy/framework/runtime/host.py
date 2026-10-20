"""Local async host for independent graphs, durable facts and completion wakeups.

Only live asyncio handles are kept here. LangGraph owns execution positions;
the application repository owns authorization, results and completion events.
"""
from __future__ import annotations

import asyncio
import math
from contextvars import Context
from typing import Awaitable, Callable

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from langsmith import tracing_context

from ..domain.contracts import FrameworkError
from ..domain.workspace import AdmissionWait
from .control import control_graph
from .ownership import own_run
from .task_graph import task_graph


def _config(thread_id, resources=None):
    limit = math.inf if resources is not None and resources.max_model_calls is None else 256
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": limit}


def _inspection(snapshot):
    return {"next": list(snapshot.next),
            "checkpoint_id": (snapshot.config or {}).get("configurable", {}).get("checkpoint_id"),
            "tasks": [{"id": task.id, "name": task.name, "error": task.error,
                       "interrupts": [{"id": item.id, "value": item.value} for item in task.interrupts]}
                      for task in snapshot.tasks]}


def parallel_task_limit(repository):
    """Task graph parallelism comes from this run's frozen configuration.

    A run without a frozen live configuration keeps the legacy fixed limit.
    """
    configuration = repository.live_config() if hasattr(repository, "live_config") else None
    return configuration.max_parallel_tasks if configuration is not None else 2


def _connection_wait(fact):
    wait = AdmissionWait("Confirmed-unsent connection recovery for " + fact["operation_id"], fact["retry_at"])
    wait.connection_recovery = fact
    return wait


async def run(repository, calls, jobs=None, *, resume: bool = False,
              hooks: Callable[[str, str], Awaitable[None]] | None = None) -> dict:
    """Run until terminal, paused, externally waiting, or unrecoverably blocked.

    Fresh Context prevents a containing graph or tracing configuration from
    changing the identities or observability of these standalone graph threads.
    """
    async def isolated():
        with tracing_context(enabled=False):
            with own_run(repository.root):
                await asyncio.to_thread(repository.verify_source_version)
                async with aiosqlite.connect(repository.root / "checkpoints.sqlite") as connection:
                    saver = AsyncSqliteSaver(connection, serde=JsonPlusSerializer(
                        allowed_msgpack_modules=[("edara.framework.domain.contracts", "WorkerDraft"),
                                                 ("edara.framework.domain.science", "ScienceDraft"),
                                                 ("edara.framework.domain.proposal", "ProposalDraft"),
                                                 ("edara.framework.domain.study", "StudyDraft"),
                                                 ("edara.framework.domain.reporting", "ReportDraft")]))
                    return await _drive(repository, calls, jobs, saver, resume, hooks)
    return await asyncio.create_task(isolated(), context=Context())


async def _drive(repo, calls, jobs, saver, resume, hooks):
    async def hook(boundary, task_id):
        if hooks is not None:
            await hooks(boundary, task_id)

    control = control_graph(repo, calls, saver, hook)
    control_config = _config(f"{repo.run_id}/control", repo.root_task().resources)
    initial = await control.aget_state(control_config)
    if (initial.values or initial.next) and not resume:
        raise FrameworkError("existing_checkpoint", "Use resume for an existing workspace execution")
    # A run paused before its first send legitimately has no checkpoint yet.
    # Repository identity/source verification already ran; resume can start it.
    control_needed = bool(initial.next) or not initial.values
    control_failed = False
    control_wait = None
    root_task_id = repo.root_task().task_id
    # Legacy/generic unsent operations still require explicit recovery. The
    # frozen opt-in uses only the existing operation's durable connection wait.
    suspended = {}
    exhausted_unsent = set()
    active = {}
    attempt_epochs = {}
    resource_epoch = 0
    graphs = {}
    waits = {}
    cancelled_jobs = set()
    max_parallel = await asyncio.to_thread(parallel_task_limit, repo)

    for task in await asyncio.to_thread(repo.tasks):
        if task.work_kind == "external_evaluation":
            continue
        fact = await asyncio.to_thread(calls.ledger.confirmed_unsent_recovery, task.task_id)
        if fact is not None and fact["exhausted"]:
            suspended[task.task_id] = "Confirmed-unsent connection recovery exhausted its three additional retries"
            exhausted_unsent.add(task.task_id)
        elif fact is not None and fact["retry_at"] > repo.workspace.clock():
            if task.task_id == root_task_id:
                control_wait = _connection_wait(fact)
            else:
                waits[task.task_id] = _connection_wait(fact)

    async def not_sent_wait(task_id, error):
        fact = await asyncio.to_thread(calls.ledger.confirmed_unsent_recovery, task_id, str(error))
        if fact is not None and not fact["exhausted"]:
            return _connection_wait(fact)
        suspended[task_id] = str(error)
        if fact is not None:
            exhausted_unsent.add(task_id)
        return None

    async def retain_connection_deadline(task_id, wait):
        fact = await asyncio.to_thread(calls.ledger.confirmed_unsent_recovery, task_id)
        if fact is not None and not fact["exhausted"] and fact["retry_at"] == wait.retry_at:
            return _connection_wait(fact)
        return wait

    async def graph_for(task):
        if task.task_id not in graphs:
            graphs[task.task_id] = task_graph(task, repo, calls, jobs, saver, hook)
        return graphs[task.task_id]

    async def invoke_task(task, app, snapshot, config):
        if any(item.interrupts for item in snapshot.tasks):
            value = Command(resume=True)
        else:
            value = None if snapshot.values or snapshot.next else {"task_id": task.task_id}
        return await app.ainvoke(value, config, durability="sync")

    try:
        while True:
            observation = await asyncio.to_thread(repo.observe)
            waits = {task_id: wait for task_id, wait in waits.items()
                     if task_id in observation.pending_task_ids}
            if observation.events:
                control_needed = True
            now = repo.workspace.clock()
            if control_wait is not None and control_wait.retry_at is not None and now >= control_wait.retry_at:
                control_wait = None
            current = await control.aget_state(control_config)
            if (control_needed and not control_failed and control_wait is None and root_task_id not in suspended
                    and (bool(current.next) or (not observation.paused and not observation.stopped))):
                value = None if current.next else {"round_index": current.values.get("round_index", 0)}
                try:
                    await control.ainvoke(value, control_config, durability="sync")
                    control_needed = False
                    resource_epoch += 1
                    waits = {key: wait for key, wait in waits.items() if hasattr(wait, "connection_recovery")}
                except AdmissionWait as exc:
                    control_wait = await retain_connection_deadline(root_task_id, exc)
                except FrameworkError as exc:
                    if exc.code == "not_sent":
                        control_wait = await not_sent_wait(root_task_id, exc)
                    elif exc.code == 'outcome_unknown':
                        from ..storage.model_recovery_adapter import wait_for_task
                        control_wait = await asyncio.to_thread(wait_for_task,repo,root_task_id)
                        if control_wait is None:
                            await asyncio.to_thread(repo.report_failure,root_task_id,exc.code,str(exc))
                            control_failed=True
                    else:
                        await asyncio.to_thread(repo.report_failure, root_task_id, exc.code, str(exc))
                        control_failed = True
                observation = await asyncio.to_thread(repo.observe)

            for task in observation.tasks:
                if task.role == "policy" or task.work_kind == "external_evaluation":
                    continue
                # Cancellation affects new sends at the shared boundary. A
                # running external experiment is cancelled only by its backend.
                cancelled = await asyncio.to_thread(repo.is_cancelled, task.task_id)
                external_job = task.work_kind == "execute_experiment" or (task.work_kind == "synthetic" and task.role == "experiment")
                if cancelled and external_job and jobs is not None and task.task_id not in cancelled_jobs:
                    status = await asyncio.to_thread(jobs.status, task)
                    if status is not None:
                        await asyncio.to_thread(jobs.cancel, task)
                        cancelled_jobs.add(task.task_id)
                if task.task_id in active or task.task_id in suspended or cancelled:
                    continue
                receipt = await asyncio.to_thread(repo.receipt, task.task_id)
                if receipt is None and (task.task_id not in observation.pending_task_ids
                                        or task.task_id in observation.blocked_task_ids):
                    continue
                wait = waits.get(task.task_id)
                if wait is not None and (wait.retry_at is None or now < wait.retry_at):
                    continue
                app = await graph_for(task)
                config = _config(f"{repo.run_id}/task/{task.task_id}", task.resources)
                snapshot = await app.aget_state(config)
                if snapshot.values and not snapshot.next:
                    continue
                interrupted = any(item.interrupts for item in snapshot.tasks)
                if interrupted:
                    status = await asyncio.to_thread(jobs.status, task)
                    if status is None or status.status in {"prepared", "created", "running", "unknown"}:
                        continue
                elif receipt is None and (observation.paused or observation.stopped):
                    continue
                if len(active) >= max_parallel:
                    break
                waits.pop(task.task_id, None)
                # Context isolation is required even for independent top-level
                # graphs when a caller invokes this host from another graph.
                async def execute(app=app, task=task, snapshot=snapshot, config=config):
                    with tracing_context(enabled=False):
                        return await invoke_task(task, app, snapshot, config)
                active[task.task_id] = asyncio.create_task(execute(), context=Context())
                attempt_epochs[task.task_id] = resource_epoch

            if not active:
                if (observation.events and not observation.paused and not observation.stopped
                        and not control_failed and control_wait is None and not waits and root_task_id not in suspended):
                    # A committed control fact can unlock work without creating
                    # a task itself. Consume it through the same generic graph.
                    continue
                deadlines = [wait.retry_at for wait in waits.values() if wait.retry_at is not None]
                if control_wait is not None and control_wait.retry_at is not None:
                    deadlines.append(control_wait.retry_at)
                if deadlines and not observation.paused and not observation.stopped:
                    before = repo.workspace.clock()
                    await asyncio.sleep(max(0, min(deadlines) - before))
                    # A manually controlled fixture clock must be advanced by
                    # its owner; wall-clock sleeping cannot advance it.
                    if repo.workspace.clock() <= before:
                        break
                    continue
                break

            deadlines = ([wait.retry_at for wait in waits.values() if wait.retry_at is not None]
                         if not observation.paused and not observation.stopped else [])
            if (control_wait is not None and control_wait.retry_at is not None
                    and not observation.paused and not observation.stopped):
                deadlines.append(control_wait.retry_at)
            timeout = max(0, min(deadlines) - repo.workspace.clock()) if deadlines else None
            done, _ = await asyncio.wait(active.values(), timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            finished = [task_id for task_id, future in active.items() if future in done]
            if any(not isinstance(active[task_id].exception(), AdmissionWait) for task_id in finished):
                resource_epoch += 1
                waits = {key: wait for key, wait in waits.items() if hasattr(wait, "connection_recovery")}
                if control_wait is not None and not hasattr(control_wait, "connection_recovery"):
                    control_wait = None
            for task_id in finished:
                future = active.pop(task_id)
                started_epoch = attempt_epochs.pop(task_id)
                try:
                    future.result()
                except AdmissionWait as exc:
                    # The exception may have occurred while Policy occupied a
                    # slot, even when collected after Policy already finished.
                    # Recheck the original operation once after any intervening
                    # resource completion; otherwise preserve its real wait.
                    wait = await retain_connection_deadline(task_id, exc)
                    if started_epoch == resource_epoch or hasattr(wait, "connection_recovery"):
                        waits[task_id] = wait
                except FrameworkError as exc:
                    if exc.code == "not_sent":
                        wait = await not_sent_wait(task_id, exc)
                        if wait is not None:
                            waits[task_id] = wait
                    elif exc.code == 'outcome_unknown':
                        from ..storage.model_recovery_adapter import wait_for_task
                        wait=await asyncio.to_thread(wait_for_task,repo,task_id)
                        if wait is not None:
                            waits[task_id]=wait
                        else:
                            await asyncio.to_thread(repo.report_failure,task_id,exc.code,str(exc))
                    else:
                        await asyncio.to_thread(repo.report_failure, task_id, exc.code, str(exc))
    finally:
        if active:
            for future in active.values():
                future.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)

    output = await asyncio.to_thread(repo.snapshot)
    execution = {f"{repo.run_id}/control": _inspection(await control.aget_state(control_config))}
    for task in await asyncio.to_thread(repo.tasks):
        if task.role == "policy" or task.work_kind == "external_evaluation":
            continue
        app = await graph_for(task)
        thread_id = f"{repo.run_id}/task/{task.task_id}"
        execution[thread_id] = _inspection(await app.aget_state(_config(thread_id, task.resources)))
    output["execution"] = execution
    output["resource_waits"] = {task_id: {"reason": str(wait), "retry_at": wait.retry_at,
        **({"code": "confirmed_unsent_retry", **wait.connection_recovery} if hasattr(wait, "connection_recovery") else {})}
                                for task_id, wait in waits.items()}
    if control_wait is not None:
        output["resource_waits"][repo.root_task().task_id] = {
            "reason": str(control_wait), "retry_at": control_wait.retry_at,
            **({"code": "confirmed_unsent_retry", **control_wait.connection_recovery} if hasattr(control_wait, "connection_recovery") else {})}
    output["resource_waits"].update({task_id: {"reason": reason, "retry_at": None,
        "code": "not_sent", "resume_required": task_id not in exhausted_unsent,
        **({"automatic_retries_exhausted": True} if task_id in exhausted_unsent else {})} for task_id, reason in suspended.items()
        if task_id == root_task_id or task_id in observation.pending_task_ids})
    return output
