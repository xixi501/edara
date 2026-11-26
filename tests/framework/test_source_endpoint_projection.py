from copy import deepcopy
import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.agents import RuleReviewer
from edara.framework.p1a.db import now
from edara.framework.scout import admission
from edara.framework.scout.query import atom_binding, limits, make_target
from tests.framework.test_research_versions import research


def _target(db, **bounds):
    return make_target(atom_binding(db.conn, "e1"), "support", "Test the stated mechanism across domains", limits(bounds))


def _source(db, identity="other", *, mode="fake"):
    text = "The bounded effect reverses when the observation threshold changes."
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", (identity, "Different-domain observation", "fixture", "raw-" + identity, "fixture", mode, "parsed", stamp))
        for ordinal, title, body in ((1, "Topic background", "The topic vocabulary supplies background without the tested mechanism."),
                                     (2, "Threshold measurement", text)):
            section_id = identity + "-" + str(ordinal)
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,1,?)",
                         (section_id, identity, ordinal, title, body, hashlib.sha256(body.encode()).hexdigest(), stamp))
    return text


def _evidence(db, paper, identity, *, claim=None):
    section = db.fetchone("SELECT * FROM sections WHERE section_id=?", (paper + "-2",))
    with db.transaction() as conn:
        conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (identity, paper, section["section_id"], "statement", claim or section["text"], '{"metric":"bounded response","conditions":["changed threshold"]}',
                      section["text"], 0, len(section["text"]), "admitted", "accepted_with_limits", now()))


PROSE = "The bounded effect reverses when the observation threshold changes."
CAPTION = "Figure 1. A comparison of the bounded response across conditions."


def reviewed_source(db, quotes=(PROSE, CAPTION)):
    _source(db)
    body = "\n\n".join(quotes)
    db.execute("UPDATE sections SET text=?,text_sha256=? WHERE section_id='other-2'",
               (body, hashlib.sha256(body.encode()).hexdigest()))
    db.conn.commit()
    ids = []
    for index, quote in enumerate(quotes):
        identity = "source-" + str(index)
        _evidence(db, "other", identity, claim=quote)
        start = body.index(quote)
        db.execute("UPDATE evidence SET quote=?,quote_start=?,quote_end=? WHERE evidence_id=?",
                   (quote, start, start + len(quote), identity))
        db.conn.commit()
        ids.append(identity)
    db.conn.commit()
    RuleReviewer(db).run("other")
    return {"status": "admitted", "paper_id": "other", "evidence_target": _target(db),
            "selected_section_ids": ["other-2"], "evidence_ids": ids,
            "source_state": admission.source_state(db.conn, paper_id="other")}


@pytest.mark.parametrize("quotes", [(PROSE, CAPTION), (CAPTION,)])
def test_reviewed_projection_preserves_rejections_and_zero_endpoint_disposition(research, quotes):
    db, _, _ = research
    source = reviewed_source(db, quotes)
    original = deepcopy(source)
    history = {table: [dict(row) for row in db.fetchall("SELECT * FROM " + table)]
               for table in ("evidence", "events", "jobs")}
    changes = db.conn.total_changes
    projected = admission.project_source_evidence(db, source, evidence_target=source["evidence_target"])
    expected = ["source-0"] if PROSE in quotes else []
    assert projected["evidence_ids"] == expected
    assert projected["extracted_evidence_ids"] == source["evidence_ids"]
    assert projected["status"] == ("admitted" if expected else "no_source_bound_evidence")
    exclusions = projected["evidence_projection"]["excluded"]
    assert len(exclusions) == 1
    assert exclusions[0]["review_id"]
    assert source == original and db.conn.total_changes == changes
    assert admission.project_source_evidence(db, projected, evidence_target=source["evidence_target"]) == projected
    for table, rows in history.items():
        assert [dict(row) for row in db.fetchall("SELECT * FROM " + table)] == rows


@pytest.mark.parametrize("defect", ["missing", "foreign_paper", "foreign_section", "unreviewed", "missing_review",
                                    "changed_claim", "changed_text", "changed_bytes", "changed_target", "foreign_round"])
def test_projection_rejects_unbound_or_changed_evidence(research, monkeypatch, defect):
    db, _, _ = research
    source = reviewed_source(db)
    target = deepcopy(source["evidence_target"])
    if defect == "missing":
        source["evidence_ids"].append("missing")
    elif defect == "foreign_paper":
        db.execute("UPDATE evidence SET paper_id='p' WHERE evidence_id='source-0'")
    elif defect == "foreign_section":
        db.execute("UPDATE evidence SET section_id='other-1' WHERE evidence_id='source-0'")
    elif defect == "unreviewed":
        db.execute("UPDATE evidence SET review_status='not_reviewed' WHERE evidence_id='source-0'")
    elif defect == "missing_review":
        db.execute("DROP TRIGGER IF EXISTS immutable_events_delete")
        db.execute("DELETE FROM events WHERE kind='review_recorded' AND reference='source-1'")
    elif defect == "changed_claim":
        db.execute("UPDATE evidence SET claim='Changed scientific proposition' WHERE evidence_id='source-1'")
    elif defect == "changed_text":
        db.execute("UPDATE sections SET text='Changed source content' WHERE section_id='other-2'")
    elif defect == "changed_bytes":
        db.execute("UPDATE papers SET raw_sha256='changed' WHERE paper_id='other'")
    elif defect == "changed_target":
        source["evidence_target"] = {**target, "atom_id": "other-target"}
    else:
        monkeypatch.setattr(admission, "processing_scope", lambda conn: "round-other")
    db.conn.commit()
    with pytest.raises(FrameworkError) as error:
        admission.project_source_evidence(db, source, evidence_target=target)
    assert error.value.code == "evidence_source_invalid"
