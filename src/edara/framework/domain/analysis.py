"""Precommitted analysis and independent verification, separate from execution."""
from __future__ import annotations
from typing import Literal
from pydantic import Field
from .contracts import Contract


class AnalysisSpec(Contract):
    estimand: str
    metric: str
    value_unit: str = Field(min_length=1)
    direction: Literal["lower", "higher"]
    baseline_group: str
    candidate_group: str
    pairing_keys: tuple[str, ...] = Field(min_length=1)
    independent_unit: str
    aggregation: str
    missing_rule: str
    exclusion_rules: tuple[str, ...]
    interval_method: str
    confidence: float = Field(gt=0, lt=1)
    meaningful_effect: float = Field(ge=0, allow_inf_nan=False)
    minimum_units: int = Field(ge=2, strict=True)
    interpretation_rules: dict[str, str]


class UnitEstimate(Contract):
    unit_id: str
    baseline: float = Field(allow_inf_nan=False)
    candidate: float = Field(allow_inf_nan=False)
    improvement: float = Field(allow_inf_nan=False)


class AnalysisResult(Contract):
    data_status: Literal["valid", "invalid", "insufficient"]
    included_units: tuple[str, ...]
    excluded_units: dict[str, str]
    units: tuple[UnitEstimate, ...]
    n: int = Field(ge=0)
    estimate: float | None = Field(default=None, allow_inf_nan=False)
    interval: tuple[float, float] | None = None
    scientific_observation: Literal["positive", "negative", "inconclusive", "not_assessable"]
    diagnostics: tuple[str, ...]


class VerificationReport(Contract):
    status: Literal["verified", "mismatch", "unsupported", "incomplete"]
    reference: AnalysisResult | None
    coverage: tuple[str, ...]
    mismatches: tuple[str, ...]
    implementation_version: str
