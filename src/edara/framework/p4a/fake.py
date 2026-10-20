"""Deterministic P4a judge for tests and CLI smoke runs."""
from __future__ import annotations

import json


def _weak_set(label: str) -> set[str]:
    return {
        "no_evidence": {"dat-02", "ana-02", "trc-01"},
        "no_validation": {"val-01", "val-02"},
        "no_unknowns": {"dat-02", "trc-01"},
        "vague_idea": {"prb-01", "ana-02"},
        "overclaim": {"ana-01", "ana-02"},
    }.get(label, set())


def heuristic_judge(prompt: str) -> dict:
    data = json.loads(prompt)
    label = data.get("variant", {}).get("label", "")
    criteria = data.get("rubric", [])
    weak = _weak_set(label)
    ratings = []
    for item in criteria:
        criterion_id = item["criterion_id"]
        ratings.append({
            "criterion_id": criterion_id,
            "level": "major_gap" if criterion_id in weak else "stage_adequate",
            "note": "fixture judge",
            "evidence_ids": [],
        })
    return {"verdict": "incomplete" if weak else "accepted", "ratings": ratings,
            "reason": "deterministic fixture judge"}
