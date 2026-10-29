"""Plan-only Review uses real R1 records and the existing author routing ledger."""
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.author_review import ROUTING, active, pending
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.policy import LEGACY_POLICY, LIGHT_POLICY, PLAN_POLICY, stage_policy
from edara.framework.research.reviews import Reviewer, get_bundle, run_bundle
from tests.framework.test_author_review_routing import saved_author
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def adopt(service, policy=PLAN_POLICY, key="plan-policy"):
    preview = service.review_policy_preview(policy, author_review_routing=ROUTING)
    return service.apply_review_policy(preview, idempotency_key=key,
        execution_context={"source": "test", "actor": "user-authorized-policy-change"})


def proposal_chain(research):
    db, service, contract = research
    adopt(service, LIGHT_POLICY, "light-design-policy")
    idea = service.create_version(idea_request(contract))
    approve(db, service, idea)
    service.promote(promotion(service, idea))
    method = service.create_version({"artifact_id": "method", "kind": "method", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [idea["version_id"]],
        "idempotency_key": "method", "reason": "Specify the exact selected contrast",
        "execution_context": {"source": "test", "actor": "method-author"},
        "payload": {"title": "Contrast method", "steps": ["Assign paired units to conditions"],
                    "validation": ["Compare the declared outcome"], "required_evidence": ["e1"]}})
    approve(db, service, method)
    proposal = service.create_version({"artifact_id": "proposal", "kind": "proposal", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [method["version_id"]],
        "idempotency_key": "proposal", "reason": "Describe the reviewed contrast",
        "execution_context": {"source": "test", "actor": "proposal-author"},
        "payload": {"title": "Prospective contrast", "problem": "The contrast is unresolved", "gap": "No controlled contrast",
                    "idea": "Measure two conditions", "method": method["payload"]["steps"],
                    "validation": method["payload"]["validation"], "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "problem", "text": "A bounded observation motivates the design", "evidence_ids": ["e1"]}]}})
    approve(db, service, proposal)
    return proposal


def plan_version(research, proposal, *, human=False):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"])
    # This fixture isolates R1 from the separately tested human authorization API.
    with db.transaction():
        mandate = science._save_mandate({**{k: v for k, v in mandate.items()
            if k not in {"version_id", "mandate_version", "created_at", "previous_version"}},
            "target_stage": "experiment_plan", "allowed_artifact_kinds": ["experiment_plan"]}, mandate["version_id"])
    payload = PlanAuthor(db).response({"upstream": [proposal], "mandate_version": mandate["version_id"],
                                      "experimental_materials": {"target_rq_ids": ["rq-1"]}})
    return service.create_version({"artifact_id": "plan", "kind": "experiment_plan", "payload": payload,
        "expected_head": None, "topic_contract_version": contract["version_id"],
        "dependency_version_ids": [proposal["version_id"]], "idempotency_key": "plan",
        "reason": "Freeze the delegated prospective plan", "execution_context": {
            "source": "human" if human else "test", "actor": "plan-author"}})


def queue(service, plan, reviewers, arbiter=None):
    policy = service.review_policy(plan["version_id"], reviewers=[r.descriptor() for r in reviewers],
                                   arbiter=arbiter.descriptor() if arbiter else None)
    bundle = service.prepare_review({"version_id": plan["version_id"], "expected_head": plan["version_id"],
        "expected_topic_contract_version": plan["topic_contract_version"], "idempotency_key": "plan-review", "mode": "fake",
        "execution_context": {"source": "test", "actor": "review-operator"}}, policy)
    return bundle


@pytest.mark.parametrize("stage,count,effective", [("idea", 1, LIGHT_POLICY), ("method", 1, LIGHT_POLICY),
    ("proposal", 3, LIGHT_POLICY), ("experiment_plan", 1, PLAN_POLICY),
    ("result_assessment", 3, LEGACY_POLICY), ("study_synthesis", 3, LEGACY_POLICY)])
def test_plan_selector_is_stage_scoped(stage, count, effective):
    policy = stage_policy(stage, PLAN_POLICY)
    assert policy["required_reviewers"] == count and policy["policy_version"] == effective
    assert policy["auto_arbitrate"] is (effective == LEGACY_POLICY)
    assert stage_policy("experiment_plan", LIGHT_POLICY)["required_reviewers"] == 3


def test_adoption_preserves_existing_proposal_binding_reviews_and_costs(research):
    db, service, _ = research
    proposal = proposal_chain(research)
    binding = service.review_binding(proposal["version_id"])
    qualification = service.eligibility(proposal["version_id"])
    originals = [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_bundles")]
    calls = [tuple(r) for r in db.conn.execute("SELECT * FROM calls")]
    preview = service.review_policy_preview(PLAN_POLICY, author_review_routing=ROUTING)
    assert preview["assessments"] == [] and preview["model_calls_required"] == 0
    adopt(service)
    assert active(db.conn)
    assert service.review_binding(proposal["version_id"]) == binding
    assert service.eligibility(proposal["version_id"]) == qualification
    assert [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_bundles")] == originals
    assert [tuple(r) for r in db.conn.execute("SELECT * FROM calls")] == calls


@pytest.mark.parametrize("criterion,verdict,eligible", [("consistency", "partial", True),
    ("experimental_design", "partial", False), ("constraints", "misaligned", False)])
def test_plan_single_review_retains_findings_and_never_arbitrates(research, criterion, verdict, eligible):
    db, service, _ = research
    proposal = proposal_chain(research)
    adopt(service)
    plan = plan_version(research, proposal)
    saved_author(db, plan)
    assert pending(db.conn, service)[0]["version_id"] == plan["version_id"]
    suite = fake_reviewers(db, overrides={criterion: verdict})
    candidate = fake_reviewers(db)[0]
    arbiter = Reviewer("unused-arbiter", candidate.model_family, candidate.config_hash, candidate.client)
    count = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    bundle = queue(service, plan, suite, arbiter)
    assert len(bundle["policy"]["reviewers"]) == 1
    assert bundle["policy"]["arbiter"] is None and bundle["policy"]["auto_arbitrate"] is False
    result = run_bundle(db, bundle["bundle_id"], suite, arbiter)
    qualification = service.eligibility(plan["version_id"])
    assert (qualification["qualification"] == "eligible") is eligible
    assert result["completed_reviewers"] == 1 and result["review_completed"]
    assert result["items"][criterion]["votes"][0]["verdict"] == verdict
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == count + 1
    assert not arbiter.client.requests and not suite[1].client.requests
    packet = suite[0].client.requests[0]["packet"]
    assert packet["topic"]["required_rq_ids"] == ["rq-1"]
    assert [v["version_id"] for v in packet["upstream"]] == [proposal["version_id"]]
    assert "reviews" not in packet and "author_response" not in packet
    assert pending(db.conn, service) == []
    run_bundle(db, bundle["bundle_id"], suite, arbiter)
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == count + 1


def test_plan_unknown_slot_remains_pending_without_resend(research):
    db, service, _ = research
    proposal = proposal_chain(research)
    adopt(service)
    plan = plan_version(research, proposal)
    saved_author(db, plan)
    suite = fake_reviewers(db)
    original = suite[0].client.complete_json
    def unknown(system, user, **kwargs):
        original(system, user, **kwargs)
        db.execute("UPDATE calls SET phase='unknown',response_json=NULL WHERE job_id=?", (kwargs["job_id"],))
        db.conn.commit()
        raise FrameworkError("outcome_unknown", "Fixture transport outcome is unknown")
    suite[0].client.complete_json = unknown
    bundle = queue(service, plan, suite)
    run_bundle(db, bundle["bundle_id"], suite)
    assert get_bundle(db.conn, bundle["bundle_id"])["attempts"][0]["status"] == "unknown"
    assert pending(db.conn, service)[0]["version_id"] == plan["version_id"]
    run_bundle(db, bundle["bundle_id"], suite)
    assert len(suite[0].client.requests) == 1
    assert not suite[1].client.requests


def test_manual_plan_does_not_schedule_a_paid_review(research):
    db, service, _ = research
    proposal = proposal_chain(research)
    adopt(service)
    plan = plan_version(research, proposal, human=True)
    saved_author(db, plan)
    assert pending(db.conn, service) == []


def test_legacy_plan_cannot_be_silently_reassessed_as_single_review(research):
    db, service, _ = research
    proposal = proposal_chain(research)
    plan = plan_version(research, proposal)
    original = approve(db, service, plan)
    assert original["required_reviewer_count"] == 3
    rows = [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_bundles")]
    before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    preview = service.review_policy_preview(PLAN_POLICY, author_review_routing=ROUTING)
    assert not preview["applicable"] and "plan_policy_migration_required" in preview["blocking_reasons"]
    with pytest.raises(FrameworkError, match="plan_policy_migration_required"):
        adopt(service)
    assert service.eligibility(plan["version_id"]) == original
    assert [tuple(r) for r in db.conn.execute("SELECT * FROM research_review_bundles")] == rows
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == before


def test_plan_reviewer_cannot_be_its_author(research):
    db, service, _ = research
    proposal = proposal_chain(research)
    adopt(service)
    plan = plan_version(research, proposal)
    reviewer = fake_reviewers(db)[0]
    same = Reviewer("plan-author", reviewer.model_family, reviewer.config_hash, reviewer.client)
    with pytest.raises(FrameworkError) as error:
        queue(service, plan, [same])
    assert error.value.code == "review_independence"
