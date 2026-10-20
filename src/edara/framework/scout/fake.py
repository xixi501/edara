"""Deterministic Scout fixtures."""
from __future__ import annotations

from ..p1b.models import WorkItem


def heuristic_search(query: str) -> list[WorkItem]:
    stem = " ".join(query.split()[:6])
    return [
        WorkItem(source="arxiv", external_id="fake-2401.00001", title=f"Survey of {stem}",
                 authors="Fixture", year="2024", url="https://arxiv.org/abs/2401.00001",
                 abstract=f"A fixture reference about {stem}."),
        WorkItem(source="arxiv", external_id="fake-2401.00002", title=f"Benchmark for {stem}",
                 authors="Fixture", year="2024", url="https://arxiv.org/abs/2401.00002",
                 abstract=f"A fixture benchmark reference about {stem}."),
    ]
