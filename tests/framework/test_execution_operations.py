from __future__ import annotations

import base64
import contextvars
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope, current_context
from edara.framework.execution.operations import OperationService, confirmed_not_sent
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient, ModelOutputError
from edara.framework.p1a.db import Database, now
from edara.framework.providers.live import prepare_call
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, idea_request


FIXTURE_OUTPUT = OutputContract(role="fixture", schema={"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}, semantic_validator="fixture/v1")

def _job(db, identity):
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               (identity, "fixture", "model", "fixture", "running", "{}", now()))
    db.conn.commit()


def _prepared(user="user"):
    profile = _profile()
    prepared = prepare_call(profile, [SystemMessage(content="system"), HumanMessage(content=user)], [], output_limit=4096)
    return profile, prepared


def _prepare(db, identity="op-1", job="job-1", *, user="user"):
    service = OperationService(db.conn)
    service.initialize()
    _job(db, job)
    profile, prepared = _prepared(user)
    service.prepare(identity, job_id=job, kind="fixture", profile=profile, prepared=prepared,
                    request={"system": "system", "user": user, "prepared": prepared.model_dump(mode="json")})
    return service, prepared


def _raw(prepared, *, usage=True, content='{"answer":"fixture"}', model="deepseek-flash", tokens=10):
    body = {"model": model, "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}
    if usage:
        body["usage"] = {"prompt_tokens": tokens, "completion_tokens": tokens, "total_tokens": tokens * 2}
    return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                            body_base64=base64.b64encode(json.dumps(body).encode()).decode())


def _proof():
    return FrameworkError("not_sent", json.dumps({"rule_version": "edara.connect-before-http/v1",
                                                 "phase": "connect", "exception_class": "ConnectTimeout"}))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "research.db")
    yield database
    database.close()


def test_claim_requires_job_context_and_atomic_shared_budget(db):
    service = OperationService(db.conn)
    service.initialize()
    profile, prepared = _prepared()
    _job(db, "job-no-context")
    with pytest.raises(FrameworkError) as error:
        service.prepare("no-scope", job_id="job-no-context", kind="fixture", profile=profile, prepared=prepared,
                        request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
    assert error.value.code == "execution_context_missing"
    quote = prepared.quote.cost_bound_microusd
    with execution_scope(db, kind="test", budget_microusd=quote * 2 - 1):
        service, _ = _prepare(db)
        _prepare(db, "op-2", "job-2", user="alt!")
        service.claim("op-1")
        with pytest.raises(FrameworkError) as error:
            service.claim("op-2")
        assert error.value.code == "budget_exceeded"
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == quote


def test_parallel_claims_cannot_overspend_one_shared_remainder(db):
    _, prepared = _prepared()
    quote = prepared.quote.cost_bound_microusd
    with execution_scope(db, kind="test", budget_microusd=quote):
        _prepare(db)
        _prepare(db, "op-2", "job-2", user="alt!")
        barrier = threading.Barrier(2)

        def claim(identity):
            worker = Database(db.path)
            try:
                barrier.wait(timeout=10)
                try:
                    return OperationService(worker.conn).claim(identity)["status"]
                except FrameworkError as exc:
                    return exc.code
            finally:
                worker.close()

        contexts = [contextvars.copy_context(), contextvars.copy_context()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contexts[index].run, claim, identity) for index, identity in enumerate(("op-1", "op-2"))]
            assert sorted(f.result(timeout=20) for f in futures) == ["budget_exceeded", "granted"]
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == quote


def test_saved_raw_replays_without_new_attempt_and_survives_connection_reopen(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.capture_raw("op-1", 1, _raw(prepared))
    reopened = Database(db.path)
    try:
        service = OperationService(reopened.conn)
        first = service.process_saved("op-1")
        assert first["result"] == {"answer": "fixture"}
        assert first["billing_status"] == "settled"
        assert service.process_saved("op-1") == first
        assert reopened.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
        assert reopened.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_settlement'")["n"] == 1
    finally:
        reopened.close()


def test_billing_unknown_can_supply_valid_json_without_releasing_hold(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.capture_raw("op-1", 1, _raw(prepared, usage=False))
        result = service.process_saved("op-1")
        assert result["billing_status"] == "billing_unknown"
        assert result["transport_status"] == "response_captured"
        assert result["result"] == {"answer": "fixture"}
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == prepared.quote.cost_bound_microusd
        with pytest.raises(FrameworkError) as error:
            service.reconcile_evidence("op-1", {"cost_microusd": 0})
        assert error.value.code == "unsupported_evidence"
        assert service.reconcile_evidence("op-1", {"kind": "saved_raw", "raw_id": result["raw_id"]}) == result


def test_saved_result_cross_run_is_pure_read_and_cannot_authorize_new_send(db, monkeypatch):
    with execution_scope(db, kind="test", budget_microusd=100_000,
                         config={"frozen_profile": _profile().model_dump(mode="json")}):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.capture_raw("op-1", 1, _raw(prepared))
        original = service.process_saved("op-1")
    async def forbidden(*args, **kwargs):
        raise AssertionError("Saved results must never call a model")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", forbidden)
    with execution_scope(db, kind="new-research-run", budget_microusd=100_000):
        _job(db, "new-job")
        before = list(db.conn.iterdump())
        changes = db.conn.total_changes
        with sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True) as read_conn:
            saved = OperationService(read_conn).saved_result("op-1", {"system": "system", "user": "user"})
            assert read_conn.total_changes == 0
        assert saved["result"] == original["result"] and saved["origin_job_id"] == "job-1"
        assert saved["continuation_id"] is None
        assert db.conn.total_changes == changes and list(db.conn.iterdump()) == before
        with pytest.raises(FrameworkError, match="continuation receipt"):
            service.verify_receipt("op-1", "new-job")
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_continuation'")["n"] == 0


@pytest.mark.parametrize("fault", ["fake", "model", "parsed", "config"])
def test_saved_result_rechecks_provider_model_parser_and_frozen_configuration(db, fault):
    with execution_scope(db, kind="test", budget_microusd=100_000) as execution:
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.capture_raw("op-1", 1, _raw(prepared))
        service.process_saved("op-1")
        if fault == "fake":
            db.execute("DROP TRIGGER immutable_execution_operations_update")
            db.execute("UPDATE execution_operations SET provider='fake' WHERE operation_id='op-1'")
        elif fault == "model":
            db.execute("DROP TRIGGER immutable_execution_operations_update")
            db.execute("UPDATE execution_operations SET model='different-model' WHERE operation_id='op-1'")
        elif fault == "parsed":
            db.execute("DROP TRIGGER immutable_execution_commands_update")
            db.execute("UPDATE execution_commands SET result_json=json_set(result_json, '$.result_json', '{}') WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')='op-1'")
        else:
            db.execute("UPDATE execution_state SET config_json='{}' WHERE execution_id=?", (execution["execution_id"],))
        db.conn.commit()
        changes = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            service.saved_result("op-1")
        assert error.value.code == "operation_receipt_invalid" and db.conn.total_changes == changes


def test_saved_result_rejects_fake_call_without_operation_raw_proof(db):
    service = OperationService(db.conn)
    service.initialize()
    _job(db, "fake-job")
    db.execute(
        "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
        ("fake", "fake_call", "fake-call", json.dumps({"call_id": "fake-call", "job_id": "fake-job", "kind": "fixture", "provider": "fake", "model": "fixture"}), now()),
    )
    db.conn.commit()
    with pytest.raises(FrameworkError) as error:
        service.saved_result("fake-call")
    assert error.value.code == "operation_missing"


@pytest.mark.parametrize("kind", ["bad_json", "wrong_model"])
def test_paid_invalid_result_never_becomes_valid_or_resends(db, kind):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        response = _raw(prepared, content="not JSON") if kind == "bad_json" else _raw(prepared, model="another-model")
        service.capture_raw("op-1", 1, response)
        with pytest.raises(FrameworkError):
            service.process_saved("op-1")
        assert service.bound_result("op-1") is None
        assert service.claim("op-1")["status"] == "received"
        assert len(service.get("op-1")["attempts"]) == 1
        budget = RuntimeService(db.conn).budget()
        assert budget["settled_cost_microusd"] > 0 if kind == "bad_json" else budget["unknown_hold_microusd"] > 0


def test_unknown_attempt_is_preserved_and_new_owner_does_not_resend(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, _ = _prepare(db)
        service.claim("op-1")
        old_owner = current_context(db.conn)["owner_token"]
        assert service.reconcile("op-1")["transport_status"] == "dispatching"
    with execution_scope(db, kind="recovery", budget_microusd=100_000):
        assert current_context(db.conn)["owner_token"] != old_owner
        assert service.reconcile("op-1")["transport_status"] == "outcome_unknown"
        _job(db, "recovery-job")
        with pytest.raises(FrameworkError) as error:
            service.claim("op-1", job_id="recovery-job")
        assert error.value.code == "outcome_unknown"
        assert len(service.get("op-1")["attempts"]) == 1
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_only_typed_unsent_proof_and_frozen_retry_policy_allow_another_attempt(db):
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    with execution_scope(db, kind="test", budget_microusd=100_000, config=config):
        service, _ = _prepare(db)
        for number in (1, 2, 3):
            assert service.claim("op-1")["attempt_number"] == number
            service.record_failure("op-1", number, _proof())
        with pytest.raises(FrameworkError) as error:
            service.claim("op-1")
        assert error.value.code == "not_sent_exhausted"
        assert len(service.get("op-1")["attempts"]) == 3
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_transport_receipt'")["n"] == 3
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == 0
    assert confirmed_not_sent(FrameworkError("not_sent", "connection failed")) is None


def test_disabled_unsent_policy_does_not_gain_retry_on_new_run(db):
    with execution_scope(db, kind="test", budget_microusd=100_000,
                         config={"recovery_policy": {"confirmed_not_sent": {"enabled": False}}}):
        service, _ = _prepare(db)
        service.claim("op-1")
        service.record_failure("op-1", 1, _proof())
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    with execution_scope(db, kind="recovery", budget_microusd=100_000, config=config):
        _job(db, "recovery-job")
        with pytest.raises(FrameworkError) as error:
            service.claim("op-1", job_id="recovery-job")
        assert error.value.code == "not_sent_exhausted"


def test_explicit_continuation_retains_original_call_and_parent_scopes(db):
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    with execution_scope(db, kind="test", budget_microusd=100_000, config=config):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.record_failure("op-1", 1, _proof())
        origin = current_context(db.conn)["execution_id"]
    with execution_scope(db, kind="recovery", budget_microusd=100_000):
        _job(db, "consumer-job")
        assert service.claim("op-1", job_id="consumer-job")["attempt_number"] == 2
        service.capture_raw("op-1", 2, _raw(prepared))
        result = service.process_saved("op-1", job_id="consumer-job")
        assert result["continuation_id"]
        assert result["origin_job_id"] == "job-1"
        assert db.fetchone("SELECT job_id FROM execution_operations WHERE operation_id='op-1'")["job_id"] == "job-1"
        assert service.get("op-1")["attempts"][0]["execution_id"] == origin
        assert service.get("op-1")["attempts"][1]["execution_id"] == current_context(db.conn)["execution_id"]


def test_same_job_kind_cannot_escape_unknown_by_changing_request(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.record_failure("op-1", 1, FrameworkError("outcome_unknown", "Lost response"))
        changed = prepare_call(_profile(), [SystemMessage(content="different"), HumanMessage(content="different")], [], output_limit=4096)
        with pytest.raises(FrameworkError) as error:
            service.prepare("new-identity", job_id="job-1", kind="fixture", profile=_profile(), prepared=changed,
                            request={"system": "different", "user": "different", "prepared": changed.model_dump(mode="json")})
        assert error.value.code == "operation_identity_conflict"


def test_audited_messages_must_match_actual_frozen_wire(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service = OperationService(db.conn)
        service.initialize()
        _job(db, "job-1")
        profile, prepared = _prepared()
        with pytest.raises(FrameworkError) as error:
            service.prepare("mismatched-wire", job_id="job-1", kind="fixture", profile=profile, prepared=prepared,
                            request={"system": "different instructions", "user": "user", "prepared": prepared.model_dump(mode="json")})
        assert error.value.code == "identity_conflict"
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0


def test_live_client_unknown_does_not_resend_and_billing_unknown_is_usable(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        raise FrameworkError("outcome_unknown", "Provider may have executed")

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "unknown-job")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        for _ in range(2):
            with pytest.raises(FrameworkError) as error:
                client.complete_json("system", "user", job_id="unknown-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert error.value.code == "outcome_unknown"
        assert len(sent) == 1

        async def without_usage(prepared, profile):
            sent.append(prepared.request_fingerprint)
            return _raw(prepared, usage=False)

        monkeypatch.setattr("edara.framework.providers.live.send_raw", without_usage)
        _job(db, "known-response-job")
        assert client.complete_json("system", "different user", job_id="known-response-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        assert OperationService(db.conn).bound_result(client.last_call_id)["billing_status"] == "billing_unknown"
        assert len(sent) == 2


def test_unknown_work_cannot_escape_by_new_run_job_or_profile(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, _ = _prepare(db)
        service.claim("op-1")
        service.record_failure("op-1", 1, FrameworkError("outcome_unknown", "Lost response"))
    with execution_scope(db, kind="new-run", budget_microusd=100_000):
        _job(db, "new-job")
        profile = _profile().model_copy(update={"profile_id": "different-profile"})
        prepared = prepare_call(profile, [SystemMessage(content="system"), HumanMessage(content="user")], [], output_limit=4096)
        with pytest.raises(FrameworkError) as error:
            service.prepare("new-operation", job_id="new-job", kind="fixture", profile=profile, prepared=prepared,
                            request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
        assert error.value.code == "operation_continuation_required"
        assert "op-1" in str(error.value)
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1


def test_three_independent_reviewer_slots_may_have_identical_wire(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service = OperationService(db.conn)
        service.initialize()
        profile, prepared = _prepared()
        for index in range(3):
            job = f"reviewer-job-{index}"
            _job(db, job)
            db.execute("UPDATE jobs SET payload=? WHERE job_id=?",
                       (json.dumps({"reviewer": {"reviewer_id": f"reviewer-{index}"}}), job))
            db.conn.commit()
            service.prepare(f"reviewer-op-{index}", job_id=job, kind="research_reviewer", profile=profile,
                            prepared=prepared, request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
            assert service.claim(f"reviewer-op-{index}")["status"] == "granted"
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 3


@pytest.mark.parametrize("complete", [False, True])
def test_legacy_unknown_exact_work_is_read_only_and_requires_complete_response(db, monkeypatch, complete):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    _, prepared = _prepared()
    request = json.dumps({"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
    raw = _raw(prepared, usage=False).model_dump_json() if complete else None
    db.execute(
        "CREATE TABLE IF NOT EXISTS calls ("
        "call_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, kind TEXT NOT NULL, provider TEXT NOT NULL, "
        "model TEXT NOT NULL, phase TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, "
        "request_sha256 TEXT, response_sha256 TEXT, cost_microusd INTEGER NOT NULL DEFAULT 0, "
        "held_microusd INTEGER NOT NULL DEFAULT 0, request_json TEXT, response_json TEXT, error TEXT, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,phase,attempt,cost_microusd,"
               "held_microusd,request_json,response_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("legacy-call", "missing-historical-job", "fixture", "live", "deepseek-flash", prepared.request_fingerprint,
                "unknown", 1, 0, 77, request, raw, now(), now()))
    db.conn.commit()
    before = dict(db.fetchone("SELECT * FROM calls WHERE call_id='legacy-call'"))
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        return _raw(prepared)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "new-job")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        if complete:
            assert client.complete_json("system", "user", job_id="new-job", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
            assert len(sent) == 1
        else:
            with pytest.raises(FrameworkError) as error:
                client.complete_json("system", "user", job_id="new-job", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert error.value.code == "legacy_unknown_dependency"
            assert "legacy-call" in str(error.value)
            assert not sent
        assert dict(db.fetchone("SELECT * FROM calls WHERE call_id='legacy-call'")) == before
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] == 77
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE job_id='missing-historical-job'")["n"] == 0


def test_actual_cost_above_quote_is_recorded_and_blocks_scope(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        service.capture_raw("op-1", 1, _raw(prepared, tokens=100_000))
        service.process_saved("op-1")
        budget = RuntimeService(db.conn).budget()
        assert budget["settled_cost_microusd"] > prepared.quote.cost_bound_microusd
        assert budget["blocked"]


def test_live_client_cancellation_saves_complete_bytes_for_local_replay(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        error = RuntimeError("Connection cleanup failed after EOF")
        error.complete_raw_response = _raw(prepared)
        raise error

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "job-1")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        with pytest.raises(RuntimeError, match="cleanup"):
            client.complete_json("system", "user", job_id="job-1", kind="fixture", output_contract=FIXTURE_OUTPUT)
        assert OperationService(db.conn).get(client.last_call_id)["raw"] is not None
        assert client.complete_json("system", "user", job_id="job-1", kind="fixture", output_contract=FIXTURE_OUTPUT) == {"answer": "fixture"}
        assert len(sent) == 1


def test_pause_during_response_keeps_raw_and_billing_but_blocks_author_consumption(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")

    async def send(prepared, profile):
        current = current_context(db.conn)
        RuntimeService(db.conn).control(current["execution_id"], "pause", expected_control_revision=0,
                                       idempotency_key="pause-inflight")
        return _raw(prepared)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "job-1")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        with pytest.raises(FrameworkError) as error:
            client.complete_json("system", "user", job_id="job-1", kind="fixture", output_contract=FIXTURE_OUTPUT)
        assert error.value.code in {"runtime_paused", "runtime_control_changed"}
        assert OperationService(db.conn).bound_result(client.last_call_id)["result"] == {"answer": "fixture"}


def test_outer_transaction_cannot_send_or_be_implicitly_committed(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    sent = []

    async def send(prepared, profile):
        sent.append(prepared.request_fingerprint)
        return _raw(prepared)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "job-1")
        OperationService(db.conn).initialize()
        db.conn.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO meta(key,value) VALUES('caller-uncommitted','preserve transaction')")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        with pytest.raises(FrameworkError) as error:
            client.complete_json("system", "user", job_id="job-1", kind="fixture", output_contract=FIXTURE_OUTPUT)
        assert error.value.code == "operation_transaction_open"
        assert db.conn.in_transaction
        assert db.fetchone("SELECT value FROM meta WHERE key='caller-uncommitted'")["value"] == "preserve transaction"
        assert not sent
        db.conn.rollback()
        assert db.fetchone("SELECT 1 FROM meta WHERE key='caller-uncommitted'") is None
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0


@pytest.mark.parametrize("model,content,shape_error", [("deepseek-flash", "not JSON", True),
                                                     ("wrong-model", '{"answer":"valid JSON"}', False)])
def test_client_only_adapts_complete_content_shape_failure_to_format_error(db, monkeypatch, model, content, shape_error):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")

    async def send(prepared, profile):
        return _raw(prepared, model=model, content=content)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="test", budget_microusd=100_000):
        _job(db, "job-1")
        client = LiveModelClient(db, _profile(), budget_microusd=100_000)
        with pytest.raises(FrameworkError) as error:
            client.complete_json("system", "user", job_id="job-1", kind="fixture", output_contract=FIXTURE_OUTPUT)
        assert isinstance(error.value, OutputIssue) is shape_error
        assert error.value.code == ("output_contract_blocked" if shape_error else "response_model_mismatch")
        assert len(OperationService(db.conn).get(client.last_call_id)["attempts"]) == 1


def test_operation_profile_must_belong_to_frozen_runtime_configuration(db):
    allowed = _profile().model_copy(update={"profile_id": "only-configured-profile"})
    config = {"runtime_config_schema": "execution-config/v1", "model_config": allowed.model_dump(mode="json")}
    with execution_scope(db, kind="test", budget_microusd=100_000, config=config):
        service = OperationService(db.conn)
        service.initialize()
        _job(db, "job-1")
        profile, prepared = _prepared()
        with pytest.raises(FrameworkError) as error:
            service.prepare("not-configured", job_id="job-1", kind="fixture", profile=profile, prepared=prepared,
                            request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
        assert error.value.code == "operation_profile_not_authorized"
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0


@pytest.mark.parametrize("changed", ["head", "evidence"])
def test_scientific_inputs_changed_after_prepare_block_claim(research, changed):
    db, scientific, contract = research
    version = scientific.create_version(idea_request(contract))
    with execution_scope(db, kind="test", budget_microusd=100_000):
        operations = OperationService(db.conn)
        operations.initialize()
        _job(db, "target-job")
        db.execute("UPDATE jobs SET payload=? WHERE job_id='target-job'",
                   (json.dumps({"target_version_id": version["version_id"]}),))
        db.conn.commit()
        profile, prepared = _prepared()
        operations.prepare("target-operation", job_id="target-job", kind="fixture", profile=profile, prepared=prepared,
                           request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
        if changed == "head":
            scientific.create_version(idea_request(contract, head=version["version_id"], key="changed-after-prepare",
                payload={**version["payload"], "prediction": "A different observable prediction supersedes this draft."}))
        else:
            db.execute("UPDATE evidence SET status='rejected' WHERE evidence_id='e1'")
            db.conn.commit()
        with pytest.raises(FrameworkError) as error:
            operations.claim("target-operation")
        assert error.value.code == "runtime_inputs_changed"
        assert operations.get("target-operation")["attempts"] == []
        assert RuntimeService(db.conn).budget()["outstanding_hold_microusd"] == 0


def test_saved_raw_processing_does_not_revalidate_scientific_send_dependencies(research):
    db, scientific, contract = research
    version = scientific.create_version(idea_request(contract))
    with execution_scope(db, kind="test", budget_microusd=100_000):
        operations = OperationService(db.conn)
        operations.initialize()
        _job(db, "target-job")
        db.execute("UPDATE jobs SET payload=? WHERE job_id='target-job'",
                   (json.dumps({"target_version_id": version["version_id"]}),))
        db.conn.commit()
        profile, prepared = _prepared()
        operations.prepare("target-operation", job_id="target-job", kind="fixture", profile=profile, prepared=prepared,
                           request={"system": "system", "user": "user", "prepared": prepared.model_dump(mode="json")})
        operations.claim("target-operation")
        operations.capture_raw("target-operation", 1, _raw(prepared))
        db.execute("UPDATE evidence SET status='rejected' WHERE evidence_id='e1'")
        db.conn.commit()
        assert operations.process_saved("target-operation")["result"] == {"answer": "fixture"}
        assert scientific.eligibility(version["version_id"])["qualification"] == "stale"
        assert len(operations.get("target-operation")["attempts"]) == 1


def test_existing_continuation_can_process_received_raw_after_pause(db):
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    with execution_scope(db, kind="test", budget_microusd=100_000, config=config):
        operations, prepared = _prepare(db)
        operations.claim("op-1")
        operations.record_failure("op-1", 1, _proof())
    with execution_scope(db, kind="recovery", budget_microusd=100_000):
        _job(db, "consumer-job")
        operations.claim("op-1", job_id="consumer-job")
        context = current_context(db.conn)
        RuntimeService(db.conn).control(context["execution_id"], "pause", expected_control_revision=0,
                                       idempotency_key="pause-continuation")
        operations.capture_raw("op-1", 2, _raw(prepared))
        receipt = operations.process_saved("op-1", job_id="consumer-job")
        assert receipt["result"] == {"answer": "fixture"}
        assert receipt["continuation_id"]
        assert receipt["billing_status"] == "settled"
        assert len(operations.get("op-1")["attempts"]) == 2


def test_new_owner_finishes_abandoned_stop_without_resend_or_lost_hold(db):
    with execution_scope(db, kind="test", budget_microusd=100_000):
        operations, prepared = _prepare(db)
        operations.claim("op-1")
        original_execution = current_context(db.conn)["execution_id"]
        runtime = RuntimeService(db.conn)
        runtime.control(original_execution, "stop", expected_control_revision=0, idempotency_key="stop-abandoned")
        assert runtime.get_execution(original_execution)["status"] == "draining"
    assert runtime.get_execution(original_execution)["status"] == "draining"
    with execution_scope(db, kind="recovery", budget_microusd=100_000):
        assert runtime.get_execution(original_execution)["status"] == "stopped"
        finished = db.fetchone("SELECT finished_at FROM jobs WHERE job_id=?", (original_execution,))["finished_at"]
        assert operations.get("op-1")["transport_status"] == "outcome_unknown"
        assert runtime.budget()["unknown_hold_microusd"] == prepared.quote.cost_bound_microusd
        operations.capture_raw("op-1", 1, _raw(prepared, usage=False))
        assert operations.process_saved("op-1")["billing_status"] == "billing_unknown"
        runtime.acknowledge(original_execution)
        assert db.fetchone("SELECT finished_at FROM jobs WHERE job_id=?", (original_execution,))["finished_at"] == finished
        assert runtime.get_execution(original_execution)["status"] == "stopped"
        assert runtime.budget()["unknown_hold_microusd"] == prepared.quote.cost_bound_microusd
        assert len(operations.get("op-1")["attempts"]) == 1
