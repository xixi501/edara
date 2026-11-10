from copy import deepcopy


from edara.framework.research.repair_routing import (
    PROTOCOL,
    normalize_review_output,
    summary,
)
from edara.framework.policy.action_contract import binding_errors
from edara.framework.execution.output_catalog import _review
from edara.framework.research.reviews import _findings
from edara.framework.research.policy import PLAN_POLICY


def packet():
    return {
        "review_routing_protocol": PROTOCOL,
        "required_criteria": ["rubric:ana-01", "rubric:res-01"],
        "target": {
            "version_id": "plan-v1",
            "kind": "experiment_plan",
            "payload": {
                "objective": "Measure the declared contrast.",
                "analysis": {"estimand": "paired difference"},
                "resource_requirements": {"model_api": [], "compute": [], "access": []},
            },
        },
        "upstream": [{
            "version_id": "proposal-v1",
            "kind": "proposal",
            "payload": {"validation": ["Use only the declared public comparison."]},
        }],
        "topic": {
            "user_constraints": ["Use public data."],
            "questions": [{"rq_id": "rq-1", "question": "Does the contrast hold?"}],
            "scope_rq_ids": ["rq-1"],
        },
    }


def finding(criterion, *, verdict="partial"):
    return {
        "verdict": verdict,
        "reason": "Independent finding.",
        "evidence_ids": [],
        "required_changes": [] if verdict == "pass" else ["Resolve the exact finding."],
    }


def blocker(criterion, action, fields, refs, *, version="plan-v1"):
    return {
        "criterion": criterion,
        "action": action,
        "responsible_version": version,
        "affected_fields": fields,
        "conflict_refs": refs,
        "reason": "The current finding belongs to this exact repair layer.",
    }


def test_valid_plan_local_and_external_routes_survive_normalization():
    output = {
        "items": {
            "rubric:ana-01": finding("rubric:ana-01"),
            "rubric:res-01": finding("rubric:res-01"),
        },
        "repair_routing": {
            "protocol": PROTOCOL,
            "blockers": [
                blocker("rubric:ana-01", "plan_local", ["analysis"],
                        ["packet:/target/payload/analysis"]),
                blocker("rubric:res-01", "external_limit", ["resource_requirements"],
                        ["packet:/target/payload/resource_requirements"]),
            ],
        },
    }
    result = normalize_review_output(deepcopy(output), packet())
    routes = result["repair_routing"]["blockers"]
    assert [route["action"] for route in routes] == ["plan_local", "external_limit"]


def test_missing_route_defaults_to_plan_local_without_changing_finding():
    output = {"items": {
        "rubric:ana-01": finding("rubric:ana-01"),
        "rubric:res-01": finding("rubric:res-01", verdict="pass"),
    }}
    before = deepcopy(output)
    result = normalize_review_output(output, packet())
    assert result["items"] == before["items"]
    routes = result["repair_routing"]["blockers"]
    assert len(routes) == 1
    assert routes[0]["criterion"] == "rubric:ana-01"
    assert routes[0]["action"] == "plan_local"
    assert routes[0]["responsible_version"] == "plan-v1"


def test_invalid_upstream_route_defaults_to_plan_local():
    output = {
        "items": {
            "rubric:ana-01": finding("rubric:ana-01"),
            "rubric:res-01": finding("rubric:res-01", verdict="pass"),
        },
        "repair_routing": {
            "protocol": PROTOCOL,
            "blockers": [
                blocker(
                    "rubric:ana-01",
                    "upstream_change",
                    ["analysis"],
                    ["packet:/upstream/0/payload/validation"],
                    version="proposal-v1",
                ),
            ],
        },
    }
    result = normalize_review_output(output, packet())
    route = result["repair_routing"]["blockers"][0]
    assert route["action"] == "plan_local"
    assert route["responsible_version"] == "plan-v1"
    assert "missing or invalid" in route["reason"]


def test_external_limit_cannot_hide_a_local_analysis_defect():
    output = {
        "items": {
            "rubric:ana-01": finding("rubric:ana-01"),
            "rubric:res-01": finding("rubric:res-01", verdict="pass"),
        },
        "repair_routing": {
            "protocol": PROTOCOL,
            "blockers": [blocker(
                "rubric:ana-01",
                "external_limit",
                ["analysis"],
                ["packet:/target/payload/analysis"],
            )],
        },
    }
    result = normalize_review_output(output, packet())
    route = result["repair_routing"]["blockers"][0]
    assert route["action"] == "plan_local"


def test_valid_upstream_and_user_scope_routes_are_preserved():
    upstream_finding = finding("rubric:ana-01")
    upstream_finding["rubric"] = {
        "level": "major_gap",
        "applicability": "current",
        "responsible_version": "proposal-v1",
        "required_by": "plan_to_execution",
        "verification_stage": "design",
    }
    upstream_finding["artifact_refs"] = ["packet:/upstream/0/payload/validation"]
    output = {
        "items": {
            "rubric:ana-01": upstream_finding,
            "rubric:res-01": finding("rubric:res-01"),
        },
        "repair_routing": {
            "protocol": PROTOCOL,
            "blockers": [
                blocker(
                    "rubric:ana-01",
                    "upstream_change",
                    ["validation"],
                    [
                        "packet:/upstream/0/payload/validation",
                        "packet:/target/payload/analysis",
                    ],
                    version="proposal-v1",
                ),
                blocker(
                    "rubric:res-01",
                    "user_scope",
                    ["resource_requirements"],
                    [
                        "packet:/topic/user_constraints/0",
                        "packet:/target/payload/resource_requirements",
                    ],
                ),
            ],
        },
    }
    result = normalize_review_output(output, packet())
    actions = {route["criterion"]: route["action"]
               for route in result["repair_routing"]["blockers"]}
    assert actions == {
        "rubric:ana-01": "upstream_change",
        "rubric:res-01": "user_scope",
    }


def test_summary_uses_fixed_priority_and_external_only_gate():
    assessment = {
        "review_routing_protocol": PROTOCOL,
        "blocking_reasons": ["rubric:ana-01", "rubric:res-01"],
        "items": {
            "rubric:ana-01": {"votes": [{
                "reviewer_id": "r1",
                "verdict": "partial",
                "repair_routing": [blocker(
                    "rubric:ana-01", "external_limit", ["analysis"],
                    ["packet:/target/payload/analysis"],
                )],
            }]},
            "rubric:res-01": {"votes": [{
                "reviewer_id": "r1",
                "verdict": "partial",
                "repair_routing": [blocker(
                    "rubric:res-01", "plan_local", ["resource_requirements"],
                    ["packet:/target/payload/resource_requirements"],
                )],
            }]},
        },
    }
    value = summary(assessment)
    assert value["priority_action"] == "plan_local"
    assert value["external_only"] is False

    assessment["items"]["rubric:res-01"]["votes"][0]["repair_routing"][0]["action"] = "external_limit"
    value = summary(assessment)
    assert value["priority_action"] == "external_limit"
    assert value["external_only"] is True


def test_historical_packet_is_not_modified():
    legacy = packet()
    legacy.pop("review_routing_protocol")
    output = {"items": {"rubric:ana-01": finding("rubric:ana-01")}}
    before = deepcopy(output)
    assert normalize_review_output(output, legacy) == before


def test_new_output_schema_exposes_routing_but_legacy_schema_does_not():
    current = packet()
    schema = _review({"packet": current}, False)
    assert schema["properties"]["repair_routing"]["properties"]["protocol"] == {
        "const": PROTOCOL,
    }
    legacy = deepcopy(current)
    legacy.pop("review_routing_protocol")
    legacy_schema = _review({"packet": legacy}, False)
    assert "repair_routing" not in legacy_schema["properties"]


def test_nonlocal_priority_blocks_generic_plan_authoring():
    base = {
        "research": {"artifacts": []},
        "mandate": {},
        "research_tree": None,
    }
    expected = {
        "user_scope": "plan_user_scope_decision_required",
        "evidence_search": "plan_evidence_search_required",
        "upstream_change": "plan_upstream_change_required",
    }
    for action, code in expected.items():
        view = {
            **base,
            "plan_repair_routing": {"priority_action": action},
        }
        errors = binding_errors(
            "author_artifact", "experiment_plan", "", None, [], view)
        assert code in errors

    view = {
        **base,
        "plan_repair_routing": {"priority_action": "external_limit"},
    }
    errors = binding_errors(
        "author_artifact", "experiment_plan", "", None, [], view)
    assert "plan_evidence_search_required" not in errors
    assert "plan_upstream_change_required" not in errors


def test_legacy_review_projection_does_not_gain_repair_routing_field():
    attempt = {
        "role": "reviewer",
        "status": "complete",
        "reviewer_id": "r1",
        "result": {"items": {
            "experimental_design": {
                "verdict": "pass",
                "reason": "Fixture pass.",
                "evidence_ids": [],
                "required_changes": [],
            },
        }},
    }
    legacy = {
        "stage": "experiment_plan",
        "policy": {
            "policy_version": PLAN_POLICY,
            "required_criteria": ["experimental_design"],
        },
        "packet": {},
    }
    items, _, _ = _findings(legacy, [attempt])
    assert "repair_routing" not in items["experimental_design"]["votes"][0]
    current = deepcopy(legacy)
    current["packet"] = {"review_routing_protocol": PROTOCOL}
    routed = deepcopy(attempt)
    routed["result"]["repair_routing"] = {
        "protocol": PROTOCOL,
        "blockers": [],
    }
    items, _, _ = _findings(current, [routed])
    assert items["experimental_design"]["votes"][0]["repair_routing"] == []
