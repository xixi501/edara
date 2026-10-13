"""V2 synthetic authorization. Runtime hosting does not decide scientific routes."""
from .workspace import Observation, DecisionDraft
from .contracts import FrameworkError

CAPABILITIES = {"evidence": ("list_materials", "read_material"),
                "design": ("list_materials", "read_material"),
                "experiment": ("experiment.submit", "experiment.status", "experiment.collect", "experiment.cancel")}


def legal_actions(observation: Observation) -> list[dict]:
    if observation.paused or observation.stopped:
        return [{"action": "wait"}]
    pending = set(observation.pending_task_ids)
    blocked = set(observation.blocked_task_ids)
    busy = {t.target_id for t in observation.tasks if t.task_id in pending | blocked}
    actions = []
    for role in ("evidence", "design", "experiment"):
        targets = []
        for target in observation.targets:
            if target.target_id in busy:
                continue
            if role == "evidence" and target.condition == "unknown" and target.no_progress < 2 and len(target.materials) > 1:
                targets.append(target.target_id)
            if role == "design" and target.condition == "supported" and not target.design_ready:
                targets.append(target.target_id)
            if role == "experiment" and observation.experiment_requested and target.design_ready and not any(
                t.role == "experiment" and t.target_id == target.target_id for t in observation.tasks):
                targets.append(target.target_id)
        if targets:
            actions.append({"action": "dispatch", "role": role, "targets": targets})
    if pending:
        actions.append({"action": "cancel", "cancel_task_ids": sorted(pending)})
    if not pending:
        actions.append({"action": "stop"})
    actions.append({"action": "wait"})
    return actions


def validate_decision(draft: DecisionDraft, observation: Observation):
    for action in legal_actions(observation):
        if action["action"] != draft.action:
            continue
        if draft.action == "dispatch":
            if draft.role == action["role"] and len(draft.targets) <= 2 and set(draft.targets) <= set(action["targets"]):
                return
        elif draft.action == "cancel":
            if set(draft.cancel_task_ids) <= set(action["cancel_task_ids"]):
                return
        else:
            return
    raise FrameworkError("illegal_action", "Decision is not legal under the current task-scoped state.")


def authorize_tool(task, name, arguments):
    if name not in CAPABILITIES.get(task.role, ()) or name not in task.allowed_capabilities:
        raise FrameworkError("unauthorized", "Tool is outside the task role and capability scope.")
    if name == "list_materials" and arguments:
        raise FrameworkError("unauthorized", "Listing cannot override its material scope.")
    if name == "read_material" and (set(arguments) != {"source_id"} or arguments["source_id"] not in {m.source_id for m in task.materials}):
        raise FrameworkError("unauthorized", "Material is outside the admitted task snapshot.")
