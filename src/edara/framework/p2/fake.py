"""Deterministic P2 fixture clients; no paid calls."""
from __future__ import annotations

import json


def ensure_fixture_contract(db):
    """Create the explicit offline-fixture topic, never a live fallback."""
    from ..topic.contract import active, freeze
    from ..topic.models import QueryDirection, TopicBrief

    contract = active(db)
    if contract is not None:
        return contract
    brief = TopicBrief(
        topic="Offline cross-paper fixture research",
        research_questions=("Does the declared intervention change the held-out fixture outcome?",),
        query_directions=(QueryDirection(name="fixture", queries=("fixture evidence",)),),
    )
    return freeze(db, brief, user_topic=brief.topic)


def _data(prompt: str) -> dict:
    return json.loads(prompt)


def _evidence(data: dict) -> list[dict]:
    return data.get("evidence", [])


def heuristic_canonical(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    if len(evidence) < 2:
        return {"mechanisms": [], "conditions": []}
    first, second = evidence[0], evidence[1]
    return {
        "mechanisms": [
            {"canonical": f"Mechanism from {first['paper_id']}", "aliases": ["fixture mechanism"],
             "evidence_ids": [first["evidence_id"], second["evidence_id"]]},
            {"canonical": "Shared multi-view supervision", "aliases": ["supervision"],
             "evidence_ids": [first["evidence_id"]]},
        ],
        "conditions": [
            {"key": "held-out-scene", "normalized": "Evaluation on a held-out scene or prompt set.",
             "evidence_ids": [first["evidence_id"], second["evidence_id"]]},
            {"key": "training-scale", "normalized": "The training scale used by the field.",
             "evidence_ids": [first["evidence_id"]]},
        ],
    }


def heuristic_cross(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    by_paper: dict[str, list[dict]] = {}
    for item in evidence:
        by_paper.setdefault(item["paper_id"], []).append(item)
    papers = list(by_paper)
    if len(papers) < 2:
        return {"edges": []}
    a, b = by_paper[papers[0]][0], by_paper[papers[1]][0]
    return {"edges": [
        {"src_evidence": a["evidence_id"], "dst_evidence": b["evidence_id"], "relation": "extends",
         "reason": "Fixture cross-paper bridge for P2 control-flow testing.", "conditions": ["held-out-scene"]},
        {"src_evidence": b["evidence_id"], "dst_evidence": a["evidence_id"], "relation": "bounds",
         "reason": "Fixture reverse boundary for P2 control-flow testing.", "conditions": ["training-scale"]},
    ]}


def heuristic_p2_gaps(prompt: str) -> dict:
    data = _data(prompt)
    evidence = _evidence(data)
    by_paper: dict[str, list[dict]] = {}
    for item in evidence:
        by_paper.setdefault(item["paper_id"], []).append(item)
    papers = list(by_paper)
    if len(papers) < 2:
        return {"gaps": []}
    ids = [by_paper[papers[0]][0]["evidence_id"], by_paper[papers[1]][0]["evidence_id"]]
    return {"gaps": [
        {"motif": "missing_bridge", "claim": "The corpus has no shared held-out test of the two mechanisms.",
         "evidence_ids": ids, "mechanism_ids": [], "conditions": ["held-out-scene"],
         "reason": "Fixture gap one across two papers."},
        {"motif": "transfer_gap", "claim": "The corpus does not test whether the first mechanism transfers to the second setting.",
         "evidence_ids": ids, "mechanism_ids": [], "conditions": ["training-scale"],
         "reason": "Fixture gap two across two papers."},
    ]}


def heuristic_p2_ideas(prompt: str) -> dict:
    data = _data(prompt)
    gaps = data.get("gaps", [])
    evidence = _evidence(data)
    if not gaps or not evidence:
        return {"ideas": []}
    ids = [item["evidence_id"] for item in evidence[:2]]
    result = {"ideas": [
        {"title": "Cross-paper boundary transfer", "gap_id": gaps[0]["gap_id"], "operator": "transfer",
         "mechanism": "Apply the first paper mechanism to the second paper's held-out setting.",
         "prediction": "The transfer improves the held-out metric over the source-only baseline.",
         "falsifier": "The transfer does not improve the held-out metric.", "evidence_ids": ids,
         "mechanism_ids": []},
        {"title": "Shared bridge measurement", "gap_id": gaps[0]["gap_id"], "operator": "measurement",
         "mechanism": "Measure a shared bridge variable across both paper settings.",
         "prediction": "The bridge variable predicts the cross-paper difference.",
         "falsifier": "The bridge variable has no predictive relation.", "evidence_ids": ids,
         "mechanism_ids": []},
        {"title": "Conflict-resolving ablation", "gap_id": gaps[1]["gap_id"] if len(gaps) > 1 else gaps[0]["gap_id"],
         "operator": "resolve_conflict", "mechanism": "Run an ablation that separates the two conflicting explanations.",
         "prediction": "The ablation isolates which mechanism explains the reported effect.",
         "falsifier": "Both explanations survive the ablation unchanged.", "evidence_ids": ids,
         "mechanism_ids": []},
    ]}
    contract = data.get("topic_contract") or {}
    rq_ids = contract.get("scope_rq_ids") or contract.get("rq_ids") or []
    for idea in result["ideas"]:
        idea["rq_ids"] = rq_ids
    return result


def heuristic_p2_critic(prompt: str) -> dict:
    return {"verdict": "accepted_with_limits",
            "scores": {"novelty": 3, "grounding": 4, "testability": 4, "specificity": 3},
            "findings": [{"code": "fixture_critic", "message": "Deterministic P2 fixture review; not scientific."}],
            "reason": "Fixture review only."}


def heuristic_p2_method_critic(prompt: str) -> dict:
    return {"verdict": "accepted_with_limits", "scores": {"support": 4, "feasibility": 3, "falsifiability": 4},
            "findings": [{"code": "fixture_method_review", "message": "Deterministic P2 fixture method review."}],
            "reason": "Fixture method review only."}


def heuristic_p2_method(prompt: str) -> dict:
    return {"methods": [{
        "title": "Fixture cross-paper validation",
        "steps": ["Select a held-out scene from the second paper.",
                  "Apply the first paper mechanism without retuning on the held-out scene.",
                  "Compare against the reported source-only baseline."],
        "validation": ["Metric: held-out relevancy or segmentation accuracy.",
                       "Falsifier: no improvement over the source-only baseline."],
        "risks": ["The two papers may not share a comparable evaluation protocol."],
        "required_evidence": [],
    }]}
