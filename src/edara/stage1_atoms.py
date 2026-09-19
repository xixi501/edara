from __future__ import annotations

import hashlib
import json
import re
from typing import Mapping

TECHNICAL_ATOM_V4_SCHEMA_VERSION = "edara.technical-atom/v4"


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_QUOTE_ID = re.compile(r"Q[0-9]{3}\Z")


_CLAUSE_ID = re.compile(r"Q[0-9]{3}-C[0-9]{2}\Z")


_WORD = re.compile(r"[A-Za-z0-9_]+")


_STRUCTURED_FIELDS = ("mechanism", "condition", "expected_effect")


_REQUIRED_TEXT_FIELDS = (
    "category",
    "detail_spec",
    "design_rationale",
    "limitation_notes",
    "cross_domain_hooks",
    "priority_rationale",
)


_REQUIRED_ROLES = frozenset(
    {
        "core_mechanism",
        "supporting_component",
        "training_strategy",
        "evaluation_protocol",
        "boundary_constraint",
    }
)


def _canonical_bytes(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _normalized_text(value: object) -> str:
    text = " ".join(str(value).split()).casefold()
    return " ".join(_WORD.findall(text))


def _assertion_content_digest(atom: Mapping[str, object]) -> str:
    identity = {
        field: _normalized_text(atom.get(field, "")) for field in _STRUCTURED_FIELDS
    }
    return hashlib.sha256(_canonical_bytes(identity)).hexdigest()


def assertion_content_key(atom: Mapping[str, object]) -> str:
    """Return a role-, category-, label-, and source-independent assertion key."""
    return "assertion-content-v1-" + _assertion_content_digest(atom)


def stable_atom_key_v4(atom: Mapping[str, object]) -> str:
    """Return the v4 stable key derived only from structured assertion content."""
    return "atom-v4-" + _assertion_content_digest(atom)


def _field_is_atomic(value: object) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not 3 <= len(stripped) <= 600 or stripped != value:
        return False
    if "\n" in stripped or "\r" in stripped or "\x00" in stripped:
        return False
    # Structured fields are one assertion fragment, not mini paragraphs.
    return len(re.findall(r"[.!?](?:\s|$)", stripped)) <= 1


def _lexically_grounded(
    atom: Mapping[str, object], *, source_field: str = "source_quote"
) -> bool:
    quote_tokens = set(_WORD.findall(str(atom.get(source_field, "")).casefold()))
    assertion_tokens = set(
        _WORD.findall(
            " ".join(str(atom.get(field, "")) for field in _STRUCTURED_FIELDS).casefold()
        )
    )
    informative = {token for token in assertion_tokens if len(token) > 3}
    if not informative:
        return False
    overlap = informative.intersection(quote_tokens)
    return len(overlap) >= min(2, len(informative))


def _valid_technical_keyword(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if value != value.strip() or not 3 <= len(value) <= 64:
        return False
    if "\n" in value or "\r" in value or "\x00" in value:
        return False
    tokens = _WORD.findall(value)
    return 1 <= len(tokens) <= 5


def _occurrence_key(
    prefix: str, source_text_sha256: str, start: int, end: int, text: str
) -> str:
    payload = f"{source_text_sha256}:{start}:{end}:{text}".encode("utf-8")
    return prefix + hashlib.sha256(payload).hexdigest()


def source_quote_occurrence_key(
    source_text_sha256: str, start: int, end: int, text: str
) -> str:
    """Bind a quote occurrence to its parsed source text and exact offsets."""
    return _occurrence_key("quote-occurrence-", source_text_sha256, start, end, text)


def source_clause_occurrence_key(
    source_text_sha256: str, start: int, end: int, text: str
) -> str:
    """Bind a clause occurrence to its parsed source text and exact offsets."""
    return _occurrence_key("clause-occurrence-", source_text_sha256, start, end, text)


def _validate_exact_source_clause(atom: Mapping[str, object]) -> str | None:
    quote_id = atom.get("source_quote_id")
    clause_id = atom.get("source_clause_id")
    quote_occurrence = atom.get("source_quote_occurrence_key")
    clause_occurrence = atom.get("source_clause_occurrence_key")
    source_text_hash = atom.get("source_text_sha256")
    if (
        not isinstance(quote_id, str)
        or not _QUOTE_ID.fullmatch(quote_id)
        or not isinstance(clause_id, str)
        or not _CLAUSE_ID.fullmatch(clause_id)
        or not clause_id.startswith(quote_id + "-")
        or not isinstance(quote_occurrence, str)
        or not quote_occurrence.startswith("quote-occurrence-")
        or not _SHA256.fullmatch(
            quote_occurrence.removeprefix("quote-occurrence-")
        )
        or not isinstance(clause_occurrence, str)
        or not clause_occurrence.startswith("clause-occurrence-")
        or not _SHA256.fullmatch(
            clause_occurrence.removeprefix("clause-occurrence-")
        )
        or not isinstance(source_text_hash, str)
        or not _SHA256.fullmatch(source_text_hash)
    ):
        return "source_occurrence_identity_invalid"
    quote = atom.get("source_quote")
    quote_start = atom.get("source_char_start")
    quote_end = atom.get("source_char_end")
    quote_hash = atom.get("source_quote_sha256")
    if (
        not isinstance(quote, str)
        or not quote
        or isinstance(quote_start, bool)
        or not isinstance(quote_start, int)
        or isinstance(quote_end, bool)
        or not isinstance(quote_end, int)
        or quote_start < 0
        or quote_end <= quote_start
        or quote_end - quote_start != len(quote)
    ):
        return "source_quote_location_invalid"
    if (
        not isinstance(quote_hash, str)
        or not _SHA256.fullmatch(quote_hash)
        or hashlib.sha256(quote.encode("utf-8")).hexdigest() != quote_hash
    ):
        return "source_quote_hash_invalid"
    if quote_occurrence != source_quote_occurrence_key(
        source_text_hash, quote_start, quote_end, quote
    ):
        return "source_quote_occurrence_mismatch"

    clause = atom.get("source_clause")
    clause_start = atom.get("source_clause_start")
    clause_end = atom.get("source_clause_end")
    clause_hash = atom.get("source_clause_sha256")
    if (
        not isinstance(clause, str)
        or clause != clause.strip()
        or not 3 <= len(clause) <= 600
        or "\n" in clause
        or "\r" in clause
        or "\x00" in clause
    ):
        return "source_clause_invalid"
    if (
        isinstance(clause_start, bool)
        or not isinstance(clause_start, int)
        or isinstance(clause_end, bool)
        or not isinstance(clause_end, int)
        or clause_start < quote_start
        or clause_end > quote_end
        or clause_end - clause_start != len(clause)
    ):
        return "source_clause_location_invalid"
    relative_start = clause_start - quote_start
    relative_end = clause_end - quote_start
    if quote[relative_start:relative_end] != clause:
        return "source_clause_quote_mismatch"
    if (
        not isinstance(clause_hash, str)
        or not _SHA256.fullmatch(clause_hash)
        or hashlib.sha256(clause.encode("utf-8")).hexdigest() != clause_hash
    ):
        return "source_clause_hash_invalid"
    if clause_occurrence != source_clause_occurrence_key(
        source_text_hash, clause_start, clause_end, clause
    ):
        return "source_clause_occurrence_mismatch"
    return None


def validate_atom_content(atom: Mapping[str, object], *, schema: str) -> str | None:
    """Check generated scientific fields independently of program-owned offsets."""
    if not isinstance(atom, Mapping):
        return "atom_not_object"
    for field in _REQUIRED_TEXT_FIELDS:
        value = atom.get(field)
        if (
            not isinstance(value, str)
            or value != value.strip()
            or not 3 <= len(value) <= 2000
            or "\x00" in value
        ):
            return f"{field}_invalid"
    for field in _STRUCTURED_FIELDS:
        if not _field_is_atomic(atom.get(field)):
            return f"{field}_not_atomic"
    if not isinstance(atom.get('atom_role'), str) or atom['atom_role'] not in _REQUIRED_ROLES:
        return "atom_role_invalid"
    if not isinstance(atom.get('topic_relevance'), str) or atom['topic_relevance'] not in ({"high", "medium", "low"} if schema.endswith("/v5") else {"high", "medium"}):
        return "task_relevance_insufficient"
    if not _valid_technical_keyword(atom.get("technical_keyword")):
        return "technical_keyword_invalid"
    if not _lexically_grounded(atom, source_field="source_clause"):
        return "source_clause_entailment_insufficient"
    return None


def _validate_and_enrich_atom(
    atom: Mapping[str, object], *, schema: str,
) -> tuple[dict[str, object] | None, str | None]:
    """Validate a v4 assertion with role-independent identity and exact clause binding."""
    reason = validate_atom_content(atom, schema=schema)
    if reason is not None and reason != "source_clause_entailment_insufficient":
        return None, reason
    # Diagnose invalid source bindings before judging their entailment.
    source_reason = _validate_exact_source_clause(atom)
    if source_reason is not None:
        return None, source_reason
    if reason is not None:
        return None, reason
    normalized = dict(atom)
    normalized["schema_version"] = schema
    normalized["assertion_content_key"] = assertion_content_key(normalized)
    normalized["stable_atom_key"] = stable_atom_key_v4(normalized)
    return normalized, None


def validate_and_enrich_atom_v4(atom):
    return _validate_and_enrich_atom(atom, schema=TECHNICAL_ATOM_V4_SCHEMA_VERSION)


def validate_and_enrich_atom_v5(atom):
    return _validate_and_enrich_atom(atom, schema='edara.technical-atom/v5')


def validate_and_enrich_atom(atom):
    if isinstance(atom, Mapping) and atom.get('schema_version') == 'edara.technical-atom/v5':
        return validate_and_enrich_atom_v5(atom)
    return validate_and_enrich_atom_v4(atom)
