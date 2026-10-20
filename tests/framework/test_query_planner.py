from __future__ import annotations

from edara.framework.p2.supplement import _passes_gate
from edara.framework.scout.query import short_query, terms
from edara.framework.scout.runner import relevance


def test_short_query_keeps_salient_terms():
    query = short_query("Calibrate CodeBLEU against execution pass@1 for natural-language-to-code claims", 5)
    assert "codebleu" in query.casefold()
    assert "pass@1" in query.casefold()


def test_codebleu_gate_rejects_hardware_and_accepts_code_metric():
    query = "CodeBLEU pass@k code generation evaluation"
    hardware = ("SoK: Hardware Defenses Against Speculative Execution Attacks",
                "Hardware defenses against speculative execution attacks.")
    codebleu = ("CodeBLEU: a Method for Automatic Evaluation of Code Synthesis",
                "CodeBLEU evaluates code generation with n-gram, AST and data-flow matching.")
    assert _passes_gate(query, *hardware) is False
    assert _passes_gate(query, *codebleu) is True


def test_long_derived_query_has_low_discrimination():
    query = "identical-prompt joint pass@1 blinded human-preference evidence"
    unrelated = ("SoK: Hardware Defenses Against Speculative Execution Attacks",
                 "Hardware defenses against speculative execution attacks.")
    assert len(terms(query)) >= 3
    assert _passes_gate(query, *unrelated) is False
    assert relevance(query, *unrelated) <= 2
