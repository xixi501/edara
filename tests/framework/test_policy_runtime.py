from __future__ import annotations

import sqlite3

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.db import Database
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.lease import acquire, release


def _run(tmp_path):
    db = Database(tmp_path / "research.db")
    ensure_schema(db)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
               "budget_microusd,config_sha256,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ("policy-lease", str(tmp_path), "fake", "fake", "fake", 2, 1000, "0" * 64, "running", "now"))
    db.conn.commit()
    from edara.framework.execution.service import RuntimeService
    service = RuntimeService(db.conn)
    service.initialize()
    execution = service.submit({"kind": "policy"}, idempotency_key="fixture-policy", budget_microusd=1000)
    db.execute("UPDATE policy_runs SET execution_id=? WHERE policy_run_id='policy-lease'", (execution["execution_id"],))
    db.conn.commit()
    return db


def test_lease_rejects_a_second_live_owner(tmp_path):
    db = _run(tmp_path)
    owner = acquire(db, "policy-lease", "owner-a")
    with pytest.raises(FrameworkError, match="coordinator"):
        acquire(db, "policy-lease", "owner-b")
    release(db, "policy-lease", owner)
    acquire(db, "policy-lease", "owner-b")
    db.close()


def test_policy_step_idempotency_key_is_unique(tmp_path):
    db = _run(tmp_path)
    for _ in range(2):
        try:
            db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
                       "action,status,decision_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       ("pstep-" + str(_), "policy-lease", 0, "0:stop::", "0" * 64, "stop", "done", "{}", "now"))
            db.conn.commit()
        except sqlite3.IntegrityError:
            pass
    count = db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE idempotency_key='0:stop::'")["n"]
    assert count == 1
    db.close()
