from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

@dataclass(frozen=True)
class PreparedAgentTurn:
    """Task-owned focus and legal actions for one immutable snapshot."""

    plan_node: Mapping[str, object]
    legal_actions: tuple[Mapping[str, object], ...]
    auto_action: Mapping[str, object] | None = None
    auto_rule_id: str | None = None
    obligation_state_sha256: str | None = None
    obligation_state: Mapping[str, object] | None = None
    materials: tuple[Mapping[str, object], ...] | None = None
    diagnostics: Mapping[str, object] | None = None


@dataclass(frozen=True)
class PreparedSkillInvocation:
    """Task-owned, path-free inputs for one registered Skill."""

    inputs: Mapping[str, object]


@dataclass(frozen=True)
class KernelTurnReduction:
    """Validated route the Harness may reduce after a Policy decision."""

    route: str
