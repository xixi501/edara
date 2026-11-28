"""R5 scientific payloads; runtime identities are issued by R1/R2, never by authors."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, ValidationError, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError

from ..domain.contracts import Contract, FrameworkError
from ..domain.validation import field_error, reference_error


class AnalysisDefinition(Contract):
    estimand: str = Field(min_length=3)
    metrics: tuple[str, ...] = Field(min_length=1)
    independent_unit: str = Field(min_length=1)
    aggregation: str = Field(min_length=3)
    missing_rule: Literal["error", "exclude_unit", "report"]
    exclusion_rules: tuple[str, ...] = ()
    uncertainty_method: str = Field(min_length=3)
    interpretation_rules: tuple[str, ...] = Field(min_length=1)
    tolerance: float = Field(default=1e-9, ge=0, le=0.01, allow_inf_nan=False)
    result_informed: bool = False
    exposed_result_ids: tuple[str, ...] = ()


class ProtocolNode(Contract):
    node_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    kind: Literal["compute", "model"]
    purpose: str = Field(min_length=3)
    profile_version: str | None = Field(default=None,
        description="Optional legacy execution binding. An unbound design must not invent a registered model profile version.")
    max_calls: int = Field(default=0, ge=0, strict=True,
        description="Optional legacy execution cap; zero means unbound, never permission for an unlimited run.")
    system: str = ""
    user: str = ""
    dependencies: tuple[str, ...] = ()
    @model_validator(mode="after")
    def model_prompt(self):
        if self.kind == "model" and not self.user.strip():
            raise field_error("plan_model_prompt_required", ["user"], self.user,
                {"type": "string", "minLength": 1, "pattern": r"\S"},
                message="A model design node requires its prospective user prompt")
        return self


class PlanResource(Contract):
    resource_id: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    consumer: Literal["executor", "subject", "evaluator"]
    purpose: str = Field(min_length=3)


class RequirementInterpretationPart(Contract):
    verification_stage: Literal['design', 'preparation', 'execution']
    text: str = Field(min_length=3)


class RequirementInterpretation(Contract):
    requirement_id: str = Field(min_length=1)
    reason: str = Field(min_length=3)
    parts: tuple[RequirementInterpretationPart, ...] = Field(min_length=1)


class RequirementSourcePart(Contract):
    verification_stage: Literal['design', 'preparation', 'execution']
    quote: str = Field(min_length=1)


class RequirementClassification(Contract):
    requirement_id: str = Field(min_length=1)
    reason: str = Field(min_length=3)
    verification_stage: Literal['design', 'preparation', 'execution'] | None = Field(default=None, exclude_if=lambda value:value is None)
    parts: tuple[RequirementSourcePart, ...] = Field(default=(), exclude_if=lambda value:not value)

    @model_validator(mode='after')
    def one_source_form(self):
        if (self.verification_stage is not None) == bool(self.parts):
            raise ValueError('Classify the complete original requirement or exact quoted parts, not both')
        return self


class PilotProbeSpec(Contract):
    """Optional upfront bounded exploratory gate embedded inside a confirmatory ExperimentPlan."""

    uncertainty_target: str = Field(min_length=3)
    voi_rationale: str = Field(min_length=3)
    pilot_split_id: str = Field(min_length=1)
    pilot_gpu_hours: float = Field(gt=0, allow_inf_nan=False)
    budget_share_pct: float = Field(gt=0, le=20.0, allow_inf_nan=False)
    probe_protocol_node_ids: tuple[str, ...] = Field(min_length=1)
    go_criterion: str = Field(min_length=3)
    pivot_criterion: str = Field(min_length=3)
    kill_criterion: str = Field(min_length=3)
    pivot_target_kind: Literal["experiment_plan", "proposal", "method"] = "method"
    kill_target_kind: Literal["idea", "method"] = "idea"


class CoreExperimentTier(Contract):
    """Lean primary confirmatory test directly falsifying/supporting the main hypothesis."""

    condition_ids: tuple[str, ...] = Field(min_length=1)
    protocol_node_ids: tuple[str, ...] = Field(min_length=1)
    gpu_hours: float = Field(ge=0, allow_inf_nan=False)
    objective_summary: str = Field(min_length=3)


class ExtendedAblationTier(Contract):
    """Secondary ablations/generalization runs executed only after the core test passes."""

    condition_ids: tuple[str, ...] = ()
    protocol_node_ids: tuple[str, ...] = Field(min_length=1)
    gpu_hours: float = Field(ge=0, allow_inf_nan=False)
    trigger_condition: str = Field(min_length=3)


class ExperimentTiersSpec(Contract):
    """Two-tier confirmatory structure separating Core Decisive Test from Extended Ablations."""

    core_decisive_test: CoreExperimentTier
    extended_ablations: ExtendedAblationTier | None = Field(default=None, exclude_if=lambda value: value is None)


def _condition_matches(cond_ref: str, declared_conditions: tuple[str, ...]) -> bool:
    ref = cond_ref.strip().lower()
    if not ref:
        return False
    for cond in declared_conditions:
        cand = cond.strip().lower()
        if ref == cand or ref in cand or cand.startswith(ref):
            return True
    return False


class ExperimentPlan(Contract):
    design_contract: Literal['plan-design/v1','plan-design/v2'] | None = Field(default=None, exclude_if=lambda value: value is None)
    requirement_interpretations: tuple[RequirementInterpretation, ...] = Field(default=(), exclude_if=lambda value: not value)
    requirement_classifications: tuple[RequirementClassification, ...] = Field(default=(), exclude_if=lambda value:not value)
    proposal_version_id: str = Field(min_length=1)
    mandate_version: str = Field(min_length=1)
    rq_ids: tuple[str, ...] = Field(min_length=1)
    purpose: Literal["feasibility", "exploratory", "confirmatory"]
    objective: str = Field(min_length=3)
    hypothesis: str = Field(min_length=3)
    alternative_explanations: tuple[str, ...] = ()
    conditions: tuple[str, ...] = Field(min_length=1)
    falsification: str = Field(min_length=3)
    independent_unit: str = Field(min_length=1)
    sampling_plan: str = Field(min_length=3)
    sample_size_rationale: str = Field(min_length=3)
    units: tuple[str, ...] = Field(min_length=1)
    randomization: str = Field(min_length=3)
    seeds: tuple[int, ...] = ()
    protocol: tuple[ProtocolNode, ...] = Field(min_length=1)
    data: tuple[PlanResource, ...] = ()
    analysis: AnalysisDefinition
    resource_requirements: dict
    stop_conditions: tuple[str, ...] = Field(min_length=1)
    decision_rules: tuple[str, ...] = Field(min_length=1)
    exposed_result_ids: tuple[str, ...] = ()
    result_informed: bool = False
    limitations: tuple[str, ...] = ()
    validation_independence: str = ""
    dataset_split_id: str = Field(default="default", min_length=1)
    pilot_probe: PilotProbeSpec | None = Field(default=None, exclude_if=lambda value: value is None)
    execution_tiers: ExperimentTiersSpec | None = Field(default=None, exclude_if=lambda value: value is None)
    @model_validator(mode="after")
    def coherent(self):
        error_details: list[InitErrorDetails] = []
        for field_name, values in (
            ("rq_ids", self.rq_ids),
            ("units", self.units),
            ("conditions", self.conditions),
            ("seeds", self.seeds),
            ("protocol", tuple(n.node_id for n in self.protocol)),
            ("data", tuple(r.resource_id for r in self.data)),
        ):
            if len(set(values)) != len(values):
                err = field_error(
                    "plan_unique_identities",
                    [field_name],
                    list(values),
                    {"uniqueItems": True},
                    message=f"Repeated identities in {field_name} are not independent observations",
                )
                error_details.append(InitErrorDetails(type=err, loc=(), input=None))
        if self.analysis.independent_unit != self.independent_unit:
            err = reference_error(
                "plan_analysis_unit",
                ["analysis", "independent_unit"],
                self.analysis.independent_unit,
                [self.independent_unit],
                message="Plan and analysis must use the same independent unit",
            )
            error_details.append(InitErrorDetails(type=err, loc=(), input=None))
        seen = set()
        node_by_id = {node.node_id: node for node in self.protocol}
        for index, node in enumerate(self.protocol):
            if not set(node.dependencies) <= seen:
                err = reference_error(
                    "plan_protocol_dependencies",
                    ["protocol", index, "dependencies"],
                    list(node.dependencies),
                    sorted(seen),
                    message="Protocol dependencies must precede the consumer",
                )
                error_details.append(InitErrorDetails(type=err, loc=(), input=None))
            seen.add(node.node_id)
        if self.purpose == "confirmatory" and (
            self.result_informed or self.analysis.result_informed or self.analysis.exposed_result_ids
        ):
            error_details.append(
                InitErrorDetails(
                    type=PydanticCustomError(
                        "value_error",
                        "Result-informed designs cannot claim precommitted confirmation",
                        {},
                    ),
                    loc=("purpose",),
                    input=None,
                )
            )
        if self.purpose == "confirmatory" and self.exposed_result_ids and len(self.validation_independence.strip()) < 3:
            error_details.append(
                InitErrorDetails(
                    type=PydanticCustomError(
                        "value_error",
                        "Prior exploratory results require an explicit independent validation basis",
                        {},
                    ),
                    loc=("validation_independence",),
                    input=None,
                )
            )
        if self.pilot_probe is not None:
            if self.purpose != "confirmatory":
                error_details.append(
                    InitErrorDetails(
                        type=PydanticCustomError(
                            "value_error",
                            "Embedded pilot_probe must accompany a confirmatory ExperimentPlan, never substitute for it",
                            {},
                        ),
                        loc=("pilot_probe",),
                        input=None,
                    )
                )
            if self.pilot_probe.pilot_split_id.strip().lower() == self.dataset_split_id.strip().lower():
                error_details.append(
                    InitErrorDetails(
                        type=PydanticCustomError(
                            "value_error",
                            "pilot_probe.pilot_split_id must be strictly disjoint from confirmatory dataset_split_id",
                            {},
                        ),
                        loc=("pilot_probe", "pilot_split_id"),
                        input=None,
                    )
                )
            missing_pilot_nodes = [nid for nid in self.pilot_probe.probe_protocol_node_ids if nid not in node_by_id]
            if missing_pilot_nodes:
                err = reference_error(
                    "plan_pilot_protocol_nodes",
                    ["pilot_probe", "probe_protocol_node_ids"],
                    missing_pilot_nodes,
                    sorted(node_by_id),
                    message="Pilot probe protocol nodes must reference declared protocol[].node_id entries",
                )
                error_details.append(InitErrorDetails(type=err, loc=(), input=None))
            pilot_node_set = set(self.pilot_probe.probe_protocol_node_ids)
            if self.execution_tiers is not None:
                non_pilot_tier_nodes = set(self.execution_tiers.core_decisive_test.protocol_node_ids)
                if self.execution_tiers.extended_ablations is not None:
                    non_pilot_tier_nodes |= set(self.execution_tiers.extended_ablations.protocol_node_ids)
                for p_nid in pilot_node_set:
                    node = node_by_id.get(p_nid)
                    if node and (set(node.dependencies) & (non_pilot_tier_nodes - pilot_node_set)):
                        error_details.append(
                            InitErrorDetails(
                                type=PydanticCustomError(
                                    "value_error",
                                    f"Pilot probe node {p_nid!r} cannot depend on downstream confirmatory tier nodes",
                                    {},
                                ),
                                loc=("pilot_probe", "probe_protocol_node_ids"),
                                input=None,
                            )
                        )
        if self.execution_tiers is not None:
            core = self.execution_tiers.core_decisive_test
            missing_core_nodes = [nid for nid in core.protocol_node_ids if nid not in node_by_id]
            if missing_core_nodes:
                err = reference_error(
                    "plan_tier_protocol_nodes",
                    ["execution_tiers", "core_decisive_test", "protocol_node_ids"],
                    missing_core_nodes,
                    sorted(node_by_id),
                    message="Core decisive test protocol nodes must reference declared protocol[].node_id entries",
                )
                error_details.append(InitErrorDetails(type=err, loc=(), input=None))
            invalid_core_conds = [c for c in core.condition_ids if not _condition_matches(c, self.conditions)]
            if invalid_core_conds:
                err = reference_error(
                    "plan_tier_conditions",
                    ["execution_tiers", "core_decisive_test", "condition_ids"],
                    invalid_core_conds,
                    list(self.conditions),
                    message="Core decisive test conditions must match declared ExperimentPlan conditions",
                )
                error_details.append(InitErrorDetails(type=err, loc=(), input=None))
            if self.execution_tiers.extended_ablations is not None:
                ext = self.execution_tiers.extended_ablations
                missing_ext_nodes = [nid for nid in ext.protocol_node_ids if nid not in node_by_id]
                if missing_ext_nodes:
                    err = reference_error(
                        "plan_tier_protocol_nodes",
                        ["execution_tiers", "extended_ablations", "protocol_node_ids"],
                        missing_ext_nodes,
                        sorted(node_by_id),
                        message="Extended ablation protocol nodes must reference declared protocol[].node_id entries",
                    )
                    error_details.append(InitErrorDetails(type=err, loc=(), input=None))
                invalid_ext_conds = [c for c in ext.condition_ids if not _condition_matches(c, self.conditions)]
                if invalid_ext_conds:
                    err = reference_error(
                        "plan_tier_conditions",
                        ["execution_tiers", "extended_ablations", "condition_ids"],
                        invalid_ext_conds,
                        list(self.conditions),
                        message="Extended ablation conditions must match declared ExperimentPlan conditions",
                    )
                    error_details.append(InitErrorDetails(type=err, loc=(), input=None))
        if error_details:
            raise ValidationError.from_exception_data(self.__class__.__name__, error_details)
        return self


class ModelNodeBinding(Contract):
    profile_version: str = Field(min_length=1)
    max_calls: int = Field(ge=1, le=100000, strict=True)


class ExperimentNodeBindings(Contract):
    plan_version_id: str = Field(min_length=1)
    nodes: dict[str, ModelNodeBinding]


def resolve_model_bindings(plan_version_id, payload, config, schedule=None, *, require_preconditions=True):
    """Resolve explicit execution inputs without modifying or completing the design.

    Historical Plans may already contain exact bindings. New drafts can leave
    those fields unset and bind them in a later, separately authorized execution.
    Neither route infers a model, cap, sample size, or scientific decision.
    """
    from ..domain.live import ModelProfile
    if schedule is not None:
        from .schedule import resolve_schedule
        return resolve_schedule(plan_version_id, payload, config, schedule, require_preconditions=require_preconditions)
    config = config or {}
    supplied = config.get("experiment_node_bindings")
    try:
        binding = ExperimentNodeBindings.model_validate(supplied) if supplied is not None else None
    except ValidationError as error:
        raise FrameworkError("experiment_model_binding_invalid", "Explicit model bindings require exact versions and positive call caps") from error
    if binding and binding.plan_version_id != plan_version_id:
        raise FrameworkError("experiment_model_binding_stale", "Model bindings belong to another exact Plan version")
    model_nodes = {node["node_id"]: node for node in payload["protocol"] if node["kind"] == "model"}
    if binding and not set(binding.nodes) <= set(model_nodes):
        raise FrameworkError("experiment_model_binding_foreign_node", "Model bindings name an undeclared model node")
    profiles = config.get("experiment_model_profiles", {})
    resolved = {}
    scheduled_calls = len(payload["units"]) * len(payload["conditions"]) * max(1, len(payload.get("seeds", [])))
    for identity, node in model_nodes.items():
        selected = binding.nodes.get(identity) if binding else None
        legacy_version, legacy_cap = node.get("profile_version"), node.get("max_calls", 0)
        if selected is not None and ((legacy_version and selected.profile_version != legacy_version)
                                     or (legacy_cap and selected.max_calls != legacy_cap)):
            raise FrameworkError("experiment_model_binding_conflict", "An execution binding cannot replace a declared Plan binding")
        if selected is None:
            if not legacy_version or not legacy_cap:
                raise FrameworkError("experiment_model_binding_missing", "Bind every model node to an exact profile and positive call cap before execution")
            try:
                selected = ModelNodeBinding(profile_version=legacy_version, max_calls=legacy_cap)
            except ValidationError as error:
                raise FrameworkError("experiment_model_binding_invalid", "A declared model binding is invalid") from error
        if not node.get("user", "").strip():
            raise FrameworkError("experiment_model_prompt_missing", "Execution requires the reviewed model prompt")
        if selected.max_calls < scheduled_calls:
            raise FrameworkError("experiment_model_call_bound_insufficient", "The explicit node cap does not cover the declared unit/condition/repetition schedule")
        if selected.profile_version not in profiles:
            raise FrameworkError("experiment_model_profile_missing", "Every model node needs its exact frozen experiment profile")
        try:
            ModelProfile.model_validate(profiles[selected.profile_version])
        except (ValidationError, TypeError) as error:
            raise FrameworkError("experiment_model_profile_invalid", "The selected experiment profile is not a valid frozen profile") from error
        resolved[identity] = selected.model_dump(mode="json")
    if resolved:
        if any(not set(node.get("dependencies", [])) <= set(model_nodes) for node in model_nodes.values()):
            raise FrameworkError("unsupported_model_dependency", "The execution bridge requires explicit model-to-model dependencies")
        # Reuse the actual execution consumer before a commitment is created,
        # including its repetition, ordering and per-node schedule constraints.
        from .bridge import BridgeProtocol
        try:
            BridgeProtocol.model_validate({"commitment_id": "preview:" + plan_version_id,
                "nodes": [{"node_id": identity, "system": node.get("system", ""), "user": node["user"],
                           "dependencies": node.get("dependencies", []),
                           "profile": profiles[resolved[identity]["profile_version"]],
                           "max_calls": resolved[identity]["max_calls"]} for identity, node in model_nodes.items()],
                "repetitions": max(1, len(payload.get("seeds", []))), "unit_ids": payload["units"],
                "conditions": payload["conditions"]})
        except ValidationError as error:
            raise FrameworkError("experiment_model_schedule_invalid", "The resolved bindings do not satisfy the frozen execution schedule") from error
    return {"plan_version_id": plan_version_id, "nodes": resolved}


class KnownAnswerCase(Contract):
    input: dict
    expected: dict


class ImplementationBundle(Contract):
    plan_version_id: str
    files: dict[str, str] = Field(min_length=1)
    entrypoint: str
    analysis_entrypoint: str
    input_schema: dict
    output_schema: dict
    environment: dict
    protocol_mapping: dict[str, str]
    smoke_input: dict
    smoke_expected: dict
    known_answer_cases: tuple[KnownAnswerCase, ...] = Field(min_length=1)
    changes: tuple[str, ...] = ()
    analysis_definition: AnalysisDefinition | None = None
    execution_schedule: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    resource_inputs: tuple[PlanResource, ...] = Field(default=(), exclude_if=lambda value: not value)
    node_schemas: dict[str, dict] = Field(default_factory=dict, exclude_if=lambda value: not value)


class ReferenceImplementation(Contract):
    files: dict[str, str] = Field(min_length=1)
    entrypoint: str
    shared_assumptions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()


class ResultClaim(Contract):
    claim_id: str = Field(min_length=1)
    rq_ids: tuple[str, ...] = Field(min_length=1)
    text: str = Field(min_length=3)
    relation: Literal["supports", "contradicts", "bounds", "inconclusive", "not_assessable"]
    result_ids: tuple[str, ...] = Field(min_length=1)
    limitations: tuple[str, ...] = ()


OutcomeDisposition = Literal[
    "positive_supported",
    "negative_refuted",
    "null_no_effect",
    "inconclusive_underpowered",
    "execution_failed",
]


class ResultAssessment(Contract):
    plan_version_id: str
    rq_ids: tuple[str, ...] = Field(min_length=1)
    result_ids: tuple[str, ...] = Field(min_length=1)
    analysis_ids: tuple[str, ...] = ()
    claims: tuple[ResultClaim, ...] = Field(min_length=1)
    deviations: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    outcome_disposition: OutcomeDisposition = "positive_supported"
    recommended_action: Literal["revise_plan", "revise_method", "revise_proposal", "seek_evidence",
                               "switch_candidate", "conclude", "synthesize_study"]


class StudySynthesis(Contract):
    proposal_version_id: str
    rq_ids: tuple[str, ...] = Field(min_length=1)
    assessment_version_ids: tuple[str, ...] = Field(min_length=1)
    experiment_ids: tuple[str, ...] = Field(min_length=1)
    claims: tuple[ResultClaim, ...] = Field(min_length=1)
    disclosures: tuple[dict, ...]
    figures: tuple[dict, ...] = ()
    limitations: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    outcome_disposition: OutcomeDisposition = "positive_supported"
    reproducibility: str = Field(min_length=3)


PAYLOAD_TYPES = {"experiment_plan": ExperimentPlan, "result_assessment": ResultAssessment,
                 "study_synthesis": StudySynthesis}
