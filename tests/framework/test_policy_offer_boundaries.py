"""Paid-request preparation and free raw recovery through the real v2 loop."""
from __future__ import annotations

import hashlib
import json

import pytest

from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.actions import ResearchActions
from edara.framework.policy.authoring import AUTHOR_SYSTEM
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.models import AuditDecision
from edara.framework.policy.offers import compile_selection, offers_from_view
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.selection_packet import task_schema
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.operations import OperationService
from edara.framework.execution.store import canonical
from edara.framework.research.reviews import Reviewer, REVIEW_SYSTEM
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.service import ResearchService
from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import (
    ObservingPolicy, PacketAuthor, TracingDispatcher, choose_design_action,
    decision_for, seed_design_problems, selection_for,
)
from tests.framework.test_research_recovery import FixtureCrash
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def method_setup(research):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    seed_design_problems(db, service, contract, idea)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake")
    view = snapshot(db.conn, budget_microusd=100_000)
    offers = offers_from_view(view)
    selection = selection_for([o.model_dump(mode="json") for o in offers], choose_design_action(view))
    decision = compile_selection(next(o for o in offers if o.offer_id == selection.offer_id), selection)
    packet = ResearchActions(dispatcher, db)._author_packet(decision.model_dump(mode="json"))
    return db, service, packet


def test_real_policy_model_receives_public_offer_schemas_and_returns_catalog_aliases(research):
    db, _, contract = research
    from edara.framework.policy.science import PolicyScienceService
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    view = snapshot(db.conn, budget_microusd=100_000)
    offers = offers_from_view(view)
    requests = []

    class ModelResponse:
        def complete_json(self, system, user, *, job_id, kind):
            request = json.loads(user)
            requests.append(request)
            assert kind == "policy_selection" and "research_task" in system
            selected = next(o for o in request["offers"] if o["action"] == "author_artifact" and o["operation"] == "create")
            refs = request["references"]
            return {"offer_id": selected["offer_id"], "reason": "Test a prospective contrast grounded in the supplied observations.",
                "research_task": {"problem_refs": [a for a, r in refs.items() if r["kind"] == "problem"][:1],
                    "evidence_refs": [a for a, r in refs.items() if r["kind"] == "evidence"],
                    "change": "Define matched observation units for the prospective contrast.",
                    "expected_information": "Whether the proposed contrast has an explicit falsifier.",
                    "approach": "Compare the same budget under the declared allocation conditions.",
                    "motivation": {"claim": "The observations leave a bounded contrast untested.",
                        "reason": "Source observations motivate a prospective comparison, not its conclusion.",
                        "rq_refs": [a for a, r in refs.items() if r["kind"] == "rq"][:1]}}}

    selected = PolicyModel(ModelResponse()).select([o.model_dump(mode="json") for o in offers], view, job_id="fixture-selection")
    decision = compile_selection(next(o for o in offers if o.offer_id == selected.offer_id), selected)
    assert decision.problem_ids and decision.evidence_refs
    assert all("id" not in entry for entry in requests[0]["references"].values())
    assert all("target_ref" in o and "parent_refs" in o and isinstance(task_schema(requests[0], o), dict)
               for o in requests[0]["offers"])
    assert all(not {"target_version", "expected_head", "catalog"} & set(o) for o in requests[0]["offers"])


def test_author_quote_includes_final_audit_requirement_and_blocks_before_scientific_admission(research, monkeypatch):
    db, service, packet = method_setup(research)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    quoted = []

    class QuotedAuthor(LiveModelClient):
        def prepare_json(self, system, user, **kwargs):
            prepared = super().prepare_json(system, user, **kwargs)
            quoted.append((json.loads(user), prepared.quote.cost_bound_microusd))
            return prepared

    author = QuotedAuthor(db, profile, budget_microusd=100_000)
    budget = author.prepare_json(AUTHOR_SYSTEM, json.dumps(packet, ensure_ascii=False, sort_keys=True), kind="policy_author_method").quote.cost_bound_microusd
    quoted.clear()
    requirement = "Preserve the following source-bound limitations: " + "The declared unit and budget must remain explicit. " * 100
    policy = ObservingPolicy(choose_design_action, audit=lambda *_: AuditDecision(
        verdict="approve", reason="The prospective method must retain the stated limitations.",
        output_requirements=({"text": requirement, "required_by": "method_to_proposal"},)))
    sends = []
    async def never_send(prepared, configured):
        sends.append(prepared)
        raise AssertionError("The final audited packet exceeds the authorized budget")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", never_send)
    dispatcher = TracingDispatcher(db.path.parent, mode="fake", p2_clients={"method": author})
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=budget, config={"fixture_model_config": profile.model_dump(mode="json")}).run()
    assert result["status"] == "paused_budget", result
    assert sends == []
    assert quoted and quoted[-1][1] > budget
    assert any(item["text"] == requirement for item in quoted[-1][0]["requirements"])
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions")["n"] == 0
    assert not any(v["kind"] == "method" for v in service.snapshot()["artifacts"])


def test_three_reviewer_quotes_are_checked_together_before_any_transport(research, monkeypatch):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    seed_design_problems(db, service, contract, idea)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    profile_hash = hashlib.sha256(json.dumps(profile.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    suite = [Reviewer("budget-reviewer-" + str(i), "deepseek", profile_hash,
                      LiveModelClient(db, profile, budget_microusd=100_000, phase="research_review")) for i in range(4)]
    request = canonical({"stage": "idea", "packet": service.review_packet(idea["version_id"]), "role": "reviewer"})
    quote = suite[0].client.prepare_json(REVIEW_SYSTEM, request, kind="research_reviewer").quote.cost_bound_microusd
    sends = []
    async def never_send(prepared, configured):
        sends.append(prepared)
        raise AssertionError("All three independent initial opinions must fit before the first send")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", never_send)
    policy = ObservingPolicy(lambda v: decision_for(v, "review_version", target=v["candidates"][0]))
    dispatcher = TracingDispatcher(db.path.parent, mode="live", reviewers=suite[:3], arbiter=suite[3])
    result = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=quote * 2, config={"fixture_model_config": profile.model_dump(mode="json")}).run()
    assert result["status"] == "paused_budget", result
    assert sends == []
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='research_reviewer'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions")["n"] == 0
    assert service.eligibility(idea["version_id"])["qualification"] != "eligible"


@pytest.mark.parametrize("remove_credential", [False, True])
def test_saved_author_raw_recovers_at_zero_available_budget_without_new_reservation_or_send(research, monkeypatch, remove_credential):
    db, service, packet = method_setup(research)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    author = LiveModelClient(db, profile, budget_microusd=100_000, phase="p2")
    budget = author.prepare_json(AUTHOR_SYSTEM, json.dumps(packet, ensure_ascii=False, sort_keys=True), kind="policy_author_method").quote.cost_bound_microusd
    sends = []
    async def send(prepared, configured):
        sends.append(prepared.request_fingerprint)
        response = PacketAuthor(db).response(json.loads(prepared.body["messages"][-1]["content"]))
        return _raw(prepared, usage=False, content=json.dumps(response))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    policy = ObservingPolicy(choose_design_action)
    # The selector remains an explicit fixture; the actual author's live resource
    # preflight must also permit local raw consumption without a credential.
    dispatcher = TracingDispatcher(db.path.parent, mode="live", p2_clients={"method": author})
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=budget, config={"fixture_model_config": profile.model_dump(mode="json")})
    original = ResearchService.create_version
    def interrupt(service, request):
        value = request.model_dump(mode="json") if hasattr(request, "model_dump") else request
        if value["kind"] == "method":
            assert RuntimeService(service.conn).budget()["available_microusd"] == 0
            raise FixtureCrash("Complete source-bound raw is saved; version commit has not happened")
        return original(service, request)
    with monkeypatch.context() as crash:
        crash.setattr(ResearchService, "create_version", interrupt)
        with pytest.raises(FixtureCrash):
            loop.run()
    runtime = RuntimeService(db.conn)
    state = runtime.get_execution(loop.execution_id)
    before = runtime.budget()
    raw_before = dict(db.fetchone("SELECT * FROM execution_raw_responses"))
    assert before["available_microusd"] == 0 and before["unknown_hold_microusd"] == budget
    runtime.control(loop.execution_id, "resume", expected_control_revision=state["control_revision"],
        idempotency_key="resume-zero-budget-raw", reason="Consume only the captured response; do not buy more work.")
    if remove_credential:
        monkeypatch.delenv(profile.credential_env)
    restored = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert restored["status"] == "paused_budget", restored
    assert len(sends) == 1 and len(policy.observations) == len(policy.audited) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses")) == raw_before
    assert runtime.budget() == before
    assert any(v["kind"] == "method" for v in service.snapshot()["artifacts"])


def test_all_reviewer_raws_resume_locally_without_budget_or_credential(research, monkeypatch):
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    seed_design_problems(db, service, contract, idea)
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    profile_hash = hashlib.sha256(json.dumps(profile.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    suite = [Reviewer("raw-reviewer-" + str(i), "deepseek", profile_hash,
        LiveModelClient(db, profile, budget_microusd=100_000, phase="research_review")) for i in range(4)]
    request = canonical({"stage": "idea", "packet": service.review_packet(idea["version_id"]), "role": "reviewer"})
    budget = suite[0].client.prepare_json(REVIEW_SYSTEM, request, kind="research_reviewer").quote.cost_bound_microusd * 3
    sends = []
    async def send(prepared, configured):
        sends.append(prepared.request_fingerprint)
        output = FakeStageClient(db).response(json.loads(prepared.body["messages"][-1]["content"]))
        return _raw(prepared, usage=False, content=json.dumps(output))
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    policy = ObservingPolicy(lambda v: decision_for(v, "review_version", target=v["candidates"][0]))
    dispatcher = TracingDispatcher(db.path.parent, mode="live", reviewers=suite[:3], arbiter=suite[3])
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, budget_microusd=budget, config={"fixture_model_config": profile.model_dump(mode="json")})
    process = OperationService.process_saved
    def interrupt(service, operation_id, *args, **kwargs):
        if len(sends) == 3:
            assert service.get(operation_id)["raw"] is not None
            raise FixtureCrash("All three independent responses are captured; the last needs local parsing")
        return process(service, operation_id, *args, **kwargs)
    with monkeypatch.context() as crash:
        crash.setattr(OperationService, "process_saved", interrupt)
        with pytest.raises(FixtureCrash):
            loop.run()
    runtime = RuntimeService(db.conn)
    state = runtime.get_execution(loop.execution_id)
    before = runtime.budget()
    raw_before = [dict(row) for row in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")]
    assert len(sends) == len(raw_before) == 3
    assert before["available_microusd"] == 0 and before["unknown_hold_microusd"] == budget
    runtime.control(loop.execution_id, "resume", expected_control_revision=state["control_revision"],
        idempotency_key="resume-captured-reviews", reason="Parse the captured opinions without new reviewer calls.")
    monkeypatch.delenv(profile.credential_env)
    restored = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
        max_steps=1, run_id=loop.run_id, execution_id=loop.execution_id).run()
    assert restored["status"] == "paused_budget", restored
    assert len(sends) == 3 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3
    assert runtime.budget() == before
    assert [dict(row) for row in db.fetchall("SELECT * FROM execution_raw_responses ORDER BY rowid")] == raw_before
    assert service.eligibility(idea["version_id"])["qualification"] == "eligible"
