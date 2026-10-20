"""Scout v1: discovery and reference records, no evidence admission."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path

from ..p1a.db import Database, now
from .db import ensure_schema


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _dedupe_key(source: str, external_id: str, title: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
    return f"{source}:{external_id}" if external_id else normalized


STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "paper", "topic", "is",
                  "of", "in", "on", "a", "an", "to", "using", "based", "via", "into", "their",
                  "framework", "method", "approach", "system", "systems", "task", "tasks"})


def topic_terms(topic: str) -> list[str]:
    text = re.sub(r"^the topic of this paper is\s+", "", topic.strip(), flags=re.I)
    words = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]+", text)
             if word.casefold() not in STOP]
    return list(dict.fromkeys(word.casefold() for word in words))[:8]


def relevance(topic: str, title: str, abstract: str) -> int:
    terms = topic_terms(topic)
    text = f"{title} {abstract}".casefold()
    return sum(1 for term in terms if term in text)


def plan_queries(topic: str, *, max_queries: int = 4) -> list[str]:
    text = re.sub(r"^the topic of this paper is\s+", "", topic.strip(), flags=re.I).strip(" .")
    text = " ".join(text.split())
    if not text:
        return []
    words = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]+", text)]
    base = " ".join(words[:8]) or text
    values = [text, f"{base} survey", f"{base} benchmark", f"{base} method"]
    return list(dict.fromkeys(value for value in values if value))[:max_queries]


class ScoutRunner:
    def __init__(self, workspace: str | Path, search_client, *, mode: str = "live",
                 max_results: int = 4, max_queries: int = 4):
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        self.search_client = search_client
        self.mode = mode
        self.max_results = int(max_results)
        self.max_queries = int(max_queries)

    def _start(self, topic: str, query: str) -> str:
        job_id = "job-" + uuid.uuid4().hex[:16]
        self.db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (job_id, "scout", "scout_query", "scout", "running",
                         _canonical({"topic": topic, "query": query}), _sha(query), 1, now(), now()))
        self.db.conn.commit()
        return job_id

    def _finish(self, job_id: str, status: str = "done", error: str | None = None):
        self.db.execute("UPDATE jobs SET status=?, error=?, finished_at=? WHERE job_id=?",
                        (status, error, now(), job_id))
        self.db.conn.commit()

    def run(self, topic: str, queries: list[str] | None = None) -> dict:
        planned = queries or plan_queries(topic, max_queries=self.max_queries)
        seen = {}
        inserted = 0
        rejected = 0
        errors = []
        minimum = 1 if len(topic_terms(topic)) <= 1 else 2
        for query in planned:
            query_id = "sq-" + _sha(f"{topic}:{query}")[:20]
            job = self._start(topic, query)
            try:
                works = self.search_client.search(query, max_results=self.max_results)
            except Exception as error:
                errors.append({"query": query, "error": str(error)})
                self._finish(job, "failed", str(error))
                self.db.execute("INSERT OR REPLACE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
                                "VALUES(?,?,?,?,?,?,?,?)",
                                (query_id, topic, query, "arxiv", "failed", 0, str(error), now()))
                self.db.conn.commit()
                continue
            self.db.execute("INSERT OR REPLACE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (query_id, topic, query, "arxiv", "done", len(works), None, now()))
            for work in works:
                key = _dedupe_key(work.source, work.external_id, work.title)
                if key in seen:
                    continue
                hit_id = "sh-" + _sha(key)[:20]
                score = relevance(topic, work.title, work.abstract)
                status = "reference" if score >= minimum else "rejected"
                self.db.execute("INSERT OR IGNORE INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,"
                                "abstract,status,relevance,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (hit_id, query_id, work.source, work.external_id, work.title, work.authors,
                                 work.year, work.url, work.abstract, status, score, key, now()))
                seen[key] = hit_id
                if status == "reference":
                    self.db.execute("INSERT OR IGNORE INTO reference_uses(use_id,hit_id,target_kind,target_id,role,note,created_at) "
                                    "VALUES(?,?,?,?,?,?,?)",
                                    ("refuse-" + _sha(hit_id + ":" + topic)[:20], hit_id, "topic", topic,
                                     "reference", "Scout discovery; not evidence", now()))
                    inserted += 1
                else:
                    rejected += 1
            self._finish(job)
        self.db.meta_set("scout_topic", topic)
        self.db.event("scout", "scout_completed", topic,
                      {"queries": len(planned), "hits": inserted, "errors": len(errors)})
        return {"status": "done" if not errors else "partial", "topic": topic,
                "queries": len(planned), "hits": inserted + rejected, "errors": errors,
                "references": inserted, "rejected": rejected, "evidence": 0}

    def summary(self) -> dict:
        q = self.db.fetchone("SELECT COUNT(*) n FROM scout_queries")["n"]
        h = self.db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"]
        return {"queries": q, "hits": h, "evidence": 0,
                "topic": self.db.meta_get("scout_topic")}

    def close(self):
        self.db.close()
