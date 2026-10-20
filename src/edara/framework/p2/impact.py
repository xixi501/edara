"""Deterministic impact map for a newly admitted P2 paper.

This is a narrow, auditable stale detector, not a semantic claim of relevance.
It compares the new paper's evidence text with existing gaps/ideas/methods and
records which artifacts are affected. ``--apply`` marks only those rows stale.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..p1a.db import Database, now
from .db import ensure_schema


STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
                  "has", "have", "not", "but", "can", "our", "their", "which", "into", "its",
                  "using", "based", "method", "approach", "paper", "study", "results"})


def terms(value: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9][a-z0-9-]+", value.casefold())
            if word not in STOP and len(word) > 2}


def overlap(left: str, right: str) -> float:
    a, b = terms(left), terms(right)
    return round(len(a & b) / max(1, len(a | b)), 4)


def _text(row, fields: tuple[str, ...]) -> str:
    parts = []
    for field in fields:
        value = row[field]
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, (list, dict)):
                    value = json.dumps(parsed, ensure_ascii=False)
            except Exception:
                pass
            parts.append(value)
    return " ".join(parts)


def detect(db: Database, paper_id: str, threshold: float = 0.05) -> dict:
    evidence = db.fetchall("SELECT claim,payload FROM evidence WHERE paper_id=? AND status='admitted'", (paper_id,))
    source = " ".join(_text(row, ("claim", "payload")) for row in evidence)
    affected = {"gaps": [], "ideas": [], "methods": []}
    for row in db.fetchall("SELECT gap_id,claim,motif FROM p2_gaps"):
        score = overlap(source, _text(row, ("claim", "motif")))
        if score >= threshold:
            affected["gaps"].append({"id": row["gap_id"], "score": score})
    for row in db.fetchall("SELECT idea_id,title,mechanism FROM p2_ideas"):
        score = overlap(source, _text(row, ("title", "mechanism")))
        if score >= threshold:
            affected["ideas"].append({"id": row["idea_id"], "score": score})
    for row in db.fetchall("SELECT method_id,title,steps,validation FROM p2_methods"):
        score = overlap(source, _text(row, ("title", "steps", "validation")))
        if score >= threshold:
            affected["methods"].append({"id": row["method_id"], "score": score})
    return {"paper_id": paper_id, "threshold": threshold, "evidence": len(evidence), "affected": affected}


def apply(db: Database, paper_id: str, threshold: float = 0.05) -> dict:
    result = detect(db, paper_id, threshold)
    impact_id = "p2impact-" + hashlib.sha256(json.dumps(result, sort_keys=True).encode("utf-8")).hexdigest()[:20]
    with db.transaction() as conn:
        for item in result["affected"]["gaps"]:
            conn.execute("UPDATE p2_gaps SET status='stale' WHERE gap_id=?", (item["id"],))
        for item in result["affected"]["ideas"]:
            conn.execute("UPDATE p2_ideas SET status='stale' WHERE idea_id=?", (item["id"],))
        for item in result["affected"]["methods"]:
            conn.execute("UPDATE p2_methods SET status='stale' WHERE method_id=?", (item["id"],))
    db.execute("INSERT OR REPLACE INTO p2_impact_events(impact_id,paper_id,threshold,affected,applied,created_at) "
               "VALUES(?,?,?,?,?,?)",
               (impact_id, paper_id, threshold, json.dumps(result["affected"], ensure_ascii=False), 1, now()))
    db.conn.commit()
    db.event("p2", "impact_stale", paper_id, result)
    return {"impact_id": impact_id, **result, "applied": True}
