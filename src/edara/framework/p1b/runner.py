"""P1b runner: gaps -> nearest work -> two idea branches -> independent Critic
-> compare -> promote/prune -> Decision Brief.

It runs on an existing P1a `research.db` and appends only P1b artifacts. Each
job is tagged `phase='p1b'`; live calls are scoped to the P1b budget.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs

from ..domain.contracts import FrameworkError
from ..p1a.client import BudgetExceeded
from ..p1a.db import Database, now
from .agents import (Comparator, Critic, GapFinder, Ideator, NearestWorkFinder,
                     promote_prune, rollback, write_decision_brief)
from .db import ensure_schema
from .policy import P1bPolicy, load_state


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class P1bRunner:
    def __init__(self, workspace: str | Path, *, mode: str = "fake", budget_microusd: int = 600_000,
                 gap_client=None, idea_client=None, critic_client=None, search_client=None,
                 max_steps: int = 20):
        self.workspace = Path(workspace)
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.gap_client = gap_client
        self.idea_client = idea_client
        self.critic_client = critic_client
        self.search_client = search_client
        self.max_steps = max_steps
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        recorded_mode = self.db.meta_get("run_mode")
        if recorded_mode is not None and recorded_mode != self.mode:
            self.db.close()
            raise FrameworkError("workspace_mode_mismatch",
                                 f"P1a workspace mode is {recorded_mode}, not {self.mode}")
        paper = self.db.fetchone("SELECT paper_id FROM papers ORDER BY created_at DESC LIMIT 1")
        if paper is None:
            self.db.close()
            raise FrameworkError("p1a_workspace_empty", "P1b needs an ingested P1a paper")
        self.paper_id = paper["paper_id"]
        if self.db.meta_get("map_written:" + self.paper_id) != "1":
            self.db.close()
            raise FrameworkError("p1a_map_missing", "P1b needs the P1a Evidence Map first")
        if self.db.meta_get("p1b_budget_microusd") is None:
            self.db.meta_set("p1b_budget_microusd", str(self.budget_microusd))
        self.db.meta_set("p1b_run_id", self.db.meta_get("p1b_run_id") or uuid.uuid4().hex)
        self.policy = P1bPolicy()

    def _record(self, state, decision):
        decision_id = "dec-" + uuid.uuid4().hex[:16]
        self.db.execute("INSERT INTO decisions(decision_id,paper_id,state_sha256,action,target,reason,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (decision_id, state.paper_id, state.digest(), decision.action, decision.target,
                         decision.reason, now()))
        self.db.conn.commit()
        self.db.event("p1b", "policy_decision", decision_id, {"action": decision.action})

    def _start(self, kind: str, payload: dict) -> str:
        return start_job(self.db, kind=kind, phase="p1b", payload=payload, paper_id=self.paper_id)

    def _finish(self, job_id: str, result: dict):
        status = "done"
        finish_job(self.db, job_id, status=status, result=result)

    def _fail(self, job_id: str, error: Exception):
        raise_if_control(error)
        finish_job(self.db, job_id, status="failed", error=error)

    def run(self) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p1b", budget_microusd=self.budget_microusd,
                             config={"mode": self.mode, "profiles": client_configs(gap=self.gap_client, idea=self.idea_client, critic=self.critic_client),
                                     "paper_id": self.paper_id, "max_steps": self.max_steps,
                                     "search_client": type(self.search_client).__module__ + "." + type(self.search_client).__qualname__},
                             source=origin.get("source", "system"), actor=origin.get("actor", "p1b"),
                             execution_id=origin.get("execution_id"),
                             run=lambda: self._run())

    def _run(self) -> dict:
        if not all((self.gap_client, self.idea_client, self.critic_client, self.search_client)):
            return self.summary("error", "P1b clients/search are not configured")
        for _ in range(self.max_steps):
            state = load_state(self.db, self.paper_id)
            decision = self.policy.choose(state)
            self._record(state, decision)
            if decision.action == "stop":
                return self.summary("done" if state.brief and state.promoted else "incomplete")
            if decision.action == "find_gaps":
                job = self._start("find_gaps", {})
                try:
                    result = GapFinder(self.db, self.gap_client).run(self.paper_id, job)
                except BudgetExceeded as error:
                    self._fail(job, error)
                    return self.summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                self.db.meta_set("p1b_gaps_attempted", "1")
                continue
            if decision.action == "nearest_work":
                job = self._start("nearest_work", {})
                try:
                    result = NearestWorkFinder(self.db, self.search_client).run(self.paper_id)
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "ideate":
                job = self._start("ideate", {})
                try:
                    result = Ideator(self.db, self.idea_client,
                                     branch_budget_microusd=max(1, self.budget_microusd // 2)).run(self.paper_id, job)
                except BudgetExceeded as error:
                    self._fail(job, error)
                    return self.summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "idea_work":
                job = self._start("idea_work", {})
                try:
                    result = NearestWorkFinder(self.db, self.search_client).run_ideas(self.paper_id)
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "edge_critic":
                job = self._start("edge_critic", {})
                try:
                    result = Critic(self.db, self.critic_client).run_edges(self.paper_id, job)
                except BudgetExceeded as error:
                    self._fail(job, error)
                    return self.summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "critic":
                job = self._start("critic", {})
                try:
                    result = Critic(self.db, self.critic_client).run(self.paper_id, job)
                except BudgetExceeded as error:
                    self._fail(job, error)
                    return self.summary("budget_exceeded", str(error))
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "compare":
                job = self._start("compare", {})
                try:
                    result = Comparator(self.db).run(self.paper_id)
                except FrameworkError as error:
                    self._fail(job, error)
                    return self.summary(error.code, str(error))
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "promote":
                job = self._start("promote", {})
                try:
                    result = promote_prune(self.db, self.paper_id)
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "brief":
                job = self._start("brief", {})
                try:
                    result = write_decision_brief(self.db, self.workspace, self.paper_id)
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            return self.summary("error", "unknown P1b action")
        return self.summary("step_limit", "P1b max_steps exceeded")

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p1b'")
        return int(row["total"] or 0) if row else 0

    def summary(self, status: str, error: str | None = None) -> dict:
        counts = {
            "gaps": self.db.fetchone("SELECT COUNT(*) n FROM p1b_gaps WHERE paper_id=?", (self.paper_id,))["n"],
            "nearest_work": self.db.fetchone("SELECT COUNT(*) n FROM p1b_nearest_work")["n"],
            "ideas": self.db.fetchone("SELECT COUNT(*) n FROM p1b_ideas")["n"],
            "branches": self.db.fetchone("SELECT COUNT(*) n FROM p1b_branches")["n"],
            "promoted": self.db.fetchone("SELECT COUNT(*) n FROM p1b_branches WHERE status='promoted'")["n"],
            "pruned": self.db.fetchone("SELECT COUNT(*) n FROM p1b_branches WHERE status='pruned'")["n"],
            "idea_reviews": self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='idea'")["n"],
            "edge_reviews": self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='relation' "
                                             "AND reviewer='independent-critic/v1'")["n"],
            "ideas_with_own_work": self.db.fetchone("SELECT COUNT(*) n FROM p1b_ideas WHERE nearest_work_done=1")["n"],
            "comparisons": self.db.fetchone("SELECT COUNT(*) n FROM p1b_comparisons")["n"],
            "briefs": self.db.fetchone("SELECT COUNT(*) n FROM p1b_briefs")["n"],
        }
        result = {"status": status, "paper_id": self.paper_id, "workspace": str(self.workspace),
                  "mode": self.mode, "budget_microusd": self.budget_microusd,
                  "cost_microusd": self.cost(), "counts": counts,
                  "brief": str(self.workspace / "decision_brief.md") if (self.workspace / "decision_brief.md").exists() else None}
        if error:
            result["error"] = error
        return result

    def status(self) -> dict:
        return self.summary("status")

    def rollback(self, statepoint_id: str) -> dict:
        return rollback(self.db, statepoint_id)

    def close(self):
        self.db.close()
