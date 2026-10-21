"""Model-assisted topic decomposition with a deterministic fallback."""
from __future__ import annotations

import json
import uuid

from ..p1a.db import Database, now
from ..scout.query import plan_queries
from .db import ensure_schema
from .models import QueryDirection, TopicBrief


SYSTEM = """You are the E-DARA topic planner. Decompose the user's research topic into a bounded search brief.
Return one JSON object only:
{"topic":"...","scope":"...","research_questions":["..."],
 "query_directions":[{"name":"...","queries":["..."]}],
 "inclusion":["..."],"exclusion":["..."],"min_papers":3,"max_papers":12}
Rules:
- min_papers must be 3 unless the user explicitly set another floor.
- max_papers must be 12.
- 3-6 directions; each 1-3 short search queries.
- Queries are search strings, not paper titles.
- Never invent a citation or a paper.
"""


class TopicPlanner:
    def __init__(self, client=None, *, min_papers: int = 3, max_papers: int = 12):
        self.client = client
        self.min_papers = int(min_papers)
        self.max_papers = int(max_papers)

    def _fallback(self, topic: str) -> TopicBrief:
        queries = plan_queries(topic, max_queries=4) or [topic]
        return TopicBrief(topic=topic, scope="", research_questions=(),
                          query_directions=(QueryDirection(name="general", queries=tuple(queries)),),
                          min_papers=self.min_papers, max_papers=self.max_papers)

    def plan(self, topic: str, *, job_id: str | None = None) -> TopicBrief:
        if self.client is None:
            return self._fallback(topic)
        try:
            raw = self.client.complete_json(SYSTEM, json.dumps({"topic": topic, "min_papers": self.min_papers,
                                                                 "max_papers": self.max_papers}),
                                            job_id=job_id or "topic-plan", kind="topic_plan")
            brief = TopicBrief.model_validate(raw)
            return brief.model_copy(update={
                "min_papers": max(self.min_papers, brief.min_papers),
                "max_papers": max(self.min_papers, min(self.max_papers, brief.max_papers)),
                "query_directions": brief.query_directions[:6],
            })
        except Exception:
            return self._fallback(topic)

    @staticmethod
    def save(db: Database, brief: TopicBrief, *, model: str = "topic-planner") -> str:
        ensure_schema(db)
        brief_id = "tbrief-" + uuid.uuid4().hex[:16]
        db.execute("INSERT INTO topic_briefs(topic_brief_id,topic,content_json,model,created_at) VALUES(?,?,?,?,?)",
                   (brief_id, brief.topic, brief.model_dump_json(), model, now()))
        db.conn.commit()
        return brief_id

    @staticmethod
    def latest(db: Database) -> TopicBrief | None:
        if not db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_briefs'"):
            return None
        row = db.fetchone("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1")
        return TopicBrief.model_validate_json(row["content_json"]) if row else None
