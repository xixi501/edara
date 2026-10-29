"""Semantic intent emitted by Policy; exact state IDs are resolved by the runtime."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from ..domain.contracts import Contract


class IntentTarget(Contract):
    selector: str = Field(min_length=2, max_length=120)
    value: str | None = None


class ActionIntent(Contract):
    action: str = Field(min_length=2, max_length=80)
    artifact_kind: str | None = None
    target: IntentTarget | None = None
    reason: str = Field(min_length=3, max_length=2000)
    expected_information: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)


INTENT_SYSTEM = """You are the research Policy planner. Propose exactly one semantic next action.
Return only:
{"action":"...", "artifact_kind":null, "target":{"selector":"...","value":null},
 "reason":"...", "expected_information":"...", "parameters":{}}
Rules:
- Do not output target_version, expected_head, family_id, parent_versions, contract_version,
  mandate_version, observation_id, expected_selection_revision, required_by or prerequisites.
- Selectors: new_idea, current_idea, selected_idea, current_method, current_proposal,
  selected_candidate, latest_eligible_candidate, staged_document:<sha256>,
  literature_hit:<id>, evidence:<id>, rq:<id>, problem:<rq_id>.
- Use only stored IDs for content identities; let the runtime bind state.
- Prioritize information value, falsifiability and bounded cost.
- The default mandate ends at Proposal; do not request experiment actions.
"""
