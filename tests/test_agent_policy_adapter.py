from __future__ import annotations

from edara.agent.policy import POLICY_VIEW_SCHEMA

def _action(
    action_id: str,
    action_type: str,
    description: str,
) -> dict[str, str]:
    return {
        "action_id": action_id,
        "action_type": action_type,
        "capability_id": (
            "agent.plan.extend"
            if action_type == "propose_plan_delta"
            else "experiment.inspect"
        ),
        "description": description,
        "plan_node_id": "current-node",
    }


def _view() -> dict[str, object]:
    return {
        "schema_version": POLICY_VIEW_SCHEMA,
        "source_snapshot_sha256": "1" * 64,
        "objective": "Diagnose one bounded classification experiment",
        "constraints": ["Remain inside the authorized capability set"],
        "stop_conditions": ["Stop after verified delivery"],
        "uncertainties": ["The correct target column is unknown"],
        "plan_node": {
            "node_id": "current-node",
            "capability_id": "experiment.inspect",
            "state": "ready",
        },
        "observations": [
            {
                "observation_id": "observation-one",
                "plan_node_id": "current-node",
                "status": "completed",
                "outcome": "not_assessed",
                "failure_class": None,
                "reason_code": "columns_observed",
                "outputs": {"column_count": 4, "target_known": False},
                "evidence_status": "not_assessed",
            }
        ],
        "legal_actions": [
            _action("action-pause", "pause", "Pause this bounded run"),
            _action(
                "action-plan",
                "propose_plan_delta",
                "Add the minimum next experiment step",
            ),
            _action(
                "action-execute",
                "execute_skill",
                "Inspect the candidate target column",
            ),
            _action(
                "action-finish",
                "propose_finish",
                "Request an independent completion check",
            ),
        ],
        "remaining_budget": {
            "cost_microusd": 5000,
            "input_tokens": 2000,
            "model_calls": 3,
            "output_tokens": 1000,
            "steps": 4,
        },
        "prior_policy_failure": None,
    }


def _native_view():
    from edara.agent.policy import POLICY_VIEW_V3_SCHEMA
    from edara.agent.research_autonomy import default_research_plan_intent
    from edara.agent.store_v2 import StateRef

    view = _view()
    del view["source_snapshot_sha256"]
    return view | {
        "schema_version": POLICY_VIEW_V3_SCHEMA,
        "source_state_ref": StateRef("native-run", 4, "a" * 64).as_dict(),
        "research_intent": default_research_plan_intent(),
        "obligations": [],
    }
