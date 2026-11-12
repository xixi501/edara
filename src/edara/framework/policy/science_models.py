"""Research authorization contracts; money remains owned by execution services."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract
from ..research.idea_portfolio import IdeaPortfolioConfig
from ..research.candidate_comparison import CandidateComparisonConfig


DESIGN_ACTIONS = ("organize_evidence", "inspect", "seek_evidence", "admit_evidence", "assess_evidence", "author_artifact", "focus_candidate",
           "review_version", "review_portfolio", "select_candidate", "conclude", "request_user_input")
EXPERIMENT_ACTIONS = ("prepare_resources", "implement_experiment", "verify_implementation",
                      "execute_experiment", "analyze_result", "review_result", "synthesize_study", "handoff_writing")
EXPERIMENT_KINDS = ("experiment_plan", "result_assessment", "study_synthesis")
ACTIONS = DESIGN_ACTIONS + EXPERIMENT_ACTIONS + ('compare_candidates',)
CONCLUSIONS = ("design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "direction_abandoned", "inconclusive", "needs_user_decision",
               "needs_resources", "technical_blocked", "user_stopped")
NORMAL_DELIVERY = {"design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready"}
SCIENTIFIC_STOP = {"direction_abandoned", "inconclusive"}


def design_actions(idea_portfolio=None):
    """Construct design authority from the explicit portfolio protocol."""
    if hasattr(idea_portfolio, 'model_dump'):
        idea_portfolio = idea_portfolio.model_dump(mode='json')
    if (idea_portfolio or {}).get('protocol') == 'candidate-comparison/v2':
        return tuple(a for a in DESIGN_ACTIONS if a != 'review_portfolio') + ('compare_candidates',)
    return DESIGN_ACTIONS


def conclusion_field_errors(status, scope, alternatives):
    """Delivery is not a claim that every alternative has been exhausted."""
    errors = []
    if status in NORMAL_DELIVERY | SCIENTIFIC_STOP and not scope:
        errors.append("research conclusion needs an explicit scope")
    if status in SCIENTIFIC_STOP and not alternatives:
        errors.append("early scientific stopping needs considered alternatives")
    return errors


class MandatePolicy(Contract):
    target_stage: Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis", "writing_ready"] = "proposal"
    candidate_target: int = Field(default=2, ge=1, strict=True)
    candidate_max: int = Field(default=3, ge=1, strict=True)
    stagnation_limit: int = Field(default=5, ge=1, strict=True)
    execution_window_steps: int | None = Field(default=None, ge=1, strict=True, exclude=True,
        description="Historical metadata only; not a scheduling or authorization limit.")
    allowed_actions: tuple[str, ...] = DESIGN_ACTIONS
    allowed_artifact_kinds: tuple[Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"], ...] = ("idea", "method", "proposal")
    scientific_caps: dict[str, int] = Field(default_factory=dict)
    require_supplementary_search: bool = False
    evidence_search_policy: Literal["topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"] | None = Field(default=None, exclude_if=lambda value: value is None)
    idea_portfolio: IdeaPortfolioConfig | CandidateComparisonConfig | None = Field(default=None, exclude_if=lambda value: value is None)
    active: bool = True
    plan_proposal_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    preparation_plan_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    authorization_scope: Literal['research_preparation', 'research_plan'] | None = Field(default=None, exclude_if=lambda value: value is None)
    research_tree: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def valid_limits(self):
        if self.evidence_search_policy and not self.require_supplementary_search:
            raise ValueError("Topic-first-atom requires the frozen supplementary-search obligation")
        if self.candidate_target > self.candidate_max or not set(self.allowed_actions) <= set(ACTIONS):
            raise ValueError("Invalid candidate allocation or action authority")
        if isinstance(self.idea_portfolio, IdeaPortfolioConfig) and (
                self.candidate_target != 3 or self.candidate_max != 3 or "review_portfolio" not in self.allowed_actions):
            raise ValueError("Idea portfolio requires three candidate slots and review_portfolio authority")
        if isinstance(self.idea_portfolio, CandidateComparisonConfig) and (
                self.candidate_target != 2 or self.candidate_max != 3 or "compare_candidates" not in self.allowed_actions):
            raise ValueError("Candidate comparison requires two initial slots, three maximum slots, and comparison authority")
        if any(type(value) is not int or value < 0 for value in self.scientific_caps.values()):
            raise ValueError("Scientific caps must be explicit nonnegative integer authorizations")
        return self


class UserResearchRequest(Contract):
    status: Literal["needs_user_decision", "needs_resources"]
    question: str = Field(min_length=3)
    reason: str = Field(min_length=3)
    options: tuple[str, ...] = ()
    expected_mandate_version: str | None = None
    idempotency_key: str = Field(min_length=1)
    job_id: str | None = None
    requirements: tuple[dict, ...] = Field(default=(), exclude_if=lambda value: not value)
    task_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    plan_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def resource_requirements(self):
        # Decision requirements are contextual information from QuestionTask.
        # Only needs_resources enters the typed, task-bound resource workflow.
        if self.requirements and self.status == "needs_resources":
            from ..experiments.catalog import ResourceNeed
            for requirement in self.requirements:
                ResourceNeed.model_validate(requirement)
            if not (self.task_id or self.job_id):
                raise ValueError("Resource requirements need their exact waiting task")
        return self


class ResearchConclusion(Contract):
    status: Literal["design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "direction_abandoned", "inconclusive", "needs_user_decision",
                    "needs_resources", "technical_blocked", "user_stopped"]
    reason: str = Field(min_length=3)
    mandate_version: str | None = None
    idempotency_key: str = Field(min_length=1)
    version_id: str | None = None
    family_id: str | None = None
    evidence_refs: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    unresolved: tuple[dict | str, ...] = ()
    scope: dict | tuple[str, ...] | str = Field(default_factory=dict)
    alternatives: tuple[dict | str, ...] = ()
    reopen_conditions: tuple[dict | str, ...] = ()
    r5_todos: tuple[dict | str, ...] = ()
    search_dispositions: tuple[dict, ...] = ()
