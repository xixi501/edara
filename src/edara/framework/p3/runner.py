"""P3 runner: Editor -> Final Reviewer -> readable Proposal."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.client import BudgetExceeded
from ..p1a.db import Database, now
from .agents import Editor, FinalReviewer, write_proposal
from ..topic.contract import ensure_from_brief
from .db import ensure_schema


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class P3Runner:
    def __init__(self, workspace: str | Path, *, mode: str = "live", budget_microusd: int = 1_000_000,
                 editor_client=None, reviewer_client=None, alignment_panel=None,
                 experiment_panel=None, claim_panel=None):
        self.workspace = Path(workspace)
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.editor_client = editor_client
        self.reviewer_client = reviewer_client
        self.alignment_panel = alignment_panel
        self.experiment_panel = experiment_panel
        self.claim_panel = claim_panel
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        ensure_from_brief(self.db)
        promoted = self.db.fetchone("SELECT * FROM p2_branches WHERE status='promoted' AND artifact_kind='idea'")
        method = self.db.fetchone("SELECT * FROM p2_methods ORDER BY rowid DESC LIMIT 1")
        if promoted is None or method is None:
            self.db.close()
            raise FrameworkError("p2_artifact_missing", "P3 needs a promoted P2 idea and Method/Plan")
        self.promoted = dict(promoted)
        self.method = dict(method)
        self.db.meta_set("p3_mode", self.mode)
        self.db.meta_set("p3_schema", "edara.p3/v1")
        if self.db.meta_get("p3_budget_microusd") is None:
            self.db.meta_set("p3_budget_microusd", str(self.budget_microusd))
        else:
            self.budget_microusd = int(self.db.meta_get("p3_budget_microusd"))
        self.db.meta_set("p3_run_id", self.db.meta_get("p3_run_id") or uuid.uuid4().hex)
        self._reconcile()

    def _reconcile(self):
        stale = self.db.fetchall(
            "SELECT c.call_id,c.held_microusd FROM calls c JOIN jobs j ON j.job_id=c.job_id "
            "WHERE j.phase='p3' AND c.phase IN ('prepared','dispatching','received_raw')")
        for row in stale:
            self.db.execute("UPDATE calls SET phase='unknown', held_microusd=?, error=?, updated_at=? WHERE call_id=?",
                            (row["held_microusd"] or 0, "p3_process_restart_before_settlement", now(), row["call_id"]))
        running = self.db.fetchall("SELECT job_id FROM jobs WHERE phase='p3' AND status='running'")
        for row in running:
            self.db.execute("UPDATE jobs SET status='blocked', error=?, finished_at=? WHERE job_id=?",
                            ("p3_process_restart", now(), row["job_id"]))
        if stale or running:
            self.db.conn.commit()
            self.db.event("p3", "reconcile", None, {"calls": len(stale), "jobs": len(running)})

    def _start(self, kind: str, payload: dict) -> str:
        job_id = "job-" + uuid.uuid4().hex[:16]
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (job_id, "p3", kind, "p3", "running", payload_json, _sha(payload_json), 1, now(), now()))
        self.db.conn.commit()
        return job_id

    def _finish(self, job_id: str, result: dict):
        self.db.execute("UPDATE jobs SET status='done', result=?, finished_at=? WHERE job_id=?",
                        (json.dumps(result, ensure_ascii=False, sort_keys=True), now(), job_id))
        self.db.conn.commit()

    def _fail(self, job_id: str, error: Exception):
        self.db.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE job_id=?",
                        (str(error), now(), job_id))
        self.db.conn.commit()

    def run(self, *, rerun_review: bool = False, force_new: bool = False) -> dict:
        if self.editor_client is None or self.reviewer_client is None:
            return self.summary("error", "P3 clients are not configured")
        proposal = self.db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        old_payload = None
        if force_new and proposal is not None:
            claims = [dict(row) for row in self.db.fetchall("SELECT * FROM p3_claims WHERE proposal_id=?",
                                                             (proposal["proposal_id"],))]
            old_payload = {"proposal": dict(proposal), "claims": claims}
            archive_id = "p3archive-" + _sha(json.dumps(old_payload, sort_keys=True, ensure_ascii=False))[:24]
            self.db.execute("INSERT OR IGNORE INTO p3_proposal_archive(archive_id,proposal_id,payload,created_at) "
                            "VALUES(?,?,?,?)",
                            (archive_id, proposal["proposal_id"],
                             json.dumps(old_payload, ensure_ascii=False, sort_keys=True), now()))
            self.db.conn.commit()
        if proposal is None or force_new:
            job = self._start("p3_editor", {"force_new": force_new})
            try:
                result = Editor(self.db, self.editor_client).run(job)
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
            proposal = self.db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
            if force_new and old_payload and proposal["proposal_id"] == old_payload["proposal"]["proposal_id"]:
                old = old_payload["proposal"]
                self.db.execute("UPDATE p3_proposals SET status=?,title=?,content_md=?,content_json=?,"
                                "content_sha256=?,updated_at=? WHERE proposal_id=?",
                                (old["status"], old["title"], old["content_md"], old["content_json"],
                                 old["content_sha256"], now(), old["proposal_id"]))
                self.db.execute("DELETE FROM p3_claims WHERE proposal_id=?", (old["proposal_id"],))
                for claim in old_payload["claims"]:
                    self.db.execute("INSERT OR REPLACE INTO p3_claims(claim_id,proposal_id,section,text,evidence_ids,created_at) "
                                    "VALUES(?,?,?,?,?,?)",
                                    (claim["claim_id"], claim["proposal_id"], claim["section"], claim["text"],
                                     claim["evidence_ids"], claim["created_at"]))
                self.db.conn.commit()
                raise FrameworkError("proposal_id_collision",
                                     "Versioned P3 generation produced the same proposal_id; old proposal restored")
        contract = ensure_from_brief(self.db)
        if self.alignment_panel is not None:
            if contract is not None:
                gate = self.alignment_panel.evaluate(
                    contract, json.loads(proposal["content_json"]), kind="p3_proposal",
                    target_id=proposal["proposal_id"], artifact_sha256=proposal["content_sha256"],
                    job_id=f"p3-alignment-{proposal['proposal_id']}")
                verdict = gate["decision"]["verdict"]
                self.db.event("p3", "topic_alignment_reviewed", proposal["proposal_id"], gate)
                if verdict != "aligned":
                    self.db.execute("UPDATE p3_proposals SET status='incomplete', updated_at=? WHERE proposal_id=?",
                                    (now(), proposal["proposal_id"]))
                    self.db.conn.commit()
                    return {**self.summary("topic_misaligned"), "alignment": gate}
        for panel, status in ((self.experiment_panel, "experiment_not_ready"),
                              (self.claim_panel, "claim_unsupported")):
            if panel is None or contract is None:
                continue
            gate = panel.evaluate(contract, json.loads(proposal["content_json"]), kind=panel.kind,
                                  target_id=proposal["proposal_id"],
                                  artifact_sha256=proposal["content_sha256"] or "",
                                  job_id=f"p3-{panel.kind}-{proposal['proposal_id']}")
            self.db.event("p3", f"{panel.kind}_reviewed", proposal["proposal_id"], gate)
            if gate["decision"]["verdict"] != "aligned":
                self.db.execute("UPDATE p3_proposals SET status='incomplete', updated_at=? WHERE proposal_id=?",
                                (now(), proposal["proposal_id"]))
                self.db.conn.commit()
                return {**self.summary(status), panel.kind: gate}
        review = self.db.fetchone("SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? "
                                  "ORDER BY rowid DESC LIMIT 1", (proposal["proposal_id"],))
        if review is None or rerun_review:
            job = self._start("p3_final_review", {})
            try:
                result = FinalReviewer(self.db, self.reviewer_client).run(job)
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
            review = self.db.fetchone("SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? "
                                      "ORDER BY rowid DESC LIMIT 1", (proposal["proposal_id"],))
        revisions = self.db.fetchone("SELECT COUNT(*) n FROM p3_revisions")["n"]
        if review and review["verdict"] in {"incomplete", "rejected"} and revisions == 0:
            findings = json.loads(review["findings"])
            job = self._start("p3_revision", {"findings": findings})
            try:
                result = Editor(self.db, self.editor_client).run(job, findings)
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
            revision_id = "p3rev-" + _sha(f"{proposal['proposal_id']}:1:{now()}")[:20]
            self.db.execute("INSERT INTO p3_revisions(revision_id,proposal_id,round,reason,created_at) "
                            "VALUES(?,?,?,?,?)",
                            (revision_id, proposal["proposal_id"], 1, review["verdict"], now()))
            self.db.conn.commit()
            job = self._start("p3_final_review", {"revision": revision_id})
            try:
                result = FinalReviewer(self.db, self.reviewer_client).run(job)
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
        job = self._start("p3_write", {})
        try:
            result = write_proposal(self.db, self.workspace)
        except Exception as error:
            self._fail(job, error)
            return self.summary("error", str(error))
        self._finish(job, result)
        return self.summary("done")

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p3'")
        return int(row["total"] or 0) if row else 0

    def summary(self, status: str, error: str | None = None) -> dict:
        proposal = self.db.fetchone("SELECT proposal_id,status,title FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        review = None
        if proposal:
            review = self.db.fetchone("SELECT verdict,scores FROM reviews WHERE target_kind='p3_proposal' "
                                      "AND target_id=? ORDER BY rowid DESC LIMIT 1", (proposal["proposal_id"],))
        result = {
            "status": status,
            "proposal_id": proposal["proposal_id"] if proposal else None,
            "proposal_status": proposal["status"] if proposal else None,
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
