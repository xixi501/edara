"""P1a runner: one paper, bounded jobs, Evidence Map.

This is intentionally not a workflow engine. The policy chooses an action;
the runner records one job and executes it. There is no LangGraph checkpoint,
no summary model, no memory store, and no automatic background loop.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from .agents import Atomizer, Linker, RuleReviewer, write_evidence_map
from .client import BudgetExceeded
from .db import Database, now
from .ingest import ingest_paper
from .policy import RulePolicy, load_state


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SliceRunner:
    def __init__(self, workspace: str | Path, *, paper_path: str | Path, title: str | None,
                 client=None, parser_config: dict | None = None, parser_workspace: str | Path | None = None,
                 max_sections: int = 3, max_steps: int = 30, mode: str = "fake",
                 budget_microusd: int = 400_000):
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.paper_path = Path(paper_path)
        self.title = title
        self.client = client
        self.parser_config = parser_config
        self.parser_workspace = Path(parser_workspace) if parser_workspace else self.workspace
        self.max_sections = max_sections
        self.max_steps = max_steps
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.db = Database(self.workspace / "research.db")
        recorded_mode = self.db.meta_get("run_mode")
        if recorded_mode is not None and recorded_mode != self.mode:
            self.db.close()
            raise FrameworkError("workspace_mode_mismatch",
                                 f"Workspace was created for mode {recorded_mode}, not {self.mode}")
        self.db.meta_set("run_mode", self.mode)
        self.db.meta_set("schema_version", "edara.p1a-slice/v1")
        if self.db.meta_get("run_budget_microusd") is None:
            self.db.meta_set("run_budget_microusd", str(self.budget_microusd))
        else:
            self.budget_microusd = int(self.db.meta_get("run_budget_microusd"))
        self.db.meta_set("run_id", self.db.meta_get("run_id") or uuid.uuid4().hex)
        self.policy = RulePolicy()
        self.paper_id: str | None = None
        self._reconcile()

    def _reconcile(self):
        """Conservatively close work that a previous process left running."""
        stale_calls = self.db.fetchall("SELECT call_id, held_microusd FROM calls "
                                       "WHERE phase IN ('prepared','dispatching','received_raw')")
        for row in stale_calls:
            self.db.execute("UPDATE calls SET phase='unknown', held_microusd=?, error=?, updated_at=? WHERE call_id=?",
                            (row["held_microusd"] or 0, "process_restart_before_settlement", now(), row["call_id"]))
        if stale_calls:
            self.db.conn.commit()
            self.db.event("reconcile", "stale_calls_closed", None, {"calls": len(stale_calls)})
        running = self.db.fetchall("SELECT job_id FROM jobs WHERE status='running'")
        for row in running:
            self.db.execute("UPDATE jobs SET status='blocked', error=?, finished_at=? WHERE job_id=?",
                            ("process_restart", now(), row["job_id"]))
        if running:
            self.db.conn.commit()
            self.db.event("reconcile", "stale_jobs_blocked", None, {"jobs": len(running)})

    def _record_decision(self, state, decision):
        decision_id = "dec-" + uuid.uuid4().hex[:16]
        self.db.execute("INSERT INTO decisions(decision_id,paper_id,state_sha256,action,target,reason,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (decision_id, state.paper_id, state.digest(), decision.action, decision.target,
                         decision.reason, now()))
        self.db.conn.commit()
        self.db.event(state.paper_id, "policy_decision", decision_id,
                      {"action": decision.action, "target": decision.target})

    def _start_job(self, paper_id: str, kind: str, payload: dict) -> str:
        job_id = "job-" + uuid.uuid4().hex[:16]
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (job_id, paper_id, kind, "p1a", "running", payload_json, _sha(payload_json), 1, now(), now()))
        self.db.conn.commit()
        return job_id

    def _finish_job(self, job_id: str, result: dict):
        status = "partial" if result.get("rejected", 0) or result.get("links") == 0 and "links" in result else "done"
        self.db.execute("UPDATE jobs SET status=?, result=?, finished_at=? WHERE job_id=?",
                        (status, json.dumps(result, ensure_ascii=False, sort_keys=True), now(), job_id))
        self.db.conn.commit()

    def _fail_job(self, job_id: str, error: Exception):
        self.db.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE job_id=?",
                        (str(error), now(), job_id))
        self.db.conn.commit()

    def run(self) -> dict:
        ingested = ingest_paper(self.db, self.workspace, self.paper_path, title=self.title,
                                parser_config=self.parser_config, parser_workspace=self.parser_workspace,
                                max_sections=self.max_sections, mode=self.mode)
        self.paper_id = ingested.info.paper_id
        self.db.event(self.paper_id, "slice_started", self.paper_id,
                      {"sections": len(ingested.sections), "max_sections": self.max_sections, "mode": self.mode})
        if self.client is None:
            return self._summary("error", "No model client configured")
        for _ in range(self.max_steps):
            state = load_state(self.db, self.paper_id)
            decision = self.policy.choose(state)
            self._record_decision(state, decision)
            if decision.action == "stop":
                admitted = self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted'",
                                            (self.paper_id,))["n"]
                self.db.event(self.paper_id, "slice_completed", self.paper_id, {"admitted": admitted})
                return self._summary("done" if admitted > 0 else "incomplete")
            if decision.action == "atomize":
                section = self.db.fetchone("SELECT * FROM sections WHERE section_id=?", (decision.target,))
                if section is None:
                    return self._summary("error", "Selected section disappeared")
                job_id = self._start_job(self.paper_id, "atomize", {"section_id": section["section_id"]})
                try:
                    result = Atomizer(self.db, self.client).run(self.paper_id, section, job_id)
                except BudgetExceeded as error:
                    self._fail_job(job_id, error)
                    return self._summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail_job(job_id, error)
                    return self._summary(error.code, str(error))
                except Exception as error:
                    self._fail_job(job_id, error)
                    return self._summary("error", str(error))
                self._finish_job(job_id, result)
                continue
            if decision.action == "link":
                job_id = self._start_job(self.paper_id, "link", {})
                try:
                    result = Linker(self.db, self.client).run(self.paper_id, job_id)
                except BudgetExceeded as error:
                    self._fail_job(job_id, error)
                    return self._summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail_job(job_id, error)
                    return self._summary(error.code, str(error))
                except Exception as error:
                    self._fail_job(job_id, error)
                    return self._summary("error", str(error))
                self._finish_job(job_id, result)
                self.db.meta_set("link_attempted:" + self.paper_id, "1")
                continue
            if decision.action == "review":
                job_id = self._start_job(self.paper_id, "review", {})
                try:
                    result = RuleReviewer(self.db).run(self.paper_id)
                except Exception as error:
                    self._fail_job(job_id, error)
                    return self._summary("error", str(error))
                self._finish_job(job_id, result)
                continue
            if decision.action == "write":
                job_id = self._start_job(self.paper_id, "write", {})
                try:
                    result = write_evidence_map(self.db, self.workspace, self.paper_id)
                except Exception as error:
                    self._fail_job(job_id, error)
                    return self._summary("error", str(error))
                self._finish_job(job_id, result)
                continue
            return self._summary("error", "Unknown policy action")
        return self._summary("step_limit", "P1a max_steps exceeded")

    def _summary(self, status: str, error: str | None = None) -> dict:
        result = {
            "status": status,
            "paper_id": self.paper_id,
            "workspace": str(self.workspace),
            "mode": self.mode,
            "budget_microusd": self.budget_microusd,
        }
        if self.paper_id:
            result["counts"] = {
                "sections": self.db.fetchone("SELECT COUNT(*) n FROM sections WHERE paper_id=?", (self.paper_id,))["n"],
                "selected_sections": self.db.fetchone("SELECT COUNT(*) n FROM sections WHERE paper_id=? AND selected=1",
                                                      (self.paper_id,))["n"],
                "evidence": self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=?", (self.paper_id,))["n"],
                "admitted": self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='admitted'",
                                             (self.paper_id,))["n"],
                "rejected": self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE paper_id=? AND status='rejected'",
                                             (self.paper_id,))["n"],
                "relations": self.db.fetchone("SELECT COUNT(*) n FROM relations WHERE paper_id=?", (self.paper_id,))["n"],
                "reviews": self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE paper_id=?", (self.paper_id,))["n"],
            }
            result["cost_microusd"] = self.cost()
            result["map"] = str(self.workspace / "evidence_map.md") if (self.workspace / "evidence_map.md").exists() else None
        if error:
            result["error"] = error
        return result

    def cost(self) -> int:
        if self.paper_id is None:
            return 0
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received','received_raw','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.paper_id=? AND j.phase='p1a'", (self.paper_id,))
        return int(row["total"] or 0) if row else 0

    def status(self) -> dict:
        return self._summary("status")

    def close(self):
        self.db.close()
