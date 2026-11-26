from __future__ import annotations

from edara.framework.provider_compat import (
    _AUDIT_DECISION_FIELDS,
    _POLICY_DECISION_FIELDS,
    normalise_audit_decision,
    normalise_policy_decision,
)


def test_policy_extra_field_is_dropped_with_report():
    value, report = normalise_policy_decision({
        "action": "inspect", "reason": "Inspect the frozen evidence",
        "mandate_version": "mandate-1", "observation_id": "obs-1",
        "contract_version": "rtc-1", "observation_id_note": "provider commentary",
    })
    assert "observation_id_note" not in value
    assert report["dropped"] == ["observation_id_note"]
    assert value["action"] == "inspect"
    assert set(value) <= _POLICY_DECISION_FIELDS


def test_audit_text_lists_are_normalised_and_advisory_prerequisites_preserved():
    value, report = normalise_audit_decision({
        "verdict": "approve", "reason": "Bounded review reason",
        "output_requirements": ["record the exact admission hash"],
        "carried_limits": ["no experiment claim"],
        "required_changes": [{"text": "state the remaining uncertainty"}],
        "prerequisites": ["condition: eligible | reference: staged document prose"],
        "notes": None,
    })
    assert value["output_requirements"] == [{"text": "record the exact admission hash"}]
    assert value["carried_limits"] == [{"text": "no experiment claim"}]
    assert value["required_changes"] == ["state the remaining uncertainty",
                                          "condition: eligible | reference: staged document prose"]
    assert value["prerequisites"] == []
    assert "notes" in report["dropped"]
    assert report["advisory"] == ["prerequisite"]
    assert value["verdict"] == "approve"
    assert set(value) <= _AUDIT_DECISION_FIELDS


def test_audit_long_reason_is_bounded_without_fabrication():
    value, report = normalise_audit_decision({"verdict": "approve", "reason": "x" * 2500})
    assert len(value["reason"]) == 2000
    assert "reason" in report["coerced"]
