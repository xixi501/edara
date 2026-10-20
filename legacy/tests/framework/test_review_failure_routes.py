"""Every validator error needs an explicit feedback or stop disposition."""
import ast
from pathlib import Path

import pytest

from edara.framework.domain.review_failures import CORRECTABLE, NON_CORRECTABLE, INPUT_INTEGRITY
from tools.framework_live_attempt import _classify_signal
from test_live_attempt_classification import observation


@pytest.mark.parametrize("module", ["design/rules.py", "domain/proposal_output.py",
    "domain/screening_output.py", "storage/proposal_submission.py",
    "storage/material_coverage.py", "storage/review_pairs.py", "storage/proposal_context.py"])
def test_validator_error_inventory_has_explicit_disposition(module):
    root = Path(__file__).resolve().parents[2] / "src/edara/framework"
    tree = ast.parse((root / module).read_text(encoding="utf-8"))
    codes = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        index = {"FrameworkError": 0, "_require": 1, "_unique": 1}.get(node.func.id)
        if index is not None and len(node.args) > index and isinstance(node.args[index], ast.Constant):
            codes.add(node.args[index].value)
    assert not CORRECTABLE.intersection(NON_CORRECTABLE)
    assert codes <= CORRECTABLE | NON_CORRECTABLE.keys(), "Choose a disposition for: " + repr(codes - CORRECTABLE - NON_CORRECTABLE.keys())


@pytest.mark.parametrize("code", sorted(CORRECTABLE))
def test_classifier_consumes_frozen_feedback_taxonomy(code):
    state = observation(active_failures=[{"code": code}], review_submission_codes=sorted(CORRECTABLE))
    expected = "engineering_capacity" if code == "model_output_truncated" else "engineering_protocol"
    assert _classify_signal(state, None, None)["category"] == expected


def test_unclassified_failure_is_not_silently_retried_or_classified():
    for code in ("new_unknown_error", "scope_violation", "identity_conflict", "review_conflict", "unbound_source"):
        assert code not in CORRECTABLE
    state = observation(active_failures=[{"code": "new_unknown_error"}], review_submission_codes=sorted(CORRECTABLE))
    assert _classify_signal(state, None, None)["category"] == "indeterminate"


@pytest.mark.parametrize("code", sorted(INPUT_INTEGRITY))
def test_input_integrity_is_an_engineering_stop_without_feedback(code):
    assert code not in CORRECTABLE
    state = observation(active_failures=[{"code": code}], review_input_integrity_codes=sorted(INPUT_INTEGRITY))
    assert _classify_signal(state, None, None)["category"] == "engineering_protocol"
