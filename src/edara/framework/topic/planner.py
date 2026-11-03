"""Model-assisted topic decomposition with a deterministic fallback."""
from __future__ import annotations

import json
import uuid

from ..p1a.db import Database, now
from ..scout.query import plan_queries
from .db import ensure_schema
from .models import QueryDirection, TopicBrief
from ..policy.entrypoints import model_json, raise_if_control


SYSTEM = """You are the E-DARA topic planner. Decompose the user's research topic into a bounded search brief.
Return one JSON object only:
{"topic":"...","scope":"...","research_questions":["..."],
 "scope_question_indices":[1],
 "required_question_indices_by_stage":{"idea":[1],"method":[1],"proposal":[1]},
 "query_directions":[{"name":"...","queries":["..."]}],
 "inclusion":["..."],"exclusion":["..."],"min_papers":3,"max_papers":12}
Rules:
- Use the supplied min_papers and max_papers bounds; these describe later evidence collection, not required seed files.
- Propose the smallest coherent research scope; one research question is valid.
- scope_question_indices and each stage's required_question_indices_by_stage use one-based research_questions positions.
- Choose each stage's required set deliberately. Do not copy the whole scope to every stage by default.
- Keep early stages focused; later stages may require more coverage when the research goal calls for it.
- Preserve the user's constraints and remain neutral about outcomes that have not been observed.
- inclusion and exclusion are advisory source-literature screening suggestions, not new user commands about the research design.
- Do not turn properties used to find relevant papers into mandatory properties of the proposed study.
- Use bounded, distinct search directions with short search queries appropriate to the topic.
- Queries are search strings, not paper titles.
- Never invent a citation or a paper.
"""


class TopicPlanner:
    def __init__(self, client=None, *, min_papers: int = 3, max_papers: int = 12, scope_guidance_version=None):
        from ..policy.guidance import SCOPE_VERSION
        if scope_guidance_version not in {None, SCOPE_VERSION}:
            raise ValueError('Unsupported scope guidance')
        self.scope_guidance_version = scope_guidance_version
        self.client = client
        self.min_papers = int(min_papers)
        self.max_papers = int(max_papers)

    def _fallback(self, topic: str) -> TopicBrief:
        queries = plan_queries(topic, max_queries=4) or [topic]
        return TopicBrief(topic=topic, scope="", research_questions=(),
                          query_directions=(QueryDirection(name="general", queries=tuple(queries)),),
                          min_papers=self.min_papers, max_papers=self.max_papers)

    def plan(self, topic: str, *, job_id: str | None = None, context=None) -> TopicBrief:
        if self.client is None:
            return self._fallback(topic)
        system, user = self.request(topic, context=context)
        raw = model_json(self.client, system, user,
                                        job_id=job_id, kind="topic_plan", phase="topic")
        return self.parse(raw)

    def request(self, topic: str, *, context=None):
        from ..policy.guidance import SCOPE_GUIDANCE
        system = SYSTEM + (SCOPE_GUIDANCE if self.scope_guidance_version else '')
        return system, json.dumps({"topic": topic, "min_papers": self.min_papers,
                                   "max_papers": self.max_papers, "context": context or {}},
                                  ensure_ascii=False, sort_keys=True)

    def parse(self, raw) -> TopicBrief:
        brief = TopicBrief.model_validate(raw)
        return brief.model_copy(update={
            "min_papers": max(self.min_papers, brief.min_papers),
            "max_papers": max(self.min_papers, min(self.max_papers, brief.max_papers)),
            "query_directions": brief.query_directions[:6],
        })

    @staticmethod
    def save(db: Database, brief: TopicBrief, *, model: str = "topic-planner", identity: str | None = None) -> str:
        ensure_schema(db)
        brief_id = identity or "tbrief-" + uuid.uuid4().hex[:16]
        previous = db.fetchone("SELECT content_json,model FROM topic_briefs WHERE topic_brief_id=?", (brief_id,))
        if previous:
            if TopicBrief.model_validate_json(previous["content_json"]) != brief or previous["model"] != model:
                from ..domain.contracts import FrameworkError
                raise FrameworkError("topic_brief_conflict", "Saved planning identity cannot be replaced")
            return brief_id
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
