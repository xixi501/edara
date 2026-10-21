"""Role-level dispatch from a validated PolicyDecision to existing runners."""
from __future__ import annotations

from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p3.runner import P3Runner
from ..p4b.experiment import P4bExperiment
from .models import PolicyDecision
from .observation import target_detail


class Dispatcher:
    def __init__(self, workspace: str | Path, *, mode: str = "fake",
                 p3_editor=None, p3_reviewer=None, p4b_generator=None, p4b_judge=None):
        self.workspace = Path(workspace)
        self.mode = mode
        self.p3_editor = p3_editor
        self.p3_reviewer = p3_reviewer
        self.p4b_generator = p4b_generator
        self.p4b_judge = p4b_judge

    def dispatch(self, decision: PolicyDecision) -> dict:
        if decision.action == "inspect":
            return target_detail(self.workspace, decision.target or "")
        if decision.action == "stop":
            return {"status": "stopped"}
        if decision.action != "dispatch":
            raise FrameworkError("invalid_policy_action", "Unknown action")
        if decision.role == "p3":
            runner = P3Runner(self.workspace, mode=self.mode,
                              budget_microusd=max(0, decision.budget_microusd))
            try:
                runner.editor_client = self.p3_editor
                runner.reviewer_client = self.p3_reviewer
                result = runner.run(force_new=decision.new_version)
                if result.get("status") != "done":
                    raise FrameworkError("dispatch_failed", f"P3 dispatch failed: {result.get('status')}: {result.get('error')}")
                return result
            finally:
                runner.close()
        if decision.role == "p4b":
            runner = P4bExperiment(self.workspace, generator_client=self.p4b_generator,
                                   judge_client=self.p4b_judge,
                                   budget_microusd=max(0, decision.budget_microusd), repeats=3)
            try:
                result = runner.run()
                if result.get("status") not in {"evaluated"}:
                    raise FrameworkError("dispatch_failed", f"P4b dispatch failed: {result.get('status')}")
                return result
            finally:
                runner.close()
        raise FrameworkError("role_not_enabled", f"Role {decision.role} is not enabled in v1")
