"""Finite, explicit model slots over the existing Bridge and R2 effect receipts."""
from __future__ import annotations

from collections import Counter
from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..domain.live import ModelProfile
from ..execution.store import digest


class ModelSlot(Contract):
    slot_id: str = Field(min_length=1, max_length=120)
    node_id: str = Field(min_length=1, max_length=120)
    profile_version: str = Field(min_length=1)
    participant_id: str = Field(default="", exclude_if=lambda value: not value)
    unit_id: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    round: int = Field(default=0, ge=0, strict=True)
    repetition: int = Field(default=0, ge=0, strict=True)
    dependencies: tuple[str, ...] = ()


class ComputePrecondition(Contract):
    node_id: str = Field(min_length=1)
    effect_id: str = Field(min_length=1)
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ExecutionSchedule(Contract):
    schema_version: str = "experiment-schedule/v1"
    plan_version_id: str = Field(min_length=1)
    slots: tuple[ModelSlot, ...] = Field(min_length=1, max_length=100000)
    max_calls_by_profile: dict[str, int]
    preconditions: tuple[ComputePrecondition, ...] = ()

    @model_validator(mode="after")
    def finite(self):
        if self.schema_version != "experiment-schedule/v1":
            raise ValueError("Unsupported schedule contract")
        seen, semantic = set(), set()
        for slot in self.slots:
            key = (slot.node_id, slot.profile_version, slot.participant_id, slot.unit_id, slot.condition, slot.round, slot.repetition)
            if slot.slot_id in seen or key in semantic or not set(slot.dependencies) <= seen:
                raise ValueError("Slots must have distinct identities and explicit acyclic dependencies")
            seen.add(slot.slot_id)
            semantic.add(key)
        counts = Counter(slot.profile_version for slot in self.slots)
        if set(self.max_calls_by_profile) != set(counts) or any(type(v) is not int or v < counts[k]
                for k, v in self.max_calls_by_profile.items()):
            raise ValueError("Every profile must have a positive cap covering its exact slots")
        if len({p.node_id for p in self.preconditions}) != len(self.preconditions):
            raise ValueError("Each compute precondition has exactly one original receipt")
        return self


def resolve_schedule(plan_version_id, payload, config, schedule, *, require_preconditions=True):
    value = ExecutionSchedule.model_validate(schedule)
    if value.plan_version_id != plan_version_id:
        raise FrameworkError("experiment_model_binding_stale", "Schedule binds another exact Plan")
    nodes = {n["node_id"]: n for n in payload["protocol"]}
    profiles = (config or {}).get("experiment_model_profiles", {})
    model_nodes = {k for k, n in nodes.items() if n["kind"] == "model"}
    if {slot.node_id for slot in value.slots} != model_nodes:
        raise FrameworkError("experiment_model_schedule_incomplete", "Schedule must cover the exact declared model nodes")
    for slot in value.slots:
        if slot.condition not in payload["conditions"]:
            raise FrameworkError("experiment_model_schedule_invalid", "Slot condition is outside the reviewed Plan")
        if slot.profile_version not in profiles:
            raise FrameworkError("experiment_model_profile_missing", "Slot needs an explicitly authorized immutable profile")
        ModelProfile.model_validate(profiles[slot.profile_version])
        node = nodes[slot.node_id]
        if not node.get("user", "").strip():
            raise FrameworkError("experiment_model_prompt_missing", "A scheduled model node needs its reviewed prompt")
        if node.get("profile_version") and node["profile_version"] != slot.profile_version:
            raise FrameworkError("experiment_model_binding_conflict", "Schedule cannot replace a Plan's explicit model")
    required = set()
    def ancestors(identity):
        for parent in nodes[identity].get("dependencies", []):
            if nodes[parent]["kind"] == "compute":
                required.add(parent)
            ancestors(parent)
    for identity in model_nodes:
        ancestors(identity)
    supplied = {p.node_id for p in value.preconditions}
    if not supplied <= required or require_preconditions and supplied != required:
        raise FrameworkError("experiment_precondition_missing", "Bind every compute ancestor to its actual preflight receipt")
    slots = {slot.slot_id: slot for slot in value.slots}
    for slot in value.slots:
        required_models = {x for x in nodes[slot.node_id].get("dependencies", []) if x in model_nodes}
        actual_models = {slots[x].node_id for x in slot.dependencies}
        if not required_models <= actual_models:
            raise FrameworkError("experiment_model_schedule_invalid", "Slot omits a declared model dependency")
    return {"plan_version_id": plan_version_id, "nodes": {
        identity: {"slots": [s.slot_id for s in value.slots if s.node_id == identity],
                   "max_calls": sum(s.node_id == identity for s in value.slots)} for identity in model_nodes},
        "schedule": value.model_dump(mode="json"), "calls_by_profile": dict(Counter(s.profile_version for s in value.slots)),
        "schedule_sha256": digest(value.model_dump(mode="json")), "compute_preconditions_verified": False,
        "required_compute_nodes": sorted(required),
        "prompts": {identity: {"system": nodes[identity].get("system", ""), "user": nodes[identity]["user"]} for identity in model_nodes}}


def verify_preconditions(conn, resolved, *, job_id, implementation_id):
    """Proof is original effect/raw/processing plus exact input, never passed=true."""
    from .effects import EffectService
    effects = EffectService(conn)
    if {x['node_id'] for x in resolved['schedule']['preconditions']} != set(resolved['required_compute_nodes']):
        raise FrameworkError("experiment_precondition_missing", "Every compute ancestor needs its verified original receipt")
    proofs = []
    for precondition in resolved["schedule"]["preconditions"]:
        effect = effects.get(precondition["effect_id"])
        if not effect:
            raise FrameworkError("experiment_precondition_missing", precondition["effect_id"])
        program = effect["request"].get("program", {})
        if (program.get("task_kind") != "preflight" or program.get("node_id") != precondition["node_id"]
                or program.get("plan_version_id") != resolved["plan_version_id"]
                or program.get("implementation_id") != implementation_id
                or digest(program.get("input_data")) != precondition["input_sha256"]):
            raise FrameworkError("experiment_precondition_stale", "Compute receipt has different Plan, implementation or input")
        receipt = effects.receipt(precondition["effect_id"], job_id=effect["job_id"], request=effect["request"])
        if receipt["result"].get("status") != "succeeded" or not isinstance(receipt["result"].get("output"), dict):
            raise FrameworkError("experiment_precondition_failed", "Compute prerequisite lacks a successful original result")
        proofs.append({"node_id": precondition["node_id"], "effect_id": precondition["effect_id"],
                       "input_sha256": precondition["input_sha256"], "result_sha256": digest(receipt["result"]),
                       "raw_id": receipt["raw_id"]})
    return proofs


def bridge_protocol(resolved, profiles, commitment_id, *, subject_inputs=None, condition_inputs=None):
    schedule = resolved["schedule"]
    slots = []
    for slot in schedule["slots"]:
        slots.append({**slot, **resolved["prompts"][slot["node_id"]], "profile": profiles[slot["profile_version"]]})
    return {"commitment_id": commitment_id, "nodes": [], "slots": slots,
            "unit_inputs": subject_inputs or {}, "condition_inputs": condition_inputs or {}}


def quote_schedule(resolved, profiles):
    """Complete conservative profile envelope; actual sends quote frozen wire again."""
    from ..providers.capacity import quote_for
    totals = []
    for identity, count in resolved["calls_by_profile"].items():
        profile = ModelProfile.model_validate(profiles[identity])
        if not profile.context_window or not profile.max_output_tokens or not profile.pricing.verified or not profile.capability_verified:
            raise FrameworkError("model_not_ready", "Schedule quote needs verified capacities and prices")
        output = profile.max_output_tokens if profile.capacity_policy else min(
            profile.max_output_tokens, int(profile.parameters.get("max_tokens", 4096)))
        quote = quote_for(profile, profile.context_window, output)
        totals.append({"profile_version": identity, "calls": count, "per_call_microusd": quote.cost_bound_microusd,
                       "total_microusd": count * quote.cost_bound_microusd})
    return {"status": "conservative_envelope", "profiles": totals,
            "cost_bound_microusd": sum(x["total_microusd"] for x in totals),
            "schedule_sha256": resolved["schedule_sha256"], "actual_spend": False}
