"""Offline provider context failures retain transport, money, and science boundaries."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.failures import engineering_failure_category
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.providers.live import meter_response, parse_response
from edara.framework.providers.resilience import DEFAULT_CIRCUIT_BREAKER
from edara.framework.research.reviews import run_bundle, evaluate_bundle
from edara.framework.scout.admission import AdmissionRunner
from edara.framework.scout.db import ensure_schema as ensure_scout
from tests.framework.test_execution_operations import db, _prepare, _prepared, _job, FIXTURE_OUTPUT
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_p1a_max_capacity import Body
from tests.framework.test_research_recovery import _bundle, _live_suite
from tests.framework.test_research_versions import research


def _envelope(code="context_length_exceeded", message="The requested context exceeds the model limit."):
    return {"error": {"code": code, "type": "invalid_request_error", "message": message}}


def _raw(prepared, value, status=400):
    return RawModelResponse(status_code=status, headers={}, request_fingerprint=prepared.request_fingerprint,
                            body_base64=base64.b64encode(json.dumps(value).encode()).decode())


def _context_finish():
    return {"model": "deepseek-flash", "choices": [{"finish_reason": "model_context_window_exceeded", "message": None}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}


def _transport(monkeypatch, value, *, status=400, unknown=False):
    DEFAULT_CIRCUIT_BREAKER.reset()
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        if unknown:
            raise httpx.ReadError("This model's maximum context length is 10 tokens. Requested 20, but no response arrived.",
                                  request=request)
        return httpx.Response(status, stream=Body(json.dumps(value).encode()))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-context-fixture")
    monkeypatch.setattr("edara.framework.providers.live.httpx.AsyncHTTPTransport",
                        lambda **kwargs: httpx.MockTransport(handle))
    return sent


@pytest.mark.parametrize("status,value", [
    (400, _envelope()), (413, _envelope("context_window_exceeded")),
    (422, _envelope("model_context_window_exceeded")),
    (400, _envelope("invalid_request_error", "This model's maximum context length is 64,000 tokens. However, you requested 70,000 tokens.")),
    (200, _envelope()), (200, _context_finish()),
])
def test_explicit_saved_provider_context_rejections_are_technical_capacity(status, value):
    _, prepared = _prepared()
    with pytest.raises(FrameworkError) as failure:
        parse_response(_raw(prepared, value, status), prepared=prepared)
    assert failure.value.code == "model_context_exceeded"
    assert engineering_failure_category(failure.value.code) == "engineering_capacity"


@pytest.mark.parametrize("status,value,code", [
    (400, _envelope("invalid_request_error", "Missing required model field"), "provider_http_error"),
    (413, _envelope("request_too_large", "Uploaded file is too large"), "provider_http_error"),
    (400, _envelope({"invalid": "code"}, "Invalid error code"), "provider_http_error"),
    (400, _envelope("invalid_request_error", "Invalid user text: This model's maximum context length is 10 tokens, requested 20"), "provider_http_error"),
    (200, {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "partial"}}]}, "model_output_truncated"),
])
def test_other_http_errors_and_output_truncation_are_not_input_context_rejections(status, value, code):
    _, prepared = _prepared()
    with pytest.raises(FrameworkError) as failure:
        parse_response(_raw(prepared, value, status), prepared=prepared)
    assert failure.value.code == code


def test_assistant_text_that_mentions_a_context_error_is_not_a_provider_rejection():
    _, prepared = _prepared()
    content = json.dumps(_envelope())
    response = _raw(prepared, {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}, 200)
    assert parse_response(response, prepared=prepared).content == content


@pytest.mark.parametrize("metered", [False, True])
def test_context_rejection_raw_fees_and_same_operation_replay_are_immutable(db, monkeypatch, metered):
    value, status = (_context_finish(), 200) if metered else (_envelope(), 400)
    sent = _transport(monkeypatch, value, status=status)
    profile = _profile()
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    config = {"profile": profile.model_dump(mode="json"), "recovery_policy": {
        "confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    expected_error = "model_context_exceeded"
    expected_calls = 1
    with execution_scope(db, kind="context-fixture", budget_microusd=100_000, config=config):
        _job(db, "original")
        for _ in range(2):
            with pytest.raises(FrameworkError) as failure:
                client.complete_json("system", "user", job_id="original", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert failure.value.code == expected_error
        identity = client.last_call_id
        operation = OperationService(db.conn).get(identity)
        assert operation["transport_status"] == "response_captured"
        assert operation["processing"]["error_code"] == "model_context_exceeded"
        assert len(operation["attempts"]) == 1 and len(sent) == expected_calls
        original_raw = dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (identity,)))
        original_processing = [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')=?", (identity,))]
        original_fees = [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")]
        if metered:
            assert operation["billing_status"] == "settled" and operation["attempts"][0]["held_microusd"] == 0
            raw = RawModelResponse.model_validate_json(original_raw["raw_json"])
            assert operation["attempts"][0]["cost_microusd"] == meter_response(raw, profile).cost_microusd > 0
        else:
            assert operation["billing_status"] == "billing_unknown"
            assert operation["attempts"][0]["held_microusd"] == operation["prepared"]["quote"]["cost_bound_microusd"] > 0
    with execution_scope(db, kind="context-replay", budget_microusd=0):
        _job(db, "consumer")
        with pytest.raises(FrameworkError) as failure:
            client.resume_operation(identity, job_id="consumer")
        assert failure.value.code == expected_error
    assert len(sent) == expected_calls and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == expected_calls
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (identity,))) == original_raw
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')=?", (identity,))] == original_processing
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")] == original_fees


def test_transport_uncertainty_is_not_reclassified_or_retried_from_its_error_text(db, monkeypatch):
    sent = _transport(monkeypatch, None, unknown=True)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    config = {"recovery_policy": {"confirmed_not_sent": {"enabled": True, "max_attempts": 3, "backoff_seconds": [0, 0]}}}
    with execution_scope(db, kind="unknown-context-fixture", budget_microusd=100_000, config=config):
        _job(db, "original")
        for _ in range(2):
            with pytest.raises(FrameworkError) as failure:
                client.complete_json("system", "user", job_id="original", kind="fixture", output_contract=FIXTURE_OUTPUT)
            assert failure.value.code == "outcome_unknown"
        operation = OperationService(db.conn).get(client.last_call_id)
        assert operation["raw"] is None and operation["transport_status"] == "outcome_unknown"
        assert operation["billing_status"] == "billing_unknown" and operation["attempts"][0]["held_microusd"] > 0
        assert len(sent) == len(operation["attempts"]) == 1


def test_new_context_classifier_does_not_rewrite_an_old_http_failure_receipt(db, monkeypatch):
    with execution_scope(db, kind="historical-context-fixture", budget_microusd=100_000):
        service, prepared = _prepare(db)
        service.claim("op-1")
        raw = _raw(prepared, _envelope())
        service.capture_raw("op-1", 1, raw)
        def old_parser(*args, **kwargs):
            raise FrameworkError("provider_http_error", "Saved model response has HTTP status 400")
        with monkeypatch.context() as historical:
            historical.setattr("edara.framework.providers.live.parse_response", old_parser)
            with pytest.raises(FrameworkError) as original:
                service.process_saved("op-1")
            assert original.value.code == "provider_http_error"
        recorded = [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing'")]
        fees = [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")]
        with pytest.raises(FrameworkError) as fresh_parser:
            parse_response(raw, prepared=prepared)
        assert fresh_parser.value.code == "model_context_exceeded"
        with pytest.raises(FrameworkError) as replay:
            service.process_saved("op-1")
        assert replay.value.code == "provider_http_error"
        assert [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing'")] == recorded
        assert [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")] == fees
        assert len(service.get("op-1")["attempts"]) == 1


def test_policy_context_rejection_isolates_task_without_a_scientific_decision(research, monkeypatch):
    from edara.framework.policy.tree_engine import TreePipelineEngine
    db = research[0]
    sent = _transport(monkeypatch, _envelope())
    profile = _profile()
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    cfg = {
        "mode": "live",
        "engine": "tree",
        "policy_protocol": "tree-pipeline/v2",
        "execution_profile": "linear_fast",
        "authorization_scope": "research_plan",
        "budget_microusd": 100_000,
        "initial_ideas": 1,
    }
    engine = TreePipelineEngine(db.path.parent, config=cfg, mode="live", budget_microusd=100_000, author_client=client)
    try:
        with pytest.raises(FrameworkError) as failure:
            engine.run()
        assert failure.value.code == "model_context_exceeded"
        assert engineering_failure_category(failure.value.code) == "engineering_capacity"
    finally:
        engine.close()
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
    op = OperationService(db.conn).get(client.last_call_id)
    assert op["processing"]["error_code"] == "model_context_exceeded"


def test_review_context_rejection_keeps_known_technical_cause_even_when_billing_is_unknown(db, monkeypatch):
    sent = _transport(monkeypatch, _envelope())
    reviewers = _live_suite(db)
    with execution_scope(db, kind="review-context-fixture", budget_microusd=100_000):
        bundle = _bundle(db, reviewers)
        result = run_bundle(db, bundle, reviewers)
        assert result["status"] == "unavailable" and result["items"] == {} and result["review_ids"] == []
        attempt = db.fetchone("SELECT * FROM research_review_attempts WHERE bundle_id=?", (bundle,))
        assert attempt["status"] == "unavailable" and attempt["error_code"] == "model_context_exceeded"
        assert attempt["result_json"] is None and len(sent) == 1
        assert "model_context_exceeded" in evaluate_bundle(db.conn, bundle)["blocking_reasons"]
        assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_source_context_rejection_does_not_mark_the_source_admission_failed(db, tmp_path, monkeypatch):
    sent = _transport(monkeypatch, _envelope())
    ensure_scout(db)
    db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", ("source", "query", "fixture", "source", "Source fixture", "Fixture", "2026",
               "https://example.invalid/source", "A bounded observation", "reference", "source", now()))
    db.conn.commit()
    document = tmp_path / "source.md"
    document.write_text("## Abstract\n\n" + "The bounded source describes a comparison across independently observed units. " * 10,
                        encoding="utf-8")
    runner = AdmissionRunner(db.path.parent)
    try:
        with pytest.raises(FrameworkError) as failure:
            runner.run("source", document=document, mode="live", model_config=_profile().model_dump(mode="json"),
                       budget_microusd=100_000)
        assert failure.value.code == "model_context_exceeded"
    finally:
        runner.close()
    source = db.fetchone("SELECT * FROM scout_hits WHERE hit_id='source'")
    assert source["status"] == "reference" and source["admission_status"] is None
    assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM execution_raw_responses")["n"] == len(sent) == 1
