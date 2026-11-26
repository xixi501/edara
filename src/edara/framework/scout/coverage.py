"""GLM-backed search coverage assessment with a conservative fallback."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from pathlib import Path

from ..p1a.db import Database, has_table, now
from ..storage.readonly import open_readonly_sqlite
from ..topic.models import CoverageAssessment, TopicBrief
from ..policy.entrypoints import model_json, raise_if_control


SYSTEM = """You are the E-DARA search coverage judge. You judge whether the collected corpus is sufficient to start P2, not whether the science is true.
Return one JSON object only:
{"sufficient":false,"confidence":0.0,"papers":0,"covered":[],"missing":[],
 "recommended_queries":[],"recommended_admits":[],"reason":"..."}
Rules:
- If papers < brief.min_papers, sufficient MUST be false.
- If papers >= brief.max_papers, recommend no more search; judge only whether the material is coherent.
- Be strict about missing dimensions and do not approve an empty/one-paper corpus.
- Do not invent paper IDs; recommended_admits must come from candidates.
"""


class CoverageJudge:
    def __init__(self, client=None, *, min_papers: int = 3, max_papers: int = 12):
        self.client = client
        self.min_papers = int(min_papers)
        self.max_papers = int(max_papers)

    def _snapshot(self, workspace: Path, candidates: list[dict]) -> dict:
        path = workspace / "research.db"
        papers = []
        evidence = 0
        if path.exists():
            conn = open_readonly_sqlite(path)
            try:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='p2_corpus'").fetchone():
                    from ..policy import research_rounds
                    corpus = [dict(row) for row in conn.execute("SELECT paper_id,title FROM p2_corpus ORDER BY rowid")]
                    papers = [{"title": item["title"]} for item in corpus if research_rounds.allows_paper(conn,item["paper_id"])][:50]
                elif conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='papers'").fetchone():
                    from ..policy import research_rounds
                    corpus = [dict(row) for row in conn.execute("SELECT paper_id,title FROM papers ORDER BY rowid")]
                    papers = [{"title": item["title"]} for item in corpus if research_rounds.allows_paper(conn, item["paper_id"])][:50]
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evidence'").fetchone():
                    from ..policy import research_rounds
                    evidence = sum(research_rounds.allows_paper(conn,item[0]) for item in conn.execute("SELECT paper_id FROM evidence WHERE status='admitted'"))
                from ..policy.research_rounds import filter_collection
                candidates = filter_collection(conn, "literature_hits", candidates)
            finally:
                conn.close()
        return {"papers": papers, "evidence": int(evidence), "candidates": candidates[:12]}

    def assess(self, workspace: str | Path, brief: TopicBrief, candidates: list[dict],
               *, job_id: str | None = None) -> CoverageAssessment:
        workspace = Path(workspace)
        snap = self._snapshot(workspace, candidates)
        papers = len(snap["papers"])
        fallback = CoverageAssessment(
            sufficient=False, confidence=0.2, papers=papers, covered=(),
            missing=tuple(item.name for item in brief.query_directions),
            recommended_queries=(), recommended_admits=(),
            reason="coverage judge unavailable; conservative fallback")
        if self.client is None:
            return fallback
        raw = model_json(self.client, SYSTEM, json.dumps({
            "brief": brief.model_dump(mode="json"), "snapshot": snap,
            "min_papers": max(self.min_papers, brief.min_papers),
            "max_papers": min(self.max_papers, brief.max_papers)}, ensure_ascii=False, sort_keys=True),
            job_id=job_id, kind="coverage", phase="coverage")
        result = CoverageAssessment.model_validate(raw)
        if papers < max(self.min_papers, brief.min_papers):
            result = result.model_copy(update={"sufficient": False, "papers": papers})
        return result.model_copy(update={"papers": papers})

    @staticmethod
    def save(db: Database, topic: str, result: CoverageAssessment, *, model: str = "coverage-judge") -> str:
        assessment_id = "cov-" + uuid.uuid4().hex[:16]
        stamp = now()
        content_dict = result.model_dump(mode="json")
        payload = {
            "assessment_id": assessment_id,
            "topic": topic,
            "content": content_dict,
            "model": model,
            "created_at": stamp,
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if has_table(db.conn, "research_commands"):
            req_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            db.execute(
                "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"coverage-assessment:{assessment_id}", req_hash, "coverage_assessment", assessment_id, payload_json, stamp),
            )
        if has_table(db.conn, "events"):
            db.execute(
                "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                ("scout", "coverage_assessment", assessment_id, payload_json, stamp),
            )
        db.conn.commit()
        return assessment_id

    @staticmethod
    def latest(db: Database) -> CoverageAssessment | None:
        if has_table(db.conn, "research_commands"):
            cmd = db.fetchone(
                "SELECT result_json FROM research_commands WHERE kind='coverage_assessment' ORDER BY rowid DESC LIMIT 1"
            )
            if cmd:
                parsed = json.loads(cmd["result_json"])
                return CoverageAssessment.model_validate(parsed.get("content", parsed))
        if has_table(db.conn, "events"):
            ev = db.fetchone(
                "SELECT payload FROM events WHERE kind='coverage_assessment' ORDER BY rowid DESC LIMIT 1"
            )
            if ev:
                parsed = json.loads(ev["payload"])
                return CoverageAssessment.model_validate(parsed.get("content", parsed))
        if has_table(db.conn, "coverage_assessments"):
            row = db.fetchone("SELECT content_json FROM coverage_assessments ORDER BY rowid DESC LIMIT 1")
            return CoverageAssessment.model_validate_json(row["content_json"]) if row else None
        return None
