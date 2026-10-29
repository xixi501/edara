"""Compatibility names delegating coordinator ownership to the execution authority."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from ..execution.service import RuntimeService


def acquire(db, run_id, owner, *, ttl_seconds=120):
    row = db.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (run_id,))
    if row is None or not row["execution_id"]:
        raise FrameworkError("legacy_execution_unbound", "Policy ownership requires an execution root")
    return RuntimeService(db.conn).claim_owner(owner, ttl_seconds=ttl_seconds)


def heartbeat(db, run_id, owner, *, ttl_seconds=120):
    if not isinstance(owner, dict):
        raise FrameworkError("owner_token_required", "Heartbeat requires the original owner and epoch token")
    return RuntimeService(db.conn).heartbeat(owner, ttl_seconds=ttl_seconds)


def release(db, run_id, owner):
    if not isinstance(owner, dict):
        raise FrameworkError("owner_token_required", "Release requires the original owner and epoch token")
    return RuntimeService(db.conn).release(owner)
