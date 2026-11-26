"""Scout v1: discovery and reference records, no evidence admission."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control

from ..p1a.db import Database, has_table, now
from ..p1a.ingest import processing_scope, scoped_source_key
from .db import ensure_schema
from .models import WorkItem
from .query import plan_queries


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _dedupe_key(source: str, external_id: str, title: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
    return f"{source}:{external_id}" if external_id else normalized


def source_identity(work) -> str:
    """Conservative publication identity; versions are not independent sources."""
    from .query import source_keys
    return source_keys(work.model_dump(mode="json"))[0]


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


def search_history(conn, topic: str | None = None) -> list[dict]:
    """Read original R2 jobs and responses, not inferred success from hit counts.

    Adapt the retired research_memory source-reference rule: reuse the original
    record, without reviving its separate index or scientific acceptance.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
        return []
    history = []
    cursor = conn.execute("SELECT job_id,status,payload,result,error,created_at FROM jobs "
                          "WHERE kind='scout_query' AND phase='scout' ORDER BY rowid")
    names = [item[0] for item in cursor.description]
    for record in cursor:
        row = dict(zip(names, record))
        payload = json.loads(row["payload"] or "{}")
        request = payload.get("search_input") or payload
        if topic is not None and request.get("topic") != topic:
            continue
        result = json.loads(row["result"] or "null")
        history.append({**row, **request, "query_key": payload.get("query_key"),
                        "directions": payload.get("directions", []),
                        "result": result, "hit_ids": (result or {}).get("hit_ids", []),
                        "reused_from": (result or {}).get("reused_from"),
                        "scientific_acceptance": False})
    return history


def _source_identity(client):
    children = getattr(client, "clients", None)
    if children is not None:
        return {"provider": type(client).__module__ + "." + type(client).__qualname__,
                "sources": [_source_identity(item) for item in children]}
    return {"provider": type(client).__module__ + "." + type(client).__qualname__,
            "source": getattr(client, "source", type(client).__name__)}


def _transport_receipts(client):
    """Copy only receipts of actual transports; a fixture result is not a GET."""
    direct = getattr(client, "last_receipts", None)
    if isinstance(direct, list):
        return deepcopy(direct)
    return [receipt for child in getattr(client, "clients", ()) for receipt in _transport_receipts(child)]


def _has_transport_journal(client):
    return isinstance(getattr(client, "last_receipts", None), list) or any(
        _has_transport_journal(child) for child in getattr(client, "clients", ()))


def _source_unavailable(receipts, source_results):
    if any(item.get("status") == "done" for item in source_results):
        return None  # A valid empty response also leaves a healthy source.
    limited = [receipt for receipt in receipts if receipt.get("status_code") == 429]
    if not limited:
        if source_results and all(item.get("status") in {"failed", "unavailable"} for item in source_results):
            return {"status": "source_unavailable", "retry_at": None,
                    "unavailable_sources": sorted({item["source"] for item in source_results if item.get("source")})}
        return None
    latest = max(limited, key=lambda receipt: receipt.get("retry_at") or 0)
    return {"status": "source_unavailable", "retry_at": latest.get("retry_at"),
            "retry_after_seconds": latest.get("retry_after_seconds"),
            "retry_after_basis": latest.get("retry_after_basis"),
            "unavailable_sources": sorted({receipt["source"] for receipt in limited if receipt.get("source")})}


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

    def _start(self, request, query_key, directions) -> str:
        return start_job(self.db, kind="scout_query", phase="scout",
                         payload={"search_input": request, "query_key": query_key, "directions": directions},
                         paper_id="scout", reuse_terminal=True)

    def _own_query_receipt(self, request, query_key):
        """Replay this parent's actual response, including a documented partial one.

        This is recovery of existing work, not a cross-action partial cache.
        Failed/unknown queries remain subject to their normal recovery protocol.
        """
        from ..execution.context import current_context, require_job
        from .query import verify_query_receipt
        from ..domain.contracts import FrameworkError
        context = current_context(self.db.conn)
        if not context:
            return None
        parent = context.get('parent_job_id') or context['execution_id']
        candidates = self.db.fetchall("SELECT * FROM jobs WHERE execution_id=? AND parent_job_id=? AND kind='scout_query' AND phase='scout' AND status IN ('done','partial') ORDER BY rowid DESC",
                                     (context['execution_id'], parent))
        for candidate in candidates:
            saved = dict(candidate)
            payload = json.loads(saved['payload'])
            if payload.get('query_key') != query_key:
                continue
            if payload.get('search_input') != request:
                raise FrameworkError('search_receipt_conflict', 'The original query key does not match its frozen input')
            jobs = {saved['job_id']: saved}
            cursor = saved
            while cursor:
                original = json.loads(cursor.get('result') or '{}').get('reused_from')
                if not original or original in jobs:
                    break
                found = self.db.fetchone('SELECT * FROM jobs WHERE job_id=?', (original,))
                if not found:
                    break
                cursor = dict(found)
                jobs[original] = cursor
            try:
                verify_query_receipt(saved, jobs, self.mode)
            except (ValueError, TypeError, KeyError, FrameworkError) as error:
                raise FrameworkError('search_receipt_unverified', 'The original query response cannot be verified') from error
            require_job(self.db.conn, saved['job_id'])
            return saved
        return None

    def _finish(self, job_id: str, status: str = "done", error: str | None = None, result=None):
        finish_job(self.db, job_id, status=status, error=error, result=result)


    def run(self, topic: str, queries: list[str] | None = None, *, directions: list[dict] | None = None,
            evidence_target: dict | None = None) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="scout", budget_microusd=0,
            config={"mode": self.mode, "topic": topic, "queries": queries,
                    "max_results": self.max_results, "max_queries": self.max_queries, "directions": directions,
                    **({"evidence_target": evidence_target} if evidence_target is not None else {})},
            source=origin.get("source", "system"), actor=origin.get("actor", "scout"),
            execution_id=origin.get("execution_id"),
            run=lambda: self._run(topic, queries, directions=directions, evidence_target=evidence_target))

    def _run(self, topic: str, queries: list[str] | None = None, *, directions=None, evidence_target=None) -> dict:
        from .boundary import for_workspace, filter_sources, filter_source_results
        boundary = for_workspace(self.workspace, self.db.conn)
        if evidence_target is not None:
            from .query import validate_target
            evidence_target = validate_target(self.db.conn, evidence_target)
            if not queries:
                from ..domain.contracts import FrameworkError
                raise FrameworkError("search_bounds_invalid", "Atom evidence search requires explicit target-bound queries")
        scope = processing_scope(self.db.conn, writing=True)
        planned = list(dict.fromkeys(queries or plan_queries(topic, max_queries=self.max_queries)))
        if len(planned) > self.max_queries or not all(isinstance(q, str) and q.strip() for q in planned):
            from ..domain.contracts import FrameworkError
            raise FrameworkError("search_bounds_invalid", "Queries must be nonempty and fit the frozen query bound")
        if directions is None:
            brief_data = None
            if has_table(self.db.conn, "research_commands"):
                cmd = self.db.fetchone(
                    "SELECT result_json FROM research_commands WHERE kind='topic_brief' ORDER BY rowid DESC LIMIT 1"
                )
                if cmd:
                    parsed = json.loads(cmd["result_json"])
                    brief_data = parsed.get("content", parsed)
            if brief_data is None and has_table(self.db.conn, "topic_briefs"):
                brief = self.db.fetchone("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1")
                brief_data = json.loads(brief["content_json"]) if brief else None
            if brief_data is not None:
                directions = brief_data.get("query_directions", [])
        seen = {}
        errors = []
        reused = 0
        responses = []
        unavailable = None
        skipped = []
        for query_index, query in enumerate(planned):
            query_id = "sq-" + _sha(scoped_source_key(f"{topic}:{query}", scope))[:20]
            request = {"topic": topic, "query": query, "source": _source_identity(self.search_client),
                       "mode": self.mode, "max_results": self.max_results}
            if scope:
                request["processing_scope"] = scope
            if evidence_target is not None:
                request["evidence_target"] = evidence_target
            if _has_transport_journal(self.search_client):
                # An old completed job without wire evidence cannot be rewritten
                # or silently upgraded when this transport protocol is introduced.
                request["transport_protocol"] = "search-http-receipt/v1"
            key = _sha(_canonical(request))
            provenance = [item for item in directions or [] if query in item.get("queries", [])]
            owned = self._own_query_receipt(request, key)
            if owned is not None:
                saved_result = json.loads(owned['result'])
                for hit_id in saved_result['hit_ids']:
                    hit = self.db.fetchone('SELECT dedupe_key FROM scout_hits WHERE hit_id=?', (hit_id,))
                    if hit is None or 'sh-' + _sha(hit['dedupe_key'])[:20] != hit_id:
                        from ..domain.contracts import FrameworkError
                        raise FrameworkError('search_receipt_unverified', 'A saved query hit no longer matches its source identity')
                    source_key = json.loads(hit['dedupe_key'])['source_key'] if scope else hit['dedupe_key']
                    seen[source_key] = hit_id
                errors.extend({'query': query, **item} if isinstance(item, dict) else {'query': query, 'error': str(item)}
                              for item in saved_result.get('errors', []))
                responses.append({'query': query, 'job_id': owned['job_id'], **saved_result})
                reused += 1
                continue
            from ..policy.research_rounds import active_id, job_in_round
            fresh_topic_round = evidence_target is None and active_id(self.db.conn) is not None
            prior = next((item for item in reversed(search_history(self.db.conn, topic))
                          if (not fresh_topic_round or job_in_round(self.db.conn, item['job_id'])) and
                          item["query_key"] == key and item["status"] == "done" and
                          isinstance(item["result"], dict) and "works" in item["result"] and
                          (not _has_transport_journal(self.search_client) or any(
                              receipt.get("parse_status") in {"valid_atom", "valid_metadata"} and receipt.get("status_code") == 200
                              for receipt in item["result"].get("transport_receipts", [])))), None)
            job = self._start(request, key, provenance)
            try:
                works = ([WorkItem.model_validate(item) for item in prior["result"]["works"]] if prior else
                         self.search_client.search(query, max_results=self.max_results))
                transport_receipts = (deepcopy(prior["result"].get("transport_receipts", [])) if prior else
                                      _transport_receipts(self.search_client))
                source_results = (deepcopy(prior["result"].get("source_results", [])) if prior else
                                  deepcopy(getattr(self.search_client, "source_results", [])))
                source_errors = [] if prior else list(getattr(self.search_client, "errors", []))
                # A partial multi-source response is not a complete cache hit.
                if source_errors:
                    errors.extend({"query": query, **item} for item in source_errors)
            except Exception as error:
                raise_if_control(error)
                errors.append({"query": query, "error": str(error)})
                transport_receipts = _transport_receipts(self.search_client)
                source_results = filter_source_results(deepcopy(getattr(self.search_client, "source_results", [])), boundary)
                unavailable = _source_unavailable(transport_receipts, source_results)
                result = {"works": [], "hit_ids": [], "transport_receipts": transport_receipts,
                    "source_results": source_results,
                    "errors": [{"query": query, "error_code": getattr(error, "code", "search_failed"), "error": str(error)}],
                    "scientific_acceptance": False, **(unavailable or {})}
                self._finish(job, "failed", str(error), result=result)
                self.db.execute("INSERT OR IGNORE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
                                "VALUES(?,?,?,?,?,?,?,?)",
                                (query_id, topic, query, _canonical(request["source"]), "failed", 0, str(error), now()))
                self.db.conn.commit()
                responses.append({"query": query, "job_id": job, **result})
                if unavailable:
                    skipped = planned[query_index + 1:]
                    break
                continue
            works, boundary_exclusions = filter_sources(works, boundary)
            source_results = filter_source_results(source_results, boundary)
            unavailable = _source_unavailable(transport_receipts, source_results)
            self.db.execute("INSERT OR IGNORE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (query_id, topic, query, _canonical(request["source"]), "failed" if unavailable else "partial" if source_errors else "done", len(works),
                             _canonical(source_errors) if source_errors else None, now()))
            hit_ids = []
            selected_works, deferred_works, duplicate_works = list(works), [], []
            relevance_object = topic
            if evidence_target is not None:
                relevance_object = " ".join(str(evidence_target[field]) for field in
                    ("proposition", "mechanism", "conditions", "measurement", "requested_need"))
                selected_works = []
                identities = set(seen)
                limit = min(self.max_results, int(evidence_target["limits"].get("max_results_per_query", self.max_results)))
                remaining = max(0, int(evidence_target["limits"].get("max_candidates", limit * self.max_queries)) - len(seen))
                for work in sorted(works, key=lambda item: (-relevance(relevance_object, item.title, item.abstract), source_identity(item))):
                    identity = source_identity(work)
                    if identity in identities:
                        duplicate_works.append(work.model_dump(mode="json"))
                        continue
                    identities.add(identity)
                    if len(selected_works) >= min(limit, remaining):
                        deferred_works.append(work.model_dump(mode="json"))
                        continue
                    selected_works.append(work)
            for work in selected_works:
                key = source_identity(work) if evidence_target is not None else _dedupe_key(work.source, work.external_id, work.title)
                stored_key = scoped_source_key(key, scope)
                hit_id = "sh-" + _sha(stored_key)[:20]
                hit_ids.append(hit_id)
                score = relevance(relevance_object, work.title, work.abstract)
                status = "reference"
                self.db.execute("INSERT OR IGNORE INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,"
                                "abstract,status,relevance,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (hit_id, query_id, work.source, work.external_id, work.title, work.authors,
                                 work.year, work.url, work.abstract, status, score, stored_key, now()))
                seen[key] = hit_id
                use_id = "refuse-" + _sha(hit_id + ":" + topic)[:20]
                use_stamp = now()
                use_payload = {
                    "use_id": use_id,
                    "hit_id": hit_id,
                    "target_kind": "topic",
                    "target_id": topic,
                    "role": "reference",
                    "note": "Scout discovery; not evidence",
                    "created_at": use_stamp,
                }
                use_json = _canonical(use_payload)
                if has_table(self.db.conn, "reference_uses"):
                    self.db.execute("INSERT OR IGNORE INTO reference_uses(use_id,hit_id,target_kind,target_id,role,note,created_at) "
                                    "VALUES(?,?,?,?,?,?,?)",
                                    (use_id, hit_id, "topic", topic, "reference", "Scout discovery; not evidence", use_stamp))
                if has_table(self.db.conn, "research_commands"):
                    self.db.execute(
                        "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (f"reference-use:{use_id}", _sha(use_json), "reference_use", hit_id, use_json, use_stamp),
                    )
                if has_table(self.db.conn, "events"):
                    if not self.db.fetchone("SELECT 1 FROM events WHERE kind='reference_use' AND reference=?", (use_id,)):
                        self.db.execute(
                            "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                            ("scout", "reference_use", use_id, use_json, use_stamp),
                        )
            result = {"works": [work.model_dump(mode="json") for work in works], "hit_ids": hit_ids,
                      "transport_receipts": transport_receipts, "source_results": source_results,
                      "directions": provenance, "reused_from": (prior["result"].get("reused_from") or prior["job_id"]) if prior else None,
                      "errors": source_errors, "scientific_acceptance": False, **(unavailable or {})}
            if boundary is not None:
                result["boundary_exclusions"] = boundary_exclusions
            if evidence_target is not None:
                result.update(evidence_target=evidence_target, deferred_works=deferred_works,
                              duplicate_works=duplicate_works, selected_count=len(selected_works))
            # Never rewrite the original completed response during idempotent resume.
            if not prior or job != prior["job_id"]:
                self._finish(job, "failed" if unavailable else "partial" if source_errors else "done", result=result,
                             error="Search source returned HTTP 429" if unavailable else None)
            else:
                self.db.conn.commit()
            reused += bool(prior)
            responses.append({"query": query, "job_id": job, **result})
            if unavailable:
                skipped = planned[query_index + 1:]
                break
        self.db.meta_set("scout_topic", topic)
        self.db.event("scout", "scout_completed", topic,
                      {"queries": len(planned), "attempted_queries": len(responses), "skipped_queries": skipped,
                       "hits": len(seen), "errors": len(errors), "reused_queries": reused, **(unavailable or {})})
        hits = [dict(self.db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (identity,))) for identity in seen.values()]
        hits.sort(key=lambda item: (-item["relevance"], item["hit_id"]))
        return {"status": "done" if not errors else "partial", "topic": topic,
                "queries": len(planned), "hits": len(seen), "errors": errors,
                "references": len(seen), "rejected": 0, "evidence": 0, "reused_queries": reused,
                "literature_hits": hits, "query_results": responses,
                "attempted_queries": len(responses), "skipped_queries": skipped, **(unavailable or {})}

    def summary(self) -> dict:
        q = self.db.fetchone("SELECT COUNT(*) n FROM scout_queries")["n"]
        h = self.db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"]
        return {"queries": q, "hits": h, "evidence": 0,
                "topic": self.db.meta_get("scout_topic")}

    def close(self):
        self.db.close()
