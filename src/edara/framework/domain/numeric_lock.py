"""Decimal-exact numeric anchor extraction and lock verification."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Iterable

_CITATION_BRACKET_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_NUMERIC_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:,\d{3})*(?:\.\d+)?)")


def extract_numeric_anchors(text: str) -> list[str]:
    """Extract normalized numeric tokens outside [k] citation markers."""
    stripped = _CITATION_BRACKET_RE.sub(" ", text or "")
    anchors: list[str] = []
    for raw in _NUMERIC_TOKEN_RE.findall(stripped):
        norm = raw.replace(",", "")
        if norm not in anchors:
            anchors.append(norm)
    return anchors


def _decimal_equal_in_set(anchor: str, candidate_set: set[str]) -> bool:
    if anchor in candidate_set:
        return True
    try:
        target = Decimal(anchor)
    except InvalidOperation:
        return False
    for cand in candidate_set:
        try:
            if Decimal(cand) == target:
                return True
        except InvalidOperation:
            continue
    return False


def decimal_equal_in_set(anchor: str, candidate_set: set[str]) -> bool:
    """Public alias for _decimal_equal_in_set."""
    return _decimal_equal_in_set(anchor, candidate_set)


def verify_text_numeric_lock(texts: Iterable[str], candidate_set: set[str]) -> tuple[bool, list[str]]:
    """Verify every numeric anchor extracted from texts matches a Decimal value in candidate_set."""
    mismatches: list[str] = []
    for text in texts:
        for anchor in extract_numeric_anchors(text):
            if not _decimal_equal_in_set(anchor, candidate_set) and anchor not in mismatches:
                mismatches.append(anchor)
    return (not mismatches, mismatches)
