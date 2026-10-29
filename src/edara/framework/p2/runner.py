"""P2 runner: five local papers -> cross-paper graph -> method slice."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs, review_configs, input_file

from ..domain.contracts import FrameworkError
from ..p1a.agents import Atomizer, Linker, RuleReviewer
from ..p1a.client import BudgetExceeded
from ..p1a.db import Database, now
from ..p1a.ingest import ingest_paper
from .agents import (Canonicalizer, CrossLinker, MethodDesigner, P2Critic,
                     P2Decider, P2GapFinder, P2Ideator, P2MethodCritic, rollback, write_decision_brief)
from ..topic.contract import ensure_from_brief
from .db import ensure_schema
from .state import prepare as prepare_research
from ..research.service import ResearchService
from .policy import P2Policy, load_state


@dataclass(frozen=True)
class PaperSpec:
    reference_id: str
    title: str
    path: Path


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class P2Runner:
    def __init__(self, workspace: str | Path, papers: list[PaperSpec], *, mode: str = "fake",
                 budget_microusd: int = 5_000_000, atomize_client=None, canonical_client=None,
                 cross_client=None, gap_client=None, idea_client=None, critic_client=None,
                 method_client=None, parser_config: dict | None = None,
                 parser_workspace: str | Path | None = None, max_sections: int = 3,
                 max_steps: int = 120, reviewers=None, arbiter=None,
                 execution_context=None, requirements=()):
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.papers = list(papers)
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.atomize_client = atomize_client
        self.canonical_client = canonical_client
        self.cross_client = cross_client
        self.gap_client = gap_client
        self.idea_client = idea_client
        self.critic_client = critic_client
        self.method_client = method_client
        self.parser_config = parser_config
        self.parser_workspace = Path(parser_workspace) if parser_workspace else self.workspace
        self.max_sections = max_sections
        self.max_steps = max_steps
        self.reviewers, self.arbiter = reviewers, arbiter
        self.db = Database(self.workspace / "research.db")
        self.db.research_execution_context = execution_context or {"source": "system"}
        self.db.research_requirements = list(requirements)
        ensure_schema(self.db)
        ensure_from_brief(self.db)
        self.db.meta_set("p2_mode", self.mode)
        self.db.meta_set("p2_schema", "edara.p2/v1")
        if self.db.meta_get("p2_budget_microusd") is None:
            self.db.meta_set("p2_budget_microusd", str(self.budget_microusd))
        self.db.meta_set("p2_run_id", self.db.meta_get("p2_run_id") or uuid.uuid4().hex)
        self.policy = P2Policy()

    def _recovery(self, kind: str, reference: str, status: str, error: str, held: int = 0, *,
                  call_id: str | None = None):
        recovery_id = "rec-" + _sha(f"{kind}:{reference}:{now()}")[:20]
        self.db.execute("INSERT OR IGNORE INTO p2_recovery(recovery_id,job_id,call_id,kind,status,error,"
                        "held_microusd,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (recovery_id, reference if kind != "stale_call" else None, call_id,
                         kind, status, error, int(held), now()))
        self.db.conn.commit()

    @property
    def paper_ids(self) -> list[str]:
        return [row["paper_id"] for row in self.db.fetchall("SELECT paper_id FROM p2_corpus ORDER BY rowid")]

    def _start(self, kind: str, payload: dict) -> str:
        return start_job(self.db, kind=kind, phase="p2", payload=payload, paper_id="p2")

    def _finish(self, job_id: str, result: dict):
        status = "done"
        finish_job(self.db, job_id, status=status, result=result)

    def _fail(self, job_id: str, error: Exception):
        raise_if_control(error)
        finish_job(self.db, job_id, status="failed", error=error)
        self._recovery("job_failed", job_id, "failed", str(error))

    def _record(self, state, decision):
        decision_id = "dec-" + uuid.uuid4().hex[:16]
        self.db.execute("INSERT INTO decisions(decision_id,paper_id,state_sha256,action,target,reason,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (decision_id, "p2", state.digest(), decision.action, decision.target, decision.reason, now()))
        self.db.conn.commit()
        self.db.event("p2", "policy_decision", decision_id, {"action": decision.action})

    def _ingest(self, job_id: str) -> dict:
        added = 0
        for spec in self.papers:
            if self.db.fetchone("SELECT 1 FROM p2_corpus WHERE reference_id=?", (spec.reference_id,)):
                continue
            ingested = ingest_paper(self.db, self.workspace, spec.path, title=spec.title,
                                    parser_config=self.parser_config, parser_workspace=self.parser_workspace,
                                    max_sections=self.max_sections, mode=self.mode)
            with self.db.transaction() as conn:
                conn.execute("INSERT OR REPLACE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,"
                             "status,created_at) VALUES(?,?,?,?,?,?,?)",
                             (spec.reference_id, ingested.info.paper_id, spec.title, ingested.info.raw_sha256,
                              str(spec.path), "ingested", now()))
            added += 1
        return {"papers": len(self.paper_ids), "added": added}

    def _next_section(self):
        return self.db.fetchone(
            "SELECT s.* FROM sections s JOIN p2_corpus c ON c.paper_id=s.paper_id "
            "WHERE s.selected=1 AND s.atomized=0 ORDER BY c.rowid, s.ordinal LIMIT 1")

    def _next_link_paper(self):
        for paper_id in self.paper_ids:
            if self.db.meta_get("p2_link_done:" + paper_id) != "1":
                return paper_id
        return None

    def _next_review_paper(self):
        for paper_id in self.paper_ids:
            if self.db.meta_get("p2_review_done:" + paper_id) != "1":
                return paper_id
        return None

    def execution_config(self) -> dict:
        return {"mode": self.mode, "reviews": review_configs(self.reviewers, self.arbiter),
                "profiles": client_configs(atomize=self.atomize_client, canonical=self.canonical_client,
                                           cross=self.cross_client, gap=self.gap_client,
                                           idea=self.idea_client, method=self.method_client),
                "papers": [{"reference_id": spec.reference_id, "title": spec.title, **input_file(spec.path)}
                           for spec in self.papers],
                "parser_config": self.parser_config, "parser_workspace": str(self.parser_workspace.resolve()),
                "max_sections": self.max_sections, "max_steps": self.max_steps,
                "requirements": getattr(self.db, "research_requirements", [])}

    def run(self) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p2", budget_microusd=self.budget_microusd,
                             config=self.execution_config(),
                             source=origin.get("source", "system"), actor=origin.get("actor", "p2"),
                             execution_id=origin.get("execution_id"),
                             run=lambda: self._run())

    def _run(self) -> dict:
        try:
            prepare_research(self.db, self.mode)
            from .state import stage_review_clients
            self.reviewers, self.arbiter = stage_review_clients(self.db, "idea", self.reviewers, self.arbiter, self.mode)
        except FrameworkError as error:
            return self.summary(error.code, str(error))
        required = (self.atomize_client, self.canonical_client, self.cross_client, self.gap_client,
                    self.idea_client, self.method_client)
        if not all(required):
            return self.summary("error", "P2 model clients are not configured")
        for _ in range(self.max_steps):
            state = load_state(self.db, len(self.papers))
            decision = self.policy.choose(state)
            self._record(state, decision)
            if decision.action == "stop":
                return self.summary("done" if state.briefs and state.methods and state.promoted else "incomplete")
            if decision.action == "ingest":
                job = self._start("ingest", {})
                try:
                    result = self._ingest(job)
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                continue
            if decision.action == "atomize":
                section = self._next_section()
                if section is None:
                    self._finish(self._start("atomize", {}), {"sections": 0})
                    continue
                job = self._start("atomize", {"section": section["section_id"]})
                try:
                    result = Atomizer(self.db, self.atomize_client).run(section["paper_id"], section, job)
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
            if decision.action == "link":
                paper_id = self._next_link_paper()
                job = self._start("link", {"paper": paper_id})
                try:
                    if paper_id and self.db.fetchone("SELECT 1 FROM evidence WHERE paper_id=? AND status='admitted'",
                                                     (paper_id,)):
                        result = Linker(self.db, self.atomize_client).run(paper_id, job)
                    else:
                        result = {"links": 0, "reason": "no admitted evidence"}
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                if paper_id:
                    self.db.meta_set("p2_link_done:" + paper_id, "1")
                continue
            if decision.action == "review":
                paper_id = self._next_review_paper()
                job = self._start("review", {"paper": paper_id})
                try:
                    result = RuleReviewer(self.db).run(paper_id) if paper_id and self.db.fetchone(
                        "SELECT 1 FROM evidence WHERE paper_id=?", (paper_id,)) else {"reviews": 0}
                except Exception as error:
                    self._fail(job, error)
                    return self.summary("error", str(error))
                self._finish(job, result)
                if paper_id:
                    self.db.meta_set("p2_review_done:" + paper_id, "1")
                continue
            if decision.action in {"canonicalize", "cross_edges", "find_gaps", "ideate", "critic", "decide", "method", "method_review", "brief"}:
                job = self._start(decision.action, {})
                try:
                    if decision.action == "canonicalize":
                        result = Canonicalizer(self.db, self.canonical_client).run(self.paper_ids, job)
                        if result.get("mechanisms", 0) == 0:
                            raise FrameworkError("canonicalization_empty", "No canonical mechanism survived validation")
                    elif decision.action == "cross_edges":
                        result = CrossLinker(self.db, self.cross_client).run(self.paper_ids, job)
                        if result.get("edges", 0) == 0:
                            raise FrameworkError("cross_edges_empty", "No cross-paper edge survived validation")
                    elif decision.action == "find_gaps":
                        result = P2GapFinder(self.db, self.gap_client).run(self.paper_ids, job)
                        self.db.meta_set("p2_gaps_attempted", "1")
                    elif decision.action == "ideate":
                        result = P2Ideator(self.db, self.idea_client,
                                           branch_budget_microusd=max(1, self.budget_microusd // 3)).run(self.paper_ids, job)
                    elif decision.action == "critic":
                        result = P2Critic(self.db, self.critic_client, reviewers=self.reviewers,
                                          arbiter=self.arbiter, mode=self.mode).run(self.paper_ids, job)
                    elif decision.action == "decide":
                        result = P2Decider(self.db).run(job)
                    elif decision.action == "method":
                        result = MethodDesigner(self.db, self.method_client,
                                                branch_budget_microusd=max(1, self.budget_microusd // 3)).run(self.paper_ids, job)
                    elif decision.action == "method_review":
                        result = P2MethodCritic(self.db, self.critic_client, reviewers=self.reviewers,
                                                arbiter=self.arbiter, mode=self.mode).run(self.paper_ids, job)
                        if not result["eligible"]:
                            self._finish(job, result)
                            return self.summary("method_ineligible", "Method stage review has unresolved criteria")
                    else:
                        result = write_decision_brief(self.db, self.workspace, self.paper_ids)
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
            return self.summary("error", "unknown P2 action")
        return self.summary("step_limit", "P2 max_steps exceeded")

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p2'")
        return int(row["total"] or 0) if row else 0

    def summary(self, status: str, error: str | None = None) -> dict:
        svc = ResearchService(self.db.conn)
        selection = svc.current_selection()
        qualification = svc.eligibility(selection["version_id"]) if selection else None
        counts = {
            "papers": self.db.fetchone("SELECT COUNT(*) n FROM p2_corpus")["n"],
            "evidence": self.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE status='admitted'")["n"],
            "mechanisms": self.db.fetchone("SELECT COUNT(*) n FROM p2_mechanisms")["n"],
            "conditions": self.db.fetchone("SELECT COUNT(*) n FROM p2_conditions")["n"],
            "cross_edges": self.db.fetchone("SELECT COUNT(*) n FROM p2_cross_edges WHERE status='admitted'")["n"],
            "gaps": self.db.fetchone("SELECT COUNT(*) n FROM p2_gaps")["n"],
            "ideas": self.db.fetchone("SELECT COUNT(*) n FROM p2_ideas")["n"],
            "idea_reviews": self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='p2_idea'")["n"],
            "branches": self.db.fetchone("SELECT COUNT(*) n FROM p2_branches")["n"],
            "promoted": int(bool(qualification and qualification["qualification"] == "eligible")),
            "merged": self.db.fetchone("SELECT COUNT(*) n FROM p2_branches WHERE status='merged'")["n"],
            "pruned": self.db.fetchone("SELECT COUNT(*) n FROM p2_branches WHERE status='pruned'")["n"],
            "methods": self.db.fetchone("SELECT COUNT(*) n FROM p2_methods")["n"],
            "method_reviews": self.db.fetchone("SELECT COUNT(*) n FROM reviews WHERE target_kind='p2_method'")["n"],
            "review_batches": self.db.fetchone("SELECT COUNT(*) n FROM p2_review_batches")["n"],
            "briefs": self.db.fetchone("SELECT COUNT(*) n FROM p2_briefs")["n"],
            "recovery": self.db.fetchone("SELECT COUNT(*) n FROM p2_recovery")["n"],
        }
        result = {"status": status, "paper_ids": self.paper_ids, "workspace": str(self.workspace),
                  "mode": self.mode, "budget_microusd": self.budget_microusd,
                  "cost_microusd": self.cost(), "counts": counts,
                  "current_selection": selection, "selection_qualification": qualification,
                  "brief": str(self.workspace / "p2_decision_brief.md") if (self.workspace / "p2_decision_brief.md").exists() else None}
        if error:
            result["error"] = error
        return result

    def status(self) -> dict:
        return self.summary("status")

    def rollback(self, statepoint_id: str) -> dict:
        return rollback(self.db, statepoint_id)

    def close(self):
        self.db.close()
