from __future__ import annotations

from edara.framework.p1a.agents import _normalise_atomizer
from edara.framework.p2.agents import _normalise_canonical, _normalise_cross


def test_atomizer_null_scalars_become_empty_strings():
    value = _normalise_atomizer({"atoms": [], "statements": [
        {"claim": "c", "dataset": None, "metric": None, "baseline": None,
         "result": None, "conditions": None, "limitations": None, "quote": "q"},
    ]})
    statement = value["statements"][0]
    assert statement["baseline"] == ""
    assert statement["dataset"] == ""
    assert statement["conditions"] == []


def test_canonical_provider_aliases_are_normalised():
    value = _normalise_canonical({"mechanisms": [
        {"mechanism": "m", "aliases": None, "evidence_ids": "ev-1"},
    ], "conditions": []})
    mechanism = value["mechanisms"][0]
    assert mechanism["canonical"] == "m"
    assert mechanism["aliases"] == []
    assert mechanism["evidence_ids"] == ["ev-1"]


def test_cross_conditions_string_is_wrapped():
    value = _normalise_cross({"edges": [
        {"src_evidence": "a", "dst_evidence": "b", "relation": "supports",
         "reason": "r", "conditions": "single condition"},
    ]})
    assert value["edges"][0]["conditions"] == ["single condition"]
