"""Recover paid correction-v1 echoes through public, append-only R2 routes."""
from __future__ import annotations

import base64
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution import correction
from edara.framework.execution.correction import complete_validated, consumed_output_receipt
from edara.framework.execution.correction_recovery import PROCESSOR
from edara.framework.execution.operations import OperationService
from edara.framework.execution.context import execution_scope
from edara.framework.execution.output_contract import OutputContract, OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.policy.audit_recovery import apply_output_recovery, preview_output_recovery
from edara.framework.policy.entrypoints import start_job
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_output_correction import env, contract, GOOD


ECHO = {"role_contract_version": "author-fixture/v1"}
SYSTEM = "Author only the supplied prospective fixture claim."
USER = json.dumps({"task": "A prospective fixture claim", "materials": ["e1"]})


def _contract(*, scientific_protocol=False):
    value = contract().model_dump(mode="json", by_alias=True)
    value["metadata_echoes"] = dict(ECHO)
    if scientific_protocol:
        value["schema"]["properties"]["protocol"] = {"type": "string"}
        value["schema"]["required"].append("protocol")
        value["metadata_echoes"]["protocol"] = "transport-context-not-science"
    return OutputContract.model_validate(value)


def _consume(client, expected_contract, consumer=lambda value: value, *, job_id="origin"):
    return complete_validated(client, SYSTEM, USER, job_id=job_id, kind="policy_author_idea",
                              output_contract=expected_contract, validator=consumer)


def _capture(env, monkeypatch, *, fault=None, scientific_protocol=False):
    db, client, responses, sent, execution = env
    expected_contract = _contract(scientific_protocol=scientific_protocol)
    good = {**GOOD, **({"protocol": "prospective-measurement-protocol"} if scientific_protocol else {})}
    first = {**good, **ECHO}
    if fault == "echo_conflict":
        first["role_contract_version"] = "different-parent-version"
    elif fault == "unknown_content":
        first["undeclared_obligation"] = "This scientific limitation must not be discarded."
    original = {key:value for key, value in good.items() if key != "claim"}
    responses.extend([original, first, {**original, **ECHO}])
    if fault == "truncated":
        from edara.framework.providers import live
        send = live.send_raw
        async def truncated(prepared, profile):
            raw = await send(prepared, profile)
            if len(sent) == 2:
                body = json.loads(base64.b64decode(raw.body_base64))
                body["choices"][0]["finish_reason"] = "length"
                raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
            return raw
        monkeypatch.setattr(live, "send_raw", truncated)
    with monkeypatch.context() as historical:
        historical.setattr(correction, "REQUEST_PROTOCOL", correction.PROTOCOL)
        current_classification = correction._correctable
        # Reproduce the old purchase history explicitly. Today's classifier no
        # longer buys another correction when the parent scientific shape is valid.
        historical.setattr(correction, "_correctable", lambda error, value, bound:
            error.diagnostics.get("classification") == "schema" if isinstance(error, OutputIssue)
            else current_classification(error, value, bound))
        with pytest.raises(FrameworkError):
            _consume(client, expected_contract)
    origin = client.last_call_id
    children = [dict(row) for row in db.fetchall("SELECT o.* FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
                                               "WHERE c.kind='output_correction' ORDER BY o.rowid")]
    assert children and json.loads(children[0]["request_json"])["output_contract"]["metadata_echoes"].get("role_contract_version") is None
    assert json.loads(json.loads(children[0]["request_json"])["user"])["protocol"] == "output-correction/v1"
    return {"db": db, "client": client, "sent": sent, "responses": responses, "execution": execution,
            "contract": expected_contract, "origin": origin, "children": children, "expected": good}


def _facts(db):
    tables = ("execution_operations", "execution_attempts", "execution_raw_responses", "execution_settlements")
    result = {table: [dict(row) for row in db.fetchall(f"SELECT * FROM {table} ORDER BY rowid")] for table in tables}
    result["calls"] = [dict(row) for row in db.fetchall("SELECT call_id,job_id,kind,request_json,response_json,phase,attempt,cost_microusd,held_microusd FROM calls ORDER BY rowid")]
    result["failures"] = [dict(row) for row in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid' ORDER BY rowid")]
    result["slots"] = [dict(row) for row in db.fetchall("SELECT * FROM execution_commands WHERE kind='output_correction' ORDER BY rowid")]
    result["failed_slot_jobs"] = [dict(row) for row in db.fetchall("SELECT * FROM jobs WHERE kind='output_correction' ORDER BY rowid")]
    return result


def _apply(item):
    db, child = item["db"], item["children"][0]["operation_id"]
    operation = OperationService(db.conn).get(child)
    command = {"operation_id": child, "expected_request_hash": operation["request_hash"],
               "evidence": {"kind": "saved_raw", "raw_id": operation["raw"]["raw_id"]}}
    job = start_job(db, kind="operation_reconciliation", phase="execution_recovery", payload=command)
    return apply_output_recovery(db.conn, child, job_id=job), job


def test_paid_v1_first_correction_is_locally_recovered_and_consumed_without_new_calls(env, monkeypatch):
    item = _capture(env, monkeypatch)
    db, origin, child = item["db"], item["origin"], item["children"][0]["operation_id"]
    assert len(item["sent"]) == 3 and len(item["children"]) == 2
    assert len(db.fetchall("SELECT * FROM execution_commands WHERE kind='output_correction'")) == 2
    assert all(row["status"] == "failed" for row in db.fetchall("SELECT status FROM jobs WHERE kind='output_correction'"))
    original = _facts(db)
    money = RuntimeService(db.conn).budget()
    assert money["settled_cost_microusd"] > 0 and money["outstanding_hold_microusd"] == 0
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        preview = preview_output_recovery(db.conn, child)
        assert preview["status"] == "ready" and preview["recovery_kind"] == "correction_metadata"
        assert preview["model_calls_required_for_recovery"] == 0 and not preview["publication_allowed"]
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    applied, job = _apply(item)
    assert applied["existing_processing"] and applied["origin_operation_id"] == origin
    assert apply_output_recovery(db.conn, child, job_id=job) == applied
    assert _facts(db) == original and RuntimeService(db.conn).budget() == money
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        receipt = consumed_output_receipt(db.conn, origin, job_id="origin")
        assert receipt["result"] == item["expected"] and receipt["correction_operation_id"] == child
        assert receipt["correction_number"] == 1 and receipt["metadata"] == ECHO
        assert receipt["requires"] == ["independent_stage_review"]
        assert receipt["scientific_content_equal"] is False and receipt["interpretation_preserves_scientific_payload"] is True
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    checked = []
    def original_consumer(payload):
        checked.append(deepcopy(payload))
        assert payload == item["expected"] and payload["evidence_refs"] == ["e1"]
        return payload
    assert _consume(item["client"], item["contract"], original_consumer) == item["expected"]
    assert checked == [item["expected"]]
    assert len(item["sent"]) == 3 and _facts(db) == original and RuntimeService(db.conn).budget() == money
    assert correction.correction_preview(db.conn, origin)["remaining_attempts"] == 0
    assert not db.fetchone("SELECT 1 FROM jobs WHERE kind IN ('research_reviewer','research_arbiter')")


def test_public_cli_zero_cost_recovery_and_new_consumer_use_original_paid_v1_payload(tmp_path, monkeypatch, capsys):
    from edara.framework.policy.cli import main
    db = Database(tmp_path / "research.db")
    profile = _profile()
    client = LiveModelClient(db, profile, budget_microusd=100_000)
    responses, sent = [], []
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    async def send(prepared, configured):
        sent.append(prepared)
        return _raw(prepared, content=json.dumps(responses.pop(0)), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    try:
        with execution_scope(db, kind="fixture-author", budget_microusd=100_000,
                             config={"profile": client.profile.model_dump(mode="json")}) as execution:
            _job(db, "origin")
            item = _capture((db, client, responses, sent, execution), monkeypatch)
        child = item["children"][0]["operation_id"]
        op = OperationService(db.conn).get(child)
        before, money = _facts(db), RuntimeService(db.conn).budget()
        monkeypatch.delenv(profile.credential_env)
        assert main(["output-recovery-preview", "--workspace", str(tmp_path), "--operation", child]) == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["status"] == "ready" and preview["model_calls_required_for_recovery"] == 0
        assert _facts(db) == before and RuntimeService(db.conn).budget() == money
        args = ["output-recover", "--workspace", str(tmp_path), "--operation", child,
                "--expected-request-hash", op["request_hash"], "--raw-id", op["raw"]["raw_id"],
                "--idempotency-key", "fixture-public-local-recovery"]
        assert main(args) == 0
        first = json.loads(capsys.readouterr().out)
        assert first["status"] == "completed" and first["budget"]["limit_microusd"] == 0
        assert main(args) == 0
        repeated = json.loads(capsys.readouterr().out)
        assert repeated["execution_id"] == first["execution_id"]
        assert _facts(db) == before and RuntimeService(db.conn).budget() == money
        assert len(sent) == 3
        with execution_scope(db, kind="consume-original-author", budget_microusd=0):
            _job(db, "original-consumer")
            OperationService(db.conn).process_saved(item["origin"], job_id="original-consumer")
            actual = []
            def consumer(payload):
                actual.append(deepcopy(payload))
                assert payload == item["expected"]
                return payload
            assert _consume(client, item["contract"], consumer, job_id="original-consumer") == item["expected"]
            assert actual == [item["expected"]]
        assert len(sent) == 3 and _facts(db) == before and RuntimeService(db.conn).budget() == money
        assert not db.fetchone("SELECT 1 FROM jobs WHERE kind IN ('research_reviewer','research_arbiter')")
    finally:
        db.close()


@pytest.mark.parametrize("fault", ["echo_conflict", "unknown_content", "truncated"])
def test_conflicting_unknown_or_incomplete_old_output_has_no_local_acceptance(env, monkeypatch, fault):
    item = _capture(env, monkeypatch, fault=fault)
    db, child = item["db"], item["children"][0]["operation_id"]
    before, sent = _facts(db), len(item["sent"])
    changes = db.conn.total_changes
    db.conn.execute("PRAGMA query_only=ON")
    try:
        assert preview_output_recovery(db.conn, child)["status"] != "ready"
        with pytest.raises(FrameworkError):
            consumed_output_receipt(db.conn, item["origin"], job_id="origin")
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    with pytest.raises(FrameworkError):
        _apply(item)
    assert len(item["sent"]) == sent and _facts(db) == before


@pytest.mark.parametrize("fault", ["slot_binding", "child_failure", "recovery_processing"])
def test_tampered_slot_or_missing_processing_cannot_replay_recovery(env, monkeypatch, fault):
    item = _capture(env, monkeypatch)
    db, origin = item["db"], item["origin"]
    _apply(item)
    if fault == "slot_binding":
        db.execute("DROP TRIGGER immutable_execution_commands_update")
        slot = db.fetchone("SELECT idempotency_key,result_json FROM execution_commands WHERE idempotency_key=?", (f"output-correction:{origin}:1",))
        value = {**json.loads(slot["result_json"]), "job_id": "another-correction-slot"}
        db.execute("UPDATE execution_commands SET result_json=? WHERE idempotency_key=?", (canonical(value), slot["idempotency_key"]))
    else:
        db.execute("DROP TRIGGER immutable_execution_processing_delete")
        if fault == "child_failure":
            db.execute("DELETE FROM execution_processing WHERE operation_id=? AND status='invalid'", (item["children"][0]["operation_id"],))
        else:
            db.execute("DELETE FROM execution_processing WHERE operation_id=? AND processor_version=?", (origin, PROCESSOR))
    db.conn.commit()
    changes, sent = db.conn.total_changes, len(item["sent"])
    db.conn.execute("PRAGMA query_only=ON")
    try:
        with pytest.raises(FrameworkError):
            consumed_output_receipt(db.conn, origin, job_id="origin")
        assert db.conn.total_changes == changes and len(item["sent"]) == sent
    finally:
        db.conn.execute("PRAGMA query_only=OFF")


def test_declared_scientific_protocol_field_is_preserved_not_treated_as_an_echo(env, monkeypatch):
    item = _capture(env, monkeypatch, scientific_protocol=True)
    before = _facts(item["db"])
    _apply(item)
    result = consumed_output_receipt(item["db"].conn, item["origin"], job_id="origin")
    assert result["result"] == item["expected"]
    assert result["result"]["protocol"] == "prospective-measurement-protocol"
    assert "protocol" not in result["metadata"] and result["metadata"] == ECHO
    assert _facts(item["db"]) == before and len(item["sent"]) == 3
