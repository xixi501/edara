"""R5 Policy tests run the actual SQLite, Dispatcher and independent R1 reviews."""
from __future__ import annotations

import copy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.science_models import DESIGN_ACTIONS, EXPERIMENT_ACTIONS, EXPERIMENT_KINDS
from edara.framework.policy.models import PolicyDecision
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from tests.framework.test_policy_research_loop import (
    ObservingPolicy as OfferPolicy, PacketAuthor, choose_design_action, decision_for,
    run_policy as run_offer_policy, seed_design_problems,
)
from tests.framework.test_research_versions import research, idea_request


class ObservingPolicy:
    """Explicit historical fake R5 protocol; not evidence for offers-v2."""
    __init__ = OfferPolicy.__init__
    audit = OfferPolicy.audit

    def decide(self, observation, *, repair_error=None, job_id=None):
        self.observations.append(copy.deepcopy(observation))
        return PolicyDecision.model_validate(self.choose(observation))


def run_policy(db, policy, **kwargs):
    return run_offer_policy(db, policy, policy_config={"policy_protocol": "research/v1"}, **kwargs)


def qualified_proposal(db, research_service, contract):
    idea = research_service.create_version(idea_request(contract))
    science = seed_design_problems(db, research_service, contract, idea)
    author = PacketAuthor(db)
    result, _ = run_policy(db, ObservingPolicy(choose_design_action), steps=9,
        p2_clients={"method": author}, p3_editor=author, reviewers=fake_reviewers(db))
    assert result["status"] == "design_ready", result
    proposal = next(v for v in research_service.snapshot()["artifacts"] if v["kind"] == "proposal")
    assert proposal["eligibility"]["qualification"] == "eligible"
    return science, proposal


def authorize(db, science, key="authorize-experiments"):
    with execution_scope(db, kind="research_response", source="human", actor="fixture-user",
                         config={"mode": "local"}, budget_microusd=0) as execution:
        return science.authorize_experiments(expected_mandate_version=science.mandate()["version_id"],
            idempotency_key=key, reason="Authorize a controlled offline experimental continuation.",
            job_id=execution["execution_id"])


def plan_author_output(packet, payload):
    """Fixtures follow the actual new author contract; old frozen calls keep full drafts."""
    from copy import deepcopy
    if packet.get('author_contract_version') not in {'experiment-plan-design/v3','experiment-plan-design/v4'}: return payload
    value = deepcopy(payload)
    value['resource_requirements'] = {'model_api': [], 'compute': [], 'access': []}
    value.pop('design_contract', None)
    if packet.get('base_version_id'):
        from edara.framework.policy.plan_revision import LOCKED_FIELDS
        return {'base_version_id':packet['base_version_id'],
                'replacements':{k:v for k,v in value.items() if k not in LOCKED_FIELDS and v != packet['target'].get(k)},
                'reason':'Resolve the exact independently reviewed design findings.'}
    return value


class PlanAuthor(FakeStageClient):
    def response(self, packet):
        proposal = next(p for p in packet["upstream"] if p["kind"] == "proposal")
        payload = {"proposal_version_id": proposal["version_id"], "mandate_version": packet["mandate_version"],
            "rq_ids": packet["experimental_materials"]["target_rq_ids"], "purpose": "feasibility",
            "objective": "Measure the delegated prospective contrast using declared observation units.",
            "hypothesis": "The declared comparison changes the observed outcome.",
            "alternative_explanations": ["An allocation imbalance explains the contrast."],
            "conditions": ["baseline", "candidate"], "falsification": "No difference across the declared paired units.",
            "independent_unit": "case", "sampling_plan": "Use every predeclared case exactly once per condition.",
            "sample_size_rationale": "Two controlled cases test feasibility without a population claim.",
            "units": ["case-a", "case-b"], "randomization": "A fixed disclosed seed assigns order.", "seeds": [41],
            "protocol": [{"node_id": "contrast", "kind": "compute", "purpose": "Compute the declared contrast."}],
            "data": [], "analysis": {"estimand": "The mean paired contrast over the declared cases.",
                "metrics": ["mean_contrast"], "independent_unit": "case", "aggregation": "Mean paired difference.",
                "missing_rule": "error", "exclusion_rules": [], "uncertainty_method": "Report both case outcomes.",
                "interpretation_rules": ["Feasibility supports no population-level conclusion."]},
            "resource_requirements": {"backend": "fixture", "timeout_seconds": 5},
            "stop_conditions": ["Stop at the declared time bound or malformed output."],
            "decision_rules": ["A failed known-answer check requires technical investigation."],
            "limitations": ["This is a bounded engineering fixture, not scientific validation."]}
        return plan_author_output(packet, payload)


def next_plan_action(observation):
    artifacts = observation["research"]["artifacts"]
    proposal = next(v for v in artifacts if v["kind"] == "proposal")
    plan = next((v for v in artifacts if v["kind"] == "experiment_plan"), None)
    if plan is None:
        family = next(f["family_id"] for f in observation["families"] if proposal["version_id"] in f["version_ids"])
        question = next(p for p in observation["problems"] if p["family_id"] == "topic" and p.get("rq_id") == "rq-1")
        return decision_for(observation, "author_artifact", artifact_kind="experiment_plan", family_id=family,
            parent_versions=[proposal["version_id"]], evidence_refs=[e["evidence_id"] for e in proposal["evidence"]],
            problem_ids=[question["problem_id"]], proposed_change="Specify the exact qualified prospective design for a bounded feasibility experiment.",
            parameters={"target_rq_ids": ["rq-1"]})
    if plan["eligibility"]["qualification"] != "eligible":
        return decision_for(observation, "review_version", target=plan)
    return decision_for(observation, "request_user_input", target=plan, parameters={"status": "needs_resources",
        "question": "Provide the explicitly frozen execution environment for this qualified Plan."})


def test_default_proposal_mandate_cannot_purchase_plan_or_execution(research):
    db, scientific, contract = research
    science, _ = qualified_proposal(db, scientific, contract)
    assert science.mandate()["target_stage"] == "proposal"
    assert science.mandate()["allowed_actions"] == list(DESIGN_ACTIONS)
    before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    policy = ObservingPolicy(next_plan_action)
    result, dispatcher = run_policy(db, policy, experiment_clients={"experiment_plan": PlanAuthor(db)})
    assert result["status"] == "output_blocked"
    assert dispatcher.dispatched == []
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before
    assert not set(EXPERIMENT_ACTIONS) & {a["action"] for a in policy.observations[0]["legal_actions"]}


def test_only_human_local_command_extends_mandate_without_budget_grant(research):
    db, scientific, contract = research
    science, _ = qualified_proposal(db, scientific, contract)
    runtime = RuntimeService(db.conn)
    before = runtime.budget()
    with execution_scope(db, kind="policy", source="system", config={"mode": "fake"}, budget_microusd=1000) as execution:
        with pytest.raises(FrameworkError) as denied:
            science.authorize_experiments(expected_mandate_version=science.mandate()["version_id"],
                idempotency_key="self-authorize", reason="Policy attempts to extend its own scope.", job_id=execution["execution_id"])
        assert denied.value.code == "human_authorization_required"
    receipt = authorize(db, science)
    assert receipt["budget_granted"] is False
    assert runtime.budget() == before
    assert set(EXPERIMENT_KINDS) <= set(science.mandate()["allowed_artifact_kinds"])
    assert set(EXPERIMENT_ACTIONS) <= set(science.mandate()["allowed_actions"])
    assert science.mandate()["target_stage"] == "writing_ready"
    assert science.mandate()["scientific_caps"] == {}


def test_explicit_r5_policy_authors_and_reviews_plan_in_original_family(research):
    db, scientific, contract = research
    science, proposal = qualified_proposal(db, scientific, contract)
    family = science.family_for(proposal["version_id"])
    authorize(db, science)
    policy = ObservingPolicy(next_plan_action)
    first, _ = run_policy(db, policy, steps=3, reviewers=fake_reviewers(db))
    assert first["status"] == "needs_resources"
    admissions = [json.loads(r["data_json"])["decision"] for r in db.fetchall("SELECT data_json FROM policy_science_admissions")]
    assert not any(a.get("artifact_kind") == "experiment_plan" for a in admissions)
    budget = RuntimeService(db.conn).budget()
    result, dispatcher = run_policy(db, policy, steps=3, experiment_clients={"experiment_plan": PlanAuthor(db)},
                                    reviewers=fake_reviewers(db))
    assert result["status"] == "needs_resources", result
    assert [d["action"] for d in dispatcher.dispatched] == ["author_artifact", "review_version", "request_user_input"]
    plan = next(v for v in scientific.snapshot()["artifacts"] if v["kind"] == "experiment_plan")
    assert plan["eligibility"]["qualification"] == "eligible"
    assert science.family_for(plan["version_id"]) == family
    assert plan["dependencies"][0]["version_id"] == proposal["version_id"]
    assert plan["payload"]["mandate_version"] == science.mandate()["version_id"]
    assert RuntimeService(db.conn).budget() == budget
    assert not [d for d in dispatcher.dispatched if d["action"] == "execute_experiment"]
    assert all(o["conclusions"][-1]["empirically_validated"] is False for o in policy.observations)


class ExperimentalInterpretation(FakeStageClient):
    def response(self, packet):
        results = packet["experimental_materials"]["results"]
        assessments = [p for p in packet["upstream"] if p["kind"] == "result_assessment"]
        if not assessments:
            result = results[0]["result"]
            assert result["execution_status"] == "succeeded"
            analyses = result["analyses"]
            assert analyses and all(a["verification"]["status"] == "verified" for a in analyses)
            return {"plan_version_id": result["plan_version_id"], "rq_ids": results[0]["plan"]["payload"]["rq_ids"],
                "result_ids": [result["id"]], "analysis_ids": [a["id"] for a in analyses],
                "claims": [{"claim_id": "bounded-observation", "rq_ids": results[0]["plan"]["payload"]["rq_ids"],
                    "text": "The declared cases bound the observed mean; they establish no population effect.",
                    "relation": "bounds", "result_ids": [result["id"]], "limitations": ["Controlled descriptive fixture only."]}],
                "limitations": ["No population inference."], "recommended_action": "synthesize_study"}
        proposal = next(p for p in packet["upstream"] if p["kind"] == "proposal")
        inventory = packet["experimental_materials"]["experiment_inventory"]
        return {"proposal_version_id": proposal["version_id"], "rq_ids": assessments[0]["payload"]["rq_ids"],
            "assessment_version_ids": [a["version_id"] for a in assessments],
            "experiment_ids": [record["id"] for record in inventory],
            "claims": [claim for a in assessments for claim in a["payload"]["claims"]],
            "disclosures": [{"experiment_id": record["id"], "result_ids": record["result_ids"],
                "execution_statuses": record["execution_statuses"], "disposition": "Disclose all stored experimental outcomes."}
                for record in inventory],
            "limitations": ["Controlled descriptive fixture only."],
            "reproducibility": "The frozen Plan, implementation, raw output and independent analysis remain linked."}


def choose_experiment_action(observation):
    artifacts = observation["research"]["artifacts"]
    plan = next(v for v in artifacts if v["kind"] == "experiment_plan")
    proposal = next(v for v in artifacts if v["kind"] == "proposal")
    facts = observation["experiments"]
    family = next(f["family_id"] for f in observation["families"] if plan["version_id"] in f["version_ids"])
    problem = next(p for p in observation["problems"] if p["family_id"] == "topic" and p.get("rq_id") == "rq-1")
    if not facts["implementations"]:
        return decision_for(observation, "implement_experiment", target=plan)
    implementation = facts["implementations"][-1]
    if not facts["validations"]:
        return decision_for(observation, "verify_implementation", target=plan, parameters={"implementation_id": implementation["id"]})
    assert facts["validations"][-1]["status"] == "ready"
    if not facts["results"]:
        return decision_for(observation, "execute_experiment", target=plan,
            parameters={"implementation_id": implementation["id"]}, problem_ids=[problem["problem_id"]],
            proposed_change="Collect the predeclared measurements from the independently checked implementation.")
    result = facts["results"][-1]
    if not facts["analyses"]:
        return decision_for(observation, "analyze_result", target=plan, parameters={"result_id": result["id"]})
    assessment = next((v for v in artifacts if v["kind"] == "result_assessment"), None)
    if assessment is None:
        return decision_for(observation, "author_artifact", artifact_kind="result_assessment", family_id=family,
            parent_versions=[plan["version_id"]], problem_ids=[problem["problem_id"]],
            proposed_change="Interpret only the stored raw outcomes and independent calculations with their limits.",
            parameters={"result_ids": [result["id"]], "analysis_ids": [a["id"] for a in facts["analyses"]]})
    if assessment["eligibility"]["qualification"] != "eligible":
        return decision_for(observation, "review_result", target=assessment)
    synthesis = next((v for v in artifacts if v["kind"] == "study_synthesis"), None)
    if synthesis is None:
        return decision_for(observation, "synthesize_study", artifact_kind="study_synthesis", family_id=family,
            parent_versions=[proposal["version_id"], assessment["version_id"]], problem_ids=[problem["problem_id"]],
            proposed_change="Synthesize the exact independently assessed claims and disclose every observed experiment.")
    if synthesis["eligibility"]["qualification"] != "eligible":
        return decision_for(observation, "review_version", target=synthesis)
    return decision_for(observation, "handoff_writing", target=synthesis)


def test_policy_experimental_facts_independent_result_review_and_writing_handoff(research):
    from tests.framework.experiment_fixture import setup, clients, Backend
    db, scientific, _ = research
    experiments, plan, proposal, _ = setup(research)
    implementation, reference, verifier = clients(db, plan["version_id"])
    interpreter = ExperimentalInterpretation(db)
    backend = Backend()
    policy = ObservingPolicy(choose_experiment_action)
    result, dispatcher = run_policy(db, policy, steps=None, reviewers=fake_reviewers(db),
        experiment_clients={"implementation": implementation, "reference_analyst": reference,
            "implementation_verifier": verifier, "result_assessment": interpreter, "study_synthesis": interpreter},
        experiment_backend=backend)
    assert result["status"] == "writing_ready", result
    assert [d["action"] for d in dispatcher.dispatched] == ["implement_experiment", "verify_implementation",
        "execute_experiment", "analyze_result", "author_artifact", "review_result", "synthesize_study",
        "review_version", "handoff_writing"]
    state = experiments.snapshot()
    assert len(state["experiments"]) == len(state["results"]) == len(state["analyses"]) == len(state["handoffs"]) == 1
    assert state["analyses"][0]["verification"]["status"] == "verified"
    assert state["handoffs"][0]["paper_generated"] is False
    science = PolicyScienceService(db.conn)
    family = science.family_for(proposal["version_id"])
    versions = [v for v in scientific.snapshot()["artifacts"] if v["kind"] in {"result_assessment", "study_synthesis"}]
    assert all(science.family_for(v["version_id"]) == family and v["eligibility"]["qualification"] == "eligible" for v in versions)
    outcomes = [json.loads(r["data_json"]) for r in db.fetchall("SELECT data_json FROM policy_science_outcomes")]
    technical_steps = {r["step_id"] for r in db.fetchall("SELECT step_id FROM policy_steps WHERE action IN "
        "('implement_experiment','verify_implementation','execute_experiment','analyze_result')")}
    assert all(o["research_progress"] == "none" for o in outcomes if o["step_id"] in technical_steps)
    assert all(not o["independently_checked"] for o in outcomes if o["step_id"] in technical_steps)
    assert len(reference.requests) == 1
    assert "implementation" not in reference.requests[0] and "files" not in reference.requests[0]
    assert RuntimeService(db.conn).get_execution(result["execution_id"])["status"] == "completed"


def test_committed_writing_handoff_recovers_without_policy_audit_or_external_calls(research, monkeypatch):
    from edara.framework.experiments.service import ExperimentService
    from edara.framework.policy.loop import PolicyLoop
    from tests.framework.experiment_fixture import setup, clients, Backend
    from tests.framework.test_policy_research_loop import TracingDispatcher
    from tests.framework.test_research_recovery import FixtureCrash
    db, _, _ = research
    _, plan, _, _ = setup(research)
    implementation, reference, verifier = clients(db, plan["version_id"])
    interpreter, backend = ExperimentalInterpretation(db), Backend()
    policy = ObservingPolicy(choose_experiment_action)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", reviewers=fake_reviewers(db), experiment_backend=backend,
        experiment_clients={"implementation": implementation, "reference_analyst": reference,
            "implementation_verifier": verifier, "result_assessment": interpreter, "study_synthesis": interpreter})
    original = ExperimentService.handoff

    def crash_after_commit(self, request):
        original(self, request)
        raise FixtureCrash("after atomic writing handoff")

    monkeypatch.setattr(ExperimentService, "handoff", crash_after_commit)
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
                      budget_microusd=100_000, config={"policy_protocol": "research/v1"})
    with pytest.raises(FixtureCrash):
        loop.run()
    counts = (len(policy.observations), len(policy.audited), len(backend.requests),
              db.fetchone("SELECT COUNT(*) n FROM calls")["n"])
    runtime = RuntimeService(db.conn)
    state = runtime.get_execution(loop.execution_id)
    assert state["status"] == "paused"
    runtime.control(loop.execution_id, "resume", expected_control_revision=state["control_revision"],
                    idempotency_key="resume-writing-receipt", reason="Recover the already committed handoff.")
    resumed_dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    resumed = PolicyLoop(db.path.parent, policy, resumed_dispatcher, mode="fake", audit_model=policy,
                         run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert resumed["status"] == "writing_ready", resumed
    assert resumed_dispatcher.dispatched == []
    assert counts == (len(policy.observations), len(policy.audited), len(backend.requests),
                      db.fetchone("SELECT COUNT(*) n FROM calls")["n"])
    assert db.fetchone("SELECT COUNT(*) n FROM experiment_handoffs")["n"] == 1


def test_unknown_experiment_blocks_dependent_author_and_preserves_original_facts(research):
    from tests.framework.experiment_fixture import setup, clients, Backend
    db, scientific, _ = research
    experiments, plan, _, _ = setup(research)
    implementation, reference, verifier = clients(db, plan["version_id"])

    class UnknownExperiment(Backend):
        def run(self, job_id, request, **kwargs):
            value = super().run(job_id, request, **kwargs)
            if request["task_kind"] == "experiment":
                value.update(status="unknown", output=None)
            return value

    backend = UnknownExperiment()
    policy = ObservingPolicy(choose_experiment_action)
    first, dispatcher = run_policy(db, policy, steps=None, reviewers=fake_reviewers(db), experiment_backend=backend,
        experiment_clients={"implementation": implementation, "reference_analyst": reference, "implementation_verifier": verifier})
    assert first["status"] == "waiting", first
    assert [d["action"] for d in dispatcher.dispatched] == ["implement_experiment", "verify_implementation", "execute_experiment"]
    original = experiments.snapshot()["results"]
    assert len(original) == 1 and original[0]["execution_status"] == "unknown"
    count = len(backend.requests)

    def forbidden_revision(observation):
        current = next(v for v in observation["research"]["artifacts"] if v["kind"] == "experiment_plan")
        assert any(p.get("result_id") == original[0]["id"] for p in observation["technical_pending"])
        problem = next(p for p in observation["problems"] if p["family_id"] == "topic")
        return decision_for(observation, "author_artifact", artifact_kind="result_assessment",
            parent_versions=[current["version_id"]], problem_ids=[problem["problem_id"]],
            parameters={"result_ids": [original[0]["id"]]}, proposed_change="Try to replace an unresolved operation with an interpretation.")

    second, rejected = run_policy(db, ObservingPolicy(forbidden_revision),
        experiment_clients={"result_assessment": ExperimentalInterpretation(db)}, experiment_backend=backend)
    assert second["status"] == "output_blocked", second
    assert rejected.dispatched == [] and len(backend.requests) == count
    assert experiments.snapshot()["results"] == original
    assert not any(v["kind"] == "result_assessment" for v in scientific.snapshot()["artifacts"])
