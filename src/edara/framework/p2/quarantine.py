"""Audit-only quarantine for papers admitted outside the active corpus."""
from __future__ import annotations

from ..p1a.db import Database, now
from .db import ensure_schema


def quarantine(db: Database, paper_id: str, reason: str) -> dict:
    ensure_schema(db)
    paper = db.fetchone("SELECT paper_id,title FROM papers WHERE paper_id=?", (paper_id,))
    if paper is None:
        raise ValueError("paper missing: " + paper_id)
    db.execute("INSERT OR REPLACE INTO p2_excluded_papers(paper_id,reason,created_at) VALUES(?,?,?)",
               (paper_id, reason, now()))
    db.conn.commit()
    db.event("p2", "paper_quarantined", paper_id, {"reason": reason})
    return {"paper_id": paper_id, "title": paper["title"], "reason": reason, "evidence_preserved": True}
