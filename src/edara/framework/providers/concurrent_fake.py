"""Deterministic v2 model: decisions use only visible observations and permissions."""
from __future__ import annotations

from .fake import FakeResearchModel


class ConcurrentFakeModel(FakeResearchModel):
    @property
    def _llm_type(self) -> str:
        return "edara-framework-concurrent-fake-v2"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        for generation in result.generations:
            generation.message.response_metadata["simulation_cost_microusd"] = 20
        return result

    @staticmethod
    def _decision(payload: dict) -> dict:
        observation = payload["observation"]
        allowed = payload["legal_actions"]
        targets = {item["target_id"]: item for item in observation["targets"]}
        # Legal actions include only targets whose inputs and resource authority
        # permit this role. No fixture name or expected route reaches the model.
        for role in ("evidence", "design", "experiment"):
            for action in allowed:
                if action.get("action") != "dispatch" or action.get("role") != role:
                    continue
                selected = []
                for target_id in action["targets"]:
                    target = targets[target_id]
                    if target["no_progress"] >= 2 or target["condition"] == "contradicted":
                        continue
                    if role == "evidence" and target["condition"] != "unknown":
                        continue
                    if role == "design" and (target["condition"] != "supported" or target["design_ready"]):
                        continue
                    selected.append(target_id)
                if selected:
                    return {"action": "dispatch", "role": role, "targets": selected[:2],
                            "reason": f"Visible target conditions support authorized {role} work."}
        if observation["pending_task_ids"] and any(a["action"] == "wait" for a in allowed):
            return {"action": "wait", "reason": "Authorized tasks remain in flight; wait for new recorded results."}
        return {"action": "stop", "reason": "No further authorized work can advance the visible targets."}
