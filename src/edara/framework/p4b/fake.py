"""Deterministic P4b baseline/judge fixtures."""
from __future__ import annotations

import json


def heuristic_generate(prompt: str) -> dict:
    data = json.loads(prompt)
    ids = [item["evidence_id"] for item in data.get("evidence", [])][:2]
    return {
        "title": "Baseline fixture proposal",
        "problem": "A sufficiently detailed problem statement from the baseline.",
        "gap": data.get("gap") or "A sufficiently detailed gap statement.",
        "idea": data.get("idea") or "A sufficiently detailed idea statement.",
        "method": data.get("method") or ["Do a thing."],
        "validation": data.get("validation") or ["Compare against a baseline; if the difference disappears, the claim is falsified."],
        "risks": ["Baseline risk."],
        "unknowns": ["No experiment has been run."],
        "claims": [{"section": "problem", "text": "A baseline claim with a source.",
                     "evidence_ids": ids[:1]}],
    }


def heuristic_judge(prompt: str) -> dict:
    return {"winner": "A", "scores": {"A": 4, "B": 3}, "reason": "deterministic fixture judge"}
