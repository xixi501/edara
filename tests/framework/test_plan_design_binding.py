"""Prospective model designs are reviewable; execution needs separate exact bindings."""
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.validation import validation_diagnostics
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.models import ExperimentPlan, resolve_model_bindings
from edara.framework.experiments import store
from edara.framework.research.fake import FakeStageClient
from tests.framework.experiment_fixture import setup, make_version, implementation
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, approve


def _plan_author_output(packet, payload):
    if packet.get("author_contract_version") not in {"experiment-plan-design/v3", "experiment-plan-design/v4"}:
        return payload
    value = deepcopy(payload)
    value["resource_requirements"] = {"model_api": [], "compute": [], "access": []}
    value.pop("design_contract", None)
    if packet.get("base_version_id"):
        from edara.framework.policy.plan_revision import LOCKED_FIELDS
        return {
            "base_version_id": packet["base_version_id"],
            "replacements": {k: v for k, v in value.items() if k not in LOCKED_FIELDS and v != packet["target"].get(k)},
            "reason": "Resolve the exact independently reviewed design findings.",
        }
    return value


class PlanAuthor(FakeStageClient):
    def response(self, packet):
        proposal = next(p for p in packet["upstream"] if p["kind"] == "proposal")
        payload = {
            "proposal_version_id": proposal["version_id"],
            "mandate_version": packet["mandate_version"],
            "rq_ids": packet["experimental_materials"]["target_rq_ids"],
            "purpose": "feasibility",
            "objective": "Measure the delegated prospective contrast using declared observation units.",
            "hypothesis": "The declared comparison changes the observed outcome.",
            "alternative_explanations": ["An allocation imbalance explains the contrast."],
            "conditions": ["baseline", "candidate"],
            "falsification": "No difference across the declared paired units.",
            "independent_unit": "case",
            "sampling_plan": "Use every predeclared case exactly once per condition.",
            "sample_size_rationale": "Two controlled cases test feasibility without a population claim.",
            "units": ["case-a", "case-b"],
            "randomization": "A fixed disclosed seed assigns order.",
            "seeds": [41],
            "protocol": [{"node_id": "contrast", "kind": "compute", "purpose": "Compute the declared contrast."}],
            "data": [],
            "analysis": {
                "estimand": "The mean paired contrast over the declared cases.",
                "metrics": ["mean_contrast"],
                "independent_unit": "case",
                "aggregation": "Mean paired difference.",
                "missing_rule": "error",
                "exclusion_rules": [],
                "uncertainty_method": "Report both case outcomes.",
                "interpretation_rules": ["Feasibility supports no population-level conclusion."],
            },
            "resource_requirements": {"backend": "fixture", "timeout_seconds": 5},
            "stop_conditions": ["Stop at the declared time bound or malformed output."],
            "decision_rules": ["A failed known-answer check requires technical investigation."],
            "limitations": ["This is a bounded engineering fixture, not scientific validation."],
        }
        return _plan_author_output(packet, payload)


def draft():
    value = PlanAuthor.response(None, {"upstream": [{"kind": "proposal", "version_id": "proposal"}],
        "mandate_version": "mandate", "experimental_materials": {"target_rq_ids": ["rq-1"]}})
    value["protocol"] = [{"node_id": "elicitation", "kind": "model", "purpose": "Measure each declared contrast.",
        "system": "Use only the supplied unit evidence.", "user": "Estimate the target for {unit_id} in {condition}."}]
    return value


def config(plan="plan", cap=4):
    return {"mode": "fake", "experiment_model_profiles": {"subject-v1": _profile().model_dump(mode="json")},
            "experiment_node_bindings": {"plan_version_id": plan,
                "nodes": {"elicitation": {"profile_version": "subject-v1", "max_calls": cap}}}}


def test_unbound_model_design_is_valid_without_fabricating_execution_fields():
    value = draft(); original = deepcopy(value)
    assert list(Draft202012Validator(ExperimentPlan.model_json_schema()).iter_errors(value)) == []
    parsed = ExperimentPlan.model_validate(value)
    assert parsed.protocol[0].profile_version is None and parsed.protocol[0].max_calls == 0
    assert value == original
    with pytest.raises(FrameworkError) as error:
        resolve_model_bindings("plan", parsed.model_dump(mode="json"), {})
    assert error.value.code == "experiment_model_binding_missing"


@pytest.mark.parametrize("prompt", [None, "", "  \n\t"])
def test_model_prompt_rule_matches_wire_schema_and_typed_local_diagnostics(prompt):
    value = draft()
    if prompt is None:
        value["protocol"][0].pop("user")
    else:
        value["protocol"][0]["user"] = prompt
    schema = ExperimentPlan.model_json_schema()
    assert "oneOf" not in schema["$defs"]["ProtocolNode"]
    with pytest.raises(ValidationError) as error:
        ExperimentPlan.model_validate(value)
    diagnostic = validation_diagnostics(error.value)
    assert diagnostic["correctable"]
    assert diagnostic["failures"][0]["field_path"] == ["protocol", 0, "user"]
    assert diagnostic["failures"][0]["expected"] == {"type": "string", "minLength": 1, "pattern": r"\S"}


@pytest.mark.parametrize("relation", ["analysis_unit", "dependency"])
def test_plan_internal_reference_errors_remain_precise_and_correctable(relation):
    value = draft()
    if relation == "analysis_unit":
        value["analysis"]["independent_unit"] = "different-unit"
        expected = ["analysis", "independent_unit"]
    else:
        value["protocol"][0]["dependencies"] = ["future-node"]
        expected = ["protocol", 0, "dependencies"]
    with pytest.raises(ValidationError) as error:
        ExperimentPlan.model_validate(value)
    diagnostic = validation_diagnostics(error.value)
    assert diagnostic["correctable"] and diagnostic["failures"][0]["field_path"] == expected
    value = draft(); value.update(purpose="confirmatory", result_informed=True)
    with pytest.raises(ValidationError) as error:
        ExperimentPlan.model_validate(value)
    assert not validation_diagnostics(error.value)["correctable"]


def test_explicit_execution_binding_does_not_modify_plan_and_legacy_fields_still_bind():
    value = ExperimentPlan.model_validate(draft()).model_dump(mode="json")
    original = deepcopy(value)
    resolved = resolve_model_bindings("plan", value, config())
    assert resolved == config()["experiment_node_bindings"] and value == original
    value["protocol"][0].update(profile_version="subject-v1", max_calls=4)
    legacy = config(); legacy.pop("experiment_node_bindings")
    assert resolve_model_bindings("plan", value, legacy) == resolved
    with pytest.raises(FrameworkError) as error:
        resolve_model_bindings("plan", value, config(cap=5))
    assert error.value.code == "experiment_model_binding_conflict"


@pytest.mark.parametrize("change,code", [
    ("stale", "experiment_model_binding_stale"),
    ("foreign_node", "experiment_model_binding_foreign_node"),
    ("zero_cap", "experiment_model_binding_invalid"),
    ("short_cap", "experiment_model_call_bound_insufficient"),
    ("missing_node", "experiment_model_binding_missing"),
    ("foreign_profile", "experiment_model_profile_missing"),
])
def test_execution_binding_rejects_incomplete_foreign_or_insufficient_values(change, code):
    value = ExperimentPlan.model_validate(draft()).model_dump(mode="json")
    cfg = config(); nodes = cfg["experiment_node_bindings"]["nodes"]
    if change == "stale": cfg["experiment_node_bindings"]["plan_version_id"] = "another-plan"
    if change == "foreign_node": nodes["undeclared"] = nodes["elicitation"]
    if change == "zero_cap": nodes["elicitation"]["max_calls"] = 0
    if change == "short_cap": nodes["elicitation"]["max_calls"] = 3
    if change == "missing_node": nodes.clear()
    if change == "foreign_profile": nodes["elicitation"]["profile_version"] = "missing"
    with pytest.raises(FrameworkError) as error:
        resolve_model_bindings("plan", value, cfg)
    assert error.value.code == code


def model_plan(research):
    db, service, contract = research
    experiments, _, proposal, mandate = setup(research)
    value = draft()
    value.update(proposal_version_id=proposal["version_id"], mandate_version=mandate["mandate_version"])
    plan = make_version(service, contract, "experiment_plan", value, [proposal["version_id"]], artifact="model-design")
    approve(db, service, plan)
    # Existing immutable fact store supplies a fixed reviewed implementation;
    # these tests perform no implementation/model/backend operation.
    bundle = store.put(db.conn, "implementations", plan["version_id"], plan["job_id"], {
        "implementation": implementation(plan["version_id"]), "reference": {}, "implementation_hash": "fixture"})
    store.put(db.conn, "validations", plan["version_id"], plan["job_id"], {"implementation_id": bundle["id"], "status": "ready"})
    db.conn.commit()
    return db, experiments, plan, bundle


def test_separate_bindings_are_in_execution_preview_fingerprint_and_read_is_pure(research):
    db, experiments, plan, bundle = model_plan(research)
    request = {"plan_version_id": plan["version_id"], "implementation_id": bundle["id"]}
    before = db.conn.total_changes
    first = experiments.preview(request, execution_config=config(plan["version_id"]))
    second = experiments.preview(request, execution_config=config(plan["version_id"], cap=5))
    assert first["can_execute"] and second["can_execute"]
    assert first["model_node_bindings"] == config(plan["version_id"])["experiment_node_bindings"]
    assert first["binding_fingerprint"] != second["binding_fingerprint"]
    assert db.conn.total_changes == before


@pytest.mark.parametrize("case,code", [("unbound", "experiment_model_binding_missing"), ("foreign", "experiment_model_profile_missing"), ("zero_budget", "budget_exceeded")])
def test_execution_never_starts_backend_or_creates_commitment_without_binding_and_budget(research, case, code):
    db, experiments, plan, bundle = model_plan(research)
    cfg = config(plan["version_id"])
    if case == "unbound": cfg.pop("experiment_node_bindings")
    if case == "foreign": cfg["experiment_model_profiles"] = {}
    class ForbiddenBackend:
        def run(self, *args, **kwargs):
            raise AssertionError("An unready experiment must not start any backend")
    with execution_scope(db, kind="experiment", config=cfg, budget_microusd=0 if case == "zero_budget" else 100000) as execution:
        request = {"job_id": execution["execution_id"], "plan_version_id": plan["version_id"],
            "implementation_id": bundle["id"], "idempotency_key": "blocked-" + case}
        before = db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"]
        ready = experiments.preview(request)
        assert not ready["can_execute"] and code in ready["blocking_reasons"]
        with pytest.raises(FrameworkError) as error:
            experiments.execute(request, ForbiddenBackend())
        assert error.value.code == "experiment_not_ready"
        assert not store.values(db.conn, "commitments")
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == before


def test_direct_execution_guard_precedes_environment_and_backend_work(research):
    db, experiments, plan, bundle = model_plan(research)
    cfg = {"mode": "fake", "experiment": {"dependency_environment_id": "must-not-be-materialized"}}
    with execution_scope(db, kind="experiment", config=cfg, budget_microusd=100000) as execution:
        with pytest.raises(FrameworkError) as error:
            experiments._run({"job_id": execution["execution_id"]}, bundle, task_kind="experiment", input_data={})
        assert error.value.code == "experiment_model_binding_missing"
