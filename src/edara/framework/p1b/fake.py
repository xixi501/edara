"""Deterministic P1b fixture clients for CLI smoke tests.

These are not scientific generators. They exist so the full P1b control flow
can be exercised without paid calls; real runs use live profiles.
"""
from __future__ import annotations

import json
import re

from .models import WorkItem


class FixtureJsonClient:
    """Dispatch to deterministic fixture functions; no paid call or ledger row."""

    def __init__(self, **handlers):
        self.handlers = handlers

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        handler = self.handlers.get(kind)
        if handler is None:
            raise KeyError(f"No fixture handler for {kind}")
        return handler(user)


def _data(prompt: str) -> dict:
    return json.loads(prompt)


def heuristic_gap(prompt: str) -> dict:
    data = _data(prompt)
    evidence = data.get("evidence", [])
    if len(evidence) < 2:
        return {"gaps": []}
    paper = data.get("paper", {})
    title = paper.get("title", "the paper")
    return {"gaps": [{
        "motif": "unexplored_condition",
        "claim": f"The evidence does not test {title} under a held-out condition or boundary case.",
        "conditions": ["held-out condition"],
        "evidence_ids": [evidence[0]["evidence_id"], evidence[1]["evidence_id"]],
        "search_query": " ".join(re.findall(r"[A-Za-z0-9-]+", title)[:8]),
        "reason": "Fixture gap derived mechanically from the first two admitted evidence items.",
    }]}


def heuristic_ideas(prompt: str) -> dict:
    data = _data(prompt)
    gap = data.get("gap", {})
    evidence = data.get("evidence", [])
    works = data.get("nearest_work", [])
    evidence_ids = [item["evidence_id"] for item in evidence]
    work_ids = [item["work_id"] for item in works]
    return {"ideas": [
        {"title": "Boundary transfer test",
         "operator": "boundary_test",
         "mechanism": "Apply the existing mechanism to a held-out boundary condition and measure whether the reported effect persists.",
         "prediction": "The effect should shrink but remain positive under the held-out condition.",
         "falsifier": "The effect disappears or reverses under the held-out condition.",
         "nearest_work_ids": work_ids[:1], "evidence_ids": evidence_ids[:1]},
        {"title": "Targeted measurement",
         "operator": "measurement",
         "mechanism": "Add a measurement that separates the claimed mechanism from a simpler baseline explanation.",
         "prediction": "The mechanism-specific measurement should move while the baseline measurement stays flat.",
         "falsifier": "Both measurements move together, indicating the mechanism claim is not identified.",
         "nearest_work_ids": work_ids[:1], "evidence_ids": evidence_ids[:1]},
    ]}


def heuristic_critic(prompt: str) -> dict:
    return {"verdict": "accepted_with_limits",
            "scores": {"novelty": 3, "grounding": 4, "testability": 4, "specificity": 3},
            "findings": [{"code": "fixture_review", "message": "Deterministic fixture review; not a scientific judgment."}],
            "reason": "The fixture idea is grounded and falsifiable, but it is not a real scientific review."}


def heuristic_edge_critic(prompt: str) -> dict:
    return {"verdict": "accepted_with_limits",
            "scores": {"support": 4, "specificity": 4},
            "findings": [{"code": "fixture_edge_review", "message": "Deterministic fixture edge review."}],
            "reason": "The fixture relation is mechanically plausible but not scientifically reviewed."}


def heuristic_work(query: str) -> list[WorkItem]:
    return [WorkItem(source="fixture", external_id="fixture-1",
                     title=f"Fixture nearest work for: {query}", authors="Fixture Author",
                     year="2026", url="https://example.invalid/fixture", abstract="Fixture abstract.")]
