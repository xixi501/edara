"""Deterministic coverage checks for raw subject-model responses.

This module deliberately does not interpret numbers returned by the subject
model.  It only verifies that the frozen request grid was observed exactly
once per replicate and that each response has a durable raw artifact.
"""
from __future__ import annotations

from collections import Counter
from typing import Mapping, Sequence

from edara.errors import ArtifactValidationError

COVERAGE_SCHEMA = "edara.subject-api-response-coverage/v1"


def check_response_coverage(records: Sequence[Mapping[str, object]], *, conditions: Sequence[str],
                            repetitions: int, agents: Sequence[str] | None = None,
                            rounds: int | None = None) -> dict[str, object]:
    if not isinstance(repetitions, int) or repetitions < 1:
        raise ArtifactValidationError("Subject response repetitions are invalid.")
    round_robin = agents is not None or rounds is not None
    if round_robin:
        if (not isinstance(agents, Sequence) or isinstance(agents, (str, bytes))
                or not agents or len(agents) > 16
                or any(not isinstance(agent, str) or not agent for agent in agents)
                or len(set(agents)) != len(agents)
                or not isinstance(rounds, int) or isinstance(rounds, bool)
                or not 1 <= rounds <= 16):
            raise ArtifactValidationError("Subject response round-robin coverage is invalid.")
        expected = {
            (condition, replicate, agent, round_number)
            for condition in conditions
            for replicate in range(repetitions)
            for agent in agents
            for round_number in range(rounds)
        }
    else:
        expected = {
            (condition, replicate)
            for condition in conditions
            for replicate in range(repetitions)
        }
    if len(expected) != len(conditions) * repetitions * (
            len(agents) * rounds if round_robin else 1):
        raise ArtifactValidationError("Subject response conditions are duplicated.")
    seen: Counter[tuple[object, ...]] = Counter()
    issues: list[dict[str, object]] = []
    for record in records:
        if not isinstance(record, Mapping):
            issues.append({"kind": "record", "reason": "record is not an object"})
            continue
        condition = record.get("condition_id")
        replicate = record.get("replicate")
        if round_robin:
            agent = record.get("agent_id")
            round_number = record.get("round")
            key = (
                (condition, replicate, agent, round_number)
                if isinstance(condition, str) and isinstance(replicate, int)
                and isinstance(agent, str) and isinstance(round_number, int)
                else None
            )
        else:
            key = (
                (condition, replicate)
                if isinstance(condition, str) and isinstance(replicate, int)
                else None
            )
        if key is None:
            issues.append({"kind": "record", "reason": "condition or replicate is invalid"})
            continue
        seen[key] += 1
        if key not in expected:
            issue = {"kind": "unexpected_group", "condition_id": condition,
                     "replicate": replicate}
            if round_robin:
                issue.update(agent_id=agent, round=round_number)
            issues.append(issue)
        if record.get("status") != "completed":
            issue = {"kind": "response_status", "condition_id": condition,
                     "replicate": replicate, "status": record.get("status")}
            if round_robin:
                issue.update(agent_id=agent, round=round_number)
            issues.append(issue)
        if not isinstance(record.get("request_sha256"), str) or not isinstance(record.get("response_sha256"), str):
            issue = {"kind": "binding", "condition_id": condition, "replicate": replicate}
            if round_robin:
                issue.update(agent_id=agent, round=round_number)
            issues.append(issue)
    for key in sorted(expected):
        count = seen[key]
        if count == 0:
            issue = {"kind": "missing_group", "condition_id": key[0], "replicate": key[1]}
            if round_robin:
                issue.update(agent_id=key[2], round=key[3])
            issues.append(issue)
        elif count > 1:
            issue = {"kind": "duplicate_group", "condition_id": key[0],
                     "replicate": key[1], "count": count}
            if round_robin:
                issue.update(agent_id=key[2], round=key[3])
            issues.append(issue)
    result = {
        "schema_version": COVERAGE_SCHEMA,
        "expected_count": len(expected),
        "observed_count": len(records),
        "complete": not issues and len(records) == len(expected),
        "issues": issues,
    }
    if round_robin:
        result.update(protocol="round_robin", agents=list(agents), rounds=rounds)
    return result


def validate_response_coverage(value: object) -> dict[str, object]:
    required = {"schema_version", "expected_count", "observed_count", "complete", "issues"}
    allowed = required | {"protocol", "agents", "rounds"}
    if not isinstance(value, Mapping) or not required.issubset(value) or not set(value).issubset(allowed) \
            or value["schema_version"] != COVERAGE_SCHEMA:
        raise ArtifactValidationError("Subject response coverage fields differ.")
    if type(value["expected_count"]) is not int or value["expected_count"] < 0:
        raise ArtifactValidationError("Subject response expected count is invalid.")
    if type(value["observed_count"]) is not int or value["observed_count"] < 0:
        raise ArtifactValidationError("Subject response observed count is invalid.")
    if type(value["complete"]) is not bool or not isinstance(value["issues"], list):
        raise ArtifactValidationError("Subject response coverage status is invalid.")
    if "protocol" in value:
        if value["protocol"] not in {"independent", "round_robin"}:
            raise ArtifactValidationError("Subject response coverage protocol is invalid.")
        if value["protocol"] == "round_robin":
            if (not isinstance(value.get("agents"), list)
                    or not value["agents"]
                    or any(not isinstance(item, str) or not item for item in value["agents"])
                    or type(value.get("rounds")) is not int
                    or value["rounds"] < 1):
                raise ArtifactValidationError("Subject response coverage round-robin fields are invalid.")
        elif "agents" in value or "rounds" in value:
            raise ArtifactValidationError("Independent coverage cannot declare round-robin fields.")
    return dict(value)
