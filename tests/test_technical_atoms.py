import hashlib
import pytest
from edara.stage1_atoms import validate_and_enrich_atom_v4, source_quote_occurrence_key, source_clause_occurrence_key
QUOTE = "The bounded controller reuses state and limits accumulated planning error."


def _atom(*, title="Paper A", role="core_mechanism", **overrides):
    quote_hash = hashlib.sha256(QUOTE.encode("utf-8")).hexdigest()
    atom = {
        "atom_role": role,
        "category": "Architecture",
        "condition": "During bounded planning",
        "cross_domain_hooks": "The controller can transfer to other planners.",
        "design_rationale": "The bound limits accumulated planning error.",
        "detail_spec": "The controller reuses a bounded planning state.",
        "evidence_need": "medium",
        "evidence_priority": "high",
        "expected_effect": "The controller limits accumulated planning error",
        "extraction_confidence": 0.9,
        "limitation_notes": "Long-range state may be omitted.",
        "mechanism": "The bounded controller reuses planning state",
        "principle_tags": ["Grounding"],
        "priority_rationale": "The mechanism directly addresses the task.",
        "proposal_priority": "high",
        "source_char_end": len(QUOTE),
        "source_char_start": 0,
        "source_paper": {"arxiv_id": title[-1], "title": title},
        "source_quote": QUOTE,
        "source_quote_sha256": quote_hash,
        "topic_relevance": "high",
        "transfer_value": "high",
    }
    atom.update(overrides)
    return atom

def _v4_payload(*, title="Paper A", role="core_mechanism", **overrides):
    atom = _atom(title=title, role=role)
    atom.pop("schema_version", None)
    atom.pop("stable_atom_key", None)
    source_hash = hashlib.sha256(QUOTE.encode("utf-8")).hexdigest()
    atom.update(
        {
            "source_quote_id": "Q001",
            "source_quote_occurrence_key": source_quote_occurrence_key(
                source_hash, 0, len(QUOTE), QUOTE
            ),
            "source_text_sha256": source_hash,
            "source_clause": QUOTE,
            "source_clause_id": "Q001-C01",
            "source_clause_occurrence_key": source_clause_occurrence_key(
                source_hash, 0, len(QUOTE), QUOTE
            ),
            "source_clause_start": 0,
            "source_clause_end": len(QUOTE),
            "source_clause_sha256": hashlib.sha256(QUOTE.encode("utf-8")).hexdigest(),
            "technical_keyword": "bounded state reuse",
        }
    )
    atom.update(overrides)
    return atom

@pytest.mark.parametrize(
    "keyword",
    [
        "ab",
        "one two three four five six",
        "x" * 65,
        " bounded reuse",
        "bounded\nreuse",
    ],
)
def test_v4_rejects_invalid_technical_keyword(keyword):
    enriched, reason = validate_and_enrich_atom_v4(
        _v4_payload(technical_keyword=keyword)
    )

    assert enriched is None
    assert reason == "technical_keyword_invalid"

@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"source_clause": ""}, "source_clause_invalid"),
        ({"source_clause_start": 1}, "source_clause_location_invalid"),
        (
            {
                "source_clause": QUOTE[:-1] + "!",
                "source_clause_sha256": hashlib.sha256(
                    (QUOTE[:-1] + "!").encode("utf-8")
                ).hexdigest(),
            },
            "source_clause_quote_mismatch",
        ),
        ({"source_clause_sha256": "0" * 64}, "source_clause_hash_invalid"),
    ],
)
def test_v4_rejects_missing_or_inexact_source_clause(overrides, reason):
    enriched, actual_reason = validate_and_enrich_atom_v4(_v4_payload(**overrides))

    assert enriched is None
    assert actual_reason == reason

@pytest.mark.parametrize(
    "field",
    ["source_quote_occurrence_key", "source_clause_occurrence_key"],
)
def test_v4_atom_rejects_occurrence_key_not_bound_to_source_text(field):
    payload = _v4_payload()
    prefix = (
        "quote-occurrence-"
        if field == "source_quote_occurrence_key"
        else "clause-occurrence-"
    )
    payload[field] = prefix + "0" * 64

    atom, reason = validate_and_enrich_atom_v4(payload)

    assert atom is None
    assert reason in {
        "source_quote_occurrence_mismatch",
        "source_clause_occurrence_mismatch",
    }
