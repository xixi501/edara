from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research import reviews as review_engine
from edara.framework.research.reviews import (
    POLICY_VERSION, Reviewer, create_bundle, ensure_schema, evaluate_bundle, fail_bundle,
    get_bundle, review_policy, run_bundle,
)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "research.db")
    yield database
    database.close()


def _inputs(db, *, stage="idea", reviewers=None, arbiter=None):
    reviewers = reviewers or fake_reviewers(db)
    stage_criterion = {"idea": "falsifiability", "method": "identifiability", "proposal": "fidelity"}[stage]
    criteria = ["grounding", "alignment", "constraints", "consistency", stage_criterion,
                "rq:primary", "requirement:gap-disclosure"]
    packet = {"target": {"version_id": "version-1", "artifact_id": "artifact-1", "kind": stage,
                         "content_hash": "a" * 64, "payload": {"hypothesis": "Prospective hypothesis"},
                         "dependencies": []},
              "topic": {"version_id": "topic-1", "required_rq_ids": ["primary"],
                        "scope_rq_ids": ["primary"], "questions": [{"rq_id": "primary", "question": "Question"}]},
              "evidence": [{"evidence_id": "ev-1", "claim": "Source-bound observation"}],
              "required_criteria": criteria, "requirements": [{"id": "gap-disclosure"}],
              "carried_limits": [{"id": "obtain-resource", "due": "execution"}]}
    binding = {"version_id": "version-1", "content_hash": "a" * 64,
               "topic_contract_version": "topic-1", "packet_hash": _hash(packet), "policy_version": POLICY_VERSION}
    policy = review_policy(reviewers, required_criteria=criteria, author_id="author-1", arbiter=arbiter,
                           carried_limits=packet["carried_limits"])
    return reviewers, packet, binding, policy


def _queue(db, **kwargs):
    reviewers, packet, binding, policy = _inputs(db, **kwargs)
    bundle_id = create_bundle(db.conn, binding=binding, packet=packet, stage=packet["target"]["kind"], policy=policy)
    return bundle_id, reviewers, packet, binding, policy


def _arbiter(db, decision="dismissed"):
    return Reviewer("independent-arbiter", "fixture", "b" * 64,
                    FakeStageClient(db, arbiter_decision=decision))


def _count(db, table):
    if table == "calls":
        return db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"]
    return db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"]


@pytest.mark.parametrize("stage", ["idea", "method", "proposal"])
def test_stage_review_is_blind_journaled_and_reused(db, stage):
    bundle, reviewers, packet, binding, policy = _queue(db, stage=stage)
    assert get_bundle(db.conn, bundle)["status"] == "queued"
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "pass"
    assert result["carried_limits"] == packet["carried_limits"]
    assert len(result["review_ids"]) == 3
    assert _count(db, "calls") == 3
    assert _count(db, "jobs") == 4
    for reviewer in reviewers:
        assert reviewer.client.requests[0]["packet"] == packet
        assert "reviews" not in reviewer.client.requests[0]
        assert "disputed_criteria" not in reviewer.client.requests[0]
    finished = db.fetchone("SELECT finished_at FROM jobs WHERE job_id=?", (result["job_id"],))["finished_at"]
    assert create_bundle(db.conn, binding=binding, packet=packet, stage=stage, policy=policy) == bundle
    assert run_bundle(db, bundle, fake_reviewers(db))["status"] == "pass"
    assert _count(db, "calls") == 3
    assert db.fetchone("SELECT finished_at FROM jobs WHERE job_id=?", (result["job_id"],))["finished_at"] == finished
    orphan_calls = db.fetchone("SELECT COUNT(*) n FROM events e LEFT JOIN jobs j ON j.job_id=json_extract(e.payload,'$.job_id') "
                              "WHERE e.kind='fake_call' AND j.job_id IS NULL")["n"]
    assert orphan_calls == 0


@pytest.mark.parametrize("verdict,status", [("partial", "needs_revision"), ("insufficient", "insufficient"),
                                            ("misaligned", "blocked")])
def test_consensus_nonpass_is_not_relabelled_or_arbitrated(db, verdict, status):
    reviewers = fake_reviewers(db, overrides={"rq:primary": verdict})
    arbiter = _arbiter(db)
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    result = run_bundle(db, bundle, reviewers, arbiter)
    assert result["status"] == status
    assert result["blocking_reasons"] == ["rq:primary"]
    assert _count(db, "calls") == 3
    assert not arbiter.client.requests


@pytest.mark.parametrize("decision,status", [("dismissed", "pass"), ("upheld", "needs_revision"),
                                              ("unresolved", "insufficient")])
def test_one_item_arbitration_is_evidence_bound_and_at_most_once(db, decision, status):
    reviewers = fake_reviewers(db)
    reviewers[0].client.overrides["rq:primary"] = "partial"
    arbiter = _arbiter(db, decision)
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    result = run_bundle(db, bundle, reviewers, arbiter)
    assert result["status"] == status
    assert _count(db, "calls") == 4
    assert arbiter.client.requests[0]["disputed_criteria"] == ["rq:primary"]
    assert len(arbiter.client.requests[0]["reviews"]) == 3
    assert run_bundle(db, bundle, reviewers, arbiter)["status"] == status
    assert _count(db, "calls") == 4


def test_unanimous_blocker_avoids_unhelpful_arbitration(db):
    reviewers = fake_reviewers(db, overrides={"constraints": "partial"})
    reviewers[0].client.overrides["rq:primary"] = "misaligned"
    arbiter = _arbiter(db)
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    result = run_bundle(db, bundle, reviewers, arbiter)
    assert result["status"] == "blocked"
    assert not arbiter.client.requests
    assert _count(db, "calls") == 3


def test_due_requirement_blocks_but_future_limit_is_carried(db):
    reviewers = fake_reviewers(db, overrides={"requirement:gap-disclosure": "partial"})
    bundle, _, packet, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["open_requirements"] == ["gap-disclosure"]
    assert result["carried_limits"] == packet["carried_limits"]
    assert "requirement:obtain-resource" not in result["items"]


def test_invalid_output_is_not_scientific_rejection_and_does_not_resend(db):
    reviewers = fake_reviewers(db)
    reviewers[0].client.response = lambda request: {"items": {}}
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_output_invalid"]
    assert _count(db, "calls") == 1
    assert get_bundle(db.conn, bundle)["attempts"][0]["raw_json"] == '{"items":{}}'
    assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
    assert _count(db, "calls") == 1


@pytest.mark.parametrize("references", [[], ["invented-evidence"]])
def test_grounding_pass_requires_existing_packet_evidence(db, references):
    reviewers = fake_reviewers(db)
    response = reviewers[0].client.response

    def unbound_grounding(request):
        value = response(request)
        value["items"]["grounding"]["evidence_ids"] = references
        return value

    reviewers[0].client.response = unbound_grounding
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_output_invalid"]
    assert _count(db, "calls") == 1


def test_unknown_hold_never_becomes_scientific_failure_or_retries(db):
    reviewers = fake_reviewers(db)
    client = reviewers[0].client
    complete = client.complete_json

    def unknown(*args, **kwargs):
        complete(*args, **kwargs)
        db.execute("DROP TRIGGER IF EXISTS immutable_events_update")
        db.execute(
            "UPDATE events SET payload=json_set(payload, '$.phase', 'unknown', '$.held_microusd', 77) "
            "WHERE kind='fake_call' AND json_extract(payload,'$.job_id')=?",
            (kwargs["job_id"],),
        )
        db.conn.commit()
        raise FrameworkError("outcome_unknown", "Uncertain provider outcome")

    client.complete_json = unknown
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_call_unsettled"]
    assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
    assert _count(db, "calls") == 1
    assert db.fetchone("SELECT json_extract(payload,'$.held_microusd') AS held FROM events WHERE kind='fake_call'")["held"] == 77


def test_invalid_arbitration_cannot_dismiss_without_packet_evidence(db):
    reviewers = fake_reviewers(db)
    reviewers[0].client.overrides["rq:primary"] = "misaligned"
    arbiter = _arbiter(db)
    arbiter.client.response = lambda request: {"items": {"rq:primary": {
        "decision": "dismissed", "reason": "Unsupported dismissal", "evidence_refs": ["packet:/missing"]}}}
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    assert run_bundle(db, bundle, reviewers, arbiter)["status"] == "unavailable"
    assert run_bundle(db, bundle, reviewers, arbiter)["status"] == "unavailable"
    assert _count(db, "calls") == 4


def test_missing_configuration_sends_nothing_and_can_attach_frozen_clients(db):
    bundle, reviewers, _, _, _ = _queue(db)
    assert run_bundle(db, bundle, [])["status"] == "unavailable"
    assert _count(db, "calls") == 0
    assert run_bundle(db, bundle, reviewers)["status"] == "pass"


def test_reviewer_author_identity_collision_and_lowered_criteria_are_rejected(db):
    _, packet, binding, policy = _inputs(db)
    policy["author_id"] = policy["reviewers"][0]["reviewer_id"]
    with pytest.raises(FrameworkError, match="identities"):
        create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    policy["author_id"] = "author-1"
    policy["required_criteria"] = ["grounding"]
    with pytest.raises(FrameworkError, match="criteria"):
        create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    assert _count(db, "calls") == 0


def test_arbitration_identity_metadata_is_not_scientific_resolution_evidence(db):
    class IdentityCitation(FakeStageClient):
        def response(self, request):
            return {"items": {criterion: {"decision": "dismissed", "reason": "Only points at a version identity.",
                              "evidence_refs": ["packet:/target/version_id"]}
                              for criterion in request["disputed_criteria"]}}
    reviewers = fake_reviewers(db)
    reviewers[0].client.overrides["grounding"] = "partial"
    arbiter = Reviewer("arbiter", "fixture", "arbiter-identity-test", IdentityCitation(db))
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    result = run_bundle(db, bundle, reviewers, arbiter)
    assert result["status"] == "unavailable"
    assert "review_output_invalid" in result["blocking_reasons"]


def test_budget_and_execution_context_reuse_but_changed_profile_requires_new_reviews(db):
    bundle, reviewers, packet, binding, policy = _queue(db)
    assert run_bundle(db, bundle, reviewers)["status"] == "pass"
    policy["budget_microusd"] = 999_999
    policy["execution_context"] = {"source": "human", "actor": "another-requester"}
    assert create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy) == bundle
    policy["reviewers"][0]["config_hash"] = "changed-profile"
    newer = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    assert newer != bundle
    assert evaluate_bundle(db.conn, newer)["status"] == "pending"
    assert _count(db, "calls") == 3


def test_bundles_and_settled_reviews_are_immutable(db):
    bundle, reviewers, _, _, _ = _queue(db)
    run_bundle(db, bundle, reviewers)
    for sql, args in [("UPDATE research_review_bundles SET packet_json='{}' WHERE bundle_id=?", (bundle,)),
                      ("DELETE FROM research_review_bundles WHERE bundle_id=?", (bundle,)),
                      ("UPDATE research_review_attempts SET result_json='{}' WHERE bundle_id=?", (bundle,)),
                      ("DELETE FROM research_review_attempts WHERE bundle_id=?", (bundle,))]:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(sql, args)
        db.conn.rollback()
    assert evaluate_bundle(db.conn, bundle)["status"] == "pass"


def test_fake_client_cannot_qualify_a_live_bundle(db):
    reviewers, packet, binding, policy = _inputs(db)
    policy["mode"] = "live"
    policy["author_model_family"] = "author-fixture"
    bundle = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_client_mode"]
    assert _count(db, "calls") == 0


@pytest.mark.parametrize("mutation,code", [
    ("UPDATE events SET payload=json_set(payload, '$.phase', 'unknown') WHERE kind='fake_call' AND reference=?", "review_call_unsettled"),
    ("DELETE FROM events WHERE kind='fake_call' AND reference=?", "review_call_missing"),
    ("UPDATE events SET payload=json_set(payload, '$.job_id', 'unrelated') WHERE kind='fake_call' AND reference=?", "review_call_identity"),
    ("UPDATE events SET payload=json_set(payload, '$.provider', 'live') WHERE kind='fake_call' AND reference=?", "review_call_mode"),
    ("UPDATE events SET payload=json_set(payload, '$.request_json', '{}') WHERE kind='fake_call' AND reference=?", "review_request_unbound"),
])
def test_qualification_rechecks_call_receipts_without_resending(db, mutation, code):
    reviewers, packet, binding, policy = _inputs(db)
    policy["mode"] = "fake"
    bundle = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    assert run_bundle(db, bundle, reviewers)["status"] == "pass"
    call_id = db.fetchone("SELECT reference AS call_id FROM events WHERE kind='fake_call' ORDER BY rowid LIMIT 1")["call_id"]
    db.execute("DROP TRIGGER IF EXISTS immutable_events_update")
    db.execute("DROP TRIGGER IF EXISTS immutable_events_delete")
    db.execute(mutation, (call_id,))
    db.conn.commit()
    count = _count(db, "calls")
    assert evaluate_bundle(db.conn, bundle)["status"] == "unavailable"
    assert evaluate_bundle(db.conn, bundle)["blocking_reasons"] == [code]
    assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
    assert _count(db, "calls") == count


@pytest.mark.parametrize("role", ["reviewer", "arbiter"])
def test_system_prompt_tampering_invalidates_receipt_without_resending(db, role):
    reviewers = fake_reviewers(db)
    reviewers[0].client.overrides["rq:primary"] = "partial"
    arbiter = _arbiter(db)
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers, arbiter=arbiter)
    assert run_bundle(db, bundle, reviewers, arbiter)["status"] == "pass"
    attempt = next(item for item in get_bundle(db.conn, bundle)["attempts"] if item["role"] == role)
    call_id = attempt["call_ids"][0]
    receipt = db.fetchone("SELECT json_extract(payload,'$.request_json') AS request_json FROM events WHERE kind='fake_call' AND reference=?", (call_id,))
    request = json.loads(receipt["request_json"])
    request["system"] = "Different scientific acceptance instructions"
    db.execute("DROP TRIGGER IF EXISTS immutable_events_update")
    db.execute("UPDATE events SET payload=json_set(payload, '$.request_json', ?) WHERE kind='fake_call' AND reference=?", (json.dumps(request), call_id))
    db.conn.commit()
    result = evaluate_bundle(db.conn, bundle)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_request_unbound"]
    assert run_bundle(db, bundle, reviewers, arbiter)["status"] == "unavailable"
    assert _count(db, "calls") == 4


def test_queued_bundle_uses_frozen_prompts_and_new_prompt_creates_new_binding(db, monkeypatch):
    bundle, reviewers, packet, binding, policy = _queue(db)
    frozen = get_bundle(db.conn, bundle)["policy"]["prompts"]
    assert frozen["reviewer"]["text"] == review_engine.REVIEW_SYSTEM
    assert frozen["arbiter"]["text"] == review_engine.ARBITER_SYSTEM
    for prompt in frozen.values():
        assert prompt["sha256"] == hashlib.sha256(prompt["text"].encode("utf-8")).hexdigest()
    monkeypatch.setattr(review_engine, "REVIEW_SYSTEM", review_engine.REVIEW_SYSTEM + "\nNew policy text.")
    monkeypatch.setattr(review_engine, "ARBITER_SYSTEM", review_engine.ARBITER_SYSTEM + "\nNew arbitration text.")
    assert run_bundle(db, bundle, reviewers)["status"] == "pass"
    for receipt in db.fetchall("SELECT json_extract(payload,'$.request_json') AS request_json FROM events WHERE kind='fake_call'"):
        assert json.loads(receipt["request_json"])["system"] == frozen["reviewer"]["text"]
    newer = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    assert newer != bundle
    assert evaluate_bundle(db.conn, newer)["status"] == "pending"
    assert _count(db, "calls") == 3


def test_review_future_limit_is_stable_auditable_and_not_a_current_blocker(db):
    reviewers = fake_reviewers(db)
    response = reviewers[0].client.response

    def limited(request):
        result = response(request)
        result["carried_limits"] = [{"text": "Specify control allocation in the Method.",
                                      "required_by": "method_to_proposal",
                                      "evidence_refs": ["packet:/target/payload/hypothesis"]}]
        return result

    reviewers[0].client.response = limited
    bundle, _, packet, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "pass"
    assert result["carried_limits"][0] == packet["carried_limits"][0]
    limit = result["carried_limits"][1]
    assert set(limit) == {"requirement_id", "text", "required_by", "source_ref"}
    assert limit["required_by"] == "method_to_proposal"
    assert limit["source_ref"] in result["review_ids"]
    assert evaluate_bundle(db.conn, bundle)["carried_limits"] == result["carried_limits"]
    assert run_bundle(db, bundle, reviewers)["carried_limits"] == result["carried_limits"]
    assert _count(db, "calls") == 3


@pytest.mark.parametrize("stage,due", [("idea", "idea_to_method"), ("method", "idea_to_method"),
                                      ("proposal", "proposal_to_plan_design")])
def test_current_or_past_obligation_cannot_be_disguised_as_future_limit(db, stage, due):
    reviewers = fake_reviewers(db)
    response = reviewers[0].client.response

    def improperly_deferred(request):
        result = response(request)
        result["carried_limits"] = [{"text": "An obligation for the current stage.", "required_by": due,
                                      "evidence_refs": ["packet:/target/payload/hypothesis"]}]
        return result

    reviewers[0].client.response = improperly_deferred
    bundle, _, _, _, _ = _queue(db, stage=stage, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "unavailable"
    assert result["blocking_reasons"] == ["review_output_invalid"]
    assert _count(db, "calls") == 1


def test_future_limit_cannot_override_nonpass_current_item(db):
    reviewers = fake_reviewers(db, overrides={"alignment": "partial"})
    response = reviewers[0].client.response

    def limited(request):
        result = response(request)
        result["carried_limits"] = [{"text": "Future feasibility preparation.", "required_by": "plan_to_execution",
                                      "evidence_refs": ["packet:/target/payload/hypothesis"]}]
        return result

    reviewers[0].client.response = limited
    bundle, _, _, _, _ = _queue(db, reviewers=reviewers)
    result = run_bundle(db, bundle, reviewers)
    assert result["status"] == "needs_revision"
    assert "alignment" in result["blocking_reasons"]


def test_caller_transaction_owns_atomic_bundle_and_parent_job(db):
    ensure_schema(db.conn)
    _, packet, binding, policy = _inputs(db)
    db.conn.execute("BEGIN IMMEDIATE")
    bundle = create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)
    assert db.conn.in_transaction
    assert get_bundle(db.conn, bundle)
    db.conn.rollback()
    assert get_bundle(db.conn, bundle) is None
    assert _count(db, "jobs") == 0


def test_running_parent_cannot_be_dispatched_by_second_worker(db):
    bundle, reviewers, _, _, _ = _queue(db)
    job = get_bundle(db.conn, bundle)["job_id"]
    db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job,))
    db.conn.commit()
    assert run_bundle(db, bundle, reviewers)["status"] == "pending"
    assert _count(db, "calls") == 0


def test_worker_configuration_failure_is_durable_and_not_scientific(db):
    bundle, _, _, _, _ = _queue(db)
    result = fail_bundle(db, bundle, FrameworkError("profile_missing", "No configured profile"))
    assert result["status"] == "unavailable"
    assert "profile_missing" in result["blocking_reasons"][0]
    assert get_bundle(db.conn, bundle)["status"] == "failed"
    assert _count(db, "calls") == 0


def test_evaluation_is_read_only_including_absent_schema(tmp_path, db):
    bare = sqlite3.connect(tmp_path / "bare.db")
    bare.execute("PRAGMA query_only=ON")
    assert evaluate_bundle(bare, "missing")["status"] == "unavailable"
    assert bare.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    bare.close()
    bundle, reviewers, _, _, _ = _queue(db)
    run_bundle(db, bundle, reviewers)
    before = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    assert evaluate_bundle(db.conn, bundle)["status"] == "pass"
    assert db.conn.total_changes == before


def test_falsifier_enumeration_with_colon_does_not_false_positive_conflict():
    """Colon-delimited falsifier enumerations on a pass vote must not falsely trip concern-acceptance conflict."""
    from edara.framework.research.reviews import _vote_concern_acceptance_conflict

    passing_falsifier_vote = {
        "verdict": "pass",
        "evidence_ids": [],
        "required_changes": [],
        "reason": (
            "The falsifier provides multiple specific, operational rejection conditions: "
            "(1) primary 12% relative metric reduction not met or 95% CI including zero, "
            "(2) matched random control retaining >=50% of the gain, and "
            "(3) gains disappearing after equal-compute matching. These are quantitative and testable."
        ),
    }
    assert _vote_concern_acceptance_conflict(passing_falsifier_vote) is None

    # A genuine defect after a contrastive pivot MUST still be flagged!
    real_conflict_vote = {
        "verdict": "pass",
        "evidence_ids": [],
        "required_changes": [],
        "reason": (
            "The falsifier provides rejection conditions: (1) primary 12% gain not met. "
            "However, the baseline comparison is not grounded and omits a required control."
        ),
    }
    assert _vote_concern_acceptance_conflict(real_conflict_vote) == "insufficient"


def test_output_contract_drops_topic_meta_and_requirement_alias_refs_safely():
    """Bounded review ref normalization recovers topic metadata and real requirement aliases while keeping strict rejection of fabricated IDs."""
    from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output

    rql_key = "requirement:rql-0b7f0f24fdc6b4c1ee254acf"
    allowed_refs = [
        "ev-aaaaaaaaaaaaaaaaaaaaaaaa",
        "packet:/target/payload/mechanism",
        "packet:/target/payload/falsifier",
    ]
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["constraints", "grounding", rql_key],
                "properties": {
                    "constraints": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
                        "properties": {
                            "verdict": {"type": "string", "enum": ["pass", "partial", "insufficient", "misaligned"]},
                            "reason": {"type": "string"},
                            "evidence_ids": {"type": "array", "items": {"type": "string", "enum": allowed_refs}},
                            "required_changes": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                    "grounding": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
                        "properties": {
                            "verdict": {"type": "string", "enum": ["pass", "partial", "insufficient", "misaligned"]},
                            "reason": {"type": "string"},
                            "evidence_ids": {"type": "array", "minItems": 1, "items": {"type": "string", "enum": allowed_refs}},
                            "required_changes": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                    rql_key: {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["verdict", "reason", "evidence_ids", "required_changes"],
                        "properties": {
                            "verdict": {"type": "string", "enum": ["pass", "partial", "insufficient", "misaligned"]},
                            "reason": {"type": "string"},
                            "evidence_ids": {"type": "array", "items": {"type": "string", "enum": allowed_refs}},
                            "required_changes": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            }
        },
    }
    contract = OutputContract(
        role="research_reviewer",
        output_schema=schema,
        semantic_validator="research_review",
        max_format_repairs=1,
    )

    # 1) Topic metadata pointer on passing constraints item drops cleanly to [].
    raw_meta = {
        "items": {
            "constraints": {"verdict": "pass", "reason": "No constraints violated.", "evidence_ids": ["packet:/topic/constraint_policy_version"], "required_changes": []},
            "grounding": {"verdict": "pass", "reason": "Grounded.", "evidence_ids": ["ev-aaaaaaaaaaaaaaaaaaaaaaaa"], "required_changes": []},
            rql_key: {"verdict": "pass", "reason": "Met.", "evidence_ids": ["packet:/target/payload/mechanism"], "required_changes": []},
        }
    }
    dec_meta = decode_output(raw_meta, contract)
    assert dec_meta["payload"]["items"]["constraints"]["evidence_ids"] == []
    assert dec_meta["recovery_protocol"] == "output-review-topic-root-ref/v1"

    # 2) In-scope requirement:rql-* alias alongside >=1 valid ref drops cleanly.
    raw_rql = {
        "items": {
            "constraints": {"verdict": "pass", "reason": "Adheres to requirement.", "evidence_ids": ["packet:/target/payload/mechanism", rql_key], "required_changes": []},
            "grounding": {"verdict": "pass", "reason": "Grounded.", "evidence_ids": ["ev-aaaaaaaaaaaaaaaaaaaaaaaa"], "required_changes": []},
            rql_key: {"verdict": "pass", "reason": "Met.", "evidence_ids": ["packet:/target/payload/mechanism"], "required_changes": []},
        }
    }
    dec_rql = decode_output(raw_rql, contract)
    assert dec_rql["payload"]["items"]["constraints"]["evidence_ids"] == ["packet:/target/payload/mechanism"]
    assert dec_rql["recovery_protocol"] == "output-review-requirement-alias-ref/v1"

    # 3) Negative guard: fabricated ev-* ID or unknown requirement:rql-* MUST still fail strictly!
    raw_fab = {
        "items": {
            "constraints": {"verdict": "pass", "reason": "Bad ref.", "evidence_ids": ["packet:/target/payload/mechanism", "requirement:rql-ffffffffffffffffffffffff"], "required_changes": []},
            "grounding": {"verdict": "pass", "reason": "Grounded.", "evidence_ids": ["ev-aaaaaaaaaaaaaaaaaaaaaaaa"], "required_changes": []},
            rql_key: {"verdict": "pass", "reason": "Met.", "evidence_ids": ["packet:/target/payload/mechanism"], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(raw_fab, contract)

    # 4) Negative guard: dropping topic metadata ref on grounding (minItems=1) MUST still fail strictly!
    raw_grounding_empty = {
        "items": {
            "constraints": {"verdict": "pass", "reason": "Ok.", "evidence_ids": [], "required_changes": []},
            "grounding": {"verdict": "pass", "reason": "No source.", "evidence_ids": ["packet:/topic/constraint_policy_version"], "required_changes": []},
            rql_key: {"verdict": "pass", "reason": "Met.", "evidence_ids": ["packet:/target/payload/mechanism"], "required_changes": []},
        }
    }
    with pytest.raises(OutputIssue):
        decode_output(raw_grounding_empty, contract)

