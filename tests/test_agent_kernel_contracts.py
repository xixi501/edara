from __future__ import annotations

from edara.agent.kernel_contracts import PLANNING_CAPABILITY_ID, TASK_ROOT_SCHEMA, derive_task_id, validate_task_root

NOW = "2026-09-02T00:00:00Z"


def _capsule(seed: str) -> dict[str, object]:
    digest = seed * 64
    return {
        "path": f"control/agent/v1/capsules/{digest}.bin",
        "sha256": digest,
        "size_bytes": 1,
    }


def _task_root() -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": TASK_ROOT_SCHEMA,
        "task_id": "task-placeholder",
        "created_at": NOW,
        "objective": "Test one bounded research hypothesis",
        "constraints": ["Remain offline"],
        "stop_conditions": ["Stop after one typed plan increment"],
        "uncertainties": ["The experimental outcome is unknown"],
        "initial_input_capsules": [_capsule("1")],
        "permission_ceiling": {
            "credential_access": False,
            "external_execution": False,
            "filesystem_read": False,
            "filesystem_write": False,
            "model_calls": False,
            "network": False,
        },
        "hard_budget": {
            "max_cost_microusd": 0,
            "max_input_tokens": 0,
            "max_model_calls": 0,
            "max_output_tokens": 0,
            "max_plan_deltas": 1,
            "max_plan_nodes": 4,
        },
        "allowed_capabilities": [PLANNING_CAPABILITY_ID, "experiment.inspect"],
        "policy_identity": {
            "adapter_id": "fake-policy",
            "model_id": "user-model",
            "provider_endpoint_id": "offline-policy",
        },
        "reviewer_identity": {
            "adapter_id": "fake-reviewer",
            "model_id": "reviewer-model",
            "provider_endpoint_id": "offline-reviewer",
        },
        "prompt_capsule": _capsule("2"),
        "config_capsule": _capsule("3"),
        "budget_capsule": _capsule("4"),
        "kernel_capsule": _capsule("5"),
        "skill_capsule": _capsule("6"),
        "evaluator_capsule": _capsule("7"),
    }
    payload["task_id"] = derive_task_id(payload)
    return validate_task_root(payload)
