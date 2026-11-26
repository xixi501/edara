"""System-built review packets.

The reviewer must never receive the full TopicContract or an unprojected
artifact. Only the questions in this packet are in scope.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import Field

from .contracts import Contract

BLIND_STRIP_KEYS = frozenset({
    "out_of_scope",
    "out_of_scope_rq_ids",
    "author_profile",
    "author_id",
    "author_family",
    "author_model_family",
    "cost",
    "cost_microusd",
    "held_microusd",
    "budget_microusd",
    "prior_votes",
    "review_ids",
    "prior_reviews",
    "reviewer_votes",
    "author_defense",
    "author_self_defense",
    "self_defense",
    "author_notes",
    "author_rebuttal",
    "author_response",
    "sibling_drafts",
    "sibling_candidates",
    "sibling_scores",
    "sibling_versions",
    "elo_scores",
    "elo_rating",
})


class ReviewQuestion(Contract):
    rq_id: str
    question: str


class ReviewPacket(Contract):
    packet_id: str
    target_kind: str
    topic: str
    scope_statement: str
    primary_questions: tuple[ReviewQuestion, ...]
    supporting_questions: tuple[ReviewQuestion, ...]
    artifact: dict
    allowed_rq_ids: tuple[str, ...]
    rubric: tuple[dict, ...] = ()


def _filter_artifact(value: Any, allowed: set[str]) -> Any:
    # Database JSON columns must be decoded before scope projection.
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return _filter_artifact(json.loads(value), allowed)
        except (ValueError, TypeError):
            return value
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in BLIND_STRIP_KEYS:
                continue
            if key in {"rq_ids", "rq_coverage", "experiment_json"} and isinstance(item, str):
                try:
                    item = json.loads(item)
                except ValueError:
                    pass
            if key == "rq_ids" and isinstance(item, (list, tuple)):
                result[key] = [rq for rq in item if rq in allowed]
            elif key == "rq_coverage" and isinstance(item, dict):
                result[key] = {rq: level for rq, level in item.items() if rq in allowed}
            elif key.startswith("rq-") and key not in allowed:
                continue
            elif key == "primary_rq_id" and item not in allowed:
                continue
            else:
                result[key] = _filter_artifact(item, allowed)
        return result
    if isinstance(value, list):
        return [_filter_artifact(item, allowed) for item in value]
    return value


def strip_blind_metadata(value: Any) -> Any:
    """Recursively strip author identity, cost, prior votes, self-defense, and sibling data."""
    if isinstance(value, dict):
        return {k: strip_blind_metadata(v) for k, v in value.items() if k not in BLIND_STRIP_KEYS}
    if isinstance(value, list):
        return [strip_blind_metadata(item) for item in value]
    if isinstance(value, tuple):
        return tuple(strip_blind_metadata(item) for item in value)
    return value


def project(contract, artifact: dict, *, kind: str,
            rubric: tuple[dict, ...] = ()) -> ReviewPacket:
    scope = tuple(contract.scope_rq_ids or contract.rq_ids)
    questions = dict(zip(contract.rq_ids, contract.brief.research_questions))
    primary = tuple(ReviewQuestion(rq_id=rq, question=questions.get(rq, ""))
                    for rq in (contract.primary_rq_ids or scope[:1]))
    supporting = tuple(ReviewQuestion(rq_id=rq, question=questions.get(rq, ""))
                       for rq in scope if rq not in {q.rq_id for q in primary})
    projected = _filter_artifact(artifact, set(scope))
    clean_rubric = tuple(strip_blind_metadata(item) for item in rubric)
    packet_id = "packet-" + hashlib.sha256(json.dumps(
        {"kind": kind, "scope": scope, "artifact": projected}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
    return ReviewPacket(
        packet_id=packet_id, target_kind=kind, topic=contract.brief.topic,
        scope_statement="Only the questions in this packet are in scope; do not infer missing questions.",
        primary_questions=primary, supporting_questions=supporting,
        artifact=projected, allowed_rq_ids=scope, rubric=clean_rubric)
