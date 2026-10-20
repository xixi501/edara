from __future__ import annotations

from edara.framework.p1a.db import Database, now
from edara.framework.p2.quarantine import quarantine


def test_quarantine_preserves_evidence_but_excludes_paper(tmp_path):
    db = Database(tmp_path / "research.db")
    db.execute("INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) "
               "VALUES(?,?,?,?,?,?,?,?)",
               ("paper-x", "Unrelated Paper", "x.pdf", "0" * 64, "x.pdf", "fake", "ingested", now()))
    db.conn.commit()
    result = quarantine(db, "paper-x", "out of scope")
    assert result["paper_id"] == "paper-x"
    assert db.fetchone("SELECT 1 FROM p2_excluded_papers WHERE paper_id='paper-x'") is not None
    db.close()
