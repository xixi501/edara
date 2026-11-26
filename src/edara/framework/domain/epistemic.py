"""Three-tag epistemic separation and grounding enforcement."""
from __future__ import annotations

from collections.abc import Mapping
import re

from .contracts import FrameworkError

EPISTEMIC_TAGS = ("[OBSERVED_DATA]", "[CITED_LITERATURE]", "[INTERPRETATION]")
PROSPECTIVE_STAGES = frozenset({"idea", "method", "proposal", "experiment_plan"})

_OBSERVED_RE = re.compile(r"\[\s*observed[\s_]+data\s*\]", re.IGNORECASE)
_CITED_RE = re.compile(r"\[\s*cited[\s_]+literature\s*\]", re.IGNORECASE)
_INTERPRETATION_RE = re.compile(r"\[\s*interpretation\s*\]", re.IGNORECASE)

_CITATION_REF_FIELDS = (
    "evidence_ids",
    "evidence_refs",
    "required_evidence",
    "supporting_refs",
    "citation_refs",
    "source_refs",
    "evidence_id",
    "source_id",
)
_SUPPORTING_REF_FIELDS = (
    "supporting_refs",
    "evidence_ids",
    "evidence_refs",
    "required_evidence",
    "result_ids",
    "result_refs",
    "citation_refs",
    "source_refs",
    "evidence_id",
    "result_id",
)
_FALSIFICATION_FIELDS = ("falsification", "falsification_link", "falsifier", "falsifiers")


def _extract_refs(obj: Mapping, fields: tuple[str, ...]) -> tuple[bool, set[str]]:
    """Return (has_declared_ref_field, extracted_ids) for a mapping."""
    declared = False
    refs: set[str] = set()
    for field in fields:
        if field not in obj:
            continue
        declared = True
        value = obj[field]
        if isinstance(value, str) and value.strip():
            refs.add(value.strip())
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                if isinstance(item, str) and item.strip():
                    refs.add(item.strip())
    return declared, refs


def _has_nonempty_falsification(obj: Mapping) -> tuple[bool, bool]:
    """Return (has_declared_field, has_nonempty_value) for falsification fields."""
    declared = False
    for field in _FALSIFICATION_FIELDS:
        if field not in obj:
            continue
        declared = True
        value = obj[field]
        if isinstance(value, str) and value.strip():
            return True, True
        if isinstance(value, (list, tuple)) and any(
            isinstance(item, str) and item.strip() for item in value
        ):
            return True, True
    return declared, False


def _resolve_refs(
    ancestors: list[Mapping],
    fields: tuple[str, ...],
) -> set[str]:
    """Resolve bound refs from the enclosing object or nearest allowed ancestor."""
    if not ancestors:
        return set()
    for ancestor in reversed(ancestors):
        declared, refs = _extract_refs(ancestor, fields)
        if declared:
            return refs
    return set()


def _resolve_falsification(ancestors: list[Mapping]) -> bool:
    """Resolve non-empty falsification from the enclosing object or nearest ancestor."""
    enclosing = ancestors[-1]
    declared, nonempty = _has_nonempty_falsification(enclosing)
    if declared:
        return nonempty
    for ancestor in reversed(ancestors[:-1]):
        anc_declared, anc_nonempty = _has_nonempty_falsification(ancestor)
        if anc_declared:
            return anc_nonempty
    return False


def validate_epistemic_tags(
    stage_kind: str,
    payload: dict,
    *,
    admitted_evidence_ids: set[str],
    observed_result_ids: set[str] = frozenset(),
    is_reopen_draft: bool = False,
) -> dict[str, int]:
    """Validate epistemic tag separation and grounding across payload strings."""
    if not isinstance(payload, Mapping):
        raise FrameworkError("epistemic_payload_invalid", "Epistemic validation requires a mapping payload")

    admitted = {item for item in admitted_evidence_ids if isinstance(item, str) and item}
    observed = {item for item in observed_result_ids if isinstance(item, str) and item}
    valid_supporting = admitted | observed
    prospective = stage_kind in PROSPECTIVE_STAGES or bool(is_reopen_draft)

    counts = {
        "observed_data": 0,
        "cited_literature": 0,
        "interpretation": 0,
    }

    def visit(node, ancestors: list[Mapping], ref_ancestors: list[Mapping]) -> None:
        if isinstance(node, str):
            obs_n = len(_OBSERVED_RE.findall(node))
            cit_n = len(_CITED_RE.findall(node))
            int_n = len(_INTERPRETATION_RE.findall(node))
            if obs_n:
                if prospective:
                    raise FrameworkError(
                        "epistemic_observed_data_forbidden",
                        "[OBSERVED_DATA] is strictly forbidden in prospective/reopen stages idea..experiment_plan",
                    )
                counts["observed_data"] += obs_n
            if cit_n:
                bound_citations = _resolve_refs(ref_ancestors, _CITATION_REF_FIELDS)
                if not (bound_citations & admitted):
                    raise FrameworkError(
                        "epistemic_citation_unbound",
                        "[CITED_LITERATURE] requires at least one bound admitted evidence_id",
                    )
                counts["cited_literature"] += cit_n
            if int_n:
                bound_supporting = _resolve_refs(ref_ancestors, _SUPPORTING_REF_FIELDS)
                if not (bound_supporting & valid_supporting) or not _resolve_falsification(ancestors):
                    raise FrameworkError(
                        "epistemic_interpretation_ungrounded",
                        "[INTERPRETATION] requires non-empty supporting_refs and a falsification link",
                    )
                counts["interpretation"] += int_n
            return
        if isinstance(node, Mapping):
            next_ancestors = [*ancestors, node]
            next_ref_ancestors = [*ref_ancestors, node]
            for key, value in node.items():
                if isinstance(key, str):
                    visit(key, next_ancestors, next_ref_ancestors)
                child_ref_ancestors = [] if key == "claims" else next_ref_ancestors
                visit(value, next_ancestors, child_ref_ancestors)
            return
        if isinstance(node, (list, tuple, set)):
            for item in node:
                visit(item, ancestors, ref_ancestors)

    visit(payload, [], [])
    return counts
