from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.models import ExecutionContext, ReviewRequest
from edara.framework.research.policy import LEGACY_POLICY, LIGHT_POLICY, active_policy
from edara.framework.research.reviews import create_bundle, get_bundle, run_bundle
from edara.framework.research import reviews as review_engine
from tests.framework.test_research_reviews import db, _inputs
from tests.framework.test_research_versions import research, idea_request, approve


def enable(service, key="light-policy"):
    return service.apply_review_policy(service.review_policy_preview(), idempotency_key=key,
        execution_context=ExecutionContext(source="test", actor="user-authorized-policy-change"))


def queue_light(db, stage, reviewers=None):
    reviewers, packet, binding, policy = _inputs(db, stage=stage, reviewers=reviewers)
    count = 1 if stage in {"idea", "method"} else 3
    policy.update(policy_version=LIGHT_POLICY, reviewers=policy["reviewers"][:count])
    binding["policy_version"] = LIGHT_POLICY
    bundle = create_bundle(db.conn, binding=binding, packet=packet, stage=stage, policy=policy)
    return bundle, reviewers


@pytest.mark.parametrize("stage,count", [("idea", 1), ("method", 1), ("proposal", 3)])
def test_light_stage_count_and_independent_calls(db, stage, count):
    bundle, reviewers = queue_light(db, stage)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "pass"
    assert result["required_reviewers"] == result["completed_reviewers"] == count
    assert result["review_completed"] is True
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == count
    assert run_bundle(db, bundle, reviewers) == result


@pytest.mark.parametrize("criterion,verdict,blocked", [
    ("falsifiability", "partial", False), ("consistency", "partial", False),
    ("requirement:gap-disclosure", "partial", False),
    ("constraints", "partial", True), ("grounding", "insufficient", True),
    ("rq:primary", "misaligned", True), ("consistency", "misaligned", True),
])
def test_only_core_idea_findings_block_without_rewriting_votes(db, criterion, verdict, blocked):
    bundle, reviewers = queue_light(db, "idea", fake_reviewers(db, overrides={criterion: verdict}))
    result = run_bundle(db, bundle, reviewers)
    assert (result["status"] != "pass") is blocked
    assert result["items"][criterion]["votes"][0]["verdict"] == verdict
    assert result["items"][criterion]["votes"][0]["required_changes"]
    if not blocked:
        assert result["advisory_findings"][0]["status"] == "open"
    assert result["review_completed"] is True


def test_proposal_disagreement_completes_review_without_scientific_pass(db):
    reviewers = fake_reviewers(db)
    reviewers[0].client.overrides["fidelity"] = "partial"
    bundle, reviewers = queue_light(db, "proposal", reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["review_completed"] is True
    assert result["status"] == "needs_revision"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 3
    assert get_bundle(db.conn, bundle)["status"] == "done"


def test_invalid_slot_does_not_prevent_other_independent_reviews_or_count_as_complete(db):
    reviewers = fake_reviewers(db)
    reviewers[0].client.response = lambda _: {"items": {}}
    bundle, reviewers = queue_light(db, "proposal", reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["completed_reviewers"] == 2
    assert result["review_completed"] is False
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 3
    run_bundle(db, bundle, reviewers)
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 3


def test_empty_workspace_explicit_policy_switch_is_read_only_until_apply(research):
    db, service, _ = research
    assert active_policy(db.conn) == LEGACY_POLICY
    before = db.conn.total_changes
    preview = service.review_policy_preview()
    assert preview["status"] == "ready"
    assert db.conn.total_changes == before
    result = enable(service)
    assert result["status"] == "applied"
    assert active_policy(db.conn) == LIGHT_POLICY
    assert service.snapshot()["review_policy_version"] == LIGHT_POLICY
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0


def test_service_uses_one_configured_reviewer_and_preserves_advisory(research):
    db, service, contract = research
    enable(service)
    version = service.create_version(idea_request(contract))
    result = approve(db, service, version, overrides={"falsifiability": "partial"})
    assert result["qualification"] == "eligible"
    assert result["required_reviewer_count"] == result["completed_reviewer_count"] == 1
    assert result["advisory_findings"][0]["criterion"] == "falsifiability"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 1


def test_old_bundle_reassessment_is_append_only_and_never_rebuys(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    old = approve(db, service, version, overrides={"falsifiability": "partial"})
    assert old["qualification"] == "ineligible"
    original = dict(db.fetchone("SELECT * FROM research_review_bundles WHERE bundle_id=?", (old["review_bundle_id"],)))
    calls = [dict(row) for row in db.fetchall("SELECT * FROM events WHERE kind='fake_call' ORDER BY event_id")]
    preview = service.review_policy_preview()
    assert len(preview["assessments"]) == 1
    result = service.apply_review_policy(preview, idempotency_key="adopt-existing-review",
        execution_context=ExecutionContext(source="test", actor="user-authorized-policy-change"))
    assert service.apply_review_policy(preview, idempotency_key="adopt-existing-review",
        execution_context=ExecutionContext(source="test", actor="user-authorized-policy-change")) == result
    current = service.eligibility(version["version_id"])
    assert current["qualification"] == "eligible"
    assert current["policy_assessment_receipt"]
    assert dict(db.fetchone("SELECT * FROM research_review_bundles WHERE bundle_id=?", (old["review_bundle_id"],))) == original
    assert [dict(row) for row in db.fetchall("SELECT * FROM events WHERE kind='fake_call' ORDER BY event_id")] == calls
    assert current["advisory_findings"][0]["votes"][0]["verdict"] == "partial"


def test_policy_switch_retains_other_already_saved_core_objection(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    reviewers = fake_reviewers(db)
    reviewers[1].client.overrides["constraints"] = "misaligned"
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="old-review", mode="fake",
        execution_context=ExecutionContext(source="test", actor="reader")), policy)
    run_bundle(db, bundle["bundle_id"], reviewers)
    enable(service)
    assert service.eligibility(version["version_id"])["qualification"] == "ineligible"
    assert "constraints" in service.eligibility(version["version_id"])["blocking_reasons"]


def test_policy_preview_conflicts_with_concurrent_scientific_edit(research):
    db, service, contract = research
    preview = service.review_policy_preview()
    service.create_version(idea_request(contract))
    with pytest.raises(FrameworkError) as error:
        service.apply_review_policy(preview, idempotency_key="stale-policy", execution_context={"source": "test", "actor": "user"})
    assert error.value.code == "stale_snapshot"
    assert active_policy(db.conn) == LEGACY_POLICY


def test_policy_switch_cannot_replace_an_invalid_paid_first_slot(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    reviewers = fake_reviewers(db)
    reviewers[0].client.response = lambda _: {"items": {}}
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    request = ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="bad-old-review", mode="fake",
        execution_context=ExecutionContext(source="test", actor="reader"))
    bundle = service.prepare_review(request, policy)
    run_bundle(db, bundle["bundle_id"], reviewers)
    enable(service)
    assert service.eligibility(version["version_id"])["review_bundle_id"] == bundle["bundle_id"]
    new_policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    with pytest.raises(FrameworkError) as error:
        service.prepare_review(request.model_copy(update={"idempotency_key": "cannot-rebuy"}), new_policy)
    assert error.value.code == "review_recovery_required"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 1


def test_short_reference_preserves_raw_and_normalizes_consumer_payload(research):
    db, service, contract = research
    enable(service)
    version = service.create_version(idea_request(contract))
    reviewers = fake_reviewers(db)
    original_response = reviewers[0].client.response

    def short_references(request):
        value = original_response(request)
        alias = next(key for key, item in request["packet"]["reference_catalog"].items() if item["kind"] == "evidence")
        value["items"]["grounding"]["evidence_ids"] = [alias]
        return value

    reviewers[0].client.response = short_references
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="short-reference-review", mode="fake",
        execution_context=ExecutionContext(source="test", actor="reader")), policy)
    assert run_bundle(db, bundle["bundle_id"], reviewers)["status"] == "pass"
    attempt = get_bundle(db.conn, bundle["bundle_id"])["attempts"][0]
    assert json.loads(attempt["raw_json"])["items"]["grounding"]["evidence_ids"] != attempt["result"]["items"]["grounding"]["evidence_ids"]
    assert attempt["result"]["items"]["grounding"]["evidence_ids"] == ["e1"]


def test_only_original_first_slot_can_qualify_new_policy_without_new_calls(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    reviewers = fake_reviewers(db, overrides={"falsifiability": "partial"})
    policy = service.review_policy(version["version_id"], reviewers=[r.descriptor() for r in reviewers])
    bundle = service.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
        expected_topic_contract_version=contract["version_id"], idempotency_key="partial-old-review", mode="fake",
        execution_context=ExecutionContext(source="test", actor="reader")), policy)
    review_engine._perform(db, bundle, reviewers[0], role="reviewer")
    assert service.eligibility(version["version_id"])["qualification"] == "undetermined"
    enable(service)
    result = service.eligibility(version["version_id"])
    assert result["qualification"] == "eligible"
    assert result["review_completed"] and result["completed_reviewers"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 1
    assert get_bundle(db.conn, bundle["bundle_id"])["policy"]["policy_version"] == LEGACY_POLICY
    assert review_engine.evaluate_bundle(db.conn, bundle["bundle_id"])["review_completed"] is False


def test_formal_policy_command_is_zero_cost_and_ignores_its_own_local_execution(research):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService
    db, service, contract = research
    service.create_version(idea_request(contract))
    preview = service.review_policy_preview()
    with execution_scope(db, kind="research_policy_change", source="cli", config={"mode": "local"}, budget_microusd=0) as execution:
        receipt = service.apply_review_policy(preview, idempotency_key="formal-change", execution_context={
            "source": "cli", "actor": "authorized-local-command", "execution_id": execution["execution_id"]})
        job = db.fetchone("SELECT * FROM jobs WHERE job_id=?", (receipt["job_id"],))
        assert job["execution_id"] == execution["execution_id"]
    assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "completed"
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0


def test_policy_preview_on_query_only_connection_does_not_initialize_or_write(research):
    db, service, _ = research
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        assert service.review_policy_preview()["status"] == "ready"
        assert service.snapshot()["review_policy_version"] == LEGACY_POLICY
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    assert db.conn.total_changes == before


def test_saved_paid_review_recovers_then_adopts_single_review_with_zero_additional_sends(research, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.output import preview_recovery, apply_recovery
    from edara.framework.execution.service import RuntimeService
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.reviews import recover_bundle
    from tests.framework.test_research_recovery import _live_suite
    from tests.framework.test_execution_operations import _raw
    card = lambda: {
        "hypothesis": "The declared treatment changes the outcome.",
        "manipulation": "Compare the explicitly declared assignment conditions.",
        "primary_rq_id": "rq-1",
        "factors": [{"name": "assignment", "levels": ["base", "alternative"]}],
        "conditions": [
            {"label": "Control", "factor_levels": {"assignment": "base"}},
            {"label": "Treatment", "factor_levels": {"assignment": "alternative"}},
        ],
        "baseline": ["Control with the original resource constraint preserved"],
        "primary_outcome": "The declared outcome",
        "data": ["Prospective fixture observations"],
        "repetitions": 2,
        "analysis_unit": "one observation",
        "resource_envelope": "The original resource constraint applies.",
    }
    db, service, contract = research
    request = idea_request(contract)
    version = service.create_version(request.model_copy(update={"payload": {
        **request.payload, "experiment": {**card(), "baseline": ["Control"]}}}))
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        request = json.loads(prepared.body["messages"][-1]["content"])
        value = FakeStageClient(db, overrides={"falsifiability": "partial"}).response(request)
        value["carried_limits"] = [{"text": "Refine the bounded comparison in the next design stage.",
            "required_by": "method_to_proposal", "evidence_refs": ["packet:/target/payload/primary_outcome"]}]
        return _raw(prepared, content=json.dumps(value), model=profile.model)

    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="research_review", budget_microusd=100_000) as execution:
        reviewers = _live_suite(db)
        policy = service.review_policy(
            version["version_id"],
            reviewers=[r.descriptor() for r in reviewers],
            author_model_family="author-fixture",
        )
        bundle = service.prepare_review(ReviewRequest(version_id=version["version_id"], expected_head=version["version_id"],
            expected_topic_contract_version=contract["version_id"], idempotency_key="paid-original-review", mode="live",
            budget_microusd=100_000, execution_context=ExecutionContext(source="system", actor="review-runner",
                execution_id=execution["execution_id"])), policy)
        # Capture the historical strict-parser failure, then exercise today's
        # explicit local recovery against that same paid response.
        from edara.framework.execution.output_contract import decode_output
        with monkeypatch.context() as old_processor:
            old_processor.setattr("edara.framework.execution.output._decode_proof",
                lambda proof, contract, request=None: decode_output(proof["result"], contract))
            assert run_bundle(db, bundle["bundle_id"], reviewers)["review_completed"] is False
    assert len(sent) == 1
    old_attempt = dict(db.fetchone("SELECT * FROM research_review_attempts"))
    old_call = dict(db.fetchone(
        "SELECT o.operation_id AS call_id, o.request_json, r.raw_json AS response_json, "
        "COALESCE((SELECT SUM(a.cost_microusd) FROM execution_attempts a WHERE a.operation_id=o.operation_id), 0) AS cost_microusd "
        "FROM execution_operations o LEFT JOIN execution_raw_responses r ON r.operation_id=o.operation_id"
    ))
    spent = RuntimeService(db.conn).budget()["settled_cost_microusd"]
    recovered = preview_recovery(db.conn, old_call["call_id"])
    assert recovered["status"] == "ready"
    with execution_scope(db, kind="research_review_recovery", config={"mode": "recovery"}, budget_microusd=0):
        from edara.framework.policy.entrypoints import start_job, finish_job
        recovery_job = start_job(db, kind="research_output_recovery", phase="research_review", payload={"operation_id": old_call["call_id"]})
        value = apply_recovery(db.conn, old_call["call_id"], job_id=recovery_job)
        finish_job(db, recovery_job, result=value)
        assert recover_bundle(db, bundle["bundle_id"])["review_completed"] is False
    with execution_scope(db, kind="research_policy_change", source="cli", config={"mode": "local"}, budget_microusd=0) as execution:
        service.apply_review_policy(service.review_policy_preview(), idempotency_key="adopt-paid-first-slot",
            execution_context={"source": "cli", "actor": "policy-change", "execution_id": execution["execution_id"]})
    qualified = service.eligibility(version["version_id"])
    assert qualified["qualification"] == "eligible"
    assert qualified["review_completed"] and qualified["completed_reviewers"] == 1
    assert len(sent) == 1
    assert RuntimeService(db.conn).budget()["settled_cost_microusd"] == spent
    assert dict(db.fetchone("SELECT * FROM research_review_attempts")) == old_attempt
    assert dict(db.fetchone(
        "SELECT o.operation_id AS call_id, o.request_json, r.raw_json AS response_json, "
        "COALESCE((SELECT SUM(a.cost_microusd) FROM execution_attempts a WHERE a.operation_id=o.operation_id), 0) AS cost_microusd "
        "FROM execution_operations o LEFT JOIN execution_raw_responses r ON r.operation_id=o.operation_id"
    )) == old_call
