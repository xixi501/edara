from __future__ import annotations

import json
import sqlite3

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output import apply_recovery, preview_recovery, processed_receipt
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.output_repair import format_output, prepare_repair
from edara.framework.execution.output_wire import wire_schema
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_p1a_max_capacity import Body, maximum_profile


SCIENTIFIC = {"verdict": "reject", "references": ["ref-2", "ref-1"]}


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "research.db")
    yield database
    database.close()


def _contract(**changes):
    return OutputContract(role="fixture_review", schema={"type": "object", "properties": {
        "verdict": {"enum": ["accept", "reject"]},
        "references": {"type": "array", "items": {"type": "string"}}},
        "required": ["verdict", "references"]}, semantic_validator="fixture.review/v1",
        metadata_echoes={"protocol": "fixture/v1"}, **changes)


def _mock_send(monkeypatch, outputs):
    sent = []
    async def send(prepared, profile):
        sent.append(prepared)
        value = outputs[len(sent) - 1]
        if isinstance(value, Exception):
            raise value
        return _raw(prepared, content=json.dumps(value), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return sent


def _http_transport(monkeypatch, output):
    sent = []
    def handle(request):
        body = json.loads(request.content)
        sent.append(body)
        response = {"model": body["model"], "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(output)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}}
        return httpx.Response(200, stream=Body(json.dumps(response).encode()))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.httpx.AsyncHTTPTransport",
                        lambda **kwargs: httpx.MockTransport(handle))
    return sent


def _complete(client, job_id="origin", *, contract=None):
    return client.complete_json("Frozen scientific instructions", "Frozen review packet", job_id=job_id,
                                kind="fixture_output", output_contract=contract or _contract())


@pytest.mark.parametrize("channel", ["official", "proxy", "strict"])
def test_frozen_output_channel_reaches_actual_http_body(db, monkeypatch, channel):
    sent = _http_transport(monkeypatch, SCIENTIFIC)
    profile = _profile()
    if channel != "official":
        profile = profile.model_copy(update={"base_url": "https://proxy.example.invalid/v1"})
    if channel == "strict":
        profile = profile.model_copy(update={"structured_output": {"mode": "json_schema", "verified": True,
            "endpoint": profile.base_url + "/chat/completions", "evidence": "fixture.endpoint-contract/v1"}})
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000,
                         config={"profile": profile.model_dump(mode="json")}):
        _job(db, "origin")
        assert _complete(client) == SCIENTIFIC
        operation = OperationService(db.conn).get(client.last_call_id)
    body = sent[0]
    assert len(sent) == 1 and body["thinking"] == profile.parameters["thinking"]
    assert operation["request"]["output_contract"]["semantic_validator"] == "fixture.review/v1"
    assert "Output contract" in body["messages"][0]["content"]
    if channel == "official":
        assert body["response_format"] == {"type": "json_object"}
        assert operation["request"]["output_channel"]["verified"] is False
    elif channel == "proxy":
        assert "response_format" not in body
    else:
        format_ = body["response_format"]
        assert format_["type"] == "json_schema" and format_["json_schema"]["strict"] is True
        schema = format_["json_schema"]["schema"]
        assert schema["additionalProperties"] is False
        assert schema["properties"]["protocol"] == {"const": "fixture/v1"}


@pytest.mark.parametrize("mismatch", ["endpoint", "unverified"])
def test_strict_channel_requires_exact_endpoint_evidence_before_sending(db, monkeypatch, mismatch):
    sent = _mock_send(monkeypatch, [SCIENTIFIC])
    capability = {"mode": "json_schema", "endpoint": "https://api.deepseek.com/chat/completions",
                  "evidence": "fixture.endpoint-contract/v1", "verified": True}
    capability["endpoint" if mismatch == "endpoint" else "verified"] = (
        "https://different.example.invalid/chat/completions" if mismatch == "endpoint" else False)
    profile = _profile().model_copy(update={"structured_output": capability})
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        with pytest.raises(FrameworkError) as failure:
            _complete(client)
        assert failure.value.code == "output_capability_invalid"
    assert not sent and (
        not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_operations'")
        or db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
    )


def test_output_contract_preserves_maximum_capacity_and_thinking(db, monkeypatch):
    sent = _http_transport(monkeypatch, SCIENTIFIC)
    profile = maximum_profile()
    client = LiveModelClient(db, profile, budget_microusd=50_000)
    with execution_scope(db, kind="fixture", budget_microusd=50_000,
                         config={"profile": profile.model_dump(mode="json")}):
        _job(db, "origin")
        assert _complete(client) == SCIENTIFIC
        prepared = OperationService(db.conn).get(client.last_call_id)["prepared"]
    assert sent[0]["max_tokens"] == prepared["output_limit"] == profile.max_output_tokens
    assert sent[0]["thinking"] == profile.parameters["thinking"]
    assert prepared["capacity_decision"]["budget_snapshot"]["operation_id"] == client.last_call_id
    assert prepared["quote"]["cost_bound_microusd"] <= 50_000


@pytest.mark.parametrize("composition", ["ref", "anyOf", "oneOf"])
def test_wire_metadata_does_not_override_science_in_refs_or_union_branches(composition):
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import ValidationError as SchemaValidationError
    decision = {"type": "object", "properties": {"protocol": {"type": "string"}}, "required": ["protocol"]}
    schema = ({"$defs": {"Decision": decision}, "$ref": "#/$defs/Decision"} if composition == "ref" else
              {composition: [decision, {"type": "object", "properties": {"other": {"const": "branch"}},
                                         "required": ["other"]}]})
    contract = OutputContract(role="fixture", schema=schema, semantic_validator="fixture/v1",
                              metadata_echoes={"protocol": "must-not-overwrite", "transport": "echo/v1"})
    frozen = contract.model_dump(mode="json", by_alias=True)
    wire = wire_schema(frozen)
    Draft202012Validator(wire).validate({"protocol": "scientific-content", "transport": "echo/v1"})
    with pytest.raises(SchemaValidationError) as wrong_echo:
        Draft202012Validator(wire).validate({"protocol": "scientific-content", "transport": "wrong"})
    assert wrong_echo.value.validator == "const" or wrong_echo.value.validator in {"anyOf", "oneOf"}
    assert frozen == contract.model_dump(mode="json", by_alias=True)


def test_original_raw_processing_receipt_and_fees_survive_repeated_and_cross_run_reads(db, monkeypatch):
    original = {**SCIENTIFIC, "protocol": "fixture/v1", "unused": None}
    sent = _mock_send(monkeypatch, [original])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        assert _complete(client) == SCIENTIFIC
        identity = client.last_call_id
        proof = processed_receipt(db.conn, identity, job_id="origin")
        assert proof["raw_result"] == original and proof["metadata"] == {"protocol": "fixture/v1"}
        assert proof["processing_id"] != proof["json_processing_id"]
        raw = dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (identity,)))
        fees = [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")]
        assert _complete(client) == SCIENTIFIC
        assert processed_receipt(db.conn, identity, job_id="origin")["processing_id"] == proof["processing_id"]
    with execution_scope(db, kind="continuation", budget_microusd=100_000):
        _job(db, "consumer")
        assert client.resume_operation(identity, job_id="consumer") == SCIENTIFIC
        continued = processed_receipt(db.conn, identity, job_id="consumer")
        assert continued["continuation_id"] and continued["origin_job_id"] == "origin"
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert dict(db.fetchone("SELECT * FROM execution_raw_responses WHERE operation_id=?", (identity,))) == raw
    assert [dict(item) for item in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")] == fees


@pytest.mark.parametrize("extra", [{"protocol": "wrong"}, {"unknown": "substantive concern"}])
def test_blocked_original_cannot_be_repurchased_with_new_job_run_or_contract(db, monkeypatch, extra):
    sent = _mock_send(monkeypatch, [{**SCIENTIFIC, **extra}])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        for _ in range(2):
            with pytest.raises(OutputIssue):
                _complete(client)
        identity = client.last_call_id
        invalid_row = db.fetchone(
            "SELECT result_json FROM execution_commands WHERE kind='operation_processing' "
            "AND json_extract(result_json,'$.operation_id')=? AND json_extract(result_json,'$.status')='invalid'",
            (identity,),
        )
        assert invalid_row is not None
        invalid = json.loads(invalid_row["result_json"])
        assert invalid["error_code"] == "output_contract_blocked"
    with execution_scope(db, kind="continuation", budget_microusd=100_000):
        _job(db, "consumer")
        with pytest.raises(OutputIssue):
            client.resume_operation(identity, job_id="consumer")
        _job(db, "new-author")
        with pytest.raises(OutputIssue) as new:
            _complete(client, "new-author")
        assert new.value.diagnostics["classification"] == "original_output_pending"
        with pytest.raises(FrameworkError) as conflict:
            client.complete_json("Frozen scientific instructions", "Frozen review packet", job_id="consumer",
                kind="fixture_output", operation_id=identity, output_contract=_contract(max_format_repairs=0))
        assert conflict.value.code == "output_contract_conflict"
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_settlement'")["n"] == 1


def test_readonly_preview_does_not_write_and_apply_records_one_bound_recovery(db):
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        request = client._output_request("system", "user", "fixture_output", _contract())
        prepared = client.prepare_json("system", "user", kind="fixture_output", output_contract=_contract())
        request["prepared"] = prepared.model_dump(mode="json")
        operations = OperationService(db.conn)
        operations.initialize()
        operations.prepare("captured", job_id="origin", kind="fixture_output", profile=client.profile,
                           prepared=prepared, request=request)
        operations.claim("captured", job_id="origin")
        operations.capture_raw("captured", 1, _raw(prepared, content=json.dumps({**SCIENTIFIC, "unused": None})))
        operations.process_saved("captured", job_id="origin")
        before = list(db.conn.iterdump())
        changes = db.conn.total_changes
        with sqlite3.connect(db.path.as_uri() + "?mode=ro", uri=True) as read_conn:
            preview = preview_recovery(read_conn, "captured")
            assert preview["status"] == "ready" and preview["allowed_actions"] == ["apply_local_recovery"]
            assert read_conn.total_changes == 0
        assert db.conn.total_changes == changes and list(db.conn.iterdump()) == before
        first = apply_recovery(db.conn, "captured", job_id="origin")
        second = apply_recovery(db.conn, "captured", job_id="origin")
        assert first["processing_id"] == second["processing_id"] and second["result"] == SCIENTIFIC
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_explicit_formatter_uses_local_receipt_without_buying_an_unnecessary_model_call(db, monkeypatch):
    original = {**SCIENTIFIC, "unused": None}
    sent = _mock_send(monkeypatch, [original])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        assert _complete(client) == SCIENTIFIC
        identity = client.last_call_id
        assert len(sent) == 1  # Normal decoding never buys a formatter call.
        assert prepare_repair(db.conn, identity)["local_recovery_preferred"] is True
        first = format_output(client, identity, job_id="origin")
        assert first["result"] == SCIENTIFIC and first["scientific_content_equal"] is True
        assert first["recovery_mode"] == "local" and first["repair_operation_id"] is None
        assert format_output(client, identity, job_id="origin") == first
    with execution_scope(db, kind="new-run", budget_microusd=100_000):
        _job(db, "consumer")
        assert client.resume_operation(identity, job_id="consumer") == SCIENTIFIC
        continued = format_output(client, identity, job_id="consumer")
        assert continued["repair_operation_id"] is None and continued["processing_id"] == first["processing_id"]
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_format_repair'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_settlement'")["n"] == 1


@pytest.mark.parametrize("control", ["pause", "stop"])
def test_formatter_cannot_bypass_runtime_controls(db, monkeypatch, control):
    sent = _mock_send(monkeypatch, [{**SCIENTIFIC, "unused": None}])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000) as execution:
        _job(db, "origin")
        _complete(client)
        identity = client.last_call_id
        RuntimeService(db.conn).control(execution["execution_id"], control, expected_control_revision=0,
                                        idempotency_key="control-fixture", reason="Fixture control boundary")
        with pytest.raises(FrameworkError) as blocked:
            format_output(client, identity, job_id="origin")
        assert blocked.value.code in {"runtime_paused", "runtime_stopped", "runtime_control_changed"}
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_format_repair'")["n"] == 0


def test_local_formatter_needs_no_new_action_budget(db, monkeypatch):
    sent = _mock_send(monkeypatch, [{**SCIENTIFIC, "unused": None}])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    quote = client.prepare_json("Frozen scientific instructions", "Frozen review packet", kind="fixture_output",
                                output_contract=_contract()).quote.cost_bound_microusd
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        with job_scope(db, "origin", budget_microusd=quote):
            _complete(client)
            identity = client.last_call_id
    with execution_scope(db, kind="zero-budget-consumer", budget_microusd=0):
        _job(db, "consumer")
        with job_scope(db, "consumer", budget_microusd=0):
            assert client.resume_operation(identity, job_id="consumer") == SCIENTIFIC
            assert format_output(client, identity, job_id="consumer")["recovery_mode"] == "local"
            scope = db.fetchone("SELECT action_scope_id FROM jobs WHERE job_id='consumer'")["action_scope_id"]
            assert RuntimeService(db.conn).budget(scope)["available_microusd"] == 0
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_unknown_original_has_no_formatter_candidate_and_never_sends_again(db, monkeypatch):
    sent = _mock_send(monkeypatch, [FrameworkError("outcome_unknown", "Lost reply")])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        with pytest.raises(FrameworkError) as unknown:
            _complete(client)
        assert unknown.value.code == "outcome_unknown"
        identity = client.last_call_id
        for _ in range(2):
            with pytest.raises(FrameworkError) as blocked:
                format_output(client, identity, job_id="origin")
            assert blocked.value.code in {"outcome_unknown", "operation_not_received", "operation_not_processed"}
    with execution_scope(db, kind="new-run", budget_microusd=100_000):
        _job(db, "consumer")
        with pytest.raises(FrameworkError) as unknown:
            client.resume_operation(identity, job_id="consumer")
        assert unknown.value.code == "outcome_unknown"
        with pytest.raises(FrameworkError) as blocked:
            format_output(client, identity, job_id="consumer")
        assert blocked.value.code in {"outcome_unknown", "operation_not_received", "operation_not_processed"}
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_format_repair'")["n"] == 0
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


@pytest.mark.parametrize("raw", [{"verdict": "reject"}, {**SCIENTIFIC, "unknown": "substantive concern"}])
def test_unlocked_scientific_content_does_not_buy_a_formatter(db, monkeypatch, raw):
    sent = _mock_send(monkeypatch, [raw])
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(db, kind="fixture", budget_microusd=100_000):
        _job(db, "origin")
        with pytest.raises(OutputIssue):
            _complete(client)
        identity = client.last_call_id
        with pytest.raises(OutputIssue):
            format_output(client, identity, job_id="origin")
    assert len(sent) == 1 and db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_format_repair'")["n"] == 0
