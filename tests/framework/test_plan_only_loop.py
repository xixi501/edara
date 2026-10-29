"""Plan-only runs use real SQLite/R1/R2 with fixed external responses, never Docker."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import urllib.request

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.author_review import ROUTING
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import PolicyOffer, offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.science_models import EXPERIMENT_ACTIONS
from edara.framework.policy.selection_packet import selection_packet
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer, run_bundle
from tests.framework.experiment_fixture import make_version
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, TracingDispatcher, decision_for,
)
from tests.framework.test_research_versions import research, idea_request, promotion


def block_network(monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("Offline tests must not contact any external endpoint")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_network)
    monkeypatch.setattr(urllib.request, "urlopen", reject_network)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-plan-fixture")


def prepared_proposal(research, monkeypatch):
    db, service, contract = research
    block_network(monkeypatch)
    service.apply_review_policy(service.review_policy_preview(author_review_routing=ROUTING),
        idempotency_key="prepare-light", execution_context={"source": "test", "actor": "fixture"})
    profile = _profile().model_copy(update={"context_window": 1_000_000})
    reviewer_fixture = FakeStageClient(db)
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        assert packet["role"] == "reviewer"
        return _raw(prepared, content=json.dumps(reviewer_fixture.response(packet)), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    def approve(version):
        profiles = [profile.model_copy(update={"profile_id": "seed-reviewer-" + str(i)}) for i in range(3)]
        reviewers = [Reviewer("seed-reviewer-" + str(i), p.model_family,
            hashlib.sha256(json.dumps(p.model_dump(mode="json"), sort_keys=True).encode()).hexdigest(),
            LiveModelClient(db, p, budget_microusd=20_000_000, phase="research")) for i, p in enumerate(profiles)]
        policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
        with execution_scope(db, kind="research_review", source="system", actor="seed-review",
                             config={"mode": "live"}, budget_microusd=20_000_000) as execution:
            bundle = service.prepare_review({"version_id": version["version_id"], "expected_head": version["version_id"],
                "expected_topic_contract_version": contract["version_id"], "idempotency_key": "review-" + version["version_id"],
                "mode": "live", "budget_microusd": 20_000_000,
                "execution_context": {"source": "system", "actor": "seed-review", "job_id": execution["execution_id"]}}, policy)
            run_bundle(db, bundle["bundle_id"], reviewers)
        assert service.eligibility(version["version_id"])["qualification"] == "eligible"
    idea = service.create_version(idea_request(contract))
    approve(idea)
    service.promote(promotion(service, idea))
    method = make_version(service, contract, "method", {"title": "A prospective paired contrast",
        "steps": ["Observe the declared paired units."], "validation": ["Compare the paired outcomes."],
        "required_evidence": ["e1"]}, [idea["version_id"]])
    approve(method)
    proposal = make_version(service, contract, "proposal", {"title": "A bounded prospective proposal",
        "problem": "The contrast has not been measured.", "gap": "No prospective measurement exists.",
        "idea": "Observe declared units under a paired contrast.", "method": ["Measure paired outcomes."],
        "validation": ["Report every declared outcome."], "rq_coverage": {"rq-1": "direct"}}, [method["version_id"]])
    approve(proposal)
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    old_policy = ObservingPolicy(lambda view: decision_for(view, "conclude", target=proposal,
        parameters={"status": "proposal_reviewed", "scope": "Complete the fixed prospective Proposal fixture."}))
    original = PolicyLoop(db.path.parent, old_policy, TracingDispatcher(db.path.parent, mode="fake"),
        mode="fake", budget_microusd=20_000_000, audit_model=old_policy).run()
    assert original["status"] == "proposal_reviewed", original
    return db, service, science, proposal, original


def authorize_plan(db, service, science, proposal):
    binding = deepcopy(service.review_binding(proposal["version_id"]))
    budget = RuntimeService(db.conn).budget()
    with execution_scope(db, kind="experiment_authorize", source="human", actor="fixture-user",
                         config={"mode": "local"}, budget_microusd=0) as execution:
        result = science.authorize_experiments(scope="plan", expected_proposal_version=proposal["version_id"],
            expected_mandate_version=science.mandate()["version_id"], idempotency_key="plan-only",
            reason="Authorize drafting and one independent Plan review only.", job_id=execution["execution_id"])
    assert result["budget_granted"] is False
    assert RuntimeService(db.conn).budget() == budget
    assert service.review_binding(proposal["version_id"]) == binding
    assert service.eligibility(proposal["version_id"])["qualification"] == "eligible"
    mandate = science.mandate()
    assert mandate["target_stage"] == "experiment_plan"
    assert mandate["allowed_artifact_kinds"] == ["experiment_plan"]
    assert set(mandate["allowed_actions"]) == {"inspect", "author_artifact", "review_version", "conclude", "request_user_input"}
    assert not set(EXPERIMENT_ACTIONS) & set(mandate["allowed_actions"])


class PlanPolicy(PolicyModel):
    def __init__(self, client):
        super().__init__(client)
        self.answers, self.selected = {}, []

    def select(self, offers, observation, *, repair_error=None, job_id=None):
        assert repair_error is None, repair_error
        plan = next((v for v in observation["research"]["artifacts"] if v["kind"] == "experiment_plan"), None)
        enabled = [o for o in offers if o["enabled"]]
        if plan is None:
            offer = next(o for o in enabled if o["action"] == "author_artifact" and o["artifact_kind"] == "experiment_plan")
            catalog = offer["catalog"]
            task = {"problem_refs": [k for k, v in catalog.items() if v["kind"] == "problem"][:1],
                "evidence_refs": [k for k, v in catalog.items() if v["kind"] == "evidence"],
                "target_rq_refs": [k for k, v in catalog.items() if v["kind"] == "rq" and v["id"] == "rq-1"],
                "change": "Specify only the qualified Proposal's bounded prospective experiment plan.",
                "approach": "Bind declared conditions, units, measurements and resource assumptions.",
                "expected_information": "A reviewable prospective plan without implementation or execution."}
        else:
            # Pending Plan Review must be selected by the program, not this model.
            assert plan["eligibility"]["review_completed"]
            assert plan["eligibility"]["qualification"] == "eligible"
            offer = next(o for o in enabled if o["action"] == "conclude" and o["operation"] == "plan_reviewed")
            task = {"scope": "The exact prospective Plan has one valid independent review, with no experimental result.",
                    "limitations": ["This offline fixture makes no empirical claim."]}
        selected = {"offer_id": offer["offer_id"], "reason": "Follow the authorized Plan-only workflow.", "research_task": task}
        packet = selection_packet([PolicyOffer.model_validate(o) for o in offers], observation, repair_error)
        self.answers[digest(packet)] = selected
        self.selected.append(offer["action"])
        return super().select(offers, observation, repair_error=repair_error, job_id=job_id)


def make_loop(db, monkeypatch, *, unknown_review=False, expensive_review=False):
    block_network(monkeypatch)
    budget = 20_000_000
    profile = _profile().model_copy(update={"context_window": 1_000_000})
    review_profile = profile.model_copy(update={"profile_id": "plan-independent-reviewer"})
    if expensive_review:
        review_profile = review_profile.model_copy(update={"pricing": review_profile.pricing.model_copy(
            update={"input_microusd_per_million": 10**12, "output_microusd_per_million": 10**12})})
    policy = PlanPolicy(LiveModelClient(db, profile, budget_microusd=budget, phase="policy"))
    author_fixture, reviewer_fixture = PlanAuthor(db), FakeStageClient(db)
    sent = []
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "offers" in packet:
            role, response = "policy_selection", policy.answers[digest(packet)]
        elif packet.get("role") == "reviewer":
            role = "research_reviewer"
            assert packet["packet"]["target"]["kind"] == "experiment_plan"
            assert "author_claim" not in packet
            if unknown_review:
                sent.append({"role": role, "packet": deepcopy(packet)})
                raise FrameworkError("outcome_unknown", "The fixture loses the response after possible execution.")
            response = reviewer_fixture.response(packet)
        elif "experimental_materials" in packet:
            role, response = "policy_author_experiment_plan", author_fixture.response(packet)
        else:
            raise AssertionError("No audit, arbiter, implementation or experiment call is permitted: " + str(packet.keys()))
        sent.append({"role": role, "packet": deepcopy(packet)})
        return _raw(prepared, content=json.dumps(response), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    reviewer = Reviewer("independent-plan-reviewer", review_profile.model_family,
        hashlib.sha256(json.dumps(review_profile.model_dump(mode="json"), sort_keys=True).encode()).hexdigest(),
        LiveModelClient(db, review_profile, budget_microusd=budget, phase="research"))
    author = LiveModelClient(db, profile, budget_microusd=budget, phase="author")
    dispatcher = TracingDispatcher(db.path.parent, mode="live", experiment_clients={"experiment_plan": author}, reviewers=[reviewer])
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="live", budget_microusd=budget,
        config={"fixture_profiles": [profile.model_dump(mode="json"), review_profile.model_dump(mode="json")]})
    return loop, dispatcher, policy, sent, budget


def resume(db, loop, policy, dispatcher, budget):
    runtime = RuntimeService(db.conn)
    execution = runtime.get_execution(loop.execution_id)
    runtime.control(loop.execution_id, "resume", expected_control_revision=execution["control_revision"],
                    idempotency_key="resume-plan-" + str(execution["control_revision"]))
    return PolicyLoop(loop.db.path.parent, policy, dispatcher, mode="live", budget_microusd=budget,
                      run_id=loop.run_id, execution_id=loop.execution_id)


@pytest.mark.parametrize("interruption", [None, "author_saved", "review_committed"])
def test_plan_only_real_loop_single_review_and_receipt_recovery(research, monkeypatch, interruption):
    db, service, science, proposal, original = prepared_proposal(research, monkeypatch)
    original_run = dict(db.fetchone("SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1"))
    originals = [dict(r) for r in db.fetchall("SELECT * FROM calls ORDER BY rowid")]
    authorize_plan(db, service, science, proposal)
    loop, dispatcher, policy, sent, budget = make_loop(db, monkeypatch)
    real_complete, interrupted = PolicyLoop._complete_research_step, []
    def complete(instance, science_, step, decision, result, observation, **kwargs):
        def pause():
            interrupted.append(interruption)
            execution = instance.runtime.get_execution(instance.execution_id)
            instance.runtime.control(instance.execution_id, "pause", expected_control_revision=execution["control_revision"],
                idempotency_key="pause-plan-" + interruption, reason="Offline interruption fixture")
        if not interrupted and interruption == "review_committed" and decision.action == "review_version":
            pause()
            context = current_context(instance.db.conn)
            instance.runtime.assert_dispatch(instance.execution_id, context["owner_token"], context["control_revision"])
        value = real_complete(instance, science_, step, decision, result, observation, **kwargs)
        if not interrupted and interruption == "author_saved" and decision.action == "author_artifact":
            pause()
        return value
    monkeypatch.setattr(PolicyLoop, "_complete_research_step", complete)
    result = loop.run()
    if interruption:
        assert result["status"] == "paused", result
        saved = [dict(r) for r in db.fetchall("SELECT * FROM calls WHERE provider='live' ORDER BY rowid")]
        loop = resume(db, loop, policy, dispatcher, budget)
        result = loop.run()
        assert [dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (r["call_id"],))) for r in saved] == saved
    assert result["status"] == "plan_reviewed", result
    assert loop.run_id != original_run["policy_run_id"]
    assert dict(db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (original_run["policy_run_id"],))) == original_run
    assert [dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (r["call_id"],))) for r in originals] == originals
    assert policy.selected == ["author_artifact", "conclude"]
    assert [r["role"] for r in sent] == ["policy_selection", "policy_author_experiment_plan", "research_reviewer", "policy_selection"]
    plan = next(v for v in service.snapshot()["artifacts"] if v["kind"] == "experiment_plan")
    assert plan["eligibility"]["qualification"] == "eligible"
    assert plan["eligibility"]["required_reviewer_count"] == plan["eligibility"]["completed_reviewer_count"] == 1
    assert plan["dependencies"][0]["version_id"] == proposal["version_id"]
    step = dict(db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='review_version'", (loop.run_id,)))
    assert step["decision_job_id"] is None and step["audit_job_id"] is None
    assert not set(EXPERIMENT_ACTIONS) & {d["action"] for d in dispatcher.dispatched}
    assert not any(name[0].startswith("experiment_result") for name in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))


def test_unknown_plan_review_waits_and_does_not_buy_a_replacement(research, monkeypatch):
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    loop, dispatcher, policy, sent, budget = make_loop(db, monkeypatch, unknown_review=True)
    first = loop.run()
    assert first["status"] != "plan_reviewed"
    assert [s["role"] for s in sent].count("research_reviewer") == 1
    runtime = RuntimeService(db.conn)
    assert runtime.budget()["unknown_hold_microusd"] > 0
    originals = [dict(r) for r in db.fetchall("SELECT * FROM execution_operations ORDER BY rowid")]
    sent_before = len(sent)
    next_loop = resume(db, loop, policy, dispatcher, budget)
    second = next_loop.run()
    assert second["status"] != "plan_reviewed"
    assert len(sent) == sent_before
    assert [dict(r) for r in db.fetchall("SELECT * FROM execution_operations ORDER BY rowid")] == originals
    assert runtime.budget()["unknown_hold_microusd"] > 0


def test_plan_review_budget_failure_preserves_saved_draft_without_reauthoring(research, monkeypatch):
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    loop, _, policy, sent, _ = make_loop(db, monkeypatch, expensive_review=True)
    result = loop.run()
    assert result["status"] != "plan_reviewed"
    assert [s["role"] for s in sent] == ["policy_selection", "policy_author_experiment_plan"]
    assert policy.selected == ["author_artifact"]
    plan = next(v for v in service.snapshot()["artifacts"] if v["kind"] == "experiment_plan")
    assert plan["eligibility"]["qualification"] == "undetermined"
    assert not plan["eligibility"]["review_completed"]
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == 0


def test_plan_only_offer_catalog_excludes_execution_and_old_proposal_delivery(research, monkeypatch):
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    view = snapshot(db.conn, budget_microusd=100_000)
    offers = offers_from_view(view)
    assert any(o.enabled and o.action == "author_artifact" and o.artifact_kind == "experiment_plan" for o in offers)
    assert not any(o.enabled and o.action in EXPERIMENT_ACTIONS for o in offers)
    assert not any(o.enabled and o.action == "conclude" and o.operation in {"proposal_reviewed", "design_ready"} for o in offers)
