"""Policy-triggered, bounded supplement: one request -> one paper -> targeted retarget."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from ..p1a.db import Database, now
from ..scout.admission import AdmissionRunner
from ..scout.runner import ScoutRunner
from .db import ensure_schema
from .targeted import retarget
from ..scout.query import short_query, terms as query_terms


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _findings(value) -> list[dict]:
    try:
        parsed = json.loads(value or "[]")
        return [item for item in parsed if isinstance(item, dict)]
    except Exception:
        return []


def _query(db: Database, fallback: str) -> str:
    method = db.fetchone("SELECT title FROM p2_methods ORDER BY rowid DESC LIMIT 1")
    idea = db.fetchone("SELECT title FROM p2_ideas ORDER BY rowid DESC LIMIT 1")
    row = method or idea
    base = row["title"] if row is not None else None
    return f"{short_query(base or fallback, 5)} evidence"


def _passes_gate(query: str, title: str, abstract: str) -> bool:
    text = f"{title} {abstract}".casefold()
    words = query_terms(query)
    matched = sum(1 for word in words if word in text)
    if matched < min(2, len(words)):
        return False
    if "codebleu" in words and not any(word in text for word in ("codebleu", "pass@", "code generation")):
        return False
    return True


def detect(db: Database) -> dict | None:
    """Return one concrete, bounded supplement trigger, or None."""
    review = db.fetchone("SELECT target_id,findings FROM reviews WHERE target_kind='p3_proposal' "
                         "ORDER BY rowid DESC LIMIT 1")
    if review:
        for finding in _findings(review["findings"]):
            code = str(finding.get("code", ""))
            message = str(finding.get("message", "")).casefold()
            if (code.startswith(("LIMIT_", "F")) or "EVIDENCE" in code.upper()
                    or "BASELINE" in code.upper() or any(word in message for word in
                    ("evidence", "baseline", "confound", "unverified", "coverage", "threshold"))):
                proposal = db.fetchone("SELECT title FROM p3_proposals WHERE proposal_id=?", (review["target_id"],))
                title = proposal["title"] if proposal else "proposal"
                return {"trigger": code, "target_kind": "p3_proposal", "target_id": review["target_id"],
                        "query": _query(db, title),
                        "reason": finding.get("message", code)}
    for target_kind in ("p2_idea", "p2_method"):
        row = db.fetchone(f"SELECT target_id,findings FROM reviews WHERE target_kind=? "
                          f"ORDER BY rowid DESC LIMIT 1", (target_kind,))
        if not row:
            continue
        for finding in _findings(row["findings"]):
            code = str(finding.get("code", ""))
            if "BASELINE" in code or "COMPARABILITY" in code or "COUNTER" in code or "SMALL_EVAL" in code:
                return {"trigger": code, "target_kind": target_kind, "target_id": row["target_id"],
                        "query": "code generation baseline evaluation evidence",
                        "reason": finding.get("message", code)}
    return None


def create_request(db: Database, trigger: dict, *, max_results: int = 2,
                   budget_microusd: int = 400_000, query: str | None = None) -> dict:
    existing = db.fetchone("SELECT * FROM p2_supplement_requests WHERE target_id=? AND status IN ('proposed','running') "
                           "ORDER BY rowid DESC LIMIT 1", (trigger["target_id"],))
    if existing:
        return dict(existing)
    request_id = "p2sup-" + uuid.uuid4().hex[:16]
    db.execute("INSERT INTO p2_supplement_requests(request_id,trigger,target_kind,target_id,query,reason,"
               "max_results,budget_microusd,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (request_id, trigger["trigger"], trigger["target_kind"], trigger["target_id"],
                query or trigger["query"], trigger["reason"], int(max_results), int(budget_microusd), "proposed",
                now(), now()))
    db.conn.commit()
    db.event("p2", "supplement_requested", request_id, {"trigger": trigger["trigger"],
                                                         "target": trigger["target_id"]})
    return db.fetchone("SELECT * FROM p2_supplement_requests WHERE request_id=?", (request_id,))


def run_request(workspace: str | Path, request_id: str, *, search_client, admission_mode: str = "fake",
                document: str | Path | None = None, admission_model_config: str | Path | None = None,
                parser_config: dict | None = None, critic_client, method_client,
                threshold: float = 0.01, min_relevance: int = 3) -> dict:
    workspace = Path(workspace)
    db = Database(workspace / "research.db")
    ensure_schema(db)
    try:
        request = db.fetchone("SELECT * FROM p2_supplement_requests WHERE request_id=?", (request_id,))
        if request is None:
            raise ValueError("supplement request missing")
        db.execute("UPDATE p2_supplement_requests SET status='running', updated_at=? WHERE request_id=?",
                   (now(), request_id))
        db.conn.commit()
        scout = ScoutRunner(workspace, search_client, mode="fake", max_results=int(request["max_results"]),
                            max_queries=1)
        try:
            scout.run(request["query"], [request["query"]])
            candidates = scout.db.fetchall("SELECT * FROM scout_hits WHERE status='reference' AND relevance>=? "
                                           "ORDER BY relevance DESC, rowid", (int(min_relevance),))
            hit = next((row for row in candidates
                        if _passes_gate(request["query"], row["title"], row["abstract"])), None)
        finally:
            scout.close()
        if hit is None:
            db.execute("UPDATE p2_supplement_requests SET status='no_reference', error=?, updated_at=? WHERE request_id=?",
                       ("Scout returned no reference", now(), request_id))
            db.conn.commit()
            return {"status": "no_reference", "request_id": request_id}
        admission = AdmissionRunner(workspace)
        try:
            admitted = admission.run(hit["hit_id"], document=document, mode=admission_mode,
                                     model_config=admission_model_config, parser_config=parser_config,
                                     budget_microusd=int(request["budget_microusd"]))
        finally:
            admission.close()
        if admitted["status"] != "admitted":
            db.execute("UPDATE p2_supplement_requests SET status='admission_failed', error=?, updated_at=? WHERE request_id=?",
                       (admitted.get("slice", {}).get("error", "admission failed"), now(), request_id))
            db.conn.commit()
            return {"status": "admission_failed", "request_id": request_id, "admission": admitted}
        db.execute("INSERT OR IGNORE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,status,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   ("scout-" + hit["hit_id"], admitted["paper_id"], hit["title"], hit["external_id"],
                    admitted["pdf"], "admitted", now()))
        db.conn.commit()
        targeted = retarget(workspace, admitted["paper_id"], threshold=threshold,
                            critic_client=critic_client, method_client=method_client)
        db.execute("UPDATE p2_supplement_requests SET status=?, paper_id=?, updated_at=? WHERE request_id=?",
                   (targeted["status"], admitted["paper_id"], now(), request_id))
        db.conn.commit()
        db.event("p2", "supplement_completed", request_id,
                 {"paper_id": admitted["paper_id"], "retarget": targeted["status"]})
        return {"status": targeted["status"], "request_id": request_id, "admission": admitted, "retarget": targeted}
    finally:
        db.close()
