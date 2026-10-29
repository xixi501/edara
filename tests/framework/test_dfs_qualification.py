"""Exact branch dependencies stay qualified across recommendation changes."""
from __future__ import annotations

import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy import research_tree
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ReviewRequest, VersionRequest
from edara.framework.research.reviews import Reviewer, run_bundle
from tests.framework.test_execution_operations import _prepared, _raw
from tests.framework.test_research_versions import research, idea_request, approve, promotion


TREE_CONFIG = {"mode": "fake", "authorization_scope": "research_preparation",
    "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "preparation_ready"}}


def _chain(research, label):
    db, svc, contract = research
    first = idea_request(contract, artifact="idea-" + label, key="idea-" + label)
    idea = svc.create_version(first.model_copy(update={"payload": {
        **first.payload, "prediction": "Observe the controlled outcome under route " + label}}))
    assert approve(db, svc, idea)["qualification"] == "eligible"
    method = svc.create_version(VersionRequest(artifact_id="method-" + label, kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method-" + label, reason="Design this exact qualified Idea",
        execution_context={"source": "test", "actor": "designer"},
        payload={"title": "Bounded method", "steps": ["Compare the conditions under route " + label],
            "validation": ["Estimate the declared observable."], "required_evidence": ["e1"]}))
    assert approve(db, svc, method)["qualification"] == "eligible"
    proposal = svc.create_version(VersionRequest(artifact_id="proposal-" + label, kind="proposal", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(method["version_id"],),
        idempotency_key="proposal-" + label, reason="Present this exact reviewed Method",
        execution_context={"source": "test", "actor": "editor"},
        payload={"title": "Bounded prospective comparison", "problem": "The contrast remains unresolved.",
            "gap": "A controlled comparison is missing.", "idea": "Compare the declared conditions.",
            "method": method["payload"]["steps"], "validation": method["payload"]["validation"],
            "rq_coverage": {"rq-1": "direct"},
            "claims": [{"section": "problem", "text": "The source observation motivates this comparison.", "evidence_ids": ["e1"]}]}))
    assert approve(db, svc, proposal)["qualification"] == "eligible"
    return idea, method, proposal


def test_two_reviewed_chains_remain_qualified_when_recommendation_changes_or_is_withdrawn(research):
    db, svc, contract = research
    first, second = _chain(research, "A"), _chain(research, "B")
    assert svc.current_selection() is None
    versions = [*first, *second]
    bindings = {v["version_id"]: svc.eligibility(v["version_id"])["binding_fingerprint"] for v in versions}
    reviews = db.fetchall("SELECT * FROM research_review_attempts")
    calls = db.fetchall("SELECT * FROM calls")
    svc.promote(promotion(svc, first[0], key="recommend-A"))
    svc.promote(promotion(svc, second[0], key="recommend-B"))
    preview = svc.preview_rollback({"target_version_id": None, "expected_selection_revision": svc.selection_revision(),
        "expected_topic_contract_version": contract["version_id"], "reason": "Withdraw the current recommendation"})
    assert preview["affected_version_ids"] == []
    assert preview["qualification_effect"] == "unchanged"
    svc.apply_rollback({"preview": preview, "idempotency_key": "withdraw-recommendation",
        "execution_context": {"source": "test", "actor": "selector"}})
    assert svc.current_selection() is None
    for version in versions:
        current = svc.eligibility(version["version_id"])
        assert current["qualification"] == "eligible"
        assert current["binding_fingerprint"] == bindings[version["version_id"]]
    assert db.fetchall("SELECT * FROM research_review_attempts") == reviews
    assert db.fetchall("SELECT * FROM calls") == calls


def test_revision_invalidates_only_exact_dependent_chain(research):
    db, svc, contract = research
    first, second = _chain(research, "A"), _chain(research, "B")
    calls = db.fetchall("SELECT * FROM calls")
    svc.create_version(idea_request(contract, artifact=first[0]["artifact_id"], head=first[0]["version_id"],
        key="revise-A", payload={**first[0]["payload"], "prediction": "A changed measured comparison for route A."}))
    for version in first:
        assert svc.eligibility(version["version_id"])["qualification"] == "stale"
    for version in second:
        assert svc.eligibility(version["version_id"])["qualification"] == "eligible"
    assert db.fetchall("SELECT * FROM calls") == calls


def _operation(db, *, identity, parents, user):
    job = start_job(db, kind="policy_author_method", phase="p2", payload={
        "operation": identity, "scientific_inputs": {"version_ids": parents}, "decision": {"parent_versions": parents}})
    service = OperationService(db.conn)
    service.initialize()
    profile, prepared = _prepared(user=user)
    service.prepare(identity, job_id=job, kind="fixture", profile=profile, prepared=prepared,
        request={"system": "system", "user": user, "prepared": prepared.model_dump(mode="json")})
    return job, service, prepared


def test_legacy_job_keeps_original_selection_binding_and_saved_raw_replay(research):
    db, svc, _ = research
    first, second = _chain(research, "A"), _chain(research, "B")
    research_tree.configure(db.conn, TREE_CONFIG)
    svc.promote(promotion(svc, first[0], key="initial-A"))
    with execution_scope(db, kind="fixture-legacy", budget_microusd=1_000_000):
        job, operations, prepared = _operation(db, identity="legacy-raw", parents=[first[0]["version_id"]], user="saved legacy answer")
        _operation(db, identity="legacy-pending", parents=[first[0]["version_id"]], user="pending legacy answer")
        original = db.fetchone("SELECT input_bindings_json FROM jobs WHERE job_id=?", (job,))[0]
        bindings = json.loads(original)
        assert bindings["selection_revision"] == svc.selection_revision()
        assert "active_path_revision" not in bindings
        operations.claim("legacy-raw")
        operations.capture_raw("legacy-raw", 1, _raw(prepared))
        svc.promote(promotion(svc, second[0], key="legacy-switch-B"))
        with pytest.raises(FrameworkError) as error:
            operations.claim("legacy-pending")
        assert error.value.code == "runtime_inputs_changed"
        assert operations.get("legacy-pending")["attempts"] == []
        assert operations.process_saved("legacy-raw")["result"] == {"answer": "fixture"}
        assert len(operations.get("legacy-raw")["attempts"]) == 1
        assert db.fetchone("SELECT input_bindings_json FROM jobs WHERE job_id=?", (job,))[0] == original


def test_dfs_jobs_bind_path_and_exact_parents_without_recommendation_dependency(research):
    db, svc, _ = research
    first, second = _chain(research, "A"), _chain(research, "B")
    research_tree.configure(db.conn, TREE_CONFIG)
    for version in (first[0], second[0]):
        research_tree.register_version(db.conn, version)
    research_tree.activate(db.conn, first[0]["version_id"], reason="Explore the first prioritized route",
        idempotency_key="choose-A", priority=[first[0]["version_id"], second[0]["version_id"]])
    svc.promote(promotion(svc, second[0], key="separate-recommendation"))
    with execution_scope(db, kind="fixture-dfs", config=TREE_CONFIG, budget_microusd=1_000_000):
        job, operations, prepared = _operation(db, identity="dfs-received", parents=[first[0]["version_id"]], user="first exact route")
        _operation(db, identity="dfs-pending", parents=[first[0]["version_id"]], user="pending exact route")
        original = db.fetchone("SELECT input_bindings_json FROM jobs WHERE job_id=?", (job,))[0]
        bindings = json.loads(original)
        assert "selection_revision" not in bindings
        assert bindings["version_ids"] == [first[0]["version_id"]]
        assert second[0]["version_id"] not in bindings["parent_review_bindings"]
        assert bindings["active_path_revision"] == research_tree.view(db.conn)["active_path_revision"]
        svc.promote(promotion(svc, first[0], key="recommend-A-without-path-change"))
        operations.claim("dfs-received")
        operations.capture_raw("dfs-received", 1, _raw(prepared))
        operations.process_saved("dfs-received")
        research_tree.activate(db.conn, first[0]["version_id"], reason="Keep the active route with recorded priority",
            idempotency_key="record-current-priority", priority=[first[0]["version_id"], second[0]["version_id"]])
        with pytest.raises(FrameworkError) as error:
            operations.claim("dfs-pending")
        assert error.value.code == "runtime_inputs_changed"
        assert operations.get("dfs-pending")["attempts"] == []
        assert operations.process_saved("dfs-received")["result"] == {"answer": "fixture"}
        assert len(operations.get("dfs-received")["attempts"]) == 1
        assert db.fetchone("SELECT input_bindings_json FROM jobs WHERE job_id=?", (job,))[0] == original


def test_new_dfs_parent_review_is_rechecked_before_send(research):
    db, svc, _ = research
    first = _chain(research, "A")
    research_tree.configure(db.conn, TREE_CONFIG)
    research_tree.register_version(db.conn, first[0])
    research_tree.activate(db.conn, first[0]["version_id"], reason="Choose this qualified route", idempotency_key="choose-A")
    with execution_scope(db, kind="fixture-dfs", config=TREE_CONFIG, budget_microusd=1_000_000):
        _, operations, _ = _operation(db, identity="before-new-review", parents=[first[0]["version_id"]], user="review-bound route")
        reviewers = [Reviewer("additional-reviewer-" + str(index), "fixture",
            hashlib.sha256(("additional-reviewer-" + str(index)).encode()).hexdigest(),
            FakeStageClient(db, overrides={"rq:rq-1": "misaligned"})) for index in range(3)]
        policy = svc.review_policy(first[0]["version_id"], reviewers=[reviewer.descriptor() for reviewer in reviewers])
        bundle = svc.prepare_review(ReviewRequest(version_id=first[0]["version_id"], expected_head=first[0]["version_id"],
            expected_topic_contract_version=first[0]["topic_contract_version"], idempotency_key="additional-review",
            mode="fake", execution_context={"source": "test", "actor": "independent-review"}), policy)
        run_bundle(db, bundle["bundle_id"], reviewers)
        assert svc.eligibility(first[0]["version_id"])["qualification"] == "ineligible"
        with pytest.raises(FrameworkError) as error:
            operations.claim("before-new-review")
        assert error.value.code == "runtime_inputs_changed"
        assert operations.get("before-new-review")["attempts"] == []
