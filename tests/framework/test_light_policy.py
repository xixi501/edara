"""Policy tiers and unchanged-conclusion suppression use the production services."""
from copy import deepcopy

import pytest

from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.validator import requires_audit
from edara.framework.policy.light import remember_rejection
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.research_observation import snapshot
from edara.framework.research.policy import LIGHT_POLICY
from tests.framework.test_research_versions import research, idea_request


@pytest.mark.parametrize("action,status,expected", [
    ("admit_evidence", None, False), ("assess_evidence", None, False),
    ("author_artifact", None, False), ("review_version", None, False),
    ("select_candidate", None, False), ("conclude", "proposal_reviewed", False),
    ("conclude", "direction_abandoned", False), ("conclude", "technical_blocked", False),
    ("conclude", "inconclusive", True),
])
def test_light_action_audit_tiers(action, status, expected):
    decision = PolicyDecision(action=action, reason="A bounded research action.",
        parameters={"status": status} if status else {}, review_policy_version=LIGHT_POLICY)
    assert requires_audit(decision) is expected
    if action in {"author_artifact", "review_version", "select_candidate", "admit_evidence"}:
        assert requires_audit(decision.model_copy(update={"review_policy_version": None}))


def test_rejected_conclusion_survives_new_step_and_cosmetic_changes(research):
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(policy_version=LIGHT_POLICY),
        idempotency_key="light-fixture", execution_context={"source": "test", "actor": "fixture"})
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    view = snapshot(db.conn, budget_microusd=100_000)
    decision = PolicyDecision(action="conclude", reason="No useful next action was claimed.",
        parameters={"status": "inconclusive", "scope": "A bounded search"}, review_policy_version=LIGHT_POLICY)
    remember_rejection(db.conn, decision, view, "audit_revise", step_id="rejected-original-step")
    again = snapshot(db.conn, budget_microusd=100_000)
    ending = next(o for o in offers_from_view(again) if o.action == "conclude" and o.operation == "inconclusive")
    assert not ending.enabled and "unchanged_conclusion_rejected" in ending.blocking_reasons
    cosmetic = deepcopy(again)
    cosmetic.update(observation_id="new-step", focus={"version_id": "cosmetic-focus"})
    assert not next(o for o in offers_from_view(cosmetic) if o.operation == "inconclusive").enabled
    service.create_version(idea_request(contract))
    changed = snapshot(db.conn, budget_microusd=100_000)
    assert next(o for o in offers_from_view(changed) if o.operation == "inconclusive").enabled


@pytest.mark.parametrize("seeds", [0, 3])
def test_new_bootstrap_uses_light_strategy_with_optional_seeds(tmp_path, seeds, monkeypatch):
    from edara.framework.policy.bootstrap import bootstrap
    from tests.framework.test_policy_offer_integration import BootstrapResponse, SOURCE, TOPIC
    def no_network(*args, **kwargs):
        raise AssertionError("Offline startup must not contact external services")
    monkeypatch.setattr("httpx.Client.request", no_network)
    files = []
    for index in range(seeds):
        source = tmp_path / f"seed-{index}.md"
        source.write_text(SOURCE + f"\nFixture identifier: {index}\n", encoding="utf-8")
        files.append(source)
    result = bootstrap(tmp_path / "topics", TOPIC, files=files, mode="fake", budget_microusd=100_000,
        min_papers=1, max_papers=3, planner_factory=lambda db, budget: BootstrapResponse(db),
        audit_factory=lambda db, budget: BootstrapResponse(db), require_supplementary_search=True)
    assert result["status"] == "bootstrapped"
    assert result["review_policy_version"] == LIGHT_POLICY
    assert len(result["seed_documents"]) == seeds
    assert result["mandate"]["require_supplementary_search"]
    assert not set(result["mandate"]["allowed_artifact_kinds"]) - {"idea", "method", "proposal"}


def test_source_read_uses_original_policy_authorization_without_audit(tmp_path, monkeypatch):
    from pathlib import Path
    import json
    from tests.framework.test_policy_offer_integration import prepare, SearchResponse, choose_work
    from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
    def no_network(*args, **kwargs):
        raise AssertionError("Fixture source reading must not use real HTTP")
    monkeypatch.setattr("httpx.Client.request", no_network)
    monkeypatch.setattr("httpx.AsyncClient.request", no_network)
    db, _, boot = prepare(tmp_path, require_supplementary_search=True)
    try:
        policy = ObservingPolicy(lambda view: choose_work(view, source_kind="reference"))
        result, dispatcher = run_policy(db, policy, steps=2, scout_search=SearchResponse(),
            supplement_document=Path(boot["fixture_source"]))
        assert [d["action"] for d in dispatcher.dispatched] == ["seek_evidence", "admit_evidence"]
        assert not policy.audited
        assert db.fetchone("SELECT COUNT(*) n FROM evidence WHERE status='admitted'")["n"] > 0
        source_job = db.fetchone("SELECT result FROM jobs WHERE kind='policy_admit_evidence' AND phase='policy_actions'")
        source = json.loads(source_job["result"])
        assert source["status"] == "admitted"
        assert result["run_requirements"]["search_completed"]
        assert not result["run_requirements"]["completed"]
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='policy_audit'")["n"] == 0
    finally:
        db.close()


def test_early_stop_audit_cannot_demand_eligible_abandoned_idea(research):
    from edara.framework.policy.audit import build_audit_packet, compile_audit
    from edara.framework.domain.contracts import FrameworkError
    from tests.framework.test_policy_research_loop import decision_for, selection_for
    from edara.framework.policy.offers import compile_selection
    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(policy_version=LIGHT_POLICY),
        idempotency_key="light-fixture", execution_context={"source": "test", "actor": "fixture"})
    service.create_version(idea_request(contract))
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    view = snapshot(db.conn, budget_microusd=100_000)
    choice = decision_for(view, "conclude", parameters={"status": "inconclusive", "scope": "A bounded direction",
        "alternatives": ["A different evidential approach remains untested."]})
    offers = offers_from_view(view)
    selection = selection_for([o.model_dump(mode="json") for o in offers], choice)
    decision = compile_selection(next(o for o in offers if o.offer_id == selection.offer_id), selection)
    packet = build_audit_packet(decision, view)
    assert packet["reference_rules"]["prerequisite_refs"]["eligible"] == []
    target = next(k for k,v in packet["references"].items() if v["kind"] == "version")
    with pytest.raises(FrameworkError, match="declared reference type"):
        compile_audit({"verdict": "approve", "risk": "low", "reason": "The report can disclose unresolved issues.",
            "prerequisites": [{"condition": "eligible", "reference": target}]}, decision, view)


def test_review_action_resume_keeps_invalid_first_slot_and_runs_unstarted_slots(research, monkeypatch):
    import json
    from types import SimpleNamespace
    from edara.framework.execution.context import execution_scope, job_scope, current_context
    from edara.framework.execution.service import RuntimeService, RuntimeControlError
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.research.fake import fake_reviewers
    from edara.framework.research import reviews as engine
    from tests.framework.test_research_versions import approve, promotion

    db, service, contract = research
    service.apply_review_policy(service.review_policy_preview(), idempotency_key="light-resume",
        execution_context={"source": "test", "actor": "fixture"})
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    context = {"source": "test", "actor": "fixture-author"}
    method = service.create_version({"artifact_id": "resume-method", "kind": "method", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [idea["version_id"]],
        "idempotency_key": "resume-method", "reason": "Define the prospective comparison", "execution_context": context,
        "payload": {"title": "Bounded method", "steps": ["Assign comparable units to the declared conditions."],
                    "validation": ["Compare the declared observation units."], "required_evidence": ["e1"]}})
    approve(db, service, method)
    proposal = service.create_version({"artifact_id": "resume-proposal", "kind": "proposal", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [method["version_id"]],
        "idempotency_key": "resume-proposal", "reason": "Present the bounded design", "execution_context": context,
        "payload": {"title": "Prospective comparison", "problem": "The contrast is unresolved.", "gap": "A comparison is needed.",
                    "idea": "Measure the declared contrast.", "method": method["payload"]["steps"],
                    "validation": method["payload"]["validation"], "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "problem", "text": "A bounded source motivates a prospective design.", "evidence_ids": ["e1"]}]}})
    suite = fake_reviewers(db)
    suite[0].client.response = lambda _: {"items": {}}
    dispatcher = SimpleNamespace(reviewers=suite, arbiter=None, mode="fake", execution_context={}, requirements=[])
    actions = ResearchActions(dispatcher, db)
    value = {"action": "review_version", "target_version": proposal["version_id"], "expected_head": proposal["version_id"],
             "contract_version": contract["version_id"], "expected_selection_revision": service.selection_revision(),
             "budget_microusd": 100_000}
    original_perform = engine._perform

    def pause_after_saved_first(db, bundle, reviewer, **kwargs):
        original_perform(db, bundle, reviewer, **kwargs)
        if reviewer.reviewer_id == suite[0].reviewer_id:
            current = current_context(db.conn)
            RuntimeService(db.conn).control(current["execution_id"], "pause",
                expected_control_revision=current["control_revision"], idempotency_key="pause-after-invalid-review",
                reason="Pause after the first response has been preserved")
            raise RuntimeControlError("runtime_paused", "Fixture pause before the other independent reviewers")

    monkeypatch.setattr(engine, "_perform", pause_after_saved_first)
    with pytest.raises(RuntimeControlError, match="Fixture pause"):
        with execution_scope(db, kind="review-action", config={"mode": "fake"}, budget_microusd=100_000) as execution:
            execution_id = execution["execution_id"]
            job = start_job(db, kind="policy_review_version", phase="policy_actions", payload={"decision": value})
            dispatcher.execution_context = {"source": "system", "actor": "fixture", "execution_id": execution_id}
            with job_scope(db, job):
                actions._review_version(value, job)
    bundle_id = service.eligibility(proposal["version_id"])["review_bundle_id"]
    first = dict(db.fetchone("SELECT * FROM research_review_attempts WHERE bundle_id=?", (bundle_id,)))
    original_call = dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (json.loads(first["call_ids_json"])[0],)))
    assert len(engine.get_bundle(db.conn, bundle_id)["attempts"]) == 1
    assert not engine.evaluate_bundle(db.conn, bundle_id)["review_completed"]
    monkeypatch.setattr(engine, "_perform", original_perform)
    runtime = RuntimeService(db.conn)
    paused = runtime.get_execution(execution_id)
    runtime.control(execution_id, "resume", expected_control_revision=paused["control_revision"],
        idempotency_key="resume-independent-review-slots", reason="Continue the two still-unstarted independent slots")
    with execution_scope(db, kind="review-action", execution_id=execution_id, budget_microusd=100_000):
        with job_scope(db, job):
            result = actions._review_version(value, job)
    assert result["review_status"] == "unavailable"
    assessment = engine.evaluate_bundle(db.conn, bundle_id)
    assert assessment["completed_reviewers"] == 2 and not assessment["review_completed"]
    assert len(engine.get_bundle(db.conn, bundle_id)["attempts"]) == 3
    assert dict(db.fetchone("SELECT * FROM research_review_attempts WHERE attempt_id=?", (first["attempt_id"],))) == first
    assert dict(db.fetchone("SELECT * FROM calls WHERE call_id=?", (original_call["call_id"],))) == original_call
    assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE job_id=?", (first["job_id"],))["n"] == 1
