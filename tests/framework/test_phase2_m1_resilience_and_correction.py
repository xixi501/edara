"""M2.1 unit tests for providers/resilience.py, streamlined execution/correction.py, and ModelProfile."""
from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from pydantic import BaseModel, Field, ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import (
    complete_validated,
    consumed_output_receipt,
    parse_and_validate,
)
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.research.fake import FixtureJsonClient
from edara.framework.providers import live as providers_live
from edara.framework.providers.resilience import (
    DEFAULT_MODEL,
    EndpointCircuitBreaker,
    RetryBackoffConfig,
    classify_transport_outcome,
    invoke_with_resilience,
)


def _price() -> PriceProfile:
    return PriceProfile(
        version="fixture",
        input_microusd_per_million=300000,
        output_microusd_per_million=1200000,
        source_url="https://example.invalid/pricing",
        checked_on="2026-11-26",
        verified=True,
    )


def _profile(
    profile_id: str = "primary",
    *,
    base_url: str = "https://api.example.invalid/v1",
    structured_output: dict | None = None,
    parameters: dict | None = None,
) -> ModelProfile:
    return ModelProfile(
        profile_id=profile_id,
        account_id="acct-" + profile_id,
        rate_group="default",
        base_url=base_url,
        model="model-" + profile_id,
        credential_env="TEST_MODEL_KEY",
        context_window=128000,
        max_output_tokens=4096,
        context_margin=2048,
        capability_source="fixture",
        capability_verified=True,
        capability_basis="endpoint",
        pricing=_price(),
        model_family="family-" + profile_id,
        structured_output=structured_output,
        parameters=parameters if parameters is not None else {},
    )


def _raw_response(status_code: int, payload: dict, fingerprint: str = "fp-1") -> RawModelResponse:
    return RawModelResponse(
        status_code=status_code,
        headers={},
        body_base64=base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii"),
        request_fingerprint=fingerprint,
    )


class _SamplePayload(BaseModel):
    title: str = Field(min_length=3)
    score: int = Field(ge=0, le=10)


# --- ModelProfile capability flags ---

def test_model_profile_derives_supports_json_schema_and_supports_thinking():
    default_p = _profile()
    assert default_p.supports_json_schema is False
    assert default_p.supports_thinking is True

    schema_p = _profile(
        "json-schema",
        structured_output={
            "mode": "json_schema",
            "endpoint": "https://api.example.invalid/v1/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
        parameters={"thinking": {"type": "disabled"}},
    )
    assert schema_p.supports_json_schema is True
    assert schema_p.supports_thinking is False

    # Round-trip preserves explicit overrides
    explicit_false = ModelProfile.model_validate({
        **schema_p.model_dump(mode="json"),
        "supports_json_schema": False,
        "supports_thinking": True,
    })
    assert explicit_false.supports_json_schema is False
    assert explicit_false.supports_thinking is True


# --- parse_and_validate & complete_validated ---

def test_parse_and_validate_clean_and_fenced_json_without_repair():
    repair_calls = []

    def repair_fn(diff):
        repair_calls.append(diff)
        return "{}"

    clean = parse_and_validate('{"title": "Alpha", "score": 8}', _SamplePayload, repair_fn=repair_fn)
    assert clean.title == "Alpha" and clean.score == 8
    fenced = parse_and_validate('```json\n{"title": "Beta", "score": 5}\n```', _SamplePayload, repair_fn=repair_fn)
    assert fenced.title == "Beta" and fenced.score == 5
    assert repair_calls == []


def test_parse_and_validate_rejects_nonfinite_json_and_performs_at_most_one_bounded_repair():
    seen_diffs = []

    def repair_once(diff):
        seen_diffs.append(diff)
        return '{"title": "Repaired", "score": 7}'

    # Invalid score triggers 1 repair with ValidationError.errors(include_input=False)
    repaired = parse_and_validate('{"title": "BadInputSecret", "score": 99}', _SamplePayload, repair_fn=repair_once)
    assert repaired.title == "Repaired" and repaired.score == 7
    assert len(seen_diffs) == 1
    assert "schema" in seen_diffs[0]
    assert "input" not in seen_diffs[0]["errors"][0]
    assert "BadInputSecret" not in json.dumps(seen_diffs[0])

    # Nonfinite NaN is rejected and repaired at most once
    seen_diffs.clear()
    repaired_nan = parse_and_validate('{"title": "NanCase", "score": NaN}', _SamplePayload, repair_fn=repair_once)
    assert repaired_nan.score == 7
    assert len(seen_diffs) == 1

    # 2nd failure raises output_contract_blocked with at most 1 repair call
    fail_repairs = []

    def bad_repair(diff):
        fail_repairs.append(diff)
        return '{"title": "x", "score": -5}'

    with pytest.raises(FrameworkError) as exc:
        parse_and_validate('{"title": "ab", "score": 99}', _SamplePayload, repair_fn=bad_repair)
    assert exc.value.code == "output_contract_blocked"
    assert len(fail_repairs) == 1


@pytest.mark.parametrize("code", ["outcome_unknown", "not_sent", "budget_exceeded", "runtime_lease_lost", "model_context_exceeded"])
def test_complete_validated_fails_fast_with_zero_repairs_on_transport_and_budget_errors(code):
    calls = []

    class _FailClient:
        def complete_json(self, system, user, *, job_id, kind, **kwargs):
            calls.append((kind, user))
            raise FrameworkError(code, "Non-repairable failure: " + code)

    with pytest.raises(FrameworkError) as exc:
        complete_validated(_FailClient(), "sys", "user", job_id="j1", kind="test_kind", validator=lambda v: v)
    assert exc.value.code == code
    assert len(calls) == 1


def test_complete_validated_bounded_one_repair_and_live_ledger(tmp_path, monkeypatch):
    # 1. LiveModelClient with explicit v2 correction_policy: 1 invalid response -> 1 repair -> succeeds
    db = Database(tmp_path / "research.db")
    profile = _profile("live-corr", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-fixture-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_SamplePayload.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_bodies = []

    async def fake_send(prepared, prof):
        sent_bodies.append(prepared.body)
        content = (
            json.dumps({"title": "ValidTitle", "score": 9})
            if len(sent_bodies) == 2
            else json.dumps({"title": "x", "score": 42})
        )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-live", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db.conn.commit()
            out = complete_validated(
                client,
                "sys",
                "user",
                job_id="job-live",
                kind="policy_author_idea",
                validator=lambda v: _SamplePayload.model_validate(v).model_dump(),
                output_contract=contract,
            )
            assert out == {"title": "ValidTitle", "score": 9}
            assert len(sent_bodies) == 2
            receipt = consumed_output_receipt(db.conn, client.last_call_id)
            assert receipt["result"] == {"title": "ValidTitle", "score": 9}
            assert receipt["correction_number"] == 1
    finally:
        db.close()

    # 2. LiveModelClient: 2nd failure raises output_contract_blocked with at most 1 repair call
    db2 = Database(tmp_path / "research2.db")
    sent_bodies.clear()

    async def always_invalid_send(prepared, prof):
        sent_bodies.append(prepared.body)
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "x", "score": 42})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", always_invalid_send)
    try:
        client2 = LiveModelClient(db2, profile, budget_microusd=500_000)
        with execution_scope(db2, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db2.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-live-2", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db2.conn.commit()
            with pytest.raises(FrameworkError) as blocked:
                complete_validated(
                    client2,
                    "sys",
                    "user",
                    job_id="job-live-2",
                    kind="policy_author_idea",
                    validator=lambda v: _SamplePayload.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            assert blocked.value.code == "output_contract_blocked"
            assert len(sent_bodies) == 2
    finally:
        db2.close()


def test_complete_validated_skips_repair_when_correction_policy_none_or_max_repairs_zero(tmp_path, monkeypatch):
    profile = _profile("no-repair", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-fixture-key")
    contracts = [
        OutputContract(
            role="policy_author_idea",
            version="structured-output/v1",
            schema=_SamplePayload.model_json_schema(),
            semantic_validator="fixture/v1",
            correction_policy=None,
        ),
        OutputContract(
            role="policy_author_idea",
            version="structured-output/v2",
            schema=_SamplePayload.model_json_schema(),
            semantic_validator="fixture/v1",
            correction_policy={"mode": "author_draft"},
            max_format_repairs=0,
        ),
    ]
    for idx, contract in enumerate(contracts):
        db = Database(tmp_path / f"no_repair_{idx}.db")
        sent_bodies = []

        async def send_invalid(prepared, prof, _bodies=sent_bodies):
            _bodies.append(prepared.body)
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "x", "score": 99})}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                },
                fingerprint=prepared.request_fingerprint,
            )

        monkeypatch.setattr(providers_live, "send_raw", send_invalid)
        try:
            client = LiveModelClient(db, profile, budget_microusd=500_000)
            with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
                db.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    (f"job-nr-{idx}", "p1", "policy_author_idea", "test", "running", "{}", now()),
                )
                db.conn.commit()
                with pytest.raises(OutputIssue):
                    complete_validated(
                        client,
                        "sys",
                        "user",
                        job_id=f"job-nr-{idx}",
                        kind="policy_author_idea",
                        validator=lambda v: _SamplePayload.model_validate(v).model_dump(),
                        output_contract=contract,
                    )
                assert len(sent_bodies) == 1
                assert client.last_raw_result == {"title": "x", "score": 99}
        finally:
            db.close()


def test_complete_validated_skips_repair_for_fixture_and_non_db_clients():
    # FixtureJsonClient must not crash with KeyError('No fixture handler for output_correction').
    fixture_calls = []

    def draft_handler(user):
        fixture_calls.append(user)
        return {"title": "x", "score": 999}

    fixture_client = FixtureJsonClient(draft=draft_handler)
    with pytest.raises(OutputIssue):
        complete_validated(
            fixture_client,
            "sys",
            "user",
            job_id="j1",
            kind="draft",
            validator=lambda v: (_ for _ in ()).throw(OutputIssue("invalid draft")) if v["score"] > 10 else v,
        )
    assert fixture_calls == ["user"]

    # Generic non-DB client without db/profile must not receive output_correction calls.
    calls = []

    class _NonDbClient:
        def complete_json(self, system, user, *, job_id, kind, **kwargs):
            calls.append(kind)
            return {"title": "x", "score": 999}

    with pytest.raises(ValidationError) as exc:
        complete_validated(
            _NonDbClient(),
            "sys",
            "user",
            job_id="j1",
            kind="draft",
            validator=lambda v: _SamplePayload.model_validate(v).model_dump(),
        )
    assert calls == ["draft"]
    assert "score" in str(exc.value)


# --- providers/resilience.py ---

def test_classify_transport_outcome_matrix():
    not_sent_err = FrameworkError(
        "not_sent",
        json.dumps({"rule_version": "edara.connect-before-http/v1", "phase": "connect", "exception_class": "ConnectError"}),
    )
    assert classify_transport_outcome(not_sent_err) == "confirmed_not_sent"
    assert classify_transport_outcome(FrameworkError("outcome_unknown", "read timeout")) == "outcome_unknown"
    assert classify_transport_outcome(asyncio.CancelledError()) == "outcome_unknown"
    assert classify_transport_outcome(httpx.ReadTimeout("incomplete stream")) == "outcome_unknown"
    assert classify_transport_outcome(_raw_response(429, {"error": {"code": "rate_limit"}})) == "retryable_http"
    assert classify_transport_outcome(_raw_response(503, {"error": {"message": "overloaded"}})) == "retryable_http"
    assert classify_transport_outcome(_raw_response(400, {"error": {"code": "invalid_request_error"}})) == "permanent_http"
    assert classify_transport_outcome(_raw_response(429, {"error": {"code": "insufficient_quota"}})) == "permanent_http"
    assert classify_transport_outcome(_raw_response(200, {"choices": []})) == "ok"


def test_invoke_with_resilience_backoff_fallback_and_zero_resend_on_outcome_unknown():
    primary = _profile("primary")
    fallback = _profile("fallback")
    sleeps = []
    fallbacks = []
    breaker = EndpointCircuitBreaker(window_seconds=60.0, failure_threshold=5, cooldown_seconds=30.0)

    async def fake_sleep(delay):
        sleeps.append(delay)

    # 1. confirmed_not_sent on primary -> [2.0, 6.0] async backoff -> fallback succeeds
    attempts = []

    async def send_not_sent_then_fallback(prof):
        attempts.append(prof.profile_id)
        if prof.profile_id == "primary":
            raise FrameworkError("not_sent", '{"rule_version":"edara.connect-before-http/v1","phase":"connect","exception_class":"ConnectError"}')
        return _raw_response(200, {"ok": True})

    winner, raw = asyncio.run(
        invoke_with_resilience(
            [primary, fallback],
            send_not_sent_then_fallback,
            sleep_fn=fake_sleep,
            circuit_breaker=breaker,
            on_fallback=fallbacks.append,
        )
    )
    assert winner.profile_id == "fallback"
    assert raw.status_code == 200
    assert attempts == ["primary", "primary", "primary", "fallback"]
    assert sleeps == [2.0, 6.0]
    assert len(fallbacks) == 1 and fallbacks[0]["to_profile_id"] == "fallback"

    # 2. outcome_unknown triggers ZERO resends, ZERO sleeps, ZERO fallback
    sleeps.clear()
    fallbacks.clear()
    unknown_attempts = []
    breaker.reset()

    async def send_unknown(prof):
        unknown_attempts.append(prof.profile_id)
        raise FrameworkError("outcome_unknown", "socket dropped mid-stream")

    with pytest.raises(FrameworkError) as exc:
        asyncio.run(
            invoke_with_resilience(
                [primary, fallback],
                send_unknown,
                sleep_fn=fake_sleep,
                circuit_breaker=breaker,
                on_fallback=fallbacks.append,
            )
        )
    assert exc.value.code == "outcome_unknown"
    assert unknown_attempts == ["primary"]
    assert sleeps == []
    assert fallbacks == []


def test_invoke_with_resilience_400_wire_mismatch_fallback_policy():
    so_schema = {
        "mode": "json_schema",
        "endpoint": "https://api.example.invalid/v1/chat/completions",
        "evidence": "https://example.invalid/docs",
        "verified": True,
    }
    so_prompt = {
        "mode": "prompt",
        "endpoint": "https://api.fallback.invalid/v1/chat/completions",
        "evidence": "https://example.invalid/docs",
        "verified": False,
    }
    p_schema = _profile("p-schema", structured_output=so_schema)
    p_same = _profile("p-same", structured_output=so_schema)
    p_prompt = _profile("p-prompt", base_url="https://api.fallback.invalid/v1", structured_output=so_prompt)
    breaker = EndpointCircuitBreaker()

    # Identical structured_output -> fail fast with 0 fallback
    calls_same = []

    async def send_400(prof):
        calls_same.append(prof.profile_id)
        return _raw_response(400, {"error": {"code": "invalid_request_error", "message": "response_format unsupported"}})

    with pytest.raises(FrameworkError) as err_same:
        asyncio.run(invoke_with_resilience([p_schema, p_same], send_400, circuit_breaker=breaker))
    assert err_same.value.code == "provider_http_error"
    assert calls_same == ["p-schema"]

    # Different structured_output -> permits fallback
    calls_diff = []
    breaker.reset()

    async def send_400_then_ok(prof):
        calls_diff.append(prof.profile_id)
        if prof.profile_id == "p-schema":
            return _raw_response(400, {"error": {"code": "invalid_request_error", "message": "json_schema unsupported"}})
        return _raw_response(200, {"ok": True})

    winner, _ = asyncio.run(invoke_with_resilience([p_schema, p_same, p_prompt], send_400_then_ok, circuit_breaker=breaker))
    assert winner.profile_id == "p-prompt"
    assert calls_diff == ["p-schema", "p-prompt"]


def test_endpoint_circuit_breaker_opens_and_recovers_after_cooldown():
    clock = [100.0]
    breaker = EndpointCircuitBreaker(window_seconds=60.0, failure_threshold=5, cooldown_seconds=30.0, clock=lambda: clock[0])
    assert breaker.allow("ep-1") is True
    for _ in range(4):
        assert breaker.record_failure("ep-1") is False
        assert breaker.is_open("ep-1") is False
    assert breaker.record_failure("ep-1") is True
    assert breaker.is_open("ep-1") is True
    assert breaker.allow("ep-1") is False

    # Still open before 30s cooldown expires
    clock[0] = 129.0
    assert breaker.is_open("ep-1") is True

    # Recovers after cooldown
    clock[0] = 130.5
    assert breaker.is_open("ep-1") is False
    assert breaker.allow("ep-1") is True

    # invoke_with_resilience skips open circuit
    p1 = _profile("ep-open")
    p2 = _profile("ep-healthy")
    for _ in range(5):
        breaker.record_failure("ep-open")
    called = []

    async def send_ok(prof):
        called.append(prof.profile_id)
        return _raw_response(200, {"ok": True})

    winner, _ = asyncio.run(invoke_with_resilience([p1, p2], send_ok, circuit_breaker=breaker))
    assert winner.profile_id == "ep-healthy"
    assert called == ["ep-healthy"]


def test_live_model_client_uses_async_resilience_and_never_resends_outcome_unknown(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    profile = _profile("client-resilience", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-fixture-key")
    contract = OutputContract(
        role="fixture",
        schema=_SamplePayload.model_json_schema(),
        semantic_validator="fixture/v1",
    )
    sends = []

    async def send_not_sent_once(prepared, prof):
        sends.append(prepared.request_fingerprint)
        if len(sends) == 1:
            raise FrameworkError(
                "not_sent",
                json.dumps({"rule_version": "edara.connect-before-http/v1", "phase": "connect", "exception_class": "ConnectError"}),
            )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"title":"Recovered","score":10}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", send_not_sent_once)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        cfg = {"recovery_policy": {"model_transport": {**DEFAULT_MODEL, "backoff_seconds": [0.0, 0.0], "jitter_fraction": 0.0}}}
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config=cfg):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-1", "p1", "fixture", "test", "running", "{}", now()),
            )
            db.conn.commit()
            result = client.complete_json("sys", "user", job_id="job-1", kind="fixture", output_contract=contract)
            assert result == {"title": "Recovered", "score": 10}
            assert len(sends) == 2

        # outcome_unknown never resends
        sends.clear()

        async def send_unknown(prepared, prof):
            sends.append(prepared.request_fingerprint)
            raise FrameworkError("outcome_unknown", "dropped mid-response")

        monkeypatch.setattr(providers_live, "send_raw", send_unknown)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config=cfg):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-2", "p1", "fixture", "test", "running", "{}", now()),
            )
            db.conn.commit()
            with pytest.raises(FrameworkError) as exc:
                client.complete_json("sys", "user2", job_id="job-2", kind="fixture", output_contract=contract)
            assert exc.value.code == "outcome_unknown"
            assert len(sends) == 1
            op = OperationService(db.conn).get(client.last_call_id)
            assert op["transport_status"] == "outcome_unknown"
            assert len(op["attempts"]) == 1
    finally:
        db.close()
