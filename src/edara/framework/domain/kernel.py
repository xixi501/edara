"""Synthetic scientific admission; no scheduling or provider implementation."""
from __future__ import annotations

from .contracts import Decision, FrameworkError, Observation, ResearchTask


class Kernel:
    roles = {"evidence": ("list_materials", "read_material"),
             "design": ("list_materials", "read_material")}

    def legal_actions(self, observation: Observation) -> tuple[str, ...]:
        if observation.terminal_reason or observation.design_ready or observation.no_progress >= 2:
            return ("stop",)
        if observation.condition == "contradicted":
            return ("stop",)
        if observation.condition == "supported":
            return ("design", "stop")
        if observation.available_sources:
            return ("supplement", "stop")
        return ("stop",)

    def admit(self, decision: Decision, repository) -> ResearchTask | None:
        root = repository.root_task()
        if decision.task_id != root.task_id:
            raise FrameworkError("unauthorized", "Decision belongs to a different task.")
        if decision.action == "stop":
            if repository.delivery().terminal_reason != decision.reason:
                raise FrameworkError("unauthorized", "Stop decision was not recorded.")
            return None
        if decision.observation != repository.observe():
            raise FrameworkError("stale_dependency", "Decision observation has changed.")
        if decision.action not in self.legal_actions(decision.observation):
            raise FrameworkError("unauthorized", "Action is not currently legal.")
        role = {"supplement": "evidence", "design": "design"}.get(decision.action)
        if role not in self.roles:
            raise FrameworkError("unavailable", "Role has no implemented capability.")
        # The action identity, not a model-provided ID, creates the child task.
        task = ResearchTask(
            task_id=decision.decision_id + ":worker", run_id=root.run_id,
            parent_task_id=root.task_id, goal=root.goal,
            completion_condition="Return a sourced, unreviewed " + role + " draft.",
            role=role, allowed_capabilities=self.roles[role],
            materials=decision.observation.materials, resources=root.resources,
        )
        return repository.save_task(task)

    def authorize_tool(self, task: ResearchTask, capability: str, arguments: dict) -> None:
        task = ResearchTask.model_validate(task.model_dump(mode="json"))
        if task.role not in self.roles or capability not in self.roles[task.role]:
            raise FrameworkError("unauthorized", "Tool is unavailable for this role.")
        if capability not in task.allowed_capabilities:
            raise FrameworkError("unauthorized", "Tool is outside the task capability scope.")
        if capability == "list_materials" and arguments:
            raise FrameworkError("unauthorized", "Material listing accepts no scope override.")
        if capability == "read_material":
            if set(arguments) != {"source_id"} or arguments["source_id"] not in {
                ref.source_id for ref in task.materials
            }:
                raise FrameworkError("unauthorized", "Material is outside the task scope.")
