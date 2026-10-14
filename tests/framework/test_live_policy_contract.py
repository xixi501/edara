"""Live Policy may choose offers, but cannot rewrite their scope or shape."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.policy_output import PolicyOutputContract
from edara.framework.domain.workspace import DecisionDraft, Observation


REASON = "Read the missing evidence before choosing a candidate."
FIRST_OFFERS = [{"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": ["method"]},
                {"action": "stop"}]
# De-identified public failure shape. No private answer, reasoning trace or IDs
# from the real workspace are copied into this fixture.
MIXED = {"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": ["method"],
         "assignments": [{"target_id": "method", "subject_id": "gap-one", "role": "evidence",
                          "work_kind": "acquire", "input_ids": []}], "reason": REASON}


def observation(**updates):
    return Observation(run_id="fixture-run", goal="Compare a scientific method", targets=(), events=(), tasks=(),
        pending_task_ids=(), blocked_task_ids=(), **updates)


def assignment(subject, **updates):
    return dict(target_id="method", subject_id=subject, role="design", work_kind="candidate",
                input_ids=["anchor-1"], **updates)


def test_actual_failure_is_excluded_by_the_wire_contract_and_has_actionable_diagnostic():
    # The previous prompt exposed this permissive schema even though its Python
    # model validator later rejected the combined representation.
    assert "oneOf" not in DecisionDraft.model_json_schema()
    contract = PolicyOutputContract(FIRST_OFFERS, observation())
    dispatch = next(v for v in contract.schema["oneOf"] if v["properties"]["action"]["const"] == "dispatch")
    assert set(dispatch["properties"]) == {"action", "role", "work_kind", "targets", "reason"}
    assert dispatch["properties"]["targets"]["items"] == {"enum": ["method"]}
    assert dispatch["additionalProperties"] is False
    with pytest.raises(FrameworkError) as invalid:
        contract.validate(MIXED)
    assert invalid.value.code == "invalid_model_output"
    assert "$.assignments: not allowed" in str(invalid.value)
    assert "no legacy targets" in str(invalid.value)


def test_both_dispatch_shapes_retain_nonempty_subset_choice_and_exact_bindings():
    left, right = assignment("candidate-a"), assignment("candidate-b")
    offers = [*FIRST_OFFERS, {"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": ["other"]},
              {"action": "dispatch", "assignments": [left, right]}]
    contract = PolicyOutputContract(offers, observation())
    assert contract.validate({**FIRST_OFFERS[0], "reason": REASON}).targets == ("method",)
    both = contract.validate({**FIRST_OFFERS[0], "targets": ["method", "other"], "reason": REASON})
    assert both.targets == ("method", "other")
    for selection in ([left], [right], [left, right]):
        draft = contract.validate({"action": "dispatch", "assignments": selection, "reason": REASON})
        assert [a.model_dump(mode="json") for a in draft.assignments] == selection
        assert draft.role is None and not draft.targets


@pytest.mark.parametrize("field,value", [("subject_id", "gap-one"), ("target_id", "other-run"),
    ("input_ids", ["anchor-2"]), ("work_kind", "revise_candidate"), ("role", "reviewer")])
def test_assignment_fields_cannot_be_recombined_or_widened(field, value):
    allowed = assignment("candidate-a")
    contract = PolicyOutputContract([{"action": "dispatch", "assignments": [allowed]}], observation())
    changed = {**allowed, field: value}
    with pytest.raises(FrameworkError) as illegal:
        contract.validate({"action": "dispatch", "assignments": [changed], "reason": REASON})
    assert illegal.value.code == "illegal_action"
    assert "$.assignments[0]" in str(illegal.value)


def test_select_cancel_wait_and_reviewed_gap_closure_keep_their_choices():
    offers = [{"action": "select", "comparison_id": "comparison-1", "selected_candidate_id": "candidate-a"},
              {"action": "select", "comparison_id": "comparison-2", "selected_candidate_id": "candidate-b"},
              {"action": "cancel", "task_ids": ["task-a", "task-b"]}, {"action": "wait"}, {"action": "stop"}]
    contract = PolicyOutputContract(offers, observation(research=({"accepted_resolutions": [{"gap_ids": ["gap-reviewed"]}]},)))
    for offered in offers[:2]:
        assert contract.validate({**offered, "reason": REASON}).comparison_id == offered["comparison_id"]
    for selection in (["task-a"], ["task-b"], ["task-a", "task-b"]):
        assert contract.validate({"action": "cancel", "cancel_task_ids": selection, "reason": REASON}).cancel_task_ids == tuple(selection)
    for action in ("stop", "wait"):
        assert contract.validate({"action": action, "reason": REASON}).action == action
    assert contract.validate({"action": "stop", "resolve_gap_ids": ["gap-reviewed"], "reason": REASON}).resolve_gap_ids == ("gap-reviewed",)
    for illegal in ({**offers[0], "selected_candidate_id": "candidate-b"},
                    {"action": "cancel", "cancel_task_ids": ["foreign-task"]},
                    {"action": "stop", "resolve_gap_ids": ["unreviewed-gap"]}):
        with pytest.raises(FrameworkError) as refusal:
            contract.validate({**illegal, "reason": REASON})
        assert refusal.value.code == "illegal_action"


def test_empty_duplicate_or_unoffered_actions_do_not_become_authority():
    contract = PolicyOutputContract(FIRST_OFFERS, observation())
    for value in ({**FIRST_OFFERS[0], "targets": []}, {**FIRST_OFFERS[0], "targets": ["method", "method"]},
                  {"action": "wait"}, {"action": "stop", "assignments": [assignment("candidate-a")]}):
        with pytest.raises(FrameworkError):
            contract.validate({**value, "reason": REASON})
    # Construction snapshots the caller's offers; later mutation cannot widen it.
    offers = deepcopy(FIRST_OFFERS)
    contract = PolicyOutputContract(offers, observation())
    offers[0]["targets"].append("foreign-target")
    with pytest.raises(FrameworkError) as refusal:
        contract.validate({**FIRST_OFFERS[0], "targets": ["foreign-target"], "reason": REASON})
    assert refusal.value.code == "illegal_action"
