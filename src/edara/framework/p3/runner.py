"""P3 runner: Editor -> Final Reviewer -> readable Proposal."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs, review_configs

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now
from .agents import Editor, FinalReviewer, write_proposal, bound_proposal
from ..topic.contract import ensure_from_brief
from .db import ensure_schema
from ..p2.state import (prepare as prepare_research, selected_idea, selected_method,
                        service as research_service)
from ..research.service import ResearchService


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class P3Runner:
    def __init__(self, workspace: str | Path, *, mode: str = "live", budget_microusd: int = 1_000_000,
                 editor_client=None, reviewer_client=None, reviewers=None, arbiter=None,
                 execution_context=None, requirements=()):
        self.workspace = Path(workspace)
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.editor_client = editor_client
        self.reviewer_client = reviewer_client
        self.reviewers, self.arbiter = reviewers, arbiter
        self.db = Database(self.workspace / "research.db")
        self.db.research_execution_context = execution_context or {"source": "system"}
        self.db.research_requirements = list(requirements)
        ensure_schema(self.db)
        ensure_from_brief(self.db)
        try:
            prepare_research(self.db, self.mode)
            self.idea_version = selected_idea(self.db)
            self.method_version = selected_method(self.db)
        except FrameworkError as error:
            self.db.close()
            raise FrameworkError("p2_artifact_missing", "P3 requires exact qualified Idea and Method revisions: " + str(error)) from error
        self.db.meta_set("p3_mode", self.mode)
        self.db.meta_set("p3_schema", "edara.p3/v1")
        if self.db.meta_get("p3_budget_microusd") is None:
            self.db.meta_set("p3_budget_microusd", str(self.budget_microusd))
        self.db.meta_set("p3_run_id", self.db.meta_get("p3_run_id") or uuid.uuid4().hex)

    def _start(self, kind: str, payload: dict) -> str:
        return start_job(self.db, kind=kind, phase="p3", payload=payload, paper_id="p3")

    def _finish(self, job_id: str, result: dict):
        status = "done"
        finish_job(self.db, job_id, status=status, result=result)

    def _fail(self, job_id: str, error: Exception):
        raise_if_control(error)
        finish_job(self.db, job_id, status="failed", error=error)

    def run(self, *, rerun_review: bool = False, force_new: bool = False) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p3", budget_microusd=self.budget_microusd,
                             config={"mode": self.mode, "reviews": review_configs(self.reviewers, self.arbiter), "profiles": client_configs(editor=self.editor_client),
                                     "rerun_review": rerun_review, "force_new": force_new,
                                     "idea_version_id": self.idea_version["version_id"], "method_version_id": self.method_version["version_id"],
                                     "requirements": getattr(self.db, "research_requirements", [])},
                             source=origin.get("source", "system"), actor=origin.get("actor", "p3"),
                             execution_id=origin.get("execution_id"),
                             run=lambda: self._run(rerun_review=rerun_review, force_new=force_new))

    def _run(self, *, rerun_review: bool = False, force_new: bool = False) -> dict:
        if self.editor_client is None:
            return self.summary("error", "P3 Editor is not configured")
        try:
            from ..p2.state import stage_review_clients
            self.reviewers, self.arbiter = stage_review_clients(self.db, "proposal", self.reviewers, self.arbiter, self.mode)
        except FrameworkError as error:
            return self.summary(error.code, str(error))
        proposal = self.db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        if proposal is not None:
            payload = json.loads(proposal["content_json"])
            try:
                version, qualification, review_status = bound_proposal(self.db, proposal)
            except FrameworkError as error:
                if not force_new:
                    return self.summary(error.code, str(error))
            else:
                same_method = payload.get("method_version_id") == self.method_version["version_id"]
                if same_method and qualification.get("review_bundle_id") and review_status in {"pending", "unavailable"}:
                    return self.summary("review_unavailable", "Recover the existing unsettled review attempt before continuing")
                if not same_method and not force_new:
                    return self.summary("stale_proposal", "Historical Proposal is not bound to the current Method; explicitly request a new version")
        if proposal is None or force_new:
            job = self._start("p3_editor", {"force_new": force_new, "method_version_id": self.method_version["version_id"]})
            try:
                result = Editor(self.db, self.editor_client).run(job)
                self._finish(job, result)
            except Exception as error:
                self._fail(job, error)
                return self.summary(getattr(error, "code", "error"), str(error))
            proposal = self.db.fetchone("SELECT * FROM p3_proposals WHERE proposal_id=?", (result["proposal_id"],))
        for revision_round in range(2):
            payload = json.loads(proposal["content_json"])
            version = research_service(self.db).get_version(payload["research_version_id"])
            review = self.db.fetchone("SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? "
                                      "AND target_sha256=? AND reviewer='r1-derived-summary/v1' ORDER BY rowid DESC LIMIT 1",
                                      (proposal["proposal_id"], version["content_hash"]))
            if review is None or rerun_review:
                job = self._start("p3_stage_review", {"version_id": version["version_id"]})
                try:
                    result = FinalReviewer(self.db, self.reviewer_client, reviewers=self.reviewers,
                                           arbiter=self.arbiter, mode=self.mode).run(job, proposal["proposal_id"])
                    self._finish(job, result)
                except Exception as error:
                    self._fail(job, error)
                    return self.summary(getattr(error, "code", "error"), str(error))
                review = self.db.fetchone("SELECT * FROM reviews WHERE review_id=?", (result["review_id"],))
            try:
                _, qualification, review_status = bound_proposal(self.db, proposal, require_review=True)
            except FrameworkError as error:
                return self.summary(error.code, str(error))
            if review_status not in {"needs_revision", "blocked"} or revision_round:
                break
            job = self._start("p3_revision", {"version_id": version["version_id"], "findings": json.loads(review["findings"])})
            try:
                result = Editor(self.db, self.editor_client).run(job, json.loads(review["findings"]))
                self._finish(job, result)
            except Exception as error:
                self._fail(job, error)
                return self.summary(getattr(error, "code", "error"), str(error))
            if result["proposal_id"] == proposal["proposal_id"]:
                break
            self.db.execute("INSERT INTO p3_revisions(revision_id,proposal_id,round,reason,created_at) VALUES(?,?,?,?,?)",
                            ("p3rev-" + uuid.uuid4().hex[:20], result["proposal_id"], 1, review["verdict"], now()))
            self.db.conn.commit()
            proposal = self.db.fetchone("SELECT * FROM p3_proposals WHERE proposal_id=?", (result["proposal_id"],))
            rerun_review = False
        job = self._start("p3_write", {"proposal_id": proposal["proposal_id"]})
        try:
            result = write_proposal(self.db, self.workspace, proposal_id=proposal["proposal_id"])
            self._finish(job, result)
        except Exception as error:
            self._fail(job, error)
            return self.summary(getattr(error, "code", "error"), str(error))
        return self.summary("done")

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p3'")
        return int(row["total"] or 0) if row else 0

    def summary(self, status: str, error: str | None = None) -> dict:
        proposal = self.db.fetchone("SELECT proposal_id,status,title,content_json FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        review = None
        qualification = None
        proposal_status = proposal["status"] if proposal else None
        if proposal:
            review = self.db.fetchone("SELECT verdict,scores FROM reviews WHERE target_kind='p3_proposal' "
                                      "AND target_id=? ORDER BY rowid DESC LIMIT 1", (proposal["proposal_id"],))
            version_id = json.loads(proposal["content_json"]).get("research_version_id")
            qualification = ResearchService(self.db.conn).eligibility(version_id)
            if qualification["qualification"] in {"stale", "legacy_unbound"}:
                proposal_status = qualification["qualification"]
                review = None
        result = {
            "status": status,
            "proposal_id": proposal["proposal_id"] if proposal else None,
            "proposal_status": proposal_status,
            "qualification": qualification,
            "review": review["verdict"] if review else None,
            "claims": self.db.fetchone("SELECT COUNT(*) n FROM p3_claims WHERE proposal_id=?",
                                        (proposal["proposal_id"],))["n"] if proposal else 0,
            "revisions": self.db.fetchone("SELECT COUNT(*) n FROM p3_revisions")["n"],
            "cost_microusd": self.cost(),
            "budget_microusd": self.budget_microusd,
            "workspace": str(self.workspace),
            "proposal": str(self.workspace / "proposal.md") if (self.workspace / "proposal.md").exists() else None,
        }
        if error:
            result["error"] = error
        return result

    def status(self) -> dict:
        return self.summary("status")

    def close(self):
        self.db.close()
