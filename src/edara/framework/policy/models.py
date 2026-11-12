"""Typed contracts for the live Policy loop."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract
from .science_models import ACTIONS


PolicyRole = Literal["plan_topic", "scout", "intake", "admit", "p2", "p3", "p4b", "supplement"]
RESEARCH_ACTIONS = ACTIONS


class PolicyDecision(Contract):
    action: Literal["organize_evidence", "dispatch", "inspect", "stop", "seek_evidence", "admit_evidence", "focus_candidate",
                    "assess_evidence", "author_artifact", "review_version", "review_portfolio", "compare_candidates", "select_candidate",
                    "conclude", "request_user_input", "prepare_resources", "implement_experiment",
                    "verify_implementation", "execute_experiment", "analyze_result", "review_result",
                    "synthesize_study", "handoff_writing"]
    role: PolicyRole | None = None
    target: str | None = None
    new_version: bool = False
    accept_coverage_gap: bool = False
    budget_microusd: int = Field(default=0, ge=0)
    reason: str = Field(min_length=1)
    expected_observation: str = Field(default="", max_length=2000)
    mandate_version: str | None = None
    observation_id: str | None = None
    target_version: str | None = None
    parent_versions: tuple[str, ...] = ()
    family_id: str | None = None
    problem_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    proposed_change: str = ""
    expected_information_or_resolution: str = ""
    expected_head: str | None = None
    contract_version: str | None = None
    expected_selection_revision: int | None = Field(default=None, ge=0)
    expected_active_path_revision: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    artifact_kind: Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"] | None = None
    strategy: dict = Field(default_factory=dict)
    parameters: dict = Field(default_factory=dict)
    transition: str | None = None
    command_protocol: str | None = None
    action_contract_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    input_contract_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    review_policy_version: str | None = Field(default=None, exclude_if=lambda value: value is None)


class AuditDecision(Contract):
    verdict: Literal["approve", "reject", "revise"]
    risk: Literal["low", "medium", "high"] = "medium"
    reason: str = Field(min_length=3, max_length=2000)
    required_changes: tuple[str, ...] = ()
    prerequisites: tuple[dict, ...] = ()
    output_requirements: tuple[dict, ...] = ()
    carried_limits: tuple[dict, ...] = ()
    progress_assessments: tuple[dict, ...] = ()
    compilation: dict | None = None
