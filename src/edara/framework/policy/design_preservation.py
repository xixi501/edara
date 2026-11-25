"""Deterministic zero-LLM design-preservation and hard-spec checks for authored artifacts.

Active under research-design/v4 (or explicit design-preservation/v1), raising
correctable=True task_contract diagnostics so bounded local correction repairs
citation drops, mechanism erosion, single-source tunnel vision, compute ceiling
overruns, and degenerate non-quantitative falsifiers without deadlocking.
"""
from __future__ import annotations

import re
from typing import Any

from ..domain.contracts import FrameworkError
from ..research.review_changes import PRESERVATION_PROTOCOL, check_design_preservation

PROTOCOL = PRESERVATION_PROTOCOL

_GPU_CEILING_PATTERNS = (
    re.compile(
        r"(?i)(?:<=|≤|at\s+most|within|under|no\s+more\s+than|max(?:imum)?(?:\s+of)?|"
        r"budget(?:\s+of)?|cap(?:ped)?\s+at)\s*(\d+(?:\.\d+)?)\s*gpu[-\s]*hours?\b"
    ),
    re.compile(
        r"(?i)\b(\d+(?:\.\d+)?)\s*gpu[-\s]*hours?\s*(?:ceiling|limit|budget|cap|maximum|max)\b"
    ),
)

_QUANT_RULE_RE = re.compile(
    r"(?i)(?:[<>]=?|≤|≥|±|\bp\s*[<≤=]\s*0?\.\d+"
    r"|\b\d+(?:\.\d+)?\s*(?:%|pp|x|fold|ms|s|sec|seconds?|min|hours?|gb|mb|mib|gib|"
    r"points?|bits?|tokens?|ppl|perplexity|std|sd|se|ci)\b"
    r"|\b(?:at\s+least|at\s+most|exceeds?|below|above|within|less\s+than|greater\s+than|"
    r"drop\s+of|gain\s+of|loss\s+of|margin\s+of|factor\s+of|ratio\s+of)\s+[-+]?\d+(?:\.\d+)?)"
)

_CONTENT_STOPWORDS = frozenset({
    "about", "above", "across", "after", "against", "also", "among", "analysis",
    "because", "before", "below", "between", "both", "cannot", "compare", "compared",
    "condition", "conditions", "control", "controls", "data", "dataset", "datasets",
    "decision", "design", "does", "during", "each", "effect", "evaluation", "experiment",
    "experimental", "from", "have", "into", "less", "metric", "metrics", "method",
    "model", "models", "more", "most", "must", "only", "other", "over", "plan",
    "proposed", "protocol", "result", "results", "rule", "rules", "same", "should",
    "show", "shows", "than", "that", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "under", "using", "when", "where", "which",
    "while", "with", "within", "without", "would",
})


def _preservation_error(message: str, *, path: str, allowed: list[Any], actual: Any) -> FrameworkError:
    error = FrameworkError("design_preservation_violated", message)
    error.diagnostics = {
        "classification": "task_contract",
        "correctable": True,
        "failures": [{
            "field_path": path,
            "expected": allowed,
            "actual": actual,
            "correctable": True,
            "allowed_changes": ["preserve_core_mechanism_citations_and_quantitative_bounds"],
        }],
        "next_action": "correct_draft_within_original_packet",
    }
    return error


def _cited_evidence_ids(kind: str, payload: dict[str, Any]) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    refs: set[str] = set()
    if kind == "idea":
        refs.update(x for x in (payload.get("evidence_ids") or ()) if isinstance(x, str) and x)
    elif kind == "method":
        refs.update(x for x in (payload.get("required_evidence") or ()) if isinstance(x, str) and x)
        refs.update(x for x in (payload.get("evidence_ids") or ()) if isinstance(x, str) and x)
    elif kind == "proposal":
        refs.update(x for x in (payload.get("evidence_ids") or ()) if isinstance(x, str) and x)
        for claim in payload.get("claims") or ():
            if isinstance(claim, dict):
                refs.update(x for x in (claim.get("evidence_ids") or ()) if isinstance(x, str) and x)
    return refs


def _mechanism_text_length(kind: str, payload: dict[str, Any]) -> int:
    if not isinstance(payload, dict):
        return 0
    if kind == "idea":
        return len(str(payload.get("mechanism") or "").strip())
    if kind == "method":
        return sum(len(str(s).strip()) for s in (payload.get("steps") or ()) if str(s).strip())
    if kind == "proposal":
        return sum(len(str(s).strip()) for s in (payload.get("method") or ()) if str(s).strip())
    return 0


def extract_gpu_hour_ceiling(topic: dict[str, Any] | None) -> float | None:
    if not isinstance(topic, dict):
        return None
    texts: list[str] = []
    for key in ("user_constraints", "constraints"):
        val = topic.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    texts.append(item["text"])
        elif isinstance(val, str):
            texts.append(val)
    ceilings: list[float] = []
    for text in texts:
        for pat in _GPU_CEILING_PATTERNS:
            for match in pat.finditer(text):
                try:
                    value = float(match.group(1))
                except ValueError:
                    continue
                if value > 0:
                    ceilings.append(value)
    return min(ceilings) if ceilings else None


def _declared_gpu_hours(resource_requirements: Any) -> tuple[float, list[float]]:
    if not isinstance(resource_requirements, dict):
        return 0.0, []
    compute = resource_requirements.get("compute")
    if not isinstance(compute, (list, tuple)):
        return 0.0, []
    entries: list[float] = []
    for item in compute:
        if not isinstance(item, dict):
            continue
        raw = None
        minimum = item.get("minimum")
        if isinstance(minimum, dict) and minimum.get("gpu_hours") is not None:
            raw = minimum.get("gpu_hours")
        elif item.get("gpu_hours") is not None:
            raw = item.get("gpu_hours")
        if raw is not None:
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if val >= 0:
                entries.append(val)
    return (sum(entries), entries)


def _content_tokens(text: str) -> set[str]:
    return {
        tok for tok in re.findall(r"[a-z0-9]{4,}", (text or "").lower())
        if tok not in _CONTENT_STOPWORDS
    }


def validate_preservation(kind: str, payload: dict[str, Any], packet: dict[str, Any]) -> None:
    """Enforce deterministic anchor preservation and v4 hard-spec structural invariants."""
    from ..research.rubrics import PREFLIGHT_PROTOCOL

    oversight = packet.get("design_oversight_protocol")
    grounded_v4 = oversight == "research-design/v4" or bool(packet.get("strict_design_preservation"))
    preserve_active = (
        grounded_v4
        or packet.get("design_preservation_protocol") == PROTOCOL
        or (packet.get("authoring_rubrics") or {}).get("protocol") == PREFLIGHT_PROTOCOL
    )
    if not preserve_active:
        return

    allow_scope = bool(packet.get("reopen_source"))
    exempt_emergency = bool(
        packet.get("plan_completion")
        or packet.get("source_recovery")
        or packet.get("external_limit_confirmation")
    )

    if packet.get("target") is not None and not exempt_emergency:
        allowed_gap_ids = {
            item["id"] for item in (packet.get("materials") or ())
            if isinstance(item, dict) and item.get("kind") == "gap" and item.get("id")
        }
        preservation = check_design_preservation(
            kind,
            packet["target"],
            payload,
            allow_scope_change=allow_scope,
            allowed_gap_ids=allowed_gap_ids or None,
        )
        if not preservation["preserved"]:
            detail = (preservation["removed_anchors"] + preservation["introduced_regressions"])[0]
            raise _preservation_error(
                detail["reason"],
                path=detail.get("field") or kind,
                allowed=["preserve_existing_anchors_without_new_regressions"],
                actual=preservation,
            )

    if not grounded_v4 or exempt_emergency:
        return

    permitted_map: dict[str, str] = {}
    for entry in packet.get("evidence") or ():
        if isinstance(entry, dict) and isinstance(entry.get("evidence_id"), str) and entry["evidence_id"]:
            permitted_map[entry["evidence_id"]] = str(entry.get("paper_id") or "")
    permitted_ids = set(permitted_map)

    # 1. Revision citation & mechanism anti-erosion on Idea / Method / Proposal
    if packet.get("target") is not None and not allow_scope and kind in {"idea", "method", "proposal"}:
        base = packet["target"]
        parent_eids = _cited_evidence_ids(kind, base) & permitted_ids
        cand_eids = _cited_evidence_ids(kind, payload) & permitted_ids
        cite_field = "evidence_ids" if kind == "idea" else ("required_evidence" if kind == "method" else "claims")
        if parent_eids:
            retained = len(cand_eids & parent_eids)
            if not cand_eids or (retained * 2 < len(parent_eids) and len(cand_eids) < len(parent_eids)):
                raise _preservation_error(
                    f"Revision dropped too many valid parent evidence anchors ({retained}/{len(parent_eids)} retained); "
                    "retain core evidence anchors or replace with at least as many admitted nearest-work citations.",
                    path=cite_field,
                    allowed=sorted(parent_eids),
                    actual=sorted(cand_eids),
                )
        base_len = _mechanism_text_length(kind, base)
        cand_len = _mechanism_text_length(kind, payload)
        min_floor = 80 if kind == "idea" else 120
        mech_field = "mechanism" if kind == "idea" else ("steps" if kind == "method" else "method")
        if base_len >= min_floor and cand_len < int(base_len * 0.55):
            raise _preservation_error(
                f"Core {mech_field} specification collapsed from {base_len} to {cand_len} chars (<55% of base); "
                "preserve concrete algorithmic/mathematical mechanism specificity instead of eroding into generic prose.",
                path=mech_field,
                allowed=[f"min_chars>={int(base_len * 0.55)}"],
                actual={"base_chars": base_len, "candidate_chars": cand_len},
            )

    # 2. Multi-paper nearest-work grounding on Method and Proposal when >=2 papers are in packet
    if kind in {"method", "proposal"}:
        supplied_papers = {pid for pid in permitted_map.values() if pid}
        if len(supplied_papers) >= 2:
            cited_eids = _cited_evidence_ids(kind, payload) & permitted_ids
            cited_papers = {permitted_map[eid] for eid in cited_eids if permitted_map.get(eid)}
            if len(cited_papers) < 2:
                by_paper: dict[str, list[str]] = {}
                for eid, pid in sorted(permitted_map.items()):
                    if pid:
                        by_paper.setdefault(pid, []).append(eid)
                cite_field = "required_evidence" if kind == "method" else "claims"
                raise _preservation_error(
                    f"{kind.capitalize()} cites evidence from {len(cited_papers)} paper(s), but the packet supplies "
                    f"{len(supplied_papers)} distinct papers; cite evidence from at least 2 distinct paper_ids "
                    f"in {cite_field} to anchor both foundational premises and nearest-work contrast.",
                    path=cite_field,
                    allowed=[{"min_distinct_papers": 2, "available_by_paper": {k: v[:6] for k, v in by_paper.items()}}],
                    actual={"cited_papers": sorted(cited_papers), "cited_evidence_ids": sorted(cited_eids)},
                )

    # 3. ExperimentPlan GPU-hour ceiling & quantitative contrasting falsification
    if kind == "experiment_plan":
        ceiling = extract_gpu_hour_ceiling(packet.get("topic"))
        if ceiling is not None:
            total_gpu_h, entries = _declared_gpu_hours(payload.get("resource_requirements"))
            if any(val > ceiling for val in entries) or total_gpu_h > ceiling:
                raise _preservation_error(
                    f"Declared resource_requirements compute GPU-hours (total={total_gpu_h}, entries={entries}) "
                    f"exceed explicit user ceiling of {ceiling} GPU-hours; adjust schedule/sample size to fit total compute budget.",
                    path="resource_requirements",
                    allowed=[f"total_gpu_hours<={ceiling}"],
                    actual={"total_gpu_hours": total_gpu_h, "entries": entries, "ceiling_gpu_hours": ceiling},
                )
        falsification = str(payload.get("falsification") or "").strip()
        hypothesis = str(payload.get("hypothesis") or "").strip()
        decision_rules = " ".join(str(r).strip() for r in (payload.get("decision_rules") or ()) if str(r).strip())
        if not _QUANT_RULE_RE.search(falsification):
            raise _preservation_error(
                "ExperimentPlan falsification must specify an explicit quantitative comparator, statistical threshold, "
                "or measurable bound (e.g., '<= X%', 'p >= 0.05', 'drop of >= Y pp') that refutes the hypothesis.",
                path="falsification",
                allowed=["quantitative_comparator_or_statistical_threshold"],
                actual=falsification[:240],
            )
        if not _QUANT_RULE_RE.search(decision_rules):
            raise _preservation_error(
                "ExperimentPlan decision_rules must specify explicit quantitative comparators or statistical thresholds.",
                path="decision_rules",
                allowed=["quantitative_comparator_or_statistical_threshold"],
                actual=decision_rules[:240],
            )
        h_toks = _content_tokens(hypothesis)
        f_toks = _content_tokens(falsification)
        if h_toks and f_toks:
            jaccard = len(h_toks & f_toks) / len(h_toks | f_toks)
            if jaccard >= 0.68:
                raise _preservation_error(
                    f"ExperimentPlan falsification overlaps too heavily with hypothesis (content Jaccard={jaccard:.2f} >= 0.68); "
                    "state distinct concrete failure/null conditions and contrasting outcome bounds rather than mirroring hypothesis wording.",
                    path="falsification",
                    allowed=["content_word_jaccard_with_hypothesis<0.68"],
                    actual={"jaccard": round(jaccard, 3)},
                )
