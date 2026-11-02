"""R3 closed-loop checks using the real dispatcher, research gates and SQLite.

External model responses are fixtures. Decisions consume the
actual observation; no list of prearranged dispatcher outcomes stands in for
research execution. These tests assert engineering behavior, not scientific truth.
"""
from __future__ import annotations

import copy
import json

import pytest

from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.loop import PolicyLoop
from tests.framework.policy_test_control import ControlledPolicyLoop
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import OfferSelection, PolicyOffer
from edara.framework.research.service import ResearchService
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.reviews import Reviewer, run_bundle, evaluate_bundle
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.service import RuntimeService
from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import now
from tests.framework.test_research_versions import research, idea_request, approve


class FixtureChoice(dict):
    """A test's scientific intent; it is never dispatched as a PolicyDecision."""
    def __getattr__(self, key):
        return self.get(key)

    def model_copy(self, *, update):
        return FixtureChoice(self | update)


def selection_for(offers, choice):
    """Choose a real offer and express only its public scientific task fields.

    Matching IDs is fixture-side observation logic. The returned model response
    contains catalog aliases, and production compile_selection owns all bindings.
    """
    action = choice["action"]
    params = choice.get("parameters") or {}
    target = choice.get("target_version") or choice.get("target")
    operation = ("withdraw" if params.get("operation") == "withdraw" else
                 "reopen" if params.get('reopen_basis') else
                 params.get("status") if action == "conclude" else
                 "fork" if params.get("fork") else None)
    matches = []
    for offer in offers:
        public = PolicyOffer.model_validate(offer).public()
        aliases = {item["id"]: alias for alias, item in offer["catalog"].items()}
        if public["action"] != action:
            continue
        if choice.get("artifact_kind") and public.get("artifact_kind") != choice["artifact_kind"]:
            continue
        if operation and public.get("operation") != operation:
            continue
        if target and (target not in aliases or public.get("target_ref") != aliases[target]):
            continue
        if not target and action == "author_artifact" and public.get("target_ref"):
            continue
        if choice.get("parent_versions") and set(public.get("parent_refs", [])) != {
                aliases.get(identity) for identity in choice["parent_versions"]}:
            continue
        if params.get("document_sha256") and public.get("target_ref") != aliases.get(params["document_sha256"]):
            continue
        if params.get("source") == "uploads" and public.get("operation") != "read_upload":
            continue
        matches.append(offer)
    if not matches:
        # Negative fixtures cannot invent an offer or bypass the compiler.
        return OfferSelection(offer_id="offer-unavailable-fixture", reason=choice["reason"], research_task={})
    offer = matches[0]
    catalog = offer["catalog"]

    def ref(identity, kind=None):
        aliases = [alias for alias, item in catalog.items()
                   if item["id"] == identity and (kind is None or item["kind"] == kind)]
        assert aliases, ("Fixture reference is absent from the real offer catalog", identity, kind, offer)
        return aliases[0]

    problems = [ref(value, "problem") for value in choice.get("problem_ids", [])]
    evidence = [ref(value) for value in choice.get("evidence_refs", [])]
    expected = choice.get("expected_information_or_resolution") or "Resolve the stated source-grounded research question."
    approach = (choice.get("strategy") or {}).get("mechanism") or "Resolve the observed question using its delegated evidence."
    if action == "seek_evidence":
        task = {"problem_refs": problems, "queries": params["queries"], "max_results": params.get("max_results", 5),
                "expected_information": expected, "approach": approach}
    elif action == "admit_evidence":
        task = {"problem_refs": problems, "purpose": choice["reason"]}
    elif action == "assess_evidence":
        task = {"problem_refs": problems, "evidence_refs": evidence,
                "expected_information": expected, "approach": approach}
    elif action in {"author_artifact", "synthesize_study"}:
        task = {"problem_refs": problems, "evidence_refs": evidence,
                "change": choice.get("proposed_change") or "Develop the explicit prospective design.",
                "expected_information": expected, "approach": approach}
        if params.get('reopen_basis'):
            basis=params['reopen_basis']
            task['problem_refs']=[]
            task['reopen_basis']={**basis,'trigger_ref':ref(basis['trigger_ref'],'design_trigger')}
        if params.get("motivation"):
            motivation = params["motivation"]
            task["motivation"] = {"claim": motivation["claim"], "reason": motivation["reason"],
                                  "rq_refs": [ref(identity) for identity in motivation.get("rq_ids", [])]}
        if params.get("reopen_reason"):
            task["reopen_reason"] = params["reopen_reason"]
    elif action in {"review_version", "review_result", "inspect"}:
        task = {"purpose": choice["reason"]}
        if action != "inspect" and problems:
            task.update(problem_refs=problems, approach=approach, expected_information=expected)
    elif action == "select_candidate" and operation == "withdraw":
        task = {"purpose": choice["reason"]}
    elif action == "select_candidate":
        task = {"comparison": [{"candidate_ref": ref(item["version_id"], "version"), "reason": item["reason"],
                    "criteria": [{**criterion, "evidence_refs": [ref(identity) for identity in criterion.get("evidence_refs", [])]}
                                 for criterion in item["criteria"]]}
                    for item in params.get("comparison", [])], "uncertainty": []}
    elif action == "conclude":
        task = {key: params[key] for key in ("scope", "limitations", "unresolved", "alternatives", "reopen_conditions", "r5_todos") if key in params}
        task["unresolved"] = [next((item["label"] for item in catalog.values() if item["kind"] == "problem" and item["id"] == value), value)
                              if isinstance(value, str) else value for value in task.get("unresolved", [])]
        task["evidence_refs"] = evidence
    elif action == "request_user_input":
        task = {key: params[key] for key in ("question", "status", "options", "requirements", "independent_work_remaining") if key in params}
    else:
        task = {"purpose": choice["reason"]}
    return OfferSelection(offer_id=offer["offer_id"], reason=choice["reason"], research_task=task)


class ObservingPolicy:
    def __init__(self, choose, *, audit=None):
        self.choose = choose
        self.audit_response = audit
        self.observations = []
        self.audited = []
        self.selections = []

    def select(self, offers, observation, *, repair_error=None, job_id=None):
        self.observations.append(copy.deepcopy(observation))
        assert observation["schema_version"] == "policy-research/v1"
        selected = selection_for(offers, self.choose(observation))
        self.selections.append(selected.model_dump(mode="json"))
        return selected

    def audit(self, decision, observation, *, job_id=None):
        self.audited.append((decision.model_dump(mode="json"), copy.deepcopy(observation)))
        if self.audit_response:
            return self.audit_response(decision, observation, job_id)
        return AuditDecision(verdict="approve", risk="medium", reason="Approve the bounded fixture action.")


class TracingDispatcher(Dispatcher):
    """Record dispatch entry while executing the unchanged production dispatcher."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dispatched = []

    def dispatch(self, decision):
        self.dispatched.append(decision.model_dump(mode="json"))
        return super().dispatch(decision)


def decision_for(observation, action, *, target=None, parameters=None, **fields):
    contract = observation["research"]["topic_contract"]
    payload = {"action": action, "reason": "Choose from current observed research facts.",
               "mandate_version": observation["mandate"]["version_id"],
               "observation_id": observation["observation_id"],
               "contract_version": contract["version_id"],
               "expected_selection_revision": observation["research"]["selection_revision"],
               "strategy": {"kind": action, "mechanism": "Use current frozen evidence and stage qualification to resolve the stated decision."},
               "expected_information_or_resolution": "Resolve the explicitly observed current-stage issue.",
               "budget_microusd": 1000, "parameters": parameters or {}}
    if isinstance(target, str):
        payload["target"] = target
    elif target is not None:
        payload.update(target_version=target["version_id"], expected_head=target["version_id"],
                       evidence_refs=[item["evidence_id"] for item in target["evidence"]])
    return FixtureChoice(payload | fields)


def comparison_for(candidates):
    return [{"version_id": item["version_id"], "reason": "Compare the observed current qualification before investing further.",
             "criteria": [{"criterion": "current_stage_qualification", "assessment": item["eligibility"]["qualification"],
                           "evidence_refs": [evidence["evidence_id"] for evidence in item["evidence"]]}]}
            for item in candidates]


def run_policy(db, policy, *, steps=1, policy_config=None, **dispatcher_options):
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", **dispatcher_options)
    loop_type = PolicyLoop if steps is None else ControlledPolicyLoop
    result = loop_type(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                        audit_model=policy, **({"max_steps": steps} if steps is not None else {}), budget_microusd=100_000,
                        config=policy_config or {}).run()
    return result, dispatcher


def seed_design_problems(db, scientific, contract, version):
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    family = science.family_for(version["version_id"])
    for stage in ("method", "proposal"):
        science.register_problem(family, {"criterion": "research_design", "stage": stage,
                                          "rq_id": "rq-1", "required_action": "author_artifact"})
    return science


class PacketAuthor(FakeStageClient):
    """Return a prospective draft built from the actual delegated parent and evidence."""
    def response(self, request):
        parents = request["upstream"]
        evidence = [item["evidence_id"] for item in request["evidence"]]
        if request["materials"]:
            return {"title": "A prospective initial contrast", "gap_id": request["materials"][0]["id"],
                    "operator": "measurement", "mechanism": "Measure the source-grounded contrast under declared conditions.",
                    "prediction": "The proposed contrast would change the measured outcome.",
                    "falsifier": "The proposed contrast produces no reproducible change in the outcome.",
                    "evidence_ids": evidence, "mechanism_ids": [], "rq_ids": request["topic"]["required_rq_ids"]}
        method = next((item["payload"] for item in parents if item["kind"] == "method"), None)
        if method is None:
            assert any(item["kind"] == "idea" for item in parents)
            return {"title": "A prospective bounded comparison",
                    "steps": ["Allocate comparison conditions across source-grounded observation units."],
                    "validation": ["A null contrast on held-out units would falsify the prospective prediction."],
                    "risks": ["No empirical experiment has been performed."], "required_evidence": evidence}
        return {"title": "A prospective source-grounded proposal",
                "problem": "Explain the bounded contrast identified in the supplied observations.",
                "gap": "The declared contrast remains an untested prospective research direction.",
                "idea": "Evaluate the frozen method without asserting its outcome in advance.",
                "method": method["steps"], "validation": method["validation"],
                "risks": method["risks"], "unknowns": ["The proposed effect has not been empirically measured."],
                "rq_coverage": {identity: "direct" for identity in request["topic"]["required_rq_ids"]},
                "claims": [{"section": section, "text": text, "evidence_ids": evidence}
                           for section, text in (("problem", "The supplied observation motivates the research question."),
                                                 ("gap", "A prospective contrast follows from the bounded source material."),
                                                 ("method", "The method is a proposed test, not an observed experimental result."))]}


def choose_design_action(observation):
    artifacts = observation["research"]["artifacts"]
    idea = next(item for item in artifacts if item["kind"] == "idea")
    if idea["eligibility"]["qualification"] != "eligible":
        return decision_for(observation, "review_version", target=idea)
    if observation["research"]["current_selection"] is None:
        return decision_for(observation, "select_candidate", target=idea,
                            parameters={"comparison": comparison_for([idea])})
    family = next(item["family_id"] for item in observation["families"] if idea["version_id"] in item["version_ids"])
    parent = idea
    for kind in ("method", "proposal"):
        artifact = next((item for item in artifacts if item["kind"] == kind), None)
        if artifact is None:
            problem = next(item for item in observation["problems"] if item.get("family_id") == family and item.get("stage") == kind)
            return decision_for(observation, "author_artifact", artifact_kind=kind,
                                family_id=family, parent_versions=[parent["version_id"]],
                                evidence_refs=[item["evidence_id"] for item in parent["evidence"]],
                                problem_ids=[problem["problem_id"]],
                                proposed_change="Make the exact prior design explicit at the next prospective stage.")
        if artifact["eligibility"]["qualification"] != "eligible":
            return decision_for(observation, "review_version", target=artifact)
        parent = artifact
    return decision_for(observation, "conclude", target=parent, parameters={
        "status": "design_ready", "scope": "Prospective design only; no empirical execution or effectiveness claim.",
        "alternatives": ["Retain an unresolved design rather than claim an unperformed experiment."],
        "limitations": ["No experiment has been executed."], "unresolved": [],
        "reopen_conditions": ["New evidence or a design change requires new review."],
        "r5_todos": ["Create and approve an executable ExperimentPlan before any empirical conclusion."]})


def _candidate_pair(db, scientific, contract, *, ineligible_first):
    invalid_id = "a-promising" if ineligible_first else "z-promising"
    valid_id = "z-modest" if ineligible_first else "a-modest"
    invalid = scientific.create_version(idea_request(contract, artifact=invalid_id, key="create-promising"))
    valid = scientific.create_version(idea_request(contract, artifact=valid_id, key="create-modest", payload={
        **invalid["payload"], "title": "A modest comparison",
        "mechanism": "Compare the bridge using paired allocation across contrasting conditions.",
        "prediction": "The paired contrast predicts a bounded difference in the measured outcome."}))
    approve(db, scientific, invalid, overrides={"rq:rq-1": "partial"})
    approve(db, scientific, valid)
    return invalid, valid


@pytest.mark.parametrize("ineligible_first", [True, False])
def test_selection_uses_current_qualification_not_candidate_order_or_higher_preference(research, ineligible_first):
    db, scientific, contract = research
    invalid, valid = _candidate_pair(db, scientific, contract, ineligible_first=ineligible_first)
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    preference = {invalid["version_id"]: 100, valid["version_id"]: 1}

    def choose(observation):
        candidates = observation["candidates"]
        assert {item["version_id"] for item in candidates} == set(preference)
        qualified = [item for item in candidates if item["eligibility"]["qualification"] == "eligible"]
        selected = max(qualified, key=lambda item: preference[item["version_id"]])
        return decision_for(observation, "select_candidate", target=selected,
                            parameters={"comparison": comparison_for(candidates)})

    policy = ObservingPolicy(choose)
    result, dispatcher = run_policy(db, policy)
    assert scientific.current_selection()["version_id"] == valid["version_id"]
    assert policy.observations and policy.audited
    assert [item["action"] for item in dispatcher.dispatched] == ["select_candidate"]
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    assert scientific.eligibility(invalid["version_id"])["qualification"] == "ineligible"
    promotion = db.fetchone("SELECT receipt_json FROM research_promotions ORDER BY rowid DESC LIMIT 1")
    receipt = json.loads(promotion["receipt_json"])
    assert receipt["execution_context"]["source"] == "policy"
    assert receipt["execution_context"]["policy_run_id"] == result["run_id"]
    assert receipt["execution_context"]["policy_step_id"]


def test_policy_cannot_promote_partial_candidate_or_repoll_its_reviews(research):
    db, scientific, contract = research
    invalid, _ = _candidate_pair(db, scientific, contract, ineligible_first=True)
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]

    def choose(observation):
        preferred = next(item for item in observation["candidates"] if item["version_id"] == invalid["version_id"])
        return decision_for(observation, "select_candidate", target=preferred,
                            parameters={"comparison": comparison_for([preferred])})

    policy = ObservingPolicy(choose)
    _, dispatcher = run_policy(db, policy)
    assert scientific.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    assert scientific.eligibility(invalid["version_id"])["qualification"] == "ineligible"
    assert not dispatcher.dispatched


def test_policy_withdraws_selection_through_the_real_zero_send_maintenance_boundary(research):
    from tests.framework.test_research_versions import promotion
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    before_calls = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    def choose(observation):
        family = next(item["family_id"] for item in observation["families"] if idea["version_id"] in item["version_ids"])
        return decision_for(observation, "select_candidate", family_id=family, budget_microusd=0,
                            parameters={"operation": "withdraw"})
    policy = ObservingPolicy(choose)
    result, dispatcher = run_policy(db, policy)
    assert result["status"] == "paused"
    assert scientific.current_selection() is None and scientific.selection_revision() == 2
    assert scientific.eligibility(idea["version_id"])["qualification"] == "eligible"
    assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_rollbacks")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before_calls
    assert db.fetchone("SELECT COUNT(*) n FROM execution_control_events WHERE action='pause'")["n"] == 1
    step = db.fetchone("SELECT result_json FROM policy_steps WHERE policy_run_id=?", (result["run_id"],))
    assert json.loads(step["result_json"])["rollback"]["preview"]["execution"]["selection_maintenance"]["step_id"]


def test_candidate_change_after_audit_prevents_dispatching_the_old_selection(research):
    db, scientific, contract = research
    version = scientific.create_version(idea_request(contract))
    approve(db, scientific, version)
    changed = []
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]

    def choose(observation):
        current = next(item for item in observation["candidates"] if item["version_id"] == version["version_id"])
        return decision_for(observation, "select_candidate", target=current,
                            parameters={"comparison": comparison_for([current])})

    def revise_during_audit(decision, observation, job_id):
        changed.append(scientific.create_version(idea_request(contract, head=version["version_id"], key="edit-during-audit",
            payload={**version["payload"], "falsifier": "A new falsification contrast supersedes the observed candidate."})))
        return AuditDecision(verdict="approve", risk="medium", reason="The fixture audit approved its original snapshot.")

    policy = ObservingPolicy(choose, audit=revise_during_audit)
    _, dispatcher = run_policy(db, policy)
    assert len(changed) == 1
    assert scientific.head(version["artifact_id"])["version_id"] == changed[0]["version_id"]
    assert scientific.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    assert not dispatcher.dispatched


def test_input_driven_policy_runs_one_exact_design_chain_without_empirical_claim(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    seed_design_problems(db, scientific, contract, idea)
    author = PacketAuthor(db)
    policy = ObservingPolicy(choose_design_action)
    result, dispatcher = run_policy(db, policy, steps=None, p2_clients={"method": author},
                                    p3_editor=author, reviewers=fake_reviewers(db))
    assert result["status"] == "design_ready"
    assert [item["action"] for item in dispatcher.dispatched] == [
        "review_version", "select_candidate", "author_artifact", "review_version",
        "author_artifact", "review_version", "conclude"]
    snapshot = scientific.snapshot()
    assert {item["kind"] for item in snapshot["artifacts"]} == {"idea", "method", "proposal"}
    assert all(item["eligibility"]["qualification"] == "eligible" for item in snapshot["artifacts"])
    assert len(author.requests) == 2
    assert author.requests[1]["upstream"][0]["kind"] == "method"
    conclusion = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions ORDER BY rowid DESC LIMIT 1")["data_json"])
    assert conclusion["status"] == "design_ready"
    assert conclusion["empirically_validated"] is False
    assert conclusion["handoff"] == "plan_design"
    assert conclusion["scope"] and conclusion["alternatives"] and conclusion["r5_todos"]
    assert db.fetchone("SELECT COUNT(*) n FROM calls c LEFT JOIN jobs j ON c.job_id=j.job_id WHERE j.job_id IS NULL")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='execute_experiment'")["n"] == 0
    assert any(observation["recent_steps"] for observation in policy.observations[1:])
    for record in db.fetchall("SELECT o.data_json,s.action FROM policy_science_outcomes o JOIN policy_steps s ON s.step_id=o.step_id "
                             "WHERE s.action IN ('author_artifact','review_version')"):
        outcome = json.loads(record["data_json"])
        assert outcome["execution_result"] == "success"
        assert outcome["research_progress"] != "verified"
        assert outcome["stage_qualification"]["qualification"] == (
            "undetermined" if record["action"] == "author_artifact" else "eligible")


def test_unmet_audit_condition_cannot_be_self_closed_to_author_downstream(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    from tests.framework.test_research_versions import promotion
    scientific.promote(promotion(scientific, idea))
    seed_design_problems(db, scientific, contract, idea)
    author = PacketAuthor(db)

    class MissingCondition(FakeStageClient):
        def response(self, request):
            self.overrides = {criterion: "partial" for criterion in request["packet"]["required_criteria"]
                              if criterion.startswith("requirement:")}
            return super().response(request)

    reviewers = [Reviewer(item.reviewer_id, item.model_family, item.config_hash, MissingCondition(db))
                 for item in fake_reviewers(db)]

    def choose(observation):
        method = next((item for item in observation["research"]["artifacts"] if item["kind"] == "method"), None)
        if method and method["eligibility"].get("review_bundle_id"):
            problem = next(item for item in observation["problems"] if item.get("stage") == "proposal")
            return decision_for(observation, "author_artifact", artifact_kind="proposal",
                                parent_versions=[method["version_id"]], problem_ids=[problem["problem_id"]],
                                proposed_change="Claim that the previous audit condition is already handled.",
                                parameters={"claimed_resolved": list(method["eligibility"]["open_requirements"])})
        return choose_design_action(observation)

    def audit(decision, observation, job_id):
        conditions = ({"text": "Declare the remaining allocation limitation before producing the Proposal.",
                       "required_by": "method_to_proposal"},) if decision.artifact_kind == "method" else ()
        return AuditDecision(verdict="approve", risk="medium", reason="Audit requires an independently checked design condition.",
                             output_requirements=conditions)

    policy = ObservingPolicy(choose, audit=audit)
    run_policy(db, policy, steps=3, p2_clients={"method": author}, p3_editor=author, reviewers=reviewers)
    method = next(item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method")
    assert method["requirements"]
    assert method["eligibility"]["qualification"] == "ineligible"
    assert len(author.requests) == 1
    assert author.requests[0]["requirements"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='proposal'")["n"] == 0


def test_unknown_review_cannot_be_replaced_by_a_policy_authored_revision(research, monkeypatch):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    from tests.framework.test_research_recovery import _live_suite
    from tests.framework.test_p1a_live_ledger import _profile
    reviewers = _live_suite(db)
    policy_manifest = scientific.review_policy(idea["version_id"], reviewers=[item.descriptor() for item in reviewers])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    sent = []

    async def uncertain_send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        raise FrameworkError("outcome_unknown", "The fixture provider may have received the original review.")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", uncertain_send)
    with execution_scope(db, kind="initial-review", budget_microusd=100_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json")}):
        bundle = scientific.prepare_review({"version_id": idea["version_id"], "expected_head": idea["version_id"],
            "expected_topic_contract_version": contract["version_id"], "idempotency_key": "unknown-review",
            "mode": "live", "budget_microusd": 50_000, "execution_context": {"source": "test", "actor": "review-coordinator"}}, policy_manifest)
        try:
            run_bundle(db, bundle["bundle_id"], reviewers)
        except FrameworkError as error:
            assert error.code == "outcome_unknown"
        RuntimeService(db.conn).finish(current_context(db.conn)["execution_id"], "waiting")
    assert evaluate_bundle(db.conn, bundle["bundle_id"])["status"] == "unavailable"
    science = seed_design_problems(db, scientific, contract, idea)
    science.register_problem(science.family_for(idea["version_id"]),
                             {"criterion": "research_design", "stage": "idea", "required_action": "author_artifact"})
    author = PacketAuthor(db)

    def choose(observation):
        target = next(item for item in observation["candidates"] if item["version_id"] == idea["version_id"])
        problem = next(item for item in observation["problems"] if item.get("stage") == "idea")
        return decision_for(observation, "author_artifact", target=target, artifact_kind="idea",
                            problem_ids=[problem["problem_id"]], proposed_change="Rewrite a candidate instead of resolving its uncertain review.")

    run_policy(db, ObservingPolicy(choose), p2_clients={"idea": author}, reviewers=fake_reviewers(db))
    assert len(sent) == 1
    assert not author.requests
    assert scientific.head(idea["artifact_id"])["version_id"] == idea["version_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_five_independently_checked_nonprogress_rounds_close_only_the_current_strategy(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea, overrides={"rq:rq-1": "partial"})
    science = seed_design_problems(db, scientific, contract, idea)

    class RephrasingAuthor(FakeStageClient):
        def response(self, request):
            assert request["target"] is not None
            return {**request["target"], "prediction": request["target"]["prediction"] + " A further prospective qualifier remains unverified."}

    author = RephrasingAuthor(db)
    route = {"kind": "refine_contrast", "mechanism": "Refine the same contrast without adding evidence or resolving its primary-question gap."}

    def choose(observation):
        target = next(item for item in observation["candidates"] if item["artifact_id"] == idea["artifact_id"])
        family = next(item["family_id"] for item in observation["families"] if target["version_id"] in item["version_ids"])
        problem = next(item for item in observation["problems"] if item.get("family_id") == family and item.get("criterion") == "rq:rq-1")
        if any(window["closed"] and window["family_id"] == family for window in observation["strategy_windows"]):
            return decision_for(observation, "conclude", target=target, family_id=family, parameters={
                "status": "inconclusive", "scope": "Only the attempted contrast strategy is exhausted.",
                "alternatives": ["Seek genuinely different evidence or a different design mechanism."],
                "unresolved": [problem["problem_id"]], "reopen_conditions": ["A different justified strategy is required."],
                "limitations": ["No empirical result was produced."]})
        common = {"family_id": family, "problem_ids": [problem["problem_id"]], "strategy": route}
        if target["eligibility"].get("review_bundle_id") is None:
            return decision_for(observation, "review_version", target=target, **common)
        return decision_for(observation, "author_artifact", target=target, artifact_kind="idea",
                            proposed_change="Refine the current prediction while retaining its material evidence.", **common)

    policy = ObservingPolicy(choose)
    result, dispatcher = run_policy(db, policy, steps=None, p2_clients={"idea": author},
                                    reviewers=fake_reviewers(db, overrides={"rq:rq-1": "partial"}))
    assert result["status"] == "inconclusive"
    assert len(author.requests) == 5
    assert [item["action"] for item in dispatcher.dispatched].count("review_version") == 5
    assert scientific.current_selection() is None
    progress = science.progress(science.family_for(idea["version_id"]))
    assert any(item["closed"] and item["no_progress_streak"] == 5 for item in progress["strategy_windows"])
    assert science.mandate()["active"]
    assert science.mandate()["scientific_caps"] == {}


def test_contract_and_evidence_bootstrap_an_idea_without_manually_seeded_policy_problems(research):
    db, scientific, contract = research
    db.execute("DELETE FROM p2_gaps")
    db.conn.commit()
    assert scientific.snapshot()["candidates"] == []
    author = PacketAuthor(db)

    def choose(observation):
        if not observation["candidates"]:
            required = observation["research"]["topic_contract"]["payload"]["required_rq_ids_by_stage"]["idea"]
            problem = next(item for item in observation["problems"]
                           if item["family_id"] == "topic" and item.get("rq_id") in required)
            question = next(item["question"] for item in observation["research"]["topic_contract"]["payload"]["questions"]
                            if item["rq_id"] == problem["rq_id"])
            return decision_for(observation, "author_artifact", artifact_kind="idea", problem_ids=[problem["problem_id"]],
                evidence_refs=[item["evidence_id"] for item in observation["evidence"]],
                proposed_change="Create a testable design for the required question using the supplied source observations.",
                parameters={"motivation": {"claim": "Investigate the required question: " + question,
                    "reason": "The supplied observations motivate a prospective comparison, not an established result.",
                    "rq_ids": required}})
        return decision_for(observation, "review_version", target=observation["candidates"][0])

    policy = ObservingPolicy(choose)
    result, dispatcher = run_policy(db, policy, steps=2, p2_clients={"idea": author}, reviewers=fake_reviewers(db))
    assert result["status"] == "paused"
    assert [item["action"] for item in dispatcher.dispatched] == ["author_artifact", "review_version"]
    assert len(author.requests) == 1 and author.requests[0]["problems"]
    candidate = scientific.snapshot()["candidates"][0]
    assert candidate["eligibility"]["qualification"] == "eligible"
    assert candidate["payload"]["gap_id"] != "g"
    assert db.fetchone("SELECT status FROM p2_gaps WHERE gap_id=?", (candidate["payload"]["gap_id"],))["status"] == "proposed"
    assert scientific.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_conclusions")["n"] == 0


@pytest.mark.parametrize("audit_revise_first", [False, True])
def test_observed_material_leads_to_a_bound_user_request_without_budget_reset(research, audit_revise_first):
    db, _, _ = research
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,held_microusd,created_at,updated_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)", ("fixture-existing-cost", "historical-fixture-job", "fixture", "fake",
               "fixture", "fake", 7, 0, now(), now()))
    db.conn.commit()

    def choose(observation):
        inspected = {json.loads(item["result_json"])["evidence"]["evidence_id"]
                     for item in observation["recent_steps"] if item["action"] == "inspect"}
        if inspected == {"e1", "e2"}:
            return decision_for(observation, "request_user_input", parameters={
                "status": "needs_user_decision", "question": "Which prospective direction should receive further investigation?",
                "options": ["Continue the current contrast", "Clarify a different contrast"],
                "independent_work_remaining": False})
        if audit_revise_first and not observation["recent_steps"]:
            return decision_for(observation, "conclude", parameters={
                "status": "inconclusive", "scope": "Only the supplied prospective contrast is considered.",
                "alternatives": ["Inspect the admitted evidence before deciding whether to stop."]})
        latest = next((json.loads(item["result_json"])["evidence"]["evidence_id"]
                       for item in observation["recent_steps"] if item["action"] == "inspect"), None)
        identity = next(item["evidence_id"] for item in observation["evidence"] if item["evidence_id"] != latest)
        return decision_for(observation, "inspect", target=identity)

    def audit(decision, observation, job_id):
        if decision.action == "conclude":
            return AuditDecision(verdict="revise", reason="Inspect the available evidence before concluding.")
        return AuditDecision(verdict="approve", reason="The bounded user question follows inspection of both supplied observations.")

    policy = ObservingPolicy(choose, audit=audit)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                        audit_model=policy, budget_microusd=100_000).run()
    assert result["status"] == "needs_user_decision"
    assert len(policy.observations) == (4 if audit_revise_first else 3)
    assert [item["action"] for item in dispatcher.dispatched] == ["inspect", "inspect", "request_user_input"]
    steps = db.fetchall("SELECT step,status,result_json,decision_json FROM policy_steps WHERE policy_run_id=? ORDER BY step", (result["run_id"],))
    assert [item["step"] for item in steps] == list(range(len(policy.observations)))
    for item in steps[:-1]:
        if item["status"] == "audit_revise":
            assert audit_revise_first and item["step"] == 0
            continue
        output = json.loads(item["result_json"])
        assert output["status"] == "done"
        assert output["evidence"]["evidence_id"] == json.loads(item["decision_json"])["target"]
    assert {item["target"] for item in dispatcher.dispatched if item["action"] == "inspect"} == {"e1", "e2"}
    assert not db.fetchone("SELECT 1 FROM policy_checkpoints")
    assert not db.fetchone("SELECT 1 FROM execution_control_events WHERE action='pause'")
    assert db.fetchone("SELECT COUNT(*) n FROM execution_state")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_mandates")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_grants")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    budget = RuntimeService(db.conn).budget()
    assert budget["settled_cost_microusd"] == 7
    assert budget["outstanding_hold_microusd"] == 0
    assert budget["available_microusd"] == 100_000
    assert len({item["mandate"]["version_id"] for item in policy.observations}) == 1


@pytest.mark.parametrize("boundary", ["version_commit", "publication_index", "child_job", "parent_job"])
def test_committed_action_crash_recovers_outcome_before_rechecking_original_snapshot(research, monkeypatch, boundary):
    from tests.framework.test_research_recovery import FixtureCrash
    from tests.framework.test_research_versions import promotion

    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    seed_design_problems(db, scientific, contract, idea)
    author = PacketAuthor(db)
    policy = ObservingPolicy(choose_design_action)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    loop = ControlledPolicyLoop(db.path.parent, policy, dispatcher, mode="fake", execute=True,
                     audit_model=policy, max_steps=1, budget_microusd=100_000)
    original = PolicyScienceService.record_outcome

    def interrupt_after_commit(self, step_id, decision, result, before=None, after=None):
        assert result["kind"] == "method"
        assert self.research.get_version(result["version_id"]) is not None
        raise FixtureCrash("Interrupted after the scientific action and its job committed, before its outcome receipt.")

    with monkeypatch.context() as interrupt:
        if boundary == "parent_job":
            interrupt.setattr(PolicyScienceService, "record_outcome", interrupt_after_commit)
        elif boundary == "publication_index":
            sync = PolicyScienceService.sync_families
            def interrupt_index_after_version(service):
                if db.fetchone("SELECT 1 FROM research_versions WHERE kind='method'"):
                    raise FixtureCrash("Interrupted during publication indexing after the atomic version receipt.")
                return sync(service)
            interrupt.setattr(PolicyScienceService, "sync_families", interrupt_index_after_version)
        elif boundary == "child_job":
            from edara.framework.policy import actions
            finished = actions.finish_job
            def interrupt_after_child(db, job_id, **kwargs):
                finished(db, job_id, **kwargs)
                if db.fetchone("SELECT kind FROM jobs WHERE job_id=?", (job_id,))["kind"] == "policy_author_method":
                    raise FixtureCrash("Interrupted after the child commit, before finishing its parent action.")
            interrupt.setattr(actions, "finish_job", interrupt_after_child)
        else:
            created = ResearchService.create_version
            def interrupt_after_version(service, request):
                result = created(service, request)
                if result["kind"] == "method":
                    raise FixtureCrash("Interrupted after the atomic version receipt, before the author child job finished.")
                return result
            interrupt.setattr(ResearchService, "create_version", interrupt_after_version)
        with pytest.raises(FixtureCrash):
            loop.run()
    method = next(item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method")
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,)))
    action = dict(db.fetchone("SELECT * FROM jobs WHERE job_id=?", (step["action_job_id"],)))
    assert action["status"] == ("done" if boundary == "parent_job" else "blocked")
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_outcomes")["n"] == 0
    assert len(author.requests) == 1
    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    runtime = RuntimeService(db.conn)
    stopped = runtime.get_execution(loop.execution_id)
    assert stopped["status"] == "paused"
    runtime.control(loop.execution_id, "resume", expected_control_revision=stopped["control_revision"],
                    idempotency_key="resume-committed-action", reason="Recover the committed action receipt locally.")
    assert PolicyScienceService.record_outcome is original
    resumed_dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    resumed = ControlledPolicyLoop(db.path.parent, policy, resumed_dispatcher, mode="fake", execute=True,
                         audit_model=policy, max_steps=1, budget_microusd=100_000,
                         run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert resumed["status"] == "paused"
    assert not resumed_dispatcher.dispatched
    assert len(policy.observations) == len(policy.audited) == 1
    assert len(author.requests) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    saved = db.fetchone("SELECT status,result_json FROM policy_steps WHERE step_id=?", (step["step_id"],))
    assert saved["status"] in {"done", "done_recovered"}
    assert json.loads(saved["result_json"])["version_id"] == method["version_id"]
    outcome = json.loads(db.fetchone("SELECT data_json FROM policy_science_outcomes WHERE step_id=?", (step["step_id"],))["data_json"])
    assert outcome["execution_result"] == "success"
    assert outcome["material_changes"]["version_id"] == method["version_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 1


def test_recovered_review_slot_is_no_longer_a_technical_dependency_blocker(research):
    from tests.framework.test_research_recovery import _suite
    from edara.framework.research.reviews import get_bundle, recover_bundle
    from edara.framework.policy.research_observation import snapshot

    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    reviewers = _suite(db, crash=True)
    policy = scientific.review_policy(idea["version_id"], reviewers=[item.descriptor() for item in reviewers])
    with execution_scope(db, kind="review", budget_microusd=100_000) as old:
        bundle = scientific.prepare_review({"version_id": idea["version_id"], "expected_head": idea["version_id"],
            "expected_topic_contract_version": contract["version_id"], "idempotency_key": "captured-review",
            "mode": "live", "budget_microusd": 100_000,
            "execution_context": {"source": "test", "actor": "review-coordinator"}}, policy)
        assert run_bundle(db, bundle["bundle_id"], reviewers)["status"] == "unavailable"
        original_attempt = dict(db.fetchone("SELECT * FROM research_review_attempts WHERE bundle_id=?", (bundle["bundle_id"],)))
        assert any(item["attempt_id"] == original_attempt["attempt_id"] for item in snapshot(db.conn)["technical_pending"])
        RuntimeService(db.conn).control(old["execution_id"], "stop", expected_control_revision=0,
                                        idempotency_key="stop-captured-review", reason="End the interrupted execution.")
    with execution_scope(db, kind="review_recovery", budget_microusd=100_000):
        assert recover_bundle(db, bundle["bundle_id"])["status"] == "pending"
        continued = _suite(db)
        assert run_bundle(db, bundle["bundle_id"], continued)["status"] == "pass"
        assert continued[0].client.invocations == 0
    assert dict(db.fetchone("SELECT * FROM research_review_attempts WHERE attempt_id=?", (original_attempt["attempt_id"],))) == original_attempt
    assert all(item["status"] == "complete" for item in get_bundle(db.conn, bundle["bundle_id"])["attempts"])
    assert scientific.eligibility(idea["version_id"])["qualification"] == "eligible"
    assert not any(item["version_id"] == idea["version_id"] for item in snapshot(db.conn)["technical_pending"])
