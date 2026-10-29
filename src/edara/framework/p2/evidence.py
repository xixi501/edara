"""Generic evidence inheritance along the P2 branch ancestry."""
from __future__ import annotations

import json

from ..p1a.db import Database


def _ids(value) -> list[str]:
    try:
        parsed = json.loads(value or "[]")
        return [str(item) for item in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


def ancestry_evidence(db: Database, idea_id: str) -> list[str]:
    idea = db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (idea_id,))
    if idea is None:
        return []
    collected = _ids(idea["evidence_ids"])
    gap = db.fetchone("SELECT evidence_ids FROM p2_gaps WHERE gap_id=?", (idea["gap_id"],))
    if gap:
        collected.extend(_ids(gap["evidence_ids"]))
    branch_id = idea["branch_id"]
    for _ in range(32):
        branch = db.fetchone("SELECT * FROM p2_branches WHERE branch_id=?", (branch_id,))
        if branch is None or not branch["parent_id"]:
            break
        parent = branch["parent_id"]
        parent_branch = db.fetchone("SELECT * FROM p2_branches WHERE branch_id=?", (parent,))
        if parent_branch and parent_branch["artifact_kind"] == "idea":
            parent_idea = db.fetchone("SELECT evidence_ids FROM p2_ideas WHERE idea_id=?",
                                      (parent_branch["artifact_id"],))
            if parent_idea:
                collected.extend(_ids(parent_idea["evidence_ids"]))
            branch_id = parent_branch["branch_id"]
        else:
            entry = db.fetchone("SELECT gap_id FROM p2_entry_points WHERE entry_point_id=?", (parent,))
            if entry:
                parent_gap = db.fetchone("SELECT evidence_ids FROM p2_gaps WHERE gap_id=?", (entry["gap_id"],))
                if parent_gap:
                    collected.extend(_ids(parent_gap["evidence_ids"]))
            break
    valid = {row["evidence_id"] for row in db.fetchall("SELECT evidence_id FROM evidence")}
    return sorted({evidence_id for evidence_id in collected if evidence_id in valid})


def inherit(db: Database, idea_id: str) -> list[str]:
    from .state import head, freeze_artifact
    version = head(db, idea_id)
    inherited = ancestry_evidence(db, idea_id)
    inherited = sorted(set(inherited) | set(version["payload"].get("evidence_ids", [])))
    if inherited:
        freeze_artifact(db, artifact_id=idea_id, kind="idea",
                        payload={**version["payload"], "evidence_ids": inherited},
                        job_id=None, actor="p2-evidence-inheritance",
                        reason="Inherit admitted evidence from candidate ancestry",
                        changed_locations=("evidence_ids",), expected_head=version["version_id"],
                        expected_contract=version["topic_contract_version"])
    return inherited
