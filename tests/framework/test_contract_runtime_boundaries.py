import sqlite3
import time

import pytest

from edara.framework.execution.context import execution_scope
from edara.framework.execution.output_contract import OutputContract, decode_output, _compiled_schema
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database


def test_schema_cache_is_immutable_and_does_not_cache_payload_acceptance(monkeypatch):
    from jsonschema import Draft202012Validator
    _compiled_schema.cache_clear()
    original, calls = Draft202012Validator.check_schema, []
    def check(schema, *args, **kwargs):
        calls.append(schema)
        return original(schema, *args, **kwargs)
    monkeypatch.setattr(Draft202012Validator, "check_schema", check)
    schema = {"type": "object", "properties": {"verdict": {"enum": ["partial"]}}, "required": ["verdict"]}
    a = OutputContract(role="review", schema=schema, semantic_validator="v1")
    b = OutputContract(role="review", schema=schema, semantic_validator="v1")
    assert len(calls) == 2
    assert decode_output({"verdict": "partial"}, b)["payload"] == {"verdict": "partial"}
    with pytest.raises(Exception):
        decode_output({"verdict": "accepted"}, b)
    with pytest.raises(TypeError):
        a.output_schema["properties"]["verdict"]["enum"].append("accepted")
    schema["properties"]["verdict"]["enum"] = ["rejected"]
    c = OutputContract(role="review", schema=schema, semantic_validator="v1")
    assert len(calls) == 4
    assert c.output_schema != a.output_schema


def test_transient_sqlite_busy_does_not_permanently_stop_heartbeat(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    original = RuntimeService.heartbeat
    attempts = []
    def heartbeat(self, token, **kwargs):
        attempts.append(token.copy())
        if len(attempts) == 1:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return original(self, token, **kwargs)
    monkeypatch.setattr(RuntimeService, "heartbeat", heartbeat)
    with execution_scope(db, kind="fixture", budget_microusd=1, heartbeat_seconds=0.01, lease_seconds=1):
        deadline = time.monotonic() + 1
        while len(attempts) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(attempts) >= 2
        assert attempts[0] == attempts[1]
    event = db.fetchone("SELECT payload FROM events WHERE kind='heartbeat_diagnostics'")
    assert event and '"busy_retries":1' in event["payload"]
    db.close()
