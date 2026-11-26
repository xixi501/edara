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

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs, input_file

from ..domain.contracts import FrameworkError
from .agents import Atomizer, Linker, RuleReviewer, write_evidence_map
from .client import BudgetExceeded
from .db import Database, has_table, now
from .ingest import ingest_paper, processing_scope, processing_workspace
from .policy import RulePolicy, load_state


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SliceRunner:
    def __init__(self, workspace: str | Path, *, paper_path: str | Path, title: str | None,
                 client=None, parser_config: dict | None = None, parser_workspace: str | Path | None = None,
                 max_sections: int = 3, max_steps: int = 30, mode: str = "fake",
                 budget_microusd: int = 400_000, evidence_target: dict | None = None):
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
        self.evidence_target = evidence_target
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
        self.db.meta_set("run_id", self.db.meta_get("run_id") or uuid.uuid4().hex)
        self.policy = RulePolicy()
        self.paper_id: str | None = None

    def _record_decision(self, state, decision):
        decision_id = "dec-" + uuid.uuid4().hex[:16]
        if has_table(self.db.conn, "decisions"):
            self.db.execute("INSERT INTO decisions(decision_id,paper_id,state_sha256,action,target,reason,created_at) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (decision_id, state.paper_id, state.digest(), decision.action, decision.target,
                             decision.reason, now()))
            self.db.conn.commit()
        self.db.event(state.paper_id, "policy_decision", decision_id,
                      {"decision_id": decision_id, "state_sha256": state.digest(),
                       "action": decision.action, "target": decision.target, "reason": decision.reason})

    def _start_job(self, paper_id: str, kind: str, payload: dict) -> str:
        return start_job(self.db, kind=kind, phase="p1a", payload=payload, paper_id=paper_id)

    def _finish_job(self, job_id: str, result: dict):
        status = "partial" if result.get("rejected", 0) or result.get("links") == 0 and "links" in result else "done"
        finish_job(self.db, job_id, status=status, result=result)

    def _fail_job(self, job_id: str, error: Exception):
        raise_if_control(error)
        if getattr(error, "code", None) == "output_contract_blocked":
            finish_job(self.db, job_id, status="blocked", error=error,
                       result={"diagnostics": error.diagnostics})
            raise error
        finish_job(self.db, job_id, status="failed", error=error)

    def run(self) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p1a", budget_microusd=self.budget_microusd,
                             config={"mode": self.mode, "profiles": client_configs(author=self.client),
                                     "paper": input_file(self.paper_path), "title": self.title,
                                     "parser_config": self.parser_config, "parser_workspace": str(self.parser_workspace.resolve()),
                                     "max_sections": self.max_sections, "max_steps": self.max_steps,
                                     **({"evidence_target": self.evidence_target} if self.evidence_target is not None else {})},
                             source=origin.get("source", "system"), actor=origin.get("actor", "p1a"),
                             execution_id=origin.get("execution_id"),
                             run=lambda: self._run())

    def _run(self) -> dict:
        ingested = ingest_paper(self.db, self.workspace, self.paper_path, title=self.title,
                                parser_config=self.parser_config, parser_workspace=self.parser_workspace,
                                max_sections=self.max_sections, mode=self.mode)
        self.paper_id = ingested.info.paper_id
        self.output_workspace = processing_workspace(self.workspace, processing_scope(self.db.conn))
        if self.output_workspace != self.workspace:
            self.output_workspace = self.output_workspace / self.paper_id
        self.output_workspace.mkdir(parents=True, exist_ok=True)
        self.db.event(self.paper_id, "slice_started", self.paper_id,
                      {"sections": len(ingested.sections), "max_sections": self.max_sections, "mode": self.mode})
        if self.client is None:
            return self._summary("error", "No model client configured")
        if self.evidence_target is not None:
            from ..scout.admission import AdmissionRunner
            admission = AdmissionRunner(self.workspace)
            try:
                result = admission._run_sections(self.paper_id, None, mode=self.mode, model_config=None,
                    budget_microusd=self.budget_microusd, evidence_target=self.evidence_target, client=self.client)
            finally:
                admission.close()
            return {**self._summary("done"), "target_extraction": result}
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
                    result = write_evidence_map(self.db, self.output_workspace, self.paper_id)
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
                "reviews": (self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE paper_id=?", (self.paper_id,))["n"]
                            if has_table(self.db.conn, "reviews") else
                            self.db.fetchone("SELECT COUNT(*) n FROM events WHERE paper_id=? AND kind='review_recorded'", (self.paper_id,))["n"]),
            }
            result["cost_microusd"] = self.cost()
            result["map"] = str(getattr(self,"output_workspace",self.workspace) / "evidence_map.md") if (getattr(self,"output_workspace",self.workspace) / "evidence_map.md").exists() else None
        if error:
            result["error"] = error
        return result

    def cost(self) -> int:
        if self.paper_id is None:
            return 0
        if has_table(self.db.conn, "calls"):
            row = self.db.fetchone(
                "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received','received_raw','unknown') "
                "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
                "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.paper_id=? AND j.phase='p1a'", (self.paper_id,))
            return int(row["total"] or 0) if row else 0
        if has_table(self.db.conn, "execution_attempts"):
            row = self.db.fetchone(
                "SELECT COALESCE(SUM(CASE WHEN a.billing_status='settled' THEN COALESCE(a.cost_microusd,0) "
                "ELSE COALESCE(a.held_microusd,0) END),0) AS total "
                "FROM execution_attempts a JOIN jobs j ON j.job_id=a.job_id WHERE j.paper_id=? AND j.phase='p1a'",
                (self.paper_id,))
            return int(row["total"] or 0) if row else 0
        return 0

    def status(self) -> dict:
        return self._summary("status")

    def close(self):
        self.db.close()
