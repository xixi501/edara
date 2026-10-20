"""Targeted P2 re-review after a new paper affects existing artifacts.

Unlike supplement, this does not rebuild canonical mechanisms, cross edges,
gaps or ideas. It re-reviews affected ideas, re-decides the branch, and builds
a new method/brief when the affected set is non-empty.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..p1a.db import Database, now
from .agents import MethodDesigner, P2Critic, P2Decider, P2MethodCritic, write_decision_brief
from .impact import apply as apply_impact


def _job(db: Database, kind: str) -> str:
    job_id = "job-" + uuid.uuid4().hex[:16]
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at,started_at) "
               "VALUES(?,?,?,?,?,?,?,?)",
               (job_id, "p2", kind, "p2", "running", "{}", now(), now()))
    db.conn.commit()
    return job_id


def _finish(db: Database, job_id: str, result: dict):
    db.execute("UPDATE jobs SET status='done', result=?, finished_at=? WHERE job_id=?",
               (json.dumps(result, ensure_ascii=False, sort_keys=True), now(), job_id))
    db.conn.commit()


def retarget(workspace: str | Path, paper_id: str, *, threshold: float,
             critic_client, method_client) -> dict:
    workspace = Path(workspace)
    db = Database(workspace / "research.db")
    try:
        impact = apply_impact(db, paper_id, threshold)
        idea_ids = [item["id"] for item in impact["affected"]["ideas"]]
        if not idea_ids:
            return {"status": "no_affected_ideas", "impact": impact}
        paper_ids = [row["paper_id"] for row in db.fetchall("SELECT paper_id FROM p2_corpus ORDER BY rowid")]
        job = _job(db, "p2_targeted_critic")
        reviewed = P2Critic(db, critic_client).run(paper_ids, job, force_idea_ids=idea_ids)
        _finish(db, job, reviewed)
        job = _job(db, "p2_targeted_decision")
        decision = P2Decider(db).run()
        _finish(db, job, {"winner": decision["winner"]["branch"]["branch_id"]})
        job = _job(db, "p2_targeted_method")
        method = MethodDesigner(db, method_client).run(paper_ids, job)
        _finish(db, job, method)
        job = _job(db, "p2_targeted_method_review")
        method_review = P2MethodCritic(db, critic_client).run(paper_ids, job)
        _finish(db, job, method_review)
        brief = write_decision_brief(db, workspace, paper_ids)
        db.event("p2", "targeted_retarget", paper_id,
                 {"impact": impact["affected"], "reviewed": reviewed, "method": method, "brief": brief})
        return {"status": "done", "impact": impact, "reviewed": reviewed, "decision": decision,
                "method": method, "method_review": method_review, "brief": brief}
    finally:
        db.close()
