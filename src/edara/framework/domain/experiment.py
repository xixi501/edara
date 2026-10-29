"""Canonical R5 Plan export and explicitly historical record decoders.

Legacy records remain readable. Their old accepted/validity fields do not grant
R1 scientific eligibility, R2 execution permission or empirical acceptance.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .contracts import Contract


class DataResource(Contract):
    id: str = Field(min_length=1, max_length=120)
    source: str = Field(min_length=1, max_length=500)
    license: str = Field(default="unknown", max_length=120)
    split: str = ""
    gated: bool = False


class ModelSpec(Contract):
    provider: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=160)
    version: str = ""


class ApiSpec(Contract):
    name: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1, max_length=500)
    budget_microusd: int = Field(default=0, ge=0)


class GpuSpec(Contract):
    required: bool = False
    endpoint: str | None = None
    hours: float = Field(default=0, ge=0)
    memory_gb: int = Field(default=0, ge=0)


class LegacyExperimentPlan(Contract):
    plan_id: str = Field(min_length=1, max_length=120)
    proposal_id: str = Field(min_length=1, max_length=120)
    purpose: Literal["feasibility", "pilot", "confirmatory"]
    hypothesis: str = Field(min_length=3, max_length=3000)
    data: tuple[DataResource, ...] = ()
    models: tuple[ModelSpec, ...] = ()
    baselines: tuple[str, ...] = Field(default=(), max_length=20)
    parameters: dict = Field(default_factory=dict)
    metrics: tuple[str, ...] = Field(min_length=1, max_length=20)
    repetitions: int = Field(default=1, ge=1, le=100)
    seeds: tuple[int, ...] = (1,)
    gpu: GpuSpec = Field(default_factory=GpuSpec)
    apis: tuple[ApiSpec, ...] = ()
    budget_microusd: int = Field(default=0, ge=0)
    estimated_minutes: int = Field(default=0, ge=0)
    stop_conditions: tuple[str, ...] = Field(min_length=1, max_length=20)
    decision_rules: tuple[str, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def bounded_design(self):
        if len(set(self.seeds)) != self.repetitions:
            raise ValueError("seeds must have one unique value per repetition")
        if self.purpose == "confirmatory" and len(self.baselines) < 1:
            raise ValueError("confirmatory plans require at least one baseline")
        return self


class ResourceRequest(Contract):
    request_id: str = Field(min_length=1, max_length=120)
    plan_id: str = Field(min_length=1, max_length=120)
    kind: Literal["api_key", "gpu_endpoint", "dataset", "storage", "budget",
                  "framework_approval", "license_acceptance"]
    purpose: str = Field(min_length=3, max_length=1000)
    required: bool = True
    provider: str = ""
    scope: str = ""
    estimated_cost_microusd: int = Field(default=0, ge=0)
    secret_handle: str | None = None
    status: Literal["pending", "provided", "denied", "expired"] = "pending"
    expires_at: str | None = None


class ExperimentResult(Contract):
    run_id: str = Field(min_length=1, max_length=120)
    plan_id: str = Field(min_length=1, max_length=120)
    execution_status: Literal["succeeded", "failed", "cancelled", "unknown", "irrecoverable"]
    metrics: dict = Field(default_factory=dict)
    baseline_metrics: dict = Field(default_factory=dict)
    variance: dict = Field(default_factory=dict)
    validity: Literal["valid", "invalid", "inconclusive"] = "inconclusive"
    confounds: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    cost_microusd: int = Field(default=0, ge=0)
    audit_reason: str = ""


class ProposalRevision(Contract):
    proposal_id: str = Field(min_length=1, max_length=120)
    base_version: int = Field(ge=1)
    experiment_run_ids: tuple[str, ...] = ()
    revision_reason: str = Field(min_length=3, max_length=3000)
    decision: Literal["corroborated", "inconclusive", "falsified", "blocked"]
    changes: tuple[str, ...] = ()


from ..experiments.models import ExperimentPlan  # canonical versioned R5 design
