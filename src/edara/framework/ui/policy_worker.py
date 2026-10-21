"""Single-worker Policy controller for the local UI.

One live thread per policy run; pause/cancel are cooperative DB flags. This
keeps resume in-process instead of spawning a new process per click.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.control import set_status
from ..policy.loop import PolicyLoop
from ..policy.runtime import build


class PolicyWorkerManager:
    def __init__(self):
        self.jobs: dict[str, threading.Thread] = {}
        self.workspaces: dict[str, Path] = {}
        self.errors: dict[str, str] = {}
        self._lock = threading.Lock()

    def _start_thread(self, workspace: Path, run_id: str, config: dict, *, resume: bool):
        with self._lock:
            current = self.jobs.get(run_id)
            if current is not None and current.is_alive():
                raise FrameworkError("policy_run_active", run_id)
            for other, path in self.workspaces.items():
                other_thread = self.jobs.get(other)
                if path == workspace and other_thread is not None and other_thread.is_alive():
                    raise FrameworkError("workspace_policy_active", str(workspace))

            def work():
                try:
                    runtime = build(workspace, config)
                except Exception as error:
                    self.errors[run_id] = str(error)
                    return
                try:
                    PolicyLoop(workspace, runtime.policy, runtime.dispatcher,
                               mode=config.get("mode", "live"),
                               max_steps=int(config.get("max_steps", 4)),
                               budget_microusd=int(config.get("budget_microusd", 50_000)),
                               allow_new_version=bool(config.get("allow_new_version", False)),
                               execute=bool(config.get("execute", True)),
                               audit_model=runtime.audit, run_id=run_id, resume=resume,
                               config=config, retry_unknown=bool(config.get("retry_unknown", False))).run()
                except Exception as error:
                    self.errors[run_id] = str(error)
                finally:
                    runtime.close()
                    self.workspaces.pop(run_id, None)

            thread = threading.Thread(target=work, name=f"policy-{run_id}", daemon=True)
            self.jobs[run_id] = thread
            self.workspaces[run_id] = workspace
            thread.start()

    def start(self, workspace: Path, config: dict) -> str:
        run_id = "policy-" + uuid.uuid4().hex[:16]
        self._start_thread(workspace, run_id, config, resume=False)
        return run_id

    def resume(self, workspace: Path, run_id: str, config: dict):
        self._start_thread(workspace, run_id, config, resume=True)

    @staticmethod
    def pause(workspace: Path, run_id: str):
        return set_status(workspace, run_id, "paused")

    @staticmethod
    def cancel(workspace: Path, run_id: str):
        return set_status(workspace, run_id, "cancelled")

    def active(self, run_id: str) -> bool:
        thread = self.jobs.get(run_id)
        return bool(thread and thread.is_alive())
