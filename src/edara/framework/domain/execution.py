"""Executable definitions; identities and frozen bindings are supplied by storage."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .workspace import ScopedBlob


class ResourceFile(Contract):
    name: str
    content: ScopedBlob
    visibility: Literal["worker", "executor", "subject", "evaluator"]
    media_type: str


class ResourceManifest(Contract):
    files: tuple[ResourceFile, ...]
    environment_id: str
    dependency_lock: str
    checks: tuple[str, ...]
    ready: bool


class CodeFile(Contract):
    path: str
    text: str


class ImplementationArtifact(Contract):
    method_id: str
    plan_id: str
    files: tuple[CodeFile, ...] = Field(min_length=1)
    entrypoint: str
    dependencies: tuple[str, ...]
    input_contract: dict
    output_contract: dict


class ExecutionLimits(Contract):
    cpus: float = Field(gt=0, le=1)
    memory_bytes: int = Field(gt=0, le=536870912, strict=True)
    pids: int = Field(gt=0, le=64, strict=True)
    timeout_seconds: int = Field(gt=0, le=120, strict=True)
    output_bytes: int = Field(gt=0, le=16777216, strict=True)


class ExperimentSpec(Contract):
    method_id: str
    plan_id: str
    backend: Literal["docker", "http_fixture"]
    purpose: Literal["smoke", "pilot", "study"]
    groups: tuple[str, ...] = Field(min_length=2)
    independent_unit: str
    parameters: dict
    repetitions: int = Field(gt=0, strict=True)
    random_streams: tuple[int, ...]
    data_resource_ids: tuple[str, ...] = Field(min_length=1)
    data_allocation: dict
    limits: ExecutionLimits
    stopping_rules: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def explicit_design(self):
        if len(set(self.groups)) != len(self.groups):
            raise ValueError("Comparison groups must be distinct")
        if len(self.random_streams) != self.repetitions or len(set(self.random_streams)) != self.repetitions:
            raise ValueError("Every repetition requires its own declared random stream")
        return self


class ExperimentCommitment(Contract):
    commitment_id: str
    run_id: str
    lineage_id: str
    candidate_id: str
    method_id: str
    plan_id: str
    spec_id: str
    analysis_spec_id: str
    implementation_id: str
    resource_ids: tuple[str, ...]
    evaluator_resource_ids: tuple[str, ...]
    resource_manifest: ResourceManifest
    review_id: str
    fingerprint: str
    problem_fingerprint: str
    result_informed: bool
    exposed_result_ids: tuple[str, ...]


class ExecutionRequest(Contract):
    """Program-created backend request. Never forwarded to a scientific model."""
    run_id: str
    job_key: str
    commitment_id: str
    fingerprint: str
    spec: ExperimentSpec
    implementation: ImplementationArtifact
    input_data: dict
    environment_id: str


class BackendObservation(Contract):
    run_id: str
    job_key: str
    job_id: str
    backend: Literal["docker", "http_fixture"]
    status: Literal["prepared", "created", "running", "succeeded", "failed", "cancelled", "unknown", "irrecoverable"]
    exit_code: int | None = None
    cancel_requested: bool = False
    diagnostic: str | None = None
    facts: dict = Field(default_factory=dict)


class CollectedOutput(Contract):
    observation: BackendObservation
    output: dict | None
    stdout: str
    stderr: str
    files: dict[str, str]
    resource_usage: dict


class ExperimentResult(Contract):
    commitment_id: str
    job_id: str
    execution_status: Literal["succeeded", "failed", "cancelled", "unknown", "irrecoverable"]
    raw: ScopedBlob
    exit_code: int | None
    cancellation: dict
    resource_usage: dict
    cost_microusd: int | None
