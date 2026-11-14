"""Typed topic planning and search-coverage contracts."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract
from .requirement_basis import Basis


STARTUP_CONTRACT = "startup-contract/v2"
LEGACY_STARTUP_CONTRACT = "startup-contract/v1"
STARTUP_CONTRACTS = (LEGACY_STARTUP_CONTRACT, STARTUP_CONTRACT)
STARTUP_STAGES = ("idea", "method", "proposal")
CONSTRAINT_POLICY = "topic-constraints/v2"
DESIGN_TARGETS = ("idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis")


class TopicConstraint(Contract):
    """A sourced rule about an explicit object, not new research authorization."""
    text: str = Field(min_length=1)
    kind: Literal["requirement", "exclusion"] = "requirement"
    origin: Literal["user", "planner", "legacy_unspecified"]
    strength: Literal["required", "advisory"]
    applies_to: tuple[Literal["legacy_unscoped", "source_selection", "idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"], ...] = Field(min_length=1)
    source_ref: str = Field(min_length=1)

    @model_validator(mode="after")
    def valid_origin(self):
        if len(set(self.applies_to)) != len(self.applies_to):
            raise ValueError("Constraint targets must be distinct")
        if self.origin == "planner" and (self.strength != "advisory" or set(self.applies_to) != {"source_selection"}):
            raise ValueError("Planner screening suggestions cannot become required research-design constraints")
        if self.origin == "legacy_unspecified":
            if self.strength != "required" or self.applies_to != ("legacy_unscoped",):
                raise ValueError("Unspecified historical constraints only preserve their original unscoped behavior")
        elif "legacy_unscoped" in self.applies_to:
            raise ValueError("Only preserved historical constraints can have unspecified scope")
        return self


def project_constraints(payload: dict, kind: str) -> dict:
    """Pure per-artifact projection; never reinterpret a frozen legacy contract."""
    if payload.get("constraint_policy_version") != CONSTRAINT_POLICY:
        return {"user_constraints": payload.get("user_constraints", []), "exclusion": payload.get("exclusion", [])}
    records = [TopicConstraint.model_validate(item).model_dump(mode="json") for item in payload.get("constraint_records", [])]
    selected = [item for item in records if item["origin"] == "legacy_unspecified" or
                item["origin"] == "user" and item["strength"] == "required" and kind in item["applies_to"]]
    basis = {key: payload[key] for key in ('requirement_basis_protocol', 'requirement_basis', 'requirement_basis_inputs')
             if key in payload}
    from .scope_audit import CLAIM_BOUND_PROTOCOL, design_basis
    if payload.get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL:
        basis['requirement_basis'] = design_basis(payload)
        basis['scope_audit_protocol'] = CLAIM_BOUND_PROTOCOL
    return {**basis, "constraint_policy_version": CONSTRAINT_POLICY, "constraint_records": selected,
            "user_constraints": list(dict.fromkeys(item["text"] for item in selected if item["kind"] == "requirement")),
            "exclusion": list(dict.fromkeys(item["text"] for item in selected if item["kind"] == "exclusion"))}


class QueryDirection(Contract):
    name: str = Field(min_length=2, max_length=120)
    queries: tuple[str, ...] = Field(min_length=1, max_length=4)


class TopicBrief(Contract):
    topic: str = Field(min_length=3, max_length=500)
    scope: str = Field(default="", max_length=1500)
    research_questions: tuple[str, ...] = Field(default=(), max_length=8)
    # Optional only for historical briefs. New bootstrap requires explicit
    # one-based references and maps them to program-created contract RQ IDs.
    scope_question_indices: tuple[Annotated[int, Field(ge=1, le=8, strict=True)], ...] | None = None
    required_question_indices_by_stage: dict[Literal["idea", "method", "proposal"],
                                              tuple[Annotated[int, Field(ge=1, le=8, strict=True)], ...]] | None = None
    query_directions: tuple[QueryDirection, ...] = Field(min_length=1, max_length=8)
    inclusion: tuple[str, ...] = Field(default=(), max_length=8, description="Planner suggestions for selecting source literature; not user design constraints")
    exclusion: tuple[str, ...] = Field(default=(), max_length=8, description="Planner suggestions for excluding source literature; not user design prohibitions")
    min_papers: int = Field(default=3, ge=1, le=50)
    max_papers: int = Field(default=12, ge=1, le=100)

    @model_validator(mode="after")
    def explicit_question_references(self):
        scope = self.scope_question_indices
        required = self.required_question_indices_by_stage
        if scope is None and required is None:
            return self
        allowed = set(range(1, len(self.research_questions) + 1))
        if (not scope or len(scope) != len(set(scope)) or not set(scope) <= allowed
                or required is None or set(required) != {"idea", "method", "proposal"}
                or any(not values or len(values) != len(set(values)) or not set(values) <= set(scope)
                       for values in required.values())):
            raise ValueError("Scope and every stage require explicit nonempty references to the proposed questions")
        return self


class StartupBriefV2(Contract):
    """Problem scope plus explicitly separated validation duties.

    The first problem question is the primary one; stages are mapped by the
    program, so the planner cannot smuggle a candidate mechanism into a stage
    requirement.
    """
    topic: str = Field(min_length=3, max_length=500)
    problem_scope: str = Field(min_length=1, max_length=1500)
    problem_questions: tuple[str, ...] = Field(min_length=1, max_length=3)
    validation_requirements: tuple[str, ...] = Field(min_length=1, max_length=6)
    optional_extensions: tuple[str, ...] = Field(default=(), max_length=8)
    query_directions: tuple[QueryDirection, ...] = Field(min_length=1, max_length=8)
    inclusion: tuple[str, ...] = Field(default=(), max_length=8)
    exclusion: tuple[str, ...] = Field(default=(), max_length=8)
    min_papers: int = Field(default=3, ge=1, le=50)
    max_papers: int = Field(default=12, ge=1, le=100)

    required_question_indices_by_stage: dict[str, tuple[int, ...]] | None = Field(default=None, exclude_if=lambda v: v is None)
    question_requirement_reasons: dict[str, str] = Field(default_factory=dict, exclude_if=lambda v: not v)
    requirement_basis: dict[str, Basis] = Field(default_factory=dict, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def distinct_text(self):
        stages = self.required_question_indices_by_stage
        if stages is not None:
            allowed = set(range(1, len(self.problem_questions) + 1))
            if (set(stages) != {"idea", "method", "proposal"}
                    or any(not x or len(x) != len(set(x)) or not set(x) <= allowed for x in stages.values())
                    or any(1 not in x for x in stages.values())
                    or any(not self.question_requirement_reasons.get(str(i), "").strip()
                           for values in stages.values() for i in values if i != 1)):
                raise ValueError("Required subquestions need explicit stage references and necessity reasons")
        for field in ("problem_questions", "validation_requirements", "optional_extensions"):
            values = [item.strip() for item in getattr(self, field)]
            if any(not item for item in values) or len(values) != len(set(values)):
                raise ValueError(f"{field} must be nonempty and distinct")
        return self


class CoverageAssessment(Contract):
    sufficient: bool
    confidence: float = Field(ge=0, le=1)
    papers: int = Field(ge=0)
    covered: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    recommended_queries: tuple[str, ...] = ()
    recommended_admits: tuple[str, ...] = ()
    reason: str = Field(min_length=3, max_length=2000)
