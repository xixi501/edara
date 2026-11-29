"""Bounded workers with independent SQLite connections and execution context."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
import threading
import traceback
from typing import Callable

from ..p1a.db import Database
from .context import database_path, execution_snapshot, inherited_execution_context
from .service import RuntimeControlError

_keyed_locks = {}
_keyed_guard = threading.Lock()


@contextmanager
def keyed_lock(conn, key):
    """Serialize one external source identity across bounded workers."""
    identity = (database_path(conn), str(key))
    with _keyed_guard:
        lock = _keyed_locks.setdefault(identity, threading.Lock())
    with lock:
        yield


@dataclass(frozen=True)
class ParallelTask:
    key: str
    run: Callable[[Database], object]


def run_bounded(conn, tasks, *, max_workers=3):
    """Run independent callables under one existing execution authority."""
    values = list(tasks)
    keys = [item.key for item in values]
    if len(keys) != len(set(keys)):
        raise RuntimeControlError("parallel_task_duplicate", "Parallel task keys must be distinct")
    snapshot = execution_snapshot(conn)
    if snapshot is None:
        raise RuntimeControlError("execution_context_missing", "Parallel work requires an execution owner")
    path = Path(database_path(conn))
    workers = max(1, min(int(max_workers), len(values))) if values else 1

    def execute(task):
        database = None
        try:
            database = Database(path, initialize=False)
            with inherited_execution_context(snapshot):
                return {"status": "done", "result": task.run(database)}
        except Exception as error:
            diagnostics = {**(getattr(error, "diagnostics", None) or {}), "worker": {
                "task_key": task.key, "error_type": type(error).__name__,
                "sqlite_errorcode": getattr(error, "sqlite_errorcode", None),
                "sqlite_errorname": getattr(error, "sqlite_errorname", None),
                "frames": [{"file": Path(f.filename).name, "line": f.lineno, "function": f.name}
                           for f in traceback.extract_tb(error.__traceback__)[-8:]]}}
            return {"status": "failed", "code": getattr(error, "code", "parallel_worker_failed"),
                    "error": str(error), "error_type": type(error).__name__, "diagnostics": diagnostics}
        finally:
            if database is not None:
                database.conn.close()

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="edara-worker") as pool:
        futures = [(item.key, pool.submit(copy_context().run, execute, item)) for item in values]
        ordered = {key: future.result() for key, future in futures}
    return {"max_workers": workers, "results": ordered}


async def arun_bounded(conn, tasks, *, max_workers=3):
    """Non-blocking async variant of run_bounded so event-loop heartbeats keep ticking."""
    values = list(tasks)
    keys = [item.key for item in values]
    if len(keys) != len(set(keys)):
        raise RuntimeControlError("parallel_task_duplicate", "Parallel task keys must be distinct")
    snapshot = execution_snapshot(conn)
    if snapshot is None:
        raise RuntimeControlError("execution_context_missing", "Parallel work requires an execution owner")
    path = Path(database_path(conn))
    workers = max(1, min(int(max_workers), len(values))) if values else 1

    def execute(task):
        database = None
        try:
            database = Database(path, initialize=False)
            with inherited_execution_context(snapshot):
                return {"status": "done", "result": task.run(database)}
        except Exception as error:
            diagnostics = {**(getattr(error, "diagnostics", None) or {}), "worker": {
                "task_key": task.key, "error_type": type(error).__name__,
                "sqlite_errorcode": getattr(error, "sqlite_errorcode", None),
                "sqlite_errorname": getattr(error, "sqlite_errorname", None),
                "frames": [{"file": Path(f.filename).name, "line": f.lineno, "function": f.name}
                           for f in traceback.extract_tb(error.__traceback__)[-8:]]}}
            return {"status": "failed", "code": getattr(error, "code", "parallel_worker_failed"),
                    "error": str(error), "error_type": type(error).__name__, "diagnostics": diagnostics}
        finally:
            if database is not None:
                database.conn.close()

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="edara-worker") as pool:
        async_tasks = [(item.key, loop.run_in_executor(pool, copy_context().run, execute, item)) for item in values]
        results_list = await asyncio.gather(*(fut for _, fut in async_tasks))
        ordered = {key: res for (key, _), res in zip(async_tasks, results_list)}
    return {"max_workers": workers, "results": ordered}
