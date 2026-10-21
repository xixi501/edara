"""Deterministic validation of a model-produced PolicyDecision."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from .models import PolicyDecision


HIGH_RISK = {"scout", "p2", "supplement"}


def requires_audit(decision: PolicyDecision) -> bool:
    if decision.action != "dispatch":
        return False
    if decision.role in HIGH_RISK:
        return True
    return decision.role == "p3"


def validate(decision: PolicyDecision, observation: dict, *, allow_new_version: bool,
             remaining_microusd: int) -> list[str]:
    errors = []
    state = observation["state"]
    allowed = {item["role"] for item in observation.get("allowed", [])}
    if decision.action == "stop":
        if decision.role is not None or decision.target is not None:
            errors.append("stop must not set role/target")
        return errors
    if decision.action == "inspect":
        if not decision.target:
            errors.append("inspect requires target")
        return errors
    if decision.action != "dispatch":
        errors.append("unknown action")
        return errors
    if decision.role is None:
        errors.append("dispatch requires role")
        return errors
    if decision.role not in allowed:
        errors.append(f"role {decision.role} is not allowed by current observation")
    if decision.new_version and not allow_new_version:
        errors.append("new_version requires --allow-new-version")
    if decision.new_version and decision.role != "p3":
        errors.append("only p3 may create a new version")
    if decision.budget_microusd > remaining_microusd:
        errors.append("action budget exceeds remaining policy budget")
    if decision.role in {"p3", "p4b"} and decision.budget_microusd <= 0:
        errors.append("model-backed dispatch requires a positive budget")
    if decision.role == "p3" and not state.get("p2_brief"):
        errors.append("p3 requires a complete P2")
    if decision.role == "p4b" and not state.get("p3_review"):
        errors.append("p4b requires a reviewed P3")
    if decision.role == "supplement" and not state.get("pending_supplements"):
        errors.append("supplement requires a pending request")
    if decision.role == "p2" and state.get("p2_brief"):
        errors.append("p2 is already complete")
    return errors


def require_valid(decision: PolicyDecision, observation: dict, *, allow_new_version: bool,
                  remaining_microusd: int) -> None:
    errors = validate(decision, observation, allow_new_version=allow_new_version,
                      remaining_microusd=remaining_microusd)
    if errors:
        raise FrameworkError("invalid_policy_decision", "; ".join(errors))
