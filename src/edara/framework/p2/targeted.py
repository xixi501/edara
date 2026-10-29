"""Record exact-version impact feedback; scientific follow-up belongs to Policy."""
from __future__ import annotations

import json
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job

from ..p1a.db import Database, now
from .impact import detect, overlap
from .db import ensure_schema
from ..research.service import ResearchService
from ..research.store import digest
from ..execution.context import require_job
from ..domain.contracts import FrameworkError


def retarget(workspace: str | Path, paper_id: str, *, threshold: float,
             critic_client=None, method_client=None, reviewers=None, arbiter=None, mode=None,
             execution_context=None, requirements=()) -> dict:
    scope_db = Database(Path(workspace) / "research.db")
    try:
        origin = execution_context or {}
        scope_db.research_execution_context = origin
        return execute_stage(scope_db, kind="retarget", budget_microusd=0,
            config={"target": paper_id, "threshold": threshold, "mode": mode},
            source=origin.get("source", "system"), actor=origin.get("actor", "retarget"),
            execution_id=origin.get("execution_id"),
            run=lambda: _retarget(scope_db, paper_id, threshold))
    finally:
        scope_db.close()


def _retarget(db, paper_id, threshold):
    ensure_schema(db)
    if not 0 <= threshold <= 1:
        raise FrameworkError("invalid_threshold", "Impact overlap threshold must be between zero and one")
    if not db.fetchone("SELECT 1 FROM papers WHERE paper_id=?", (paper_id,)):
        raise FrameworkError("paper_missing", "Impact feedback requires an existing admitted paper")
    impact = detect(db, paper_id, threshold)
    research = ResearchService(db.conn)
    evidence = [research._evidence(item["evidence_id"]) for item in db.fetchall(
        "SELECT evidence_id FROM evidence WHERE paper_id=? AND status='admitted' ORDER BY evidence_id", (paper_id,))]
    source = " ".join(item["claim"] + " " + json.dumps(item["payload"], ensure_ascii=False) for item in evidence)
    for item in impact["affected"]["gaps"]:
        item["content_hash"] = research._material("gap", item["id"])["content_hash"]
    snapshot = research.snapshot()
    if snapshot["topic_contract"]:
        impact["affected"]["ideas"] = []
        impact["affected"]["methods"] = []
        for version in snapshot["artifacts"]:
            if version["kind"] not in {"idea", "method"}:
                continue
            score = overlap(source, json.dumps(version["payload"], ensure_ascii=False, sort_keys=True))
            if score >= threshold:
                impact["affected"]["ideas" if version["kind"] == "idea" else "methods"].append(
                    {"id": version["artifact_id"], "version_id": version["version_id"],
                     "content_hash": version["content_hash"], "score": score})
    else:
        for key in ("ideas", "methods"):
            for item in impact["affected"][key]:
                item["binding"] = "legacy_unbound"
    impact["scientific_snapshot_token"] = snapshot["snapshot_token"]
    impact["evidence_refs"] = [{"evidence_id": item["evidence_id"], "content_hash": item["content_hash"]} for item in evidence]
    impact["rule"] = "lexical_overlap/v1"
    impact["marking"] = "feedback_only"
    impact_id = "p2impact-" + digest(impact)[:24]
    job = start_job(db, kind="p2_impact_feedback", phase="p2", paper_id=paper_id,
                    payload={"impact_id": impact_id, "impact": impact}, reuse_terminal=True)
    require_job(db.conn, job, publish=True)
    result = {"status": "done", "job_id": job, "impact": {"impact_id": impact_id, **impact, "applied": True},
              "scientific_follow_up": "policy_decision_required", "scientific_acceptance": False}
    with db.transaction() as conn:
        previous = conn.execute("SELECT 1 FROM p2_impact_events WHERE impact_id=?", (impact_id,)).fetchone()
        if not previous:
            conn.execute("INSERT INTO p2_impact_events(impact_id,paper_id,threshold,affected,applied,created_at) VALUES(?,?,?,?,?,?)",
                         (impact_id, paper_id, threshold, json.dumps(impact["affected"], ensure_ascii=False), 1, now()))
            conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                         (paper_id, "impact_feedback_recorded", impact_id, json.dumps(result, ensure_ascii=False), now()))
    finish_job(db, job, result=result)
    return result
