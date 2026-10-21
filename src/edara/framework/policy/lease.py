"""Single-owner lease for a Policy run."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now


def _parse(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def acquire(db: Database, run_id: str, owner: str, *, ttl_seconds: int = 120) -> None:
    row = db.fetchone("SELECT owner_id,lease_expires_at FROM policy_runs WHERE policy_run_id=?", (run_id,))
    if row is None:
        raise FrameworkError("policy_run_missing", run_id)
    current = _parse(row["lease_expires_at"])
    if row["owner_id"] and row["owner_id"] != owner and current and current > datetime.now(timezone.utc):
        raise FrameworkError("policy_run_leased", f"{run_id} is owned by {row['owner_id']}")
    expires = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()
    db.execute("UPDATE policy_runs SET owner_id=?, lease_expires_at=?, heartbeat_at=? WHERE policy_run_id=?",
               (owner, expires, now(), run_id))
    db.conn.commit()


def heartbeat(db: Database, run_id: str, owner: str, *, ttl_seconds: int = 120) -> None:
    row = db.fetchone("SELECT owner_id FROM policy_runs WHERE policy_run_id=?", (run_id,))
    if row is None or row["owner_id"] != owner:
        raise FrameworkError("policy_lease_lost", run_id)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).isoformat()
    db.execute("UPDATE policy_runs SET lease_expires_at=?, heartbeat_at=? WHERE policy_run_id=?",
               (expires, now(), run_id))
    db.conn.commit()


def release(db: Database, run_id: str, owner: str) -> None:
    db.execute("UPDATE policy_runs SET owner_id=NULL, lease_expires_at=NULL WHERE policy_run_id=? AND owner_id=?",
               (run_id, owner))
    db.conn.commit()
