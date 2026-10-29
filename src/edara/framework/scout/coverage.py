"""GLM-backed search coverage assessment with a conservative fallback."""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

from ..p1a.db import Database, now
from ..scout.db import ensure_schema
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
            conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='p2_corpus'").fetchone():
                    from ..policy import research_rounds
                    corpus = [dict(row) for row in conn.execute("SELECT paper_id,title FROM p2_corpus ORDER BY rowid")]
                    papers = [{"title": item["title"]} for item in corpus if research_rounds.allows_paper(conn,item["paper_id"])][:50]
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
        ensure_schema(db)
        assessment_id = "cov-" + uuid.uuid4().hex[:16]
        db.execute("INSERT INTO coverage_assessments(assessment_id,topic,content_json,model,created_at) "
                   "VALUES(?,?,?,?,?)",
                   (assessment_id, topic, result.model_dump_json(), model, now()))
        db.conn.commit()
        return assessment_id

    @staticmethod
    def latest(db: Database) -> CoverageAssessment | None:
        if not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coverage_assessments'"):
            return None
        row = db.fetchone("SELECT content_json FROM coverage_assessments ORDER BY rowid DESC LIMIT 1")
        return CoverageAssessment.model_validate_json(row["content_json"]) if row else None
