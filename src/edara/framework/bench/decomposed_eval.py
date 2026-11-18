"""Decomposed, position-debiased pairwise evaluation over exported E-DARA research cards.

This module projects immutable stage payloads (`idea`, `method`, `proposal`,
`experiment_plan`) into comparable cards and aggregates bidirectional (`A_vs_B`
and `B_vs_A`) judgments without modifying the main Policy/Review ledger.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Literal, Sequence

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import digest

SCHEMA_VERSION = "decomposed-pairwise-eval/v1"
DIMENSIONS: tuple[str, ...] = (
    "grounding",
    "testability",
    "falsifiability",
    "decisive_metric",
    "non_obviousness",
)
Choice = Literal["A", "B", "tie"]

SYSTEM_PROMPT = """You compare two scientific research candidates (Candidate A vs Candidate B) on a shared task.
Judge purely from the supplied topic/reference packet and candidate cards across five orthogonal dimensions:
1. grounding: Claims cite supplied context or mark unverified external references honestly without hindsight.
2. testability: Concrete operational steps, controls, and conditions can run as specified.
3. falsifiability: Clear, non-degenerate criteria can refute the hypothesis rather than only confirming it.
4. decisive_metric: Primary outcome, contrasts, and decision thresholds discriminate the claim from alternative explanations.
5. non_obviousness: Genuine scientific insight or mechanism beyond trivial surface rewording.

Return strict JSON only:
{"dimensions":{"grounding":"A|B|tie","testability":"A|B|tie","falsifiability":"A|B|tie","decisive_metric":"A|B|tie","non_obviousness":"A|B|tie"},"overall":"A|B|tie","rationale":"..."}."""


class DecomposedJudgment(Contract):
    dimensions: dict[str, Choice]
    overall: Choice
    rationale: str = Field(min_length=3)


def _as_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = " ".join(value.split())
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_as_lines(item))
        return out
    if isinstance(value, dict):
        return [json.dumps(value, ensure_ascii=False, sort_keys=True)]
    return [str(value)]


def project_artifact_card(
    kind: str,
    payload: dict[str, Any],
    *,
    case_id: str = "",
    label: str = "",
) -> dict[str, Any]:
    """Normalize any supported stage payload into a stage-faithful comparison card."""
    if kind not in {"idea", "method", "proposal", "experiment_plan"}:
        raise FrameworkError("benchmark_evaluation_invalid", f"Unsupported card artifact kind: {kind!r}")
    if not isinstance(payload, dict) or not payload:
        raise FrameworkError("benchmark_evaluation_invalid", "Artifact payload must be a non-empty mapping")

    if kind == "idea":
        exp = payload.get("experiment") or {}
        controls = _as_lines(exp.get("baseline")) or _as_lines(exp.get("conditions"))
        return {
            "kind": kind,
            "case_id": case_id,
            "label": label,
            "title": str(payload.get("title") or ""),
            "hypothesis": " ".join(_as_lines(payload.get("prediction") or exp.get("hypothesis"))),
            "mechanism": " ".join(_as_lines(payload.get("mechanism"))),
            "design_summary": " ".join(_as_lines(exp.get("manipulation") or payload.get("operator"))),
            "controls": controls,
            "metrics": _as_lines(exp.get("primary_outcome")),
            "falsification": " ".join(_as_lines(payload.get("falsifier"))),
            "alternative_explanations": [],
            "limitations": [],
        }

    if kind == "method":
        return {
            "kind": kind,
            "case_id": case_id,
            "label": label,
            "title": str(payload.get("title") or ""),
            "hypothesis": "",
            "mechanism": " ".join(_as_lines(payload.get("steps"))),
            "design_summary": " ".join(_as_lines(payload.get("steps"))),
            "controls": _as_lines(payload.get("validation")),
            "metrics": _as_lines(payload.get("validation")),
            "falsification": "",
            "alternative_explanations": [],
            "limitations": _as_lines(payload.get("risks")),
        }

    if kind == "proposal":
        return {
            "kind": kind,
            "case_id": case_id,
            "label": label,
            "title": str(payload.get("title") or ""),
            "hypothesis": " ".join(_as_lines(payload.get("idea"))),
            "mechanism": " ".join(_as_lines(payload.get("method"))),
            "design_summary": " ".join(_as_lines(payload.get("problem")) + _as_lines(payload.get("gap"))),
            "controls": _as_lines(payload.get("validation")),
            "metrics": _as_lines(payload.get("validation")),
            "falsification": "",
            "alternative_explanations": [],
            "limitations": _as_lines(payload.get("risks")) + _as_lines(payload.get("unknowns")),
        }

    analysis = payload.get("analysis") or {}
    return {
        "kind": kind,
        "case_id": case_id,
        "label": label,
        "title": str(payload.get("objective") or ""),
        "hypothesis": " ".join(_as_lines(payload.get("hypothesis"))),
        "mechanism": " ".join(_as_lines(payload.get("objective"))),
        "design_summary": " ".join(_as_lines(payload.get("sampling_plan")) + _as_lines(payload.get("protocol"))),
        "controls": _as_lines(payload.get("conditions")),
        "metrics": _as_lines(analysis.get("metrics") if isinstance(analysis, dict) else [])
        + _as_lines(payload.get("decision_rules")),
        "falsification": " ".join(_as_lines(payload.get("falsification")) + _as_lines(payload.get("stop_conditions"))),
        "alternative_explanations": _as_lines(payload.get("alternative_explanations")),
        "limitations": _as_lines(payload.get("limitations")),
    }


def _strip_identity(card: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in card.items() if k not in {"label", "arm"}}


def build_pairwise_prompts(
    card_a: dict[str, Any],
    card_b: dict[str, Any],
    *,
    topic: str = "",
    reference_context: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build forward (A_vs_B) and position-swapped (B_vs_A) evaluation payloads."""
    a_clean = _strip_identity(card_a)
    b_clean = _strip_identity(card_b)
    forward = {
        "direction": "A_vs_B",
        "system": SYSTEM_PROMPT,
        "user": json.dumps(
            {
                "topic": topic,
                "reference_context": reference_context,
                "candidate_A": a_clean,
                "candidate_B": b_clean,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    }
    reversed_swap = {
        "direction": "B_vs_A",
        "system": SYSTEM_PROMPT,
        "user": json.dumps(
            {
                "topic": topic,
                "reference_context": reference_context,
                "candidate_A": b_clean,
                "candidate_B": a_clean,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    }
    return forward, reversed_swap


def parse_pairwise_judgment(raw: dict[str, Any]) -> DecomposedJudgment:
    if not isinstance(raw, dict):
        raise FrameworkError("benchmark_evaluation_invalid", "Pairwise judge output must be a JSON object")
    parsed = DecomposedJudgment.model_validate(raw)
    if set(parsed.dimensions) != set(DIMENSIONS):
        raise FrameworkError(
            "benchmark_evaluation_invalid",
            f"Pairwise judgment must score exact dimensions {DIMENSIONS}, got {sorted(parsed.dimensions)}",
        )
    return parsed


def _flip_choice(choice: Choice) -> Choice:
    if choice == "A":
        return "B"
    if choice == "B":
        return "A"
    return "tie"


def aggregate_bidirectional(
    forward_raw: dict[str, Any],
    reversed_raw: dict[str, Any],
) -> dict[str, Any]:
    """Debias A_vs_B and B_vs_A judgments into per-dimension & overall consensus."""
    fwd = parse_pairwise_judgment(forward_raw)
    rev = parse_pairwise_judgment(reversed_raw)

    dim_outcomes: dict[str, dict[str, Any]] = {}
    score_sum_delta = 0.0
    for dim in DIMENSIONS:
        left = fwd.dimensions[dim]
        right_mapped = _flip_choice(rev.dimensions[dim])
        if left == right_mapped:
            if left == "A":
                outcome, delta = "win", 1.0
            elif left == "B":
                outcome, delta = "loss", -1.0
            else:
                outcome, delta = "tie", 0.0
        elif "tie" in {left, right_mapped}:
            non_tie = left if right_mapped == "tie" else right_mapped
            if non_tie == "A":
                outcome, delta = "win", 0.5
            else:
                outcome, delta = "loss", -0.5
        else:
            outcome, delta = "unresolved", 0.0
        score_sum_delta += delta
        dim_outcomes[dim] = {
            "forward": left,
            "reversed_mapped": right_mapped,
            "outcome": outcome,
            "delta": delta,
        }

    overall_left = fwd.overall
    overall_right_mapped = _flip_choice(rev.overall)
    if overall_left == overall_right_mapped:
        overall = {"A": "win", "B": "loss", "tie": "tie"}[overall_left]
    elif "tie" in {overall_left, overall_right_mapped}:
        non_tie = overall_left if overall_right_mapped == "tie" else overall_right_mapped
        overall = "win" if non_tie == "A" else "loss"
    else:
        overall = "unresolved"

    return {
        "schema_version": SCHEMA_VERSION,
        "overall": overall,
        "score_sum_delta": score_sum_delta,
        "dimensions": dim_outcomes,
        "forward_rationale": fwd.rationale,
        "reversed_rationale": rev.rationale,
    }


def evaluate_pair(
    card_a: dict[str, Any],
    card_b: dict[str, Any],
    judge_fn: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    topic: str = "",
    reference_context: str = "",
) -> dict[str, Any]:
    """Run position-debiased pairwise evaluation via a caller-supplied judge callable."""
    forward, reversed_swap = build_pairwise_prompts(
        card_a, card_b, topic=topic, reference_context=reference_context
    )
    fwd_raw = judge_fn(forward)
    rev_raw = judge_fn(reversed_swap)
    consensus = aggregate_bidirectional(fwd_raw, rev_raw)
    return {
        **consensus,
        "case_id": card_a.get("case_id") or card_b.get("case_id") or "",
        "kind": card_a.get("kind") or card_b.get("kind") or "",
        "pair_sha256": digest({"card_a": card_a, "card_b": card_b, "topic": topic}),
    }


def summarize_cohort(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate win/loss/tie/unresolved counts, net_wins, and per-dimension deltas."""
    counts = {"win": 0, "loss": 0, "tie": 0, "unresolved": 0}
    dim_totals = {dim: 0.0 for dim in DIMENSIONS}
    total_score_delta = 0.0
    n = len(results)
    for item in results:
        outcome = item.get("overall", "unresolved")
        counts[outcome if outcome in counts else "unresolved"] += 1
        total_score_delta += float(item.get("score_sum_delta") or 0.0)
        dims = item.get("dimensions") or {}
        for dim in DIMENSIONS:
            dim_totals[dim] += float((dims.get(dim) or {}).get("delta") or 0.0)
    resolved = counts["win"] + counts["loss"] + counts["tie"]
    return {
        "schema_version": SCHEMA_VERSION,
        "total": n,
        "resolved": resolved,
        **counts,
        "net_wins": round((counts["win"] - counts["loss"]) / n, 6) if n else 0.0,
        "mean_score_sum_delta": round(total_score_delta / n, 6) if n else 0.0,
        "dimension_mean_deltas": {dim: round(dim_totals[dim] / n, 6) if n else 0.0 for dim in DIMENSIONS},
    }
