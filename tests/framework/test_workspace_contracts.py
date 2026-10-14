import pytest
from pydantic import ValidationError
from edara.framework.domain.workspace import Quote, AccountLimits, DecisionDraft


def test_simulation_contracts_are_bounded():
    assert Quote().mode == "simulation"
    assert Quote(mode="live").mode == "live"
    for args in ({"cost_bound_microusd": -1}, {"cost_bound_microusd": 1.2}, {"mode": "unknown"}):
        with pytest.raises(ValidationError):
            Quote(**args)
    with pytest.raises(ValidationError):
        AccountLimits(concurrent=0)
    with pytest.raises(ValidationError):
        DecisionDraft(action="dispatch", role="evidence", targets=(), reason="invalid")


def test_scoped_assignments_share_question_but_not_subject_and_bind_selection():
    assignment = {"target_id": "question", "subject_id": "candidate-a", "role": "design", "work_kind": "candidate"}
    decision = DecisionDraft(action="dispatch", assignments=(assignment, dict(assignment, subject_id="candidate-b")), reason="Independent designs")
    assert len(decision.assignments) == 2
    with pytest.raises(ValidationError):
        DecisionDraft(action="dispatch", assignments=(assignment, assignment), reason="Duplicate subject")
    with pytest.raises(ValidationError):
        DecisionDraft(action="select", selected_candidate_id="candidate-a:v1", reason="Missing comparison")
    with pytest.raises(ValidationError):
        DecisionDraft(action="wait", comparison_id="comparison:v1", selected_candidate_id="candidate-a:v1", reason="Hidden selection")
    selected = DecisionDraft(action="select", comparison_id="comparison:v1", selected_candidate_id="candidate-a:v1", reason="Reviewed evidence")
    assert selected.selected_candidate_id == "candidate-a:v1"
