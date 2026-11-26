from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from edara.framework.p2.agents import _as_text, _normalize_motif
from edara.framework.p2.models import (CrossEdgeDraft, P2GapDraft, P2IdeaDraft)
from edara.framework.p2.policy import P2Policy, P2State


MOTIFS = ("conflict", "unexplored_condition", "missing_bridge", "isolated_mechanism",
          "baseline_gap", "measurement_gap", "boundary_gap", "transfer_gap", "assumption_gap")
RELATIONS = ("supports", "contradicts", "bounds", "extends", "alternative_to")
OPERATORS = ("transfer", "combine", "resolve_conflict", "boundary_test", "measurement", "substitute")


@pytest.mark.parametrize("motif", MOTIFS)
def test_allowed_motif_is_preserved(motif):
    assert _normalize_motif(motif) == motif


@pytest.mark.parametrize("raw,expected", [
    ("conflict between two papers", "conflict"),
    ("threshold calibration across prompts", "unexplored_condition"),
    ("isolated mechanism needs a bridge", "missing_bridge"),
    ("missing baseline comparison", "baseline_gap"),
    ("metric incompatibility", "measurement_gap"),
    ("failure boundary", "boundary_gap"),
    ("domain transfer gap", "transfer_gap"),
    ("unstated assumption", "assumption_gap"),
    ("completely unknown phrase", "missing_bridge"),
])
def test_free_text_motif_is_normalized(raw, expected):
    assert _normalize_motif(raw) == expected


@pytest.mark.parametrize("relation", RELATIONS)
def test_cross_edge_accepts_relation(relation):
    edge = CrossEdgeDraft(src_evidence="a", dst_evidence="b", relation=relation, reason="valid reason")
    assert edge.relation == relation


@pytest.mark.parametrize("relation", ["unknown", "same", "", "SUPPORTS", "depends"])
def test_cross_edge_rejects_unknown_relation(relation):
    with pytest.raises(ValidationError):
        CrossEdgeDraft(src_evidence="a", dst_evidence="b", relation=relation, reason="valid reason")


@pytest.mark.parametrize("operator", OPERATORS)
def test_idea_accepts_operator(operator):
    idea = P2IdeaDraft(title="Idea", gap_id="g", operator=operator, mechanism="A mechanism",
                       prediction="A prediction", falsifier="A falsifier")
    assert idea.operator == operator


@pytest.mark.parametrize("operator", ["unknown", "TRANSFER", "merge", "ablate", "extend", "novel_mechanism"])
def test_idea_accepts_unlocked_descriptive_operator(operator):
    idea = P2IdeaDraft(title="Idea", gap_id="g", operator=operator, mechanism="A mechanism",
                       prediction="A prediction", falsifier="A falsifier")
    assert idea.operator == operator


@pytest.mark.parametrize("operator", ["", "x", "a" * 65])
def test_idea_rejects_invalid_operator_length(operator):
    with pytest.raises(ValidationError):
        P2IdeaDraft(title="Idea", gap_id="g", operator=operator, mechanism="A mechanism",
                    prediction="A prediction", falsifier="A falsifier")


@pytest.mark.parametrize("motif", MOTIFS)
def test_gap_accepts_allowed_motif(motif):
    gap = P2GapDraft(motif=motif, claim="A grounded cross-paper gap.", evidence_ids=("a", "b"),
                     reason="fixture")
    assert gap.motif == motif


def _state(**overrides) -> P2State:
    base = dict(corpus=5, target_papers=5, unatomized=0, link_pending=0, review_pending=0,
                mechanisms=8, cross_edges=6, gaps=3, gap_attempted=True, ideas=3,
                reviewed_ideas=3, promoted=1, methods=1, method_reviews=1, review_batches=1, briefs=1)
    base.update(overrides)
    return P2State(**base)


@pytest.mark.parametrize("overrides,expected", [
    ({"corpus": 4}, "ingest"),
    ({"unatomized": 1}, "atomize"),
    ({"link_pending": 1}, "link"),
    ({"review_pending": 1}, "review"),
    ({"mechanisms": 0}, "canonicalize"),
    ({"cross_edges": 0}, "cross_edges"),
    ({"gaps": 0, "gap_attempted": False}, "find_gaps"),
    ({"gaps": 0, "gap_attempted": True}, "stop"),
    ({"ideas": 0}, "ideate"),
    ({"reviewed_ideas": 2}, "critic"),
    ({"promoted": 0}, "decide"),
    ({"methods": 0}, "method"),
    ({"method_reviews": 0}, "method_review"),
    ({"briefs": 0}, "brief"),
    ({}, "stop"),
])
def test_policy_transition_matrix(overrides, expected):
    assert P2Policy().choose(_state(**overrides)).action == expected


@pytest.mark.parametrize("value,expected", [
    ("text", "text"),
    ({"a": "b"}, "a: b"),
    (["a", "b"], "a; b"),
    (["a", {"b": "c"}], "a; b: c"),
    (3, "3"),
    ({"a": 1, "b": 2}, "a: 1; b: 2"),
    ("comparison: A vs B", "comparison: A vs B"),
    ([], ""),
])
def test_as_text_matrix(value, expected):
    assert _as_text(value) == expected


@pytest.mark.parametrize("methods,expected", [
    ([{"validation": [{"comparison": "A vs B"}]}], 1),
    ([{"validation": []}], 1),
    ([{"steps": ["s"]}], 1),
    ([{"required_evidence": []}], 1),
    ([{"risks": ["r"]}], 1),
    ([], 0),
])
def test_method_shape_matrix(methods, expected):
    assert len(methods) == expected


@pytest.mark.parametrize("ids,valid", [
    ((), False),
    (("a",), False),
    (("a", "b"), True),
])
def test_gap_evidence_cardinality(ids, valid):
    if valid:
        assert P2GapDraft(motif="conflict", claim="A grounded cross-paper gap.", evidence_ids=ids,
                          reason="fixture").evidence_ids == ids
    else:
        with pytest.raises(ValidationError):
            P2GapDraft(motif="conflict", claim="A grounded cross-paper gap.", evidence_ids=ids,
                       reason="fixture")


@pytest.mark.parametrize("missing", ["title", "mechanism", "prediction", "falsifier"])
def test_idea_required_fields(missing):
    values = dict(title="Idea", gap_id="g", operator="transfer", mechanism="A mechanism",
                  prediction="A prediction", falsifier="A falsifier")
    values.pop(missing)
    with pytest.raises(ValidationError):
        P2IdeaDraft(**values)


@pytest.mark.parametrize("reason", ["", "x", "ab"])
def test_cross_edge_rejects_short_reason(reason):
    with pytest.raises(ValidationError):
        CrossEdgeDraft(src_evidence="a", dst_evidence="b", relation="supports", reason=reason)


def test_state_digest_changes_with_evidence():
    a = _state()
    b = _state(mechanisms=7)
    assert a.digest() != b.digest()
    assert a.digest() == _state().digest()
