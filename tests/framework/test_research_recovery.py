from __future__ import annotations

import json
import hashlib
import pytest

from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.p1a.client import LiveModelClient
from edara.framework.providers.live import prepare_call
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.reviews import Reviewer, create_bundle, evaluate_bundle, get_bundle, recover_bundle, run_bundle
from edara.framework.research import reviews as review_engine
from tests.framework.test_execution_operations import _raw, _proof
from edara.framework.domain.live import PreparedModelCall
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_reviews import _inputs


class SavedResponseClient:
    def __init__(self, db, *, crash=False, usage=True, not_sent=False, pause=False):
        self.db, self.crash, self.usage, self.not_sent = db, crash, usage, not_sent
        self.profile = _profile()
        self.phase = "research_review"
        self.invocations = 0
        self.resumptions = 0
        self.pause = pause

    def complete_json(self, system, user, *, job_id, kind):
        self.invocations += 1
        operations = OperationService(self.db.conn)
        operations.initialize()
        prepared = prepare_call(self.profile, [SystemMessage(content=system), HumanMessage(content=user)], [], output_limit=4096)
        operation_id = "op-" + job_id
        operations.prepare(operation_id, job_id=job_id, kind=kind, profile=self.profile, prepared=prepared,
                           request={"system": system, "user": user, "prepared": prepared.model_dump(mode="json")})
        operations.claim(operation_id)
        if self.not_sent:
            failure = _proof()
            operations.record_failure(operation_id, 1, failure)
            raise failure
        if self.pause:
            context = current_context(self.db.conn)
            RuntimeService(self.db.conn).control(context["execution_id"], "pause",
                expected_control_revision=context["control_revision"], idempotency_key="pause-during-response",
                reason="Pause while a response is in flight")
        output = FakeStageClient(self.db).response(json.loads(user))
        operations.capture_raw(operation_id, 1, _raw(prepared, usage=self.usage, content=json.dumps(output)))
        if self.crash:
            raise FrameworkError("fixture_crash", "Interrupted after complete raw capture")
        return operations.process_saved(operation_id)["result"]

    def resume_operation(self, operation_id, *, job_id):
        self.resumptions += 1
        operations = OperationService(self.db.conn)
        original = operations.get(operation_id)
        claimed = operations.claim(operation_id, job_id=job_id)
        prepared = PreparedModelCall.model_validate(original["prepared"])
        output = FakeStageClient(self.db).response(json.loads(original["request"]["user"]))
        operations.capture_raw(operation_id, claimed["attempt_number"], _raw(prepared, content=json.dumps(output)))
        return operations.process_saved(operation_id, job_id=job_id)["result"]


def _suite(db, *, crash=False, usage=True, not_sent=False):
    profile = _profile()
    config_hash = hashlib.sha256(json.dumps(profile.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    return [Reviewer(f"reviewer-{i}", profile.model_family, config_hash,
                     SavedResponseClient(db, crash=crash and i == 1, usage=usage, not_sent=not_sent and i == 1)) for i in range(1, 4)]


def _bundle(db, reviewers):
    _, packet, binding, policy = _inputs(db, reviewers=reviewers)
    policy.update(mode="live", budget_microusd=100_000, author_model_family="author-fixture")
    return create_bundle(db.conn, binding=binding, packet=packet, stage="idea", policy=policy)


class FixtureCrash(BaseException):
    pass


def _live_suite(db):
    return [Reviewer(item.reviewer_id, item.model_family, item.config_hash,
                     LiveModelClient(db, _profile(), budget_microusd=100_000, phase="research_review"))
            for item in _suite(db)]


def _mock_review_transport(monkeypatch, db):
    from edara.framework.providers import live
    sends = []

    async def send(prepared, profile):
        sends.append(prepared.request_fingerprint)
        request = json.loads(prepared.body["messages"][-1]["content"])
        output = FakeStageClient(db).response(request)
        return _raw(prepared, content=json.dumps(output))

    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    monkeypatch.setattr(live, "send_raw", send)
    return sends


@pytest.mark.parametrize("boundary", ["crash", "credential_missing"])
def test_managed_never_started_slot_recovers_without_replacing_original_attempt(tmp_path, monkeypatch, boundary):
    db = Database(tmp_path / "research.db")
    sends = _mock_review_transport(monkeypatch, db)
    reviewers = _live_suite(db)
    try:
        if boundary == "crash":
            def crash(*args, **kwargs):
                raise FixtureCrash("after reservation before client preparation")
            monkeypatch.setattr(reviewers[0].client, "complete_json", crash)
            with pytest.raises(FixtureCrash), execution_scope(db, kind="review", budget_microusd=100_000):
                bundle = _bundle(db, reviewers)
                run_bundle(db, bundle, reviewers)
        else:
            monkeypatch.delenv("DEEPSEEK_API_KEY")
            with execution_scope(db, kind="review", budget_microusd=100_000):
                bundle = _bundle(db, reviewers)
                assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
            monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
        original = dict(db.fetchone("SELECT * FROM research_review_attempts"))
        assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'") or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_commands WHERE kind='review_dispatch'")["n"] == 1
        with execution_scope(db, kind="review_recovery", budget_microusd=100_000):
            assert run_bundle(db, bundle, _live_suite(db))["status"] == "pass"
        assert len(sends) == 3
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_attempts")["n"] == 3
        assert dict(db.fetchone("SELECT * FROM research_review_attempts WHERE attempt_id=?", (original["attempt_id"],))) == original
        rec_row = db.fetchone(
            "SELECT result_json FROM research_commands WHERE kind='review_recovery' AND json_extract(result_json,'$.attempt_id')=?",
            (original["attempt_id"],),
        )
        assert rec_row is not None
        recovery = json.loads(rec_row["result_json"])
        call = db.fetchone("SELECT job_id FROM execution_operations WHERE operation_id=?", (recovery["operation_id"],))
        assert call["job_id"] == recovery["job_id"] != original["job_id"]
        assert evaluate_bundle(db.conn, bundle)["status"] == "pass"
    finally:
        db.close()


def test_legacy_no_call_slot_cannot_claim_never_started_proof(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    sends = _mock_review_transport(monkeypatch, db)
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000):
            reviewers = _suite(db)
            def unjournaled(*args, **kwargs):
                raise FrameworkError("fixture_interrupted", "An unbound client may have sent work")
            monkeypatch.setattr(reviewers[0].client, "complete_json", unjournaled)
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
        original = dict(db.fetchone("SELECT * FROM research_review_attempts"))
        with execution_scope(db, kind="review_recovery", budget_microusd=100_000):
            result = run_bundle(db, bundle, _live_suite(db))
            assert result["recovery_error"]["code"] == "review_protocol_unbound"
        assert sends == []
        assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'") or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
        assert dict(db.fetchone("SELECT * FROM research_review_attempts")) == original
    finally:
        db.close()


@pytest.mark.parametrize("boundary", ["active_owner", "unjournaled_response", "changed_recovery_policy"])
def test_never_started_proof_rejects_active_or_observed_or_reconfigured_slot(tmp_path, monkeypatch, boundary):
    db = Database(tmp_path / "research.db")
    sends = _mock_review_transport(monkeypatch, db)
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000):
            reviewers = _live_suite(db)
            if boundary == "unjournaled_response":
                monkeypatch.setattr(reviewers[0].client, "complete_json",
                    lambda system, user, **kwargs: FakeStageClient(db).response(json.loads(user)))
            else:
                monkeypatch.delenv("DEEPSEEK_API_KEY")
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
            monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
            if boundary == "active_owner":
                result = run_bundle(db, bundle, _live_suite(db))
                assert result["recovery_error"]["code"] == "review_slot_active"
        if boundary != "active_owner":
            config = ({"recovery_policy": {"confirmed_not_sent": {"enabled": False}}}
                      if boundary == "changed_recovery_policy" else None)
            with execution_scope(db, kind="review_recovery", budget_microusd=100_000, config=config):
                result = run_bundle(db, bundle, _live_suite(db))
                expected = "review_configuration_missing" if config else "review_slot_already_observed"
                assert result["recovery_error"]["code"] == expected
        assert sends == []
        assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'") or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_attempts")["n"] == 1
    finally:
        db.close()


@pytest.mark.parametrize("second_boundary", ["before_prepare", "after_prepare"])
def test_never_started_consumer_crash_keeps_one_operation_and_one_vote(tmp_path, monkeypatch, second_boundary):
    db = Database(tmp_path / "research.db")
    sends = _mock_review_transport(monkeypatch, db)
    def crash(*args, **kwargs):
        raise FixtureCrash("Interrupted before first transport claim")
    try:
        reviewers = _live_suite(db)
        monkeypatch.setattr(reviewers[0].client, "complete_json", crash)
        with pytest.raises(FixtureCrash), execution_scope(db, kind="review", budget_microusd=100_000):
            bundle = _bundle(db, reviewers)
            run_bundle(db, bundle, reviewers)
        original = dict(db.fetchone("SELECT * FROM research_review_attempts"))
        with monkeypatch.context() as interrupt:
            reviewers = _live_suite(db)
            if second_boundary == "before_prepare":
                interrupt.setattr(reviewers[0].client, "complete_json", crash)
            else:
                interrupt.setattr(OperationService, "claim", crash)
            with pytest.raises(FixtureCrash), execution_scope(db, kind="review_recovery", budget_microusd=100_000):
                run_bundle(db, bundle, reviewers)
        has_ops = db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'")
        old_calls = [dict(row) for row in db.fetchall("SELECT operation_id AS call_id, job_id FROM execution_operations")] if has_ops else []
        assert len(old_calls) == (1 if second_boundary == "after_prepare" else 0)
        assert sends == []
        with execution_scope(db, kind="review_recovery", budget_microusd=100_000):
            assert run_bundle(db, bundle, _live_suite(db))["status"] == "pass"
        assert len(sends) == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_attempts")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM research_commands WHERE kind='review_recovery'")["n"] == 1
        for old_call in old_calls:
            assert dict(db.fetchone("SELECT operation_id AS call_id, job_id FROM execution_operations WHERE operation_id=?", (old_call["call_id"],))) == old_call
        assert dict(db.fetchone("SELECT * FROM research_review_attempts WHERE attempt_id=?", (original["attempt_id"],))) == original
    finally:
        db.close()


def test_review_accepts_valid_raw_with_unknown_billing_without_releasing_hold(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000):
            reviewers = _suite(db, usage=False)
            bundle = _bundle(db, reviewers)
            result = run_bundle(db, bundle, reviewers)
            assert result["status"] == "pass"
            assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE billing_status='billing_unknown'")["n"] == 3
        assert evaluate_bundle(db.conn, bundle)["status"] == "pass"
    finally:
        db.close()


def test_stopped_run_raw_recovery_keeps_original_attempt_and_continues_unstarted_reviewers(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000) as old:
            reviewers = _suite(db, crash=True)
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
            attempt = dict(db.fetchone("SELECT * FROM research_review_attempts"))
            operation = dict(db.fetchone("SELECT * FROM execution_operations"))
            RuntimeService(db.conn).control(old["execution_id"], "stop", expected_control_revision=0,
                                            idempotency_key="stop", reason="End this execution")
        with execution_scope(db, kind="review_recovery", budget_microusd=100_000) as new:
            recovered = recover_bundle(db, bundle)
            assert recovered["status"] == "pending"
            assert recovered["recovery_ids"]
            continued = _suite(db)
            assert run_bundle(db, bundle, continued)["status"] == "pass"
            assert continued[0].client.invocations == 0
            assert [r.client.invocations for r in continued[1:]] == [1, 1]
            jobs = db.fetchall("SELECT execution_id,parent_job_id FROM jobs WHERE kind='research_reviewer' ORDER BY rowid")
            assert jobs[0]["execution_id"] == old["execution_id"]
            assert all(row["execution_id"] == new["execution_id"] for row in jobs[1:])
        assert dict(db.fetchone("SELECT * FROM research_review_attempts WHERE attempt_id=?", (attempt["attempt_id"],))) == attempt
        assert dict(db.fetchone("SELECT * FROM execution_operations WHERE operation_id=?", (operation["operation_id"],))) == operation
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3
        assert get_bundle(db.conn, bundle)["attempts"][0]["original_status"] == attempt["status"]
        assert RuntimeService(db.conn).get_execution(old["execution_id"])["status"] == "stopped"
        assert evaluate_bundle(db.conn, bundle)["status"] == "pass"
    finally:
        db.close()


def test_not_sent_review_continues_original_operation_in_new_run(tmp_path):
    db = Database(tmp_path / "research.db")
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000, config=config) as old:
            reviewers = _suite(db, not_sent=True)
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
            original = dict(db.fetchone("SELECT * FROM execution_operations"))
            first_attempt = dict(db.fetchone("SELECT * FROM execution_attempts"))
            RuntimeService(db.conn).control(old["execution_id"], "stop", expected_control_revision=0,
                                            idempotency_key="stop", reason="End this run")
        with execution_scope(db, kind="review", budget_microusd=100_000, config=config) as new:
            reviewers = _suite(db)
            assert run_bundle(db, bundle, reviewers)["status"] == "pass"
            assert reviewers[0].client.invocations == 0
            assert reviewers[0].client.resumptions == 1
            second = db.fetchone("SELECT * FROM execution_attempts WHERE operation_id=? AND number=2", (original["operation_id"],))
            assert second["execution_id"] == new["execution_id"]
        assert dict(db.fetchone("SELECT * FROM execution_operations WHERE operation_id=?", (original["operation_id"],))) == original
        assert dict(db.fetchone("SELECT * FROM execution_attempts WHERE operation_id=? AND number=1", (original["operation_id"],))) == first_attempt
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 4
    finally:
        db.close()


def test_reviewer_descriptor_cannot_claim_another_live_profile(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000):
            reviewers = _suite(db)
            reviewers[0] = Reviewer(reviewers[0].reviewer_id, "another-family", "f" * 64, reviewers[0].client)
            bundle = _bundle(db, reviewers)
            assert run_bundle(db, bundle, reviewers)["status"] == "unavailable"
            assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'") or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
    finally:
        db.close()


def test_pause_during_response_preserves_review_fact_and_sends_no_next_vote(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000) as execution:
            reviewers = _suite(db, usage=False)
            reviewers[0].client.pause = True
            bundle = _bundle(db, reviewers)
            with pytest.raises(FrameworkError) as error:
                run_bundle(db, bundle, reviewers)
            assert error.value.code in {"runtime_paused", "runtime_control_changed"}
            attempts = get_bundle(db.conn, bundle)["attempts"]
            assert len(attempts) == 1
            assert attempts[0]["status"] == "complete"
            assert [item.client.invocations for item in reviewers] == [1, 0, 0]
            assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0
            assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_promotions'") or db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
        assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "paused"
        assert evaluate_bundle(db.conn, bundle)["status"] == "pending"
    finally:
        db.close()


def test_multiple_saved_votes_have_distinct_recovery_consumers_and_one_action_cap(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000) as original:
            reviewers = _suite(db)
            bundle_id = _bundle(db, reviewers)
            bundle = get_bundle(db.conn, bundle_id)
            for reviewer in reviewers:
                reviewer.client.crash = True
                review_engine._perform(db, bundle, reviewer, role="reviewer")
            before = [dict(row) for row in db.fetchall("SELECT * FROM research_review_attempts")]
            RuntimeService(db.conn).control(original["execution_id"], "stop", expected_control_revision=0,
                                            idempotency_key="stop", reason="Stop interrupted reviews")
        with execution_scope(db, kind="review_recovery", budget_microusd=0):
            result = recover_bundle(db, bundle_id)
            assert result["status"] == "pass"
            consumers = db.fetchall(
                "SELECT j.job_id,j.action_scope_id FROM jobs j JOIN research_commands r "
                "ON r.kind='review_recovery' AND json_extract(r.result_json,'$.job_id')=j.job_id"
            )
            assert len({row["job_id"] for row in consumers}) == 3
            assert len({row["action_scope_id"] for row in consumers}) == 1
        assert [dict(row) for row in db.fetchall("SELECT * FROM research_review_attempts")] == before
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3
    finally:
        db.close()


def test_raw_only_recovery_failure_has_blocked_jobs_and_never_sends(tmp_path):
    db = Database(tmp_path / "research.db")
    try:
        with execution_scope(db, kind="review", budget_microusd=100_000):
            reviewers = _suite(db, not_sent=True)
            bundle_id = _bundle(db, reviewers)
            assert run_bundle(db, bundle_id, reviewers)["status"] == "unavailable"
        with execution_scope(db, kind="review_recovery", budget_microusd=0):
            with pytest.raises(FrameworkError) as error:
                recover_bundle(db, bundle_id)
            assert error.value.code == "outcome_unknown"
            jobs = db.fetchall("SELECT status FROM jobs WHERE kind IN ('research_review_recovery','research_review_recovery_slot')")
            assert jobs and all(row["status"] == "blocked" for row in jobs)
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
        assert db.fetchone("SELECT COUNT(*) n FROM research_commands WHERE kind='review_recovery'")["n"] == 0
    finally:
        db.close()
