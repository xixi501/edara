"""32-table runtime ownership lease and execution command idempotency tests."""
from __future__ import annotations

import sqlite3

import pytest

from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.p1a.db import Database


def _service(tmp_path):
    db = Database(tmp_path / "research.db")
    svc = RuntimeService(db.conn)
    svc.initialize()
    svc.submit({"kind": "policy"}, idempotency_key="fixture-policy", budget_microusd=1000)
    return db, svc


def test_runtime_owner_lease_rejects_second_live_owner(tmp_path):
    db, svc = _service(tmp_path)
    try:
        owner = svc.claim_owner("owner-a", ttl_seconds=60)
        with pytest.raises(RuntimeControlError):
            svc.claim_owner("owner-b", ttl_seconds=60)
        svc.release(owner)
        owner2 = svc.claim_owner("owner-b", ttl_seconds=60)
        svc.release(owner2)
    finally:
        db.close()


def test_execution_commands_idempotency_key_is_primary_key(tmp_path):
    db, svc = _service(tmp_path)
    try:
        for idx in range(2):
            try:
                db.execute(
                    "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    ("cmd:0:stop", "0" * 64, "policy_step", f"exec-{idx}", "{}", "now"),
                )
                db.conn.commit()
            except sqlite3.IntegrityError:
                pass
        count = db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE idempotency_key='cmd:0:stop'")["n"]
        assert count == 1
    finally:
        db.close()
