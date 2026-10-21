"""Typed contracts for the live Policy loop."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract


PolicyRole = Literal["plan_topic", "scout", "intake", "admit", "p2", "p3", "p4b", "supplement"]


class PolicyDecision(Contract):
    action: Literal["dispatch", "inspect", "stop"]
    role: PolicyRole | None = None
    target: str | None = None
    new_version: bool = False
    accept_coverage_gap: bool = False
    budget_microusd: int = Field(default=0, ge=0)
    reason: str = Field(min_length=3, max_length=2000)
    expected_observation: str = Field(default="", max_length=2000)


class AuditDecision(Contract):
    verdict: Literal["approve", "reject", "revise"]
    risk: Literal["low", "medium", "high"] = "medium"
    reason: str = Field(min_length=3, max_length=2000)
    required_changes: tuple[str, ...] = ()
