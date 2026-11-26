"""Explicit live configuration, prepared wire calls and conservative metering."""
from __future__ import annotations
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Contract
from .workspace import AccountLimits, Quote
from .materials import MaterialProtocol


class PriceProfile(Contract):
    version: str
    input_microusd_per_million: int = Field(ge=0)
    output_microusd_per_million: int = Field(ge=0)
    cached_input_microusd_per_million: int | None = Field(default=None, ge=0)
    source_url: str
    checked_on: str
    verified: bool = False
    currency_basis: str = "USD"
    conversion: dict | None = None


class ModelProfile(Contract):
    profile_id: str
    account_id: str
    rate_group: str = "default"
    base_url: str
    model: str
    credential_env: str
    context_window: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    context_margin: int = Field(default=4096, ge=0)
    capability_source: str
    capability_verified: bool = False
    capability_basis: Literal["endpoint", "upstream_documented", "upstream_documented_authorized"] = "endpoint"
    capability_authorization: str | None = Field(default=None, exclude_if=lambda value: value is None)
    pricing: PriceProfile
    parameters: dict = Field(default_factory=dict)
    timeout_seconds: float = Field(default=900, gt=0, le=3600,
        description="Legacy fixed-request timeout; max_available requests use their recorded capacity timeout.")
    model_family: str
    tool_protocol: Literal["native", "single_action_json/v1"] = "native"
    capacity_policy: Literal["max_available/v1", "max_available/v2"] | None = Field(default=None, exclude_if=lambda value: value is None,
        description="v2 reserves the evidenced context ceiling as billable input, without byte-based context rejection. v1 preserves historical byte estimation.")
    capability_checked_on: str | None = Field(default=None, exclude_if=lambda value: value is None)
    reasoning_in_output: bool | None = Field(default=None, strict=True, exclude_if=lambda value: value is None)
    structured_output: dict | None = Field(default=None, exclude_if=lambda value: value is None,
        description="Explicit endpoint-bound structured output capability: mode, endpoint, evidence and verified. Absent means only documented official endpoint defaults or prompt-only unknown capability.")
    text_response_model_aliases: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None,
        description="Explicit returned-model aliases for plain text consumers only. JSON scientific review identities remain exact.")
    supports_json_schema: bool = False
    supports_thinking: bool = True

    @model_validator(mode="after")
    def _derive_capabilities(self):
        if "supports_json_schema" not in self.model_fields_set:
            so = self.structured_output
            if isinstance(so, dict) and so.get("mode") == "json_schema" and so.get("verified") is True:
                object.__setattr__(self, "supports_json_schema", True)
        if "supports_thinking" not in self.model_fields_set:
            params = self.parameters or {}
            thinking_cfg = params.get("thinking")
            if (isinstance(thinking_cfg, dict) and thinking_cfg.get("type") == "disabled") or params.get("reasoning_effort") == "none":
                object.__setattr__(self, "supports_thinking", False)
        return self


class RetrievalPolicy(Contract):
    providers: tuple[Literal["arxiv", "crossref"], ...] = ("arxiv", "crossref")
    max_searches: int = Field(default=12, ge=1)
    max_sources: int = Field(default=15, ge=1, description="Campaign limit for successfully acquired distinct complete PDF contents; failed or repeated fetches are not new fulltexts.")
    max_candidates: int = Field(default=20, ge=1, le=100)
    max_pdf_bytes: int = Field(default=32 * 1024 * 1024, ge=1)
    allowed_pdf_hosts: tuple[str, ...] = ("arxiv.org", "export.arxiv.org")
    forbidden_identity_hashes: tuple[str, ...] = ()
    contact: str = ""
    release_closed_public_get_slots: bool = False
    rate_limit_fallback_seconds: int = Field(default=300, ge=1, le=86400,
        description="Shared public-literature cooldown after HTTP 429 without a usable Retry-After; not an automatic retry.")


class ConfirmedUnsentRecovery(Contract):
    policy: Literal["edara.confirmed-unsent-recovery/v1"]
    max_additional_retries: Literal[3] = 3
    base_delay_seconds: Literal[5] = 5


class ScientificValidation(Contract):
    mode: Literal["materials_only_validation", "independent_research"]
    origin_run_id: str | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)
    validation_scope: str = Field(pattern=r"^scientific-validation:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def origin_matches_mode(self):
        if (self.mode == "materials_only_validation") != (self.origin_run_id is not None):
            raise ValueError("Materials validation requires an origin; independent research must have none")
        return self


class CoreEvidencePolicy(Contract):
    min_queries: int = Field(default=4, ge=1)
    max_queries: int = Field(default=8, ge=1)
    max_rounds: int = Field(default=2, ge=1)
    max_reads: int = Field(default=4, ge=1)
    max_evaluations: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def bounded(self):
        if self.min_queries > self.max_queries:
            raise ValueError("Minimum core queries cannot exceed the maximum")
        return self


class FocusedResearchScope(Contract):
    protocol: Literal["edara.research-scope/focused-v1", "edara.research-scope/candidate-v1"] = "edara.research-scope/focused-v1"
    max_initial_queries: int = Field(default=6, ge=1)
    max_results_per_query: int = Field(default=12, ge=1)
    max_core_sources: int = Field(default=8, ge=1, le=12)
    target_min_core_atoms: int = Field(default=10, ge=1)
    max_core_atoms: int = Field(default=20, ge=1)
    max_core_evidence_queries: int = Field(default=120, ge=1)
    max_core_evidence_reads: int = Field(default=60, ge=1)
    per_core: CoreEvidencePolicy = Field(default_factory=CoreEvidencePolicy)

    @model_validator(mode="after")
    def coherent(self):
        if self.target_min_core_atoms > self.max_core_atoms:
            raise ValueError("Core atom target floor cannot exceed the hard ceiling")
        if self.per_core.max_queries > self.max_core_evidence_queries:
            raise ValueError("Per-core query allowance cannot exceed the stage ceiling")
        if self.per_core.max_reads > self.max_core_evidence_reads:
            raise ValueError("Per-core read allowance cannot exceed the stage ceiling")
        return self


class LiveRunConfig(Contract):
    schema_version: Literal["edara.live-proposal-config/v1"] = "edara.live-proposal-config/v1"
    case_id: str
    public_case: dict
    public_case_sha256: str
    seed_sources: tuple[dict, ...]
    models: dict[str, ModelProfile]
    retrieval: RetrievalPolicy = Field(default_factory=RetrievalPolicy)
    material_protocol: MaterialProtocol = Field(default_factory=MaterialProtocol)
    campaign_limit_microusd: int = Field(default=30_000_000, ge=0)
    generation_limit_microusd: int = Field(default=24_000_000, ge=0)
    evaluation_limit_microusd: int = Field(default=6_000_000, ge=0)
    max_format_repairs_per_task: int = Field(default=5, ge=1, le=8,
        description="Maximum distinct format-correction operations for one failed scientific task; every attempt is separately recorded and the scientific-content gate is unchanged.")
    review_batch_objects: int = Field(default=4, ge=1, le=20,
        description="Maximum independent review objects in one task; remaining objects stay pending for later Policy dispatch. This bounds complete-input context without dropping required material.")
    setting: Literal["augmented-development-proposal"] = "augmented-development-proposal"
    account_limits: dict[str, AccountLimits] = Field(default_factory=dict,
        description="Explicit concurrency and rate limits per account, including literature:<provider>; empty uses the legacy constants.")
    max_parallel_tasks: int = Field(default=2, ge=1, le=8,
        description="Host task graph parallelism for this run; the legacy fixed limit is 2.")
    research_scope: FocusedResearchScope | None = Field(
        default=None,
        description="Explicit new-round research scope; absent preserves frozen legacy behavior.")
    memory_contract: Literal["edara.research-memory/v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Explicit new-run memory and context contract; absent preserves the frozen legacy behavior.")
    scientific_coverage_contract: Literal["edara.scientific-coverage/v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Explicit source-module coverage, search provenance and early contribution review; absent preserves the frozen legacy contract.")
    scientific_validation: ScientificValidation | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Explicit one-time materials-only scientific validation; later engineering continuations preserve this scope's new results.")
    confirmed_unsent_recovery: ConfirmedUnsentRecovery | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Opt-in bounded automatic recovery only for proven connect-before-HTTP failures; original operations, accounting and checkpoints are reused.")

    @model_validator(mode="after")
    def isolated_limits(self):
        if self.scientific_validation is not None and self.scientific_coverage_contract is None:
            raise ValueError("Scientific validation requires the scientific-coverage contract")
        if self.generation_limit_microusd + self.evaluation_limit_microusd > self.campaign_limit_microusd:
            raise ValueError("Generation and evaluation must fit the shared campaign")
        if not {"policy", "evidence", "design", "reviewer", "summary", "judge_a", "judge_b"} <= self.models.keys():
            raise ValueError("Every live role requires an explicit model profile")
        if self.models["judge_a"].model_family == self.models["judge_b"].model_family:
            raise ValueError("External evaluation requires two distinct model families")
        policies = {model.capacity_policy for model in self.models.values()}
        if policies & {"max_available/v1", "max_available/v2"} and (None in policies or len(policies) != 1):
            raise ValueError("Maximum capacity must cover every configured live role, including summaries and judges")
        return self


class PreparedModelCall(Contract):
    profile_id: str
    account_id: str
    rate_group: str
    endpoint: str
    credential_env: str
    body: dict
    wire_base64: str
    quote: Quote
    request_fingerprint: str
    input_bound: int
    output_limit: int
    token_estimator: str
    response_protocol: Literal["native", "single_action_json/v1"] = "native"
    capacity_decision: dict | None = Field(default=None, exclude_if=lambda value: value is None)


class RawModelResponse(Contract):
    status_code: int
    headers: dict[str, str]
    body_base64: str
    request_fingerprint: str


class Metering(Contract):
    status: Literal["metered", "unknown"]
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    cost_microusd: int | None = Field(default=None, ge=0)
    pricing_version: str
    diagnostic: str | None = None
