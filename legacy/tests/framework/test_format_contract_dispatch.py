"""Format-repair contract dispatch is task-authorized, not tool/role guessed."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage.format_repair import _contract_error


def response(name, args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "call"}])


def test_policy_validator_illegal_action_is_not_a_format_error():
    task = SimpleNamespace(role="policy", work_kind="policy")
    def validator(value):
        raise FrameworkError("illegal_action", "action absent from current offers")
    with pytest.raises(FrameworkError) as failure:
        _contract_error(SimpleNamespace(), task, AIMessage(content='{"action":"wait"}'), validator)
    assert failure.value.code == "illegal_action"


def test_policy_validator_invalid_output_is_returned_as_contract_error():
    task = SimpleNamespace(role="policy", work_kind="policy")
    def validator(value):
        raise FrameworkError("invalid_model_output", "bad action shape")
    error = _contract_error(SimpleNamespace(), task, AIMessage(content='{"action":"wait"}'), validator)
    assert error.code == "invalid_model_output"


def test_study_reviewer_uses_studydraft_not_science_branch():
    task = SimpleNamespace(role="reviewer", work_kind="review_implementation")
    value = {
        "kind": "review_implementation", "text": "review",
        "implementation_review": {
            "spec_id": "s", "analysis_spec_id": "a", "implementation_id": "i",
            "verdict": "insufficient", "coverage": [], "findings": [], "reason": "needs work",
        },
    }
    assert _contract_error(SimpleNamespace(), task, response("StudyDraft", value)) is None
    wrong = response("ScienceDraft", value)
    assert _contract_error(SimpleNamespace(), task, wrong).code == "invalid_model_output"


def test_report_reviewer_uses_reportdraft_not_science_branch():
    task = SimpleNamespace(role="reviewer", work_kind="review_report")
    value = {
        "kind": "review_report",
        "review": {
            "report_id": "r", "verdict": "insufficient", "items": [],
            "covered_blocks": [], "disclosure_keys": [], "findings": [],
            "resolved_finding_keys": [], "reason": "needs work",
        },
    }
    assert _contract_error(SimpleNamespace(), task, response("ReportDraft", value)) is None
    wrong = response("StudyDraft", value)
    assert _contract_error(SimpleNamespace(), task, wrong).code == "invalid_model_output"
