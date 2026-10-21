"""Bounded observe -> decide -> validate -> audit -> dispatch loop."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now
from .db import ensure_schema
from .lease import acquire, heartbeat, release
from .models import PolicyDecision
from .observation import build
from .validator import require_valid, requires_audit


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class PolicyLoop:
    def __init__(self, workspace: str | Path, policy_model, dispatcher, *, mode: str = "live",
                 max_steps: int = 4, budget_microusd: int = 50_000,
                 allow_new_version: bool = False, execute: bool = True, audit_model=None,
                 policy_model_name: str = "policy", audit_model_name: str = "audit",
                 run_id: str | None = None, config: dict | None = None, owner_id: str | None = None,
                 resume: bool | None = None):
        self.workspace = Path(workspace)
        self.policy_model = policy_model
        self.dispatcher = dispatcher
        self.mode = mode
        self.max_steps = max(1, int(max_steps))
        self.budget_microusd = int(budget_microusd)
        self.allow_new_version = bool(allow_new_version)
        self.execute = bool(execute)
        self.audit_model = audit_model
        self.policy_model_name = policy_model_name
        self.audit_model_name = audit_model_name
        self.config = config or {}
        self.owner_id = owner_id or ("owner-" + uuid.uuid4().hex[:16])
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        self.resume = (run_id is not None) if resume is None else bool(resume)
        self.run_id = run_id or ("policy-" + uuid.uuid4().hex[:16])
        prior = 0
        if self.resume:
            row = self.db.fetchone("SELECT COALESCE(SUM(cost_microusd),0) n FROM policy_steps WHERE policy_run_id=?",
                                   (self.run_id,))
            prior = int(row["n"] or 0)
        self.start_cost = max(0, self._total_cost() - prior)
        self._seen = None

    def _total_cost(self) -> int:
        row = self.db.fetchone("SELECT COALESCE(SUM(cost_microusd),0) n FROM calls")
        return int(row["n"] or 0)

    def _remaining(self) -> int:
        reserved = int(self.db.fetchone("SELECT COALESCE(reserved_microusd,0) n FROM policy_runs WHERE policy_run_id=?",
                                        (self.run_id,))["n"] or 0)
        return max(0, self.budget_microusd - (self._total_cost() - self.start_cost) - reserved)

    def _reserve(self, amount: int):
        self.db.execute("UPDATE policy_runs SET reserved_microusd=? WHERE policy_run_id=?", (int(amount), self.run_id))
        self.db.conn.commit()

    def _settle_reservation(self):
        self.db.execute("UPDATE policy_runs SET reserved_microusd=0 WHERE policy_run_id=?", (self.run_id,))
        self.db.conn.commit()

    def _record_run(self, status: str, error: str | None = None):
        sha = _sha({"workspace": str(self.workspace), "mode": self.mode,
                    "model": self.policy_model_name, "audit": self.audit_model_name,
                    "max_steps": self.max_steps, "budget": self.budget_microusd})
        if self.resume:
            self.db.execute("UPDATE policy_runs SET status=?, error=?, ended_at=NULL, owner_id=?, heartbeat_at=? "
                            "WHERE policy_run_id=?", (status, error, self.owner_id, now(), self.run_id))
        else:
            self.db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
                            "budget_microusd,config_sha256,config_json,owner_id,reserved_microusd,status,error,started_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (self.run_id, str(self.workspace), self.mode, self.policy_model_name,
                             self.audit_model_name, self.max_steps, self.budget_microusd, sha,
                             json.dumps(self.config, ensure_ascii=False, sort_keys=True), self.owner_id, 0,
                             status, error, now()))
        self.db.conn.commit()

    def _record_step(self, step: int, observation: dict, decision: PolicyDecision, *,
                     audit: dict | None, status: str, result=None, error: str | None = None,
                     cost_before: int | None = None):
        before = cost_before if cost_before is not None else getattr(self, "_step_cost_before", self._total_cost())
        key = f"{step}:{decision.action}:{decision.role or ''}:{decision.target or ''}"
        self.db.execute("INSERT OR IGNORE INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,"
                        "observation_sha256,action,role,target,decision_json,audit_json,status,error,cost_microusd,"
                        "result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("pstep-" + uuid.uuid4().hex[:16], self.run_id, step, key, 1,
                         observation["observation_sha256"], decision.action, decision.role, decision.target,
                         json.dumps(decision.model_dump(mode="json"), ensure_ascii=False, sort_keys=True),
                         json.dumps(audit, ensure_ascii=False, sort_keys=True) if audit else None,
                         status, error, max(0, self._total_cost() - before),
                         json.dumps(result, ensure_ascii=False, sort_keys=True) if result is not None else None,
                         now()))
        self.db.conn.commit()

    def run(self) -> dict:
        if self.resume:
            acquire(self.db, self.run_id, self.owner_id)
        self._record_run("running")
        try:
            if not self.resume:
                acquire(self.db, self.run_id, self.owner_id)
            start_step = 0
            if self.resume:
                row = self.db.fetchone("SELECT COALESCE(MAX(step),-1) n FROM policy_steps WHERE policy_run_id=?",
                                       (self.run_id,))
                start_step = int(row["n"] or -1) + 1
            for step in range(start_step, self.max_steps):
                heartbeat(self.db, self.run_id, self.owner_id)
                current = self.db.fetchone("SELECT status,owner_id FROM policy_runs WHERE policy_run_id=?", (self.run_id,))
                if current and current["owner_id"] != self.owner_id:
                    return {"status": "lease_lost", "run_id": self.run_id, "steps": step}
                if current and current["status"] in {"paused", "cancelled"}:
                    return {"status": current["status"], "run_id": self.run_id, "steps": step}
                if self._remaining() <= 0:
                    self._record_run("budget_exceeded")
                    return {"status": "budget_exceeded", "run_id": self.run_id, "steps": step}
                cost_before = self._total_cost()
                self._step_cost_before = cost_before
                observation = build(self.workspace, budget_microusd=self.budget_microusd,
                                    allow_new_version=self.allow_new_version,
                                    recent_steps=[],
                                    spent_microusd=cost_before - self.start_cost)
                decision, error = None, None
                for attempt in range(2):
                    try:
                        decision = self.policy_model.decide(
                            observation, repair_error=error, job_id=f"{self.run_id}:step:{step}")
                        break
                    except Exception as exc:
                        error = str(exc)
                if decision is None:
                    self.db.execute("UPDATE policy_runs SET status='decision_failed', error=?, ended_at=? WHERE policy_run_id=?",
                                    (error, now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "decision_failed", "run_id": self.run_id, "error": error}
                try:
                    require_valid(decision, observation, allow_new_version=self.allow_new_version,
                                  remaining_microusd=observation["budget"]["remaining_microusd"])
                except FrameworkError as exc:
                    self._record_step(step, observation, decision, audit=None, status="rejected", error=str(exc))
                    self.db.execute("UPDATE policy_runs SET status='invalid_decision', error=?, ended_at=? WHERE policy_run_id=?",
                                    (str(exc), now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "invalid_decision", "run_id": self.run_id, "error": str(exc)}
                if self.execute and decision.action == "dispatch":
                    available = self._remaining()
                    if available <= 0:
                        self._record_step(step, observation, decision, audit=None, status="budget_exceeded")
                        self.db.execute("UPDATE policy_runs SET status='budget_exceeded', ended_at=? WHERE policy_run_id=?",
                                        (now(), self.run_id))
                        self.db.conn.commit()
                        return {"status": "budget_exceeded", "run_id": self.run_id}
                    if decision.budget_microusd > available:
                        decision = decision.model_copy(update={"budget_microusd": available})
                audit = None
                if self.execute and requires_audit(decision):
                    if self.audit_model is None:
                        self._record_step(step, observation, decision, audit=None, status="audit_missing",
                                          error="high-risk action has no audit model")
                        self.db.execute("UPDATE policy_runs SET status='audit_missing', error=?, ended_at=? WHERE policy_run_id=?",
                                        ("audit required", now(), self.run_id))
                        self.db.conn.commit()
                        return {"status": "audit_missing", "run_id": self.run_id}
                    try:
                        audit = self.audit_model.audit(decision, observation,
                                                       job_id=f"{self.run_id}:audit:{step}").model_dump(mode="json")
                    except Exception as exc:
                        self._record_step(step, observation, decision, audit=None, status="audit_failed", error=str(exc))
                        self.db.execute("UPDATE policy_runs SET status='audit_failed', error=?, ended_at=? WHERE policy_run_id=?",
                                        (str(exc), now(), self.run_id))
                        self.db.conn.commit()
                        return {"status": "audit_failed", "run_id": self.run_id, "error": str(exc)}
                    if audit["verdict"] != "approve":
                        self._record_step(step, observation, decision, audit=audit, status="audit_" + audit["verdict"],
                                          error=audit.get("reason"))
                        self.db.execute("UPDATE policy_runs SET status=?, error=?, ended_at=? WHERE policy_run_id=?",
                                        ("audit_" + audit["verdict"], audit.get("reason"), now(), self.run_id))
                        self.db.conn.commit()
                        return {"status": "audit_" + audit["verdict"], "run_id": self.run_id, "audit": audit}
                signature = _sha({"obs": observation["observation_sha256"], "decision": decision.model_dump(mode="json")})
                if decision.action == "stop":
                    self._record_step(step, observation, decision, audit=audit, status="done",
                                      result={"status": "stop"})
                    self.db.execute("UPDATE policy_runs SET status='done', ended_at=? WHERE policy_run_id=?",
                                    (now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "done", "run_id": self.run_id, "decision": decision.model_dump(mode="json"),
                            "steps": step + 1}
                if self._seen == signature:
                    self._record_step(step, observation, decision, audit=audit, status="no_progress",
                                      result={"status": "no_progress"})
                    self.db.execute("UPDATE policy_runs SET status='no_progress', ended_at=? WHERE policy_run_id=?",
                                    (now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "no_progress", "run_id": self.run_id}
                self._seen = signature
                if not self.execute:
                    self._record_step(step, observation, decision, audit=None, status="dry_run",
                                      result={"status": "dry_run", "action": decision.action, "role": decision.role})
                    continue
                self._reserve(decision.budget_microusd)
                try:
                    result = self.dispatcher.dispatch(decision)
                except Exception as exc:
                    self._record_step(step, observation, decision, audit=audit, status="dispatch_failed", error=str(exc))
                    self.db.execute("UPDATE policy_runs SET status='dispatch_failed', error=?, ended_at=? WHERE policy_run_id=?",
                                    (str(exc), now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "dispatch_failed", "run_id": self.run_id, "error": str(exc)}
                actual = self._total_cost() - cost_before
                self._settle_reservation()
                if actual > decision.budget_microusd:
                    self._record_step(step, observation, decision, audit=audit, status="budget_exceeded",
                                      error=f"actual {actual} exceeded action budget {decision.budget_microusd}",
                                      result=result)
                    self.db.execute("UPDATE policy_runs SET status='budget_exceeded', ended_at=? WHERE policy_run_id=?",
                                    (now(), self.run_id))
                    self.db.conn.commit()
                    return {"status": "budget_exceeded", "run_id": self.run_id, "actual_microusd": actual}
                self._record_step(step, observation, decision, audit=audit, status="done", result=result)
            self.db.execute("UPDATE policy_runs SET status='max_steps', ended_at=? WHERE policy_run_id=?",
                            (now(), self.run_id))
            self.db.conn.commit()
            return {"status": "max_steps", "run_id": self.run_id}
        finally:
            try:
                self._settle_reservation()
                release(self.db, self.run_id, self.owner_id)
            except Exception:
                pass
            self.db.close()
