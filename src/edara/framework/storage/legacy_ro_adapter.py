"""Strictly read-only adapter for legacy inspection, preview, and verification.

Consolidates read-only inspection/preview/verification functions from the retired
`execution/retained_liabilities.py`, `policy/plan_design_recovery.py`, and
`policy/source_review_reference_recovery.py` modules, and provides schema-era
detection (`core_v2`, `r1_policy_v1`, `legacy_p3`) for historical databases.

Read-only guarantees:
- Paths (`Path | str`) are always opened via `storage.readonly.readonly_connection`
  (`?mode=ro` + `PRAGMA query_only=ON`).
- Existing `sqlite3.Connection` instances execute strictly `SELECT` / `PRAGMA`
  queries guarded by `has_table(...)`.
- No write/mutation entrypoints (`apply_*`, `record_*`, `INSERT`/`UPDATE`/`DELETE`)
  exist in this module.
- Never imported by hot-path write modules (`execution/operations.py`,
  `execution/service.py`, `execution/output.py`, `policy/tree_engine.py`).
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..domain.science import ParsedDocument
from ..execution.output_contract import OutputContract, OutputIssue, decode_output
from ..execution.read_scope import memoized_read
from ..execution.store import canonical, digest, has_table, row, rows
from ..research.references import project_references
from .readonly import readonly_connection

# ---------------------------------------------------------------------------
# Constants (from retained_liabilities, plan_design_recovery, source_review)
# ---------------------------------------------------------------------------

PROTOCOL = "retained-rejected-billing/v1"
FIELD = "retained_billing_liabilities"
TOP_KEYS = {"protocol", "authorization_id", "authorization_sha256", "topic_budget_limit_microusd", "operations"}
ITEM_KEYS = {
    "operation_id",
    "attempt_number",
    "origin_execution_id",
    "request_sha256",
    "request_fingerprint",
    "raw_id",
    "raw_sha256",
    "held_microusd",
    "http_status",
}

REPLACEMENT_PROTOCOL = "unstarted-policy-replacement/v1"
REPLACEMENT_FIELD = "unstarted_execution_replacement"
REPLACEMENT_REQUEST_FIELDS = {
    "predecessor_execution_id",
    "predecessor_config_sha256",
    "expected_control_revision",
    "round_id",
    "authorization_id",
    "authorization_sha256",
    "reason",
}
REPLACEMENT_FIELDS = REPLACEMENT_REQUEST_FIELDS | {
    "protocol",
    "predecessor_command_sha256",
    "topic_budget_revision",
    "run_budget_limit_microusd",
}

PLAN_DESIGN_PROCESSOR = "plan-design-interpretation/v2"
PROCESSOR = PLAN_DESIGN_PROCESSOR

SOURCE_REVIEW_PROCESSOR = "source-review-reference-interpretation/v1"
REFERENCE_FIELDS = ("/findings/*/candidate_ids/*",)
COVERAGE_ERROR = "Independent source Review must assess every selected core source against every criterion"
ARXIV_ID = r"(?:[0-9]{4}[.][0-9]{4,5}|[a-z.-]+/[0-9]{7})"
HEADER = re.compile(r"^arXiv:\s*(" + ARXIV_ID + r")(v[0-9]+)?(?:\s|$)", re.IGNORECASE)

TOPIC_CORE_PROTOCOL = "topic-core-contracts/v1"
SOURCE_POLICY_PROTOCOL = "topic-core-sources/v1"
SOURCE_CRITERIA = ("topic_relevance", "technical_coverage", "redundancy", "selection_bound")


# ---------------------------------------------------------------------------
# Path / Connection Read-Only Helpers & Era Detection
# ---------------------------------------------------------------------------

def _resolve_db_path(target: str | Path) -> Path:
    path = Path(target)
    return path / "research.db" if path.is_dir() else path


def detect_schema_era(conn: sqlite3.Connection) -> Literal["core_v2", "r1_policy_v1", "legacy_p3", "unknown"]:
    """Classify a SQLite research database schema without modifying it."""
    if has_table(conn, "research_tree_branches") or has_table(conn, "research_tree_checkpoints"):
        return "core_v2"
    if has_table(conn, "research_versions") and (
        has_table(conn, "policy_runs")
        or has_table(conn, "policy_steps")
        or has_table(conn, "policy_science_mandates")
        or has_table(conn, "policy_research_tree_versions")
    ):
        return "r1_policy_v1"
    if has_table(conn, "p3_proposals") or has_table(conn, "p2_corpus") or has_table(conn, "p2_branches"):
        return "legacy_p3"
    if has_table(conn, "research_versions") or has_table(conn, "execution_state"):
        return "r1_policy_v1"
    return "unknown"


# ---------------------------------------------------------------------------
# Retained Liabilities Read-Only Validation & Inspection
# ---------------------------------------------------------------------------

def _fail(message: str) -> None:
    raise FrameworkError("retained_billing_authorization_invalid", message)


def validate_config(config: dict) -> dict | None:
    value = config.get(FIELD)
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != TOP_KEYS or value.get("protocol") != PROTOCOL:
        _fail("Use the exact versioned retained-billing authorization schema")
    if not isinstance(value["authorization_id"], str) or not value["authorization_id"].strip():
        _fail("An explicit user authorization identity is required")
    if not isinstance(value["authorization_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", value["authorization_sha256"]):
        _fail("The user authorization must have a content hash")
    if type(value["topic_budget_limit_microusd"]) is not int or value["topic_budget_limit_microusd"] <= 0:
        _fail("Retain the original positive Topic budget cap")
    if not isinstance(value["operations"], list) or not value["operations"]:
        _fail("Authorize exact operations, not a blanket unknown exception")
    seen = set()
    for item in value["operations"]:
        if not isinstance(item, dict) or set(item) != ITEM_KEYS:
            _fail("Each operation must bind its original attempt, request, raw and full hold")
        if any(not isinstance(item[k], str) or not item[k] for k in ("operation_id", "origin_execution_id", "raw_id")):
            _fail("Operation, origin and raw identities must be explicit")
        if any(
            not isinstance(item[k], str) or not re.fullmatch("[0-9a-f]{64}", item[k])
            for k in ("request_sha256", "request_fingerprint", "raw_sha256")
        ):
            _fail("Request and raw fingerprints must be complete SHA256 values")
        if (
            type(item["attempt_number"]) is not int
            or item["attempt_number"] < 1
            or type(item["held_microusd"]) is not int
            or item["held_microusd"] < 0
        ):
            _fail("Attempt and hold must be exact nonnegative integer identities")
        if type(item["http_status"]) is not int or item["http_status"] != 400:
            _fail("This version only supports a captured HTTP 400 context rejection")
        if item["operation_id"] in seen:
            _fail("An operation cannot be authorized twice")
        seen.add(item["operation_id"])
    return value


def get_execution(conn: sqlite3.Connection, identity: str) -> dict | None:
    if not has_table(conn, "execution_state") or not has_table(conn, "jobs"):
        return None
    value = row(
        conn,
        "SELECT s.execution_id,s.source,s.config_json,s.config_sha256,s.desired_control,"
        "s.owner_epoch,j.status,j.payload FROM execution_state s "
        "JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?",
        (identity,),
    )
    if value:
        value["config"] = json.loads(value["config_json"])
        value["command"] = json.loads(value["payload"])
        if digest(value["config"]) != value["config_sha256"]:
            _fail("The frozen execution configuration hash is invalid")
    return value


_execution = get_execution


def ancestor_ids(conn: sqlite3.Connection, predecessor: str | None) -> list[str]:
    result, cursor = [], predecessor
    while cursor:
        if cursor in result:
            _fail("Engineering predecessor chain contains a cycle")
        execution = get_execution(conn, cursor)
        if execution is None or execution["command"].get("kind") != "policy":
            _fail("The engineering ancestor must be an existing Policy execution")
        result.append(cursor)
        cursor = (
            execution["config"].get("engineering_predecessor_execution_id")
            or execution["config"].get("scientific_predecessor_execution_id")
        )
    return result


def describe(conn: sqlite3.Connection, operation_id: str) -> dict:
    from ..execution.operations import OperationService

    operation = OperationService(conn).get(operation_id)
    if not operation or not operation["raw"]:
        _fail("A complete captured response is required")
    raw = operation["raw"]
    response = json.loads(raw["raw_json"])
    attempt = next((a for a in operation["attempts"] if a["number"] == raw["attempt_number"]), None)
    if not attempt:
        _fail("Captured response has no original attempt")
    return {
        "operation_id": operation_id,
        "attempt_number": attempt["number"],
        "origin_execution_id": operation["execution_id"],
        "request_sha256": operation["request_hash"],
        "request_fingerprint": operation["prepared"]["request_fingerprint"],
        "raw_id": raw["raw_id"],
        "raw_sha256": raw["raw_hash"],
        "held_microusd": attempt["held_microusd"],
        "http_status": response.get("status_code"),
    }


def _validate_named(
    conn: sqlite3.Connection,
    authorization: dict,
    ancestors: set[str],
    *,
    context_statuses: tuple[int, ...] = (400,),
) -> set[str]:
    from ..execution.service import RuntimeService

    if not RuntimeService(conn).retains_budget_limit("topic", authorization["topic_budget_limit_microusd"]):
        _fail("Retain the original Topic budget or its explicitly receipted grants; liability authorization cannot change it")
    return _validate_named_records(conn, authorization, tuple(sorted(ancestors)), context_statuses)


@memoized_read
def _validate_named_records(
    conn: sqlite3.Connection,
    authorization: dict,
    ancestors: tuple[str, ...],
    context_statuses: tuple[int, ...],
) -> set[str]:
    from ..execution.operations import OperationService

    covered: set[str] = set()
    for item in authorization["operations"]:
        operation = OperationService(conn).get(item["operation_id"])
        if not operation or operation["execution_id"] not in ancestors or describe(conn, item["operation_id"]) != item:
            _fail("The named liability does not match its frozen origin/request/raw/hold")
        if any(
            a["number"] != item["attempt_number"]
            and (a["transport_status"] in {"dispatching", "outcome_unknown"} or a["billing_status"] == "billing_unknown")
            for a in operation["attempts"]
        ):
            _fail("An exact attempt authorization cannot cover another unresolved attempt")
        raw = operation["raw"]
        response = json.loads(raw["raw_json"])
        attempt = next(a for a in operation["attempts"] if a["number"] == item["attempt_number"])
        if (
            attempt["transport_status"] != "response_captured"
            or attempt["billing_status"] != "billing_unknown"
            or attempt["held_microusd"] != attempt["quote_microusd"]
            or digest(operation["request"]) != operation["request_hash"]
            or operation["request"].get("prepared") != operation["prepared"]
            or digest(response) != raw["raw_hash"]
            or response.get("request_fingerprint") != item["request_fingerprint"]
        ):
            _fail("Only the unchanged full hold of a captured rejection may be carried")
        try:
            body = json.loads(base64.b64decode(response["body_base64"], validate=True))
        except (ValueError, TypeError, KeyError):
            _fail("Captured rejection must have a complete structured error body")
        processing = operation.get("original_processing") or operation.get("processing") or {}
        if (
            response.get("status_code") not in context_statuses
            or not isinstance(body, dict)
            or not isinstance(body.get("error"), dict)
            or not body["error"]
            or any(body.get(key) for key in ("choices", "output", "content", "candidates"))
            or processing.get("raw_id") != raw["raw_id"]
            or processing.get("status") != "invalid"
            or processing.get("error_code") != "model_context_exceeded"
            or processing.get("result_json") is not None
        ):
            _fail("A scientific rejection or an uncertain delivery is not a captured context rejection")
        settlement = (
            row(
                conn,
                "SELECT raw_id FROM execution_settlements WHERE operation_id=? AND attempt_number=? AND status='billing_unknown'",
                (item["operation_id"], item["attempt_number"]),
            )
            if has_table(conn, "execution_settlements")
            else None
        )
        if not settlement or settlement["raw_id"] != raw["raw_id"]:
            _fail("The original unconfirmed settlement must remain bound to this raw response")
        covered.add(item["operation_id"])
    return covered


def validated_operation_ids(conn: sqlite3.Connection, config: dict) -> set[str]:
    from ..policy.preparation_handoff import FIELD as PREPARATION_HANDOFF, parent_binding

    authorization = validate_config(config)
    if authorization is None:
        return set()
    if config.get(PREPARATION_HANDOFF) is not None:
        predecessor = parent_binding(conn, config)
        return validated_operation_ids(conn, predecessor["config"])
    if (
        config.get("authorization_scope") != "research_plan"
        or config.get("research_tree", {}).get("completion_target") != "plan_reviewed"
    ):
        _fail("Retained rejection authority is limited to research ending at plan_reviewed")
    if config.get("round_id"):
        from ..policy import research_rounds

        stored = research_rounds.get(conn, config["round_id"])
        if not stored or stored.get("retained_billing_liabilities") != authorization:
            _fail("The round must carry this exact original liability authorization")
        ancestors = research_rounds.liability_origins(conn, config["round_id"])
    else:
        predecessor = config.get("engineering_predecessor_execution_id")
        if not isinstance(predecessor, str) or not predecessor:
            _fail("Retained billing requires an explicit engineering predecessor or round receipt")
        ancestors = set(ancestor_ids(conn, predecessor))
    return _validate_named(conn, authorization, ancestors)


def carryover_preview(conn: sqlite3.Connection, authorization: dict | None, predecessor_execution_id: str | None) -> dict:
    result: dict[str, Any] = {
        "authorized_operation_ids": [],
        "origin_execution_ids": [],
        "retained_hold_microusd": 0,
        "blocking_reasons": [],
    }
    try:
        authorization = validate_config({FIELD: authorization})
        origins: set[str] = set()
        if predecessor_execution_id:
            predecessor = get_execution(conn, predecessor_execution_id)
            if not predecessor or predecessor["command"].get("kind") != "policy":
                _fail("A research-round predecessor must be an existing Policy execution")
            origins.update(ancestor_ids(conn, predecessor_execution_id))
            if predecessor["config"].get("round_id"):
                from ..policy.research_rounds import liability_origins

                origins.update(liability_origins(conn, predecessor["config"]["round_id"]))
        covered = _validate_named(conn, authorization, origins) if authorization is not None else set()
        result.update(
            authorized_operation_ids=sorted(covered),
            origin_execution_ids=sorted(origins),
            retained_hold_microusd=sum(x["held_microusd"] for x in authorization["operations"]) if authorization else 0,
            blocking_reasons=unresolved(conn, covered=covered, include_not_sent=True),
        )
    except (FrameworkError, ValueError, KeyError, TypeError) as error:
        result["blocking_reasons"] = [
            {"code": getattr(error, "code", "retained_billing_authorization_invalid"), "message": str(error)}
        ]
    return result


def unresolved(
    conn: sqlite3.Connection,
    *,
    covered: Any = (),
    include_not_sent: bool = False,
    job_ids: Any = None,
) -> list[dict]:
    """Read-only unresolved operations/calls check across legacy & current tables."""
    covered_set = set(covered)
    result: list[dict] = []
    scoped: set[str] | None = None
    if job_ids is not None:
        job_ids_tuple = tuple(job_ids)
        if not job_ids_tuple:
            return []
        marks = ",".join("?" for _ in job_ids_tuple)
        scoped = set()
        if has_table(conn, "execution_operations"):
            scoped.update(
                x["operation_id"]
                for x in rows(conn, f"SELECT operation_id FROM execution_operations WHERE job_id IN ({marks})", job_ids_tuple)
            )
        if has_table(conn, "execution_continuations"):
            scoped.update(
                x["operation_id"]
                for x in rows(conn, f"SELECT operation_id FROM execution_continuations WHERE job_id IN ({marks})", job_ids_tuple)
            )
        if has_table(conn, "calls"):
            scoped.update(
                x["call_id"]
                for x in rows(conn, f"SELECT call_id FROM calls WHERE job_id IN ({marks})", job_ids_tuple)
            )
    if has_table(conn, "execution_operations") and has_table(conn, "execution_attempts"):
        for item in rows(
            conn,
            "SELECT DISTINCT operation_id FROM execution_attempts WHERE billing_status='billing_unknown' "
            "OR transport_status IN ('dispatching','outcome_unknown')",
        ):
            if scoped is not None and item["operation_id"] not in scoped:
                continue
            if _retention_proof(conn, item["operation_id"]):
                covered_set.add(item["operation_id"])
    if has_table(conn, "execution_attempts"):
        statuses = "'dispatching','outcome_unknown'" + (",'not_sent'" if include_not_sent else "")
        has_raw = has_table(conn, "execution_raw_responses")
        for item in rows(
            conn,
            f"SELECT operation_id,number,transport_status,billing_status,held_microusd FROM execution_attempts "
            f"WHERE transport_status IN ({statuses}) OR billing_status='billing_unknown'",
        ):
            if scoped is not None and item["operation_id"] not in scoped:
                continue
            if item["operation_id"] in covered_set:
                continue
            if (
                item["transport_status"] == "not_sent"
                and has_raw
                and row(
                    conn,
                    "SELECT 1 FROM execution_raw_responses WHERE operation_id=? AND attempt_number>?",
                    (item["operation_id"], item["number"]),
                )
            ):
                continue
            result.append({"code": "unresolved_operation", **item})
    if has_table(conn, "calls"):
        phases = "'unknown','dispatching','received_raw'" + (",'prepared','not_sent'" if include_not_sent else "")
        for item in rows(conn, f"SELECT call_id,phase FROM calls WHERE phase IN ({phases})"):
            if scoped is not None and item["call_id"] not in scoped:
                continue
            if item["phase"] == "prepared" and has_table(conn, "execution_operations"):
                from ..execution.service import RuntimeService

                operation = row(conn, "SELECT job_id FROM execution_operations WHERE operation_id=?", (item["call_id"],))
                if (
                    operation
                    and RuntimeService(conn).supersession(operation["job_id"])
                    and not (
                        has_table(conn, "execution_attempts")
                        and row(conn, "SELECT 1 FROM execution_attempts WHERE operation_id=?", (item["call_id"],))
                    )
                ):
                    continue
            if item["call_id"] not in covered_set and not any(r.get("operation_id") == item["call_id"] for r in result):
                result.append({"code": "unresolved_call", "operation_id": item["call_id"], "phase": item["phase"]})
    return result


@memoized_read
def _retention_proof(conn: sqlite3.Connection, operation_id: str) -> bool:
    from ..execution.operations import OperationService
    from ..providers.resilience import retained_transport

    operation = OperationService(conn).get(operation_id)
    return bool(
        retained_transport(conn, operation)
        or retained_schema_rejection(conn, operation)
        or retained_panel_resilience_rejection(conn, operation)
    )


def retained_panel_resilience_rejection(conn: sqlite3.Connection, operation: dict | None) -> bool:
    if not operation or operation["profile"].get("effect_type"):
        return False
    role = (operation["request"].get("output_contract") or {}).get("role")
    if role not in {"research_reviewer", "output_correction"}:
        return False
    attempts = operation.get("attempts") or []
    if not attempts or any(a["transport_status"] in {"dispatching", "outcome_unknown"} for a in attempts):
        return False
    if any(
        a["billing_status"] == "billing_unknown"
        and (a["transport_status"] != "response_captured" or a["held_microusd"] != a["quote_microusd"])
        for a in attempts
    ):
        return False
    raw = operation.get("raw") or {}
    try:
        response = json.loads(raw.get("raw_json") or "{}")
    except ValueError:
        return False
    status_code = response.get("status_code")
    processing = operation.get("original_processing") or operation.get("processing") or {}
    if not (
        isinstance(status_code, int)
        and status_code >= 400
        and processing.get("raw_id") == raw.get("raw_id")
        and processing.get("status") == "invalid"
        and processing.get("error_code") == "provider_http_error"
        and processing.get("result_json") is None
    ):
        return False
    if not (has_table(conn, "research_review_attempts") and has_table(conn, "research_review_bundles")):
        return False
    job_ids = {operation["job_id"]}
    if has_table(conn, "jobs") and any(r["name"] == "parent_job_id" for r in rows(conn, "PRAGMA table_info(jobs)")):
        ancestors = rows(
            conn,
            "WITH RECURSIVE a(job_id, parent_job_id) AS ("
            "SELECT job_id, parent_job_id FROM jobs WHERE job_id=? "
            "UNION ALL SELECT j.job_id, j.parent_job_id FROM jobs j JOIN a ON j.job_id=a.parent_job_id"
            ") SELECT job_id FROM a",
            (operation["job_id"],),
        )
        job_ids.update(item["job_id"] for item in ancestors)
    marks = ",".join("?" for _ in job_ids)
    rra_rows = rows(
        conn,
        f"SELECT attempt_id, bundle_id, job_id, call_ids_json FROM research_review_attempts WHERE job_id IN ({marks})",
        tuple(sorted(job_ids)),
    )
    if not rra_rows:
        return False
    from ..research.reviews import PANEL_RESILIENCE_PROTOCOL, evaluate_bundle

    for rra in rra_rows:
        try:
            call_ids = json.loads(rra.get("call_ids_json") or "[]")
        except ValueError:
            call_ids = []
        if rra["job_id"] != operation["job_id"] and operation["operation_id"] not in call_ids:
            continue
        bundle_row = row(conn, "SELECT policy_json FROM research_review_bundles WHERE bundle_id=?", (rra["bundle_id"],))
        if not bundle_row:
            continue
        try:
            policy = json.loads(bundle_row["policy_json"] or "{}")
        except ValueError:
            continue
        if policy.get("panel_resilience") != PANEL_RESILIENCE_PROTOCOL:
            continue
        verdict = evaluate_bundle(conn, rra["bundle_id"])
        if not verdict.get("review_completed"):
            continue
        panel = verdict.get("panel_resilience") or verdict.get("panel_degradation") or {}
        if panel.get("protocol") != PANEL_RESILIENCE_PROTOCOL or panel.get("mode") not in {"standby_failover", "degraded_quorum"}:
            continue
        if any(seat.get("attempt_id") == rra["attempt_id"] for seat in panel.get("failed_seats") or ()):
            return True
    return False


def retained_schema_rejection(conn: sqlite3.Connection, operation: dict | None) -> bool:
    from ..execution.correction import captured_capacity_failure
    from ..execution.service import RuntimeService

    if not operation or operation["profile"].get("effect_type"):
        return False
    attempts = operation.get("attempts") or []
    if any(a["transport_status"] in {"dispatching", "outcome_unknown"} for a in attempts):
        return False
    raw = operation.get("raw") or {}
    response = json.loads(raw.get("raw_json") or "{}") if raw else {}
    processing = operation.get("original_processing") or operation.get("processing") or {}
    has_slot = has_table(conn, "execution_commands") and bool(
        row(
            conn,
            "SELECT 1 FROM execution_commands WHERE idempotency_key LIKE ? LIMIT 1",
            (f"output-correction:{operation['operation_id']}:%",),
        )
    )
    if (
        response.get("status_code") == 400
        and processing.get("raw_id") == raw.get("raw_id")
        and processing.get("status") == "invalid"
        and processing.get("error_code") == "provider_http_error"
        and processing.get("result_json") is None
        and has_slot
    ):
        return True
    if captured_capacity_failure(conn, operation) and has_slot:
        authority = {
            "topic_budget_limit_microusd": RuntimeService(conn).budget()["limit_microusd"],
            "operations": [describe(conn, operation["operation_id"])],
        }
        _validate_named(conn, authority, {operation["execution_id"]}, context_statuses=(400, 413, 422))
        return True
    return False


def _replacement_command(parent_command: dict, marker: dict) -> dict:
    return {**parent_command, "policy_run_id": "policy-" + digest([REPLACEMENT_PROTOCOL, marker])[:16]}


def validate_unstarted_replacement(
    conn: sqlite3.Connection,
    command: dict,
    config: dict,
    *,
    source: str | None = None,
    budget_microusd: int | None = None,
) -> dict:
    from ..execution.service import RuntimeService
    from ..policy import research_rounds

    marker = config.get(REPLACEMENT_FIELD)
    if not isinstance(marker, dict) or set(marker) != REPLACEMENT_FIELDS or marker.get("protocol") != REPLACEMENT_PROTOCOL:
        _fail("Use the exact unstarted-execution replacement binding")
    if source is not None and source not in {"human", "cli"}:
        _fail("Unstarted replacement needs an explicit human or CLI command")
    if any(not isinstance(marker[k], str) or not marker[k].strip() for k in ("predecessor_execution_id", "round_id", "authorization_id", "reason")):
        _fail("Replacement authority, predecessor and round must be explicit")
    for key in ("predecessor_config_sha256", "predecessor_command_sha256", "authorization_sha256", "topic_budget_revision"):
        if not isinstance(marker[key], str) or not re.fullmatch("[0-9a-f]{64}", marker[key]):
            _fail("Replacement must bind exact original configuration and authorization hashes")
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(marker["predecessor_execution_id"])
    if (
        not parent
        or parent["command"].get("kind") != "policy"
        or parent["status"] != "queued"
        or parent["desired_control"] != "run"
        or parent["started_at"] is not None
        or parent["owner_epoch"] is not None
        or parent["inflight"]
    ):
        _fail("Only an unstarted queued Policy with no worker ownership may be replaced")
    if (
        type(marker["expected_control_revision"]) is not int
        or parent["control_revision"] != marker["expected_control_revision"]
        or parent["config_sha256"] != marker["predecessor_config_sha256"]
        or digest(parent["config"]) != parent["config_sha256"]
        or digest(parent["command"]) != marker["predecessor_command_sha256"]
    ):
        _fail("The original queued control/configuration binding changed")
    identity = marker["round_id"]
    if identity != research_rounds.active_id(conn) or identity != research_rounds.scope_id(conn) or parent["config"].get("round_id") != identity:
        _fail("Replacement must remain in its exact active research round")
    if has_table(conn, "jobs") and row(conn, "SELECT 1 FROM jobs WHERE execution_id=? AND job_id<>? LIMIT 1", (parent["execution_id"], parent["execution_id"])):
        _fail("A queued execution with child work is not an unstarted replacement")
    for table in ("policy_runs", "execution_operations", "execution_attempts"):
        if has_table(conn, table) and row(conn, f"SELECT 1 FROM {table} WHERE execution_id=? LIMIT 1", (parent["execution_id"],)):
            _fail("A recorded Policy run or prepared/attempted operation prevents replacement")
    owner = row(conn, "SELECT * FROM execution_owner WHERE singleton=1") if has_table(conn, "execution_owner") else None
    if owner and owner.get("owner_id") and (owner.get("expires_at") or 0) > time.time():
        _fail("Release the topic owner lease before replacing queued work")
    expected = dict(parent["config"])
    activation = expected.pop("source_selection_transition", None)
    if activation is not None and has_table(conn, "execution_commands"):
        saved = row(conn, "SELECT result_json FROM execution_commands WHERE execution_id=? AND kind='submit'", (parent["execution_id"],))
        proof = (json.loads(saved["result_json"]).get("source_selection_transition") or {}) if saved else {}
        if (
            proof.get("successor_execution_id") != parent["execution_id"]
            or proof.get("successor_config_sha256") != parent["config_sha256"]
            or proof.get("predecessor_execution_id") != activation.get("predecessor_execution_id")
        ):
            _fail("Removing a one-time activation marker requires its exact original handoff receipt")
    expected.pop(REPLACEMENT_FIELD, None)
    expected.update(engineering_predecessor_execution_id=parent["execution_id"], **{REPLACEMENT_FIELD: marker})
    if config != expected or command != _replacement_command(parent["command"], marker):
        _fail("Replacement may change only Policy run identity and the exact predecessor binding")
    if has_table(conn, "policy_runs") and row(conn, "SELECT 1 FROM policy_runs WHERE policy_run_id=?", (command["policy_run_id"],)):
        _fail("The replacement Policy run identity is already in use")
    budget = runtime.budget()
    run_limit = parent["budget"]["limit_microusd"]
    if (
        type(marker["run_budget_limit_microusd"]) is not int
        or marker["run_budget_limit_microusd"] != run_limit
        or budget_microusd is not None and budget_microusd != run_limit
        or budget["budget_revision"] != marker["topic_budget_revision"]
        or budget["blocked"]
        or budget["available_microusd"] is None
        or budget["available_microusd"] < 0
    ):
        _fail("An execution replacement cannot reset budgets or discard liabilities")
    covered = validated_operation_ids(conn, config)
    pending = unresolved(conn, covered=covered, include_not_sent=True)
    if pending:
        _fail("Resolve unrelated uncertain operations before replacement: " + json.dumps(pending, sort_keys=True))
    others = (
        rows(
            conn,
            "SELECT e.execution_id FROM execution_state e JOIN jobs j ON j.job_id=e.execution_id "
            "WHERE json_extract(e.config_json,'$.round_id')=? AND json_extract(j.payload,'$.kind')='policy' "
            "AND e.execution_id<>? AND e.desired_control='run' AND j.status IN ('queued','running','draining','paused','waiting')",
            (identity, parent["execution_id"]),
        )
        if has_table(conn, "execution_state") and has_table(conn, "jobs")
        else []
    )
    if others:
        _fail("Another Policy execution still has dispatch authority in this round")
    return {
        "protocol": REPLACEMENT_PROTOCOL,
        "predecessor_execution_id": parent["execution_id"],
        "predecessor_config_sha256": parent["config_sha256"],
        "predecessor_control_revision": parent["control_revision"],
        "predecessor_policy_run_id": parent["command"].get("policy_run_id"),
        "successor_policy_run_id": command["policy_run_id"],
        "round_id": identity,
        "authorization_id": marker["authorization_id"],
        "authorization_sha256": marker["authorization_sha256"],
        "topic_budget": budget,
        "run_budget_limit_microusd": run_limit,
        "holds_released": False,
        "budget_granted": False,
    }


def unstarted_replacement_preview(conn: sqlite3.Connection, request: dict) -> dict:
    from ..execution.service import RuntimeService

    if not isinstance(request, dict) or set(request) != REPLACEMENT_REQUEST_FIELDS:
        _fail("Specify the queued predecessor, exact revision, round and replacement authorization")
    runtime = RuntimeService(conn)
    parent = runtime.get_execution(request["predecessor_execution_id"])
    if not parent:
        _fail("The queued predecessor does not exist")
    marker = {
        **request,
        "protocol": REPLACEMENT_PROTOCOL,
        "predecessor_command_sha256": digest(parent["command"]),
        "topic_budget_revision": runtime.budget()["budget_revision"],
        "run_budget_limit_microusd": parent["budget"]["limit_microusd"],
    }
    config = {k: v for k, v in parent["config"].items() if k not in {"source_selection_transition", REPLACEMENT_FIELD}}
    config.update(engineering_predecessor_execution_id=parent["execution_id"], **{REPLACEMENT_FIELD: marker})
    command = _replacement_command(parent["command"], marker)
    proof = validate_unstarted_replacement(conn, command, config, source="cli", budget_microusd=parent["budget"]["limit_microusd"])
    body = {
        "protocol": REPLACEMENT_PROTOCOL,
        "request": request,
        "command": command,
        "config": config,
        "budget_microusd": parent["budget"]["limit_microusd"],
        "proof": proof,
        "model_calls_required": 0,
        "applicable": True,
    }
    return {**body, "preview_id": digest(body)}


def preview_retained_liabilities(conn: sqlite3.Connection, config: dict) -> dict:
    from ..execution.service import RuntimeService

    budget = RuntimeService(conn).budget()
    result: dict[str, Any] = {
        "valid": False,
        "authorized_operation_ids": [],
        "retained_hold_microusd": 0,
        "topic_budget": budget,
        "blocking_reasons": [],
        "protocol": PROTOCOL,
    }
    try:
        covered = validated_operation_ids(conn, config)
        authorization = config.get(FIELD)
        predecessor_id = config.get("engineering_predecessor_execution_id")
        predecessor = get_execution(conn, predecessor_id) if predecessor_id else None
        if predecessor_id:
            if config.get("research_route_continuation") is not None:
                _fail("Legacy research_route_continuation is retired in v2")
            elif config.get("mainline_transition") is not None:
                _fail("Legacy mainline_transition is retired in v2")
            elif config.get(REPLACEMENT_FIELD) is not None:
                if not predecessor:
                    _fail("The unstarted replacement predecessor is missing")
                validate_unstarted_replacement(conn, _replacement_command(predecessor["command"], config[REPLACEMENT_FIELD]), config)
            elif config.get("source_selection_transition") is not None:
                from ..policy.research_rounds import validate_source_selection_transition

                if not predecessor:
                    _fail("The source-policy transition predecessor is missing")
                marker = config["source_selection_transition"]
                cmd = {
                    **predecessor["command"],
                    "policy_run_id": "policy-" + digest(["source-selection-transition/v2", marker, config["source_selection_policy"]])[:16],
                }
                validate_source_selection_transition(conn, cmd, config)
            elif not predecessor or predecessor["status"] != "failed" or predecessor["desired_control"] != "run":
                _fail("Engineering continuation needs an inactive failed predecessor with run intent")
            owner = row(conn, "SELECT * FROM execution_owner WHERE singleton=1") if has_table(conn, "execution_owner") else None
            if owner and owner.get("owner_id") and predecessor and owner.get("epoch") == predecessor.get("owner_epoch") and (owner.get("expires_at") or 0) > time.time():
                _fail("The predecessor still has an active owner lease")
        result.update(
            authorized_operation_ids=sorted(covered),
            retained_hold_microusd=sum(x["held_microusd"] for x in authorization["operations"]) if authorization else 0,
        )
        result["blocking_reasons"] = unresolved(conn, covered=covered, include_not_sent=True)
        if (
            budget["blocked"]
            or (authorization is not None and budget["available_microusd"] is None)
            or (budget["available_microusd"] is not None and budget["available_microusd"] < 0)
        ):
            result["blocking_reasons"].append({"code": "budget_unavailable"})
        result["valid"] = not result["blocking_reasons"]
    except (FrameworkError, ValueError, TypeError, KeyError) as error:
        result["blocking_reasons"] = [
            {"code": getattr(error, "code", "retained_billing_authorization_invalid"), "message": str(error)}
        ]
    return result


preview = preview_retained_liabilities


def active_config(conn: sqlite3.Connection) -> dict:
    from ..execution.context import current_context

    context = current_context(conn)
    if context:
        execution = get_execution(conn, context["execution_id"])
        return execution["config"] if execution else {}
    if has_table(conn, "policy_runs"):
        recent = row(conn, "SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1")
        execution = get_execution(conn, recent["execution_id"]) if recent else None
        if execution:
            return execution["config"]
    return {}


def reject_original_request(
    conn: sqlite3.Connection,
    config: dict,
    *,
    work_key: str,
    request_fingerprint: str,
    operation_id: str | None = None,
) -> None:
    from ..execution.operations import OperationService

    for identity in validated_operation_ids(conn, config):
        original = OperationService(conn).get(identity)
        if identity == operation_id or original["work_key"] == work_key or original["prepared"]["request_fingerprint"] == request_fingerprint:
            raise FrameworkError(
                "retained_rejection_replay_forbidden",
                "The carried rejection is audit-only; never resend or repurpose its original request",
            )


@memoized_read
def effective_execution_id(conn: sqlite3.Connection, origin: str | None) -> str | None:
    if not origin or not has_table(conn, "execution_state") or not has_table(conn, "jobs"):
        return origin
    original = get_execution(conn, origin)
    for item in rows(
        conn,
        "SELECT s.execution_id,s.config_json FROM execution_state s "
        "CROSS JOIN jobs j ON j.job_id=s.execution_id "
        "WHERE json_extract(j.payload,'$.kind')='policy' ORDER BY j.rowid DESC",
    ):
        configuration = json.loads(item["config_json"])
        predecessor = (
            configuration.get("engineering_predecessor_execution_id")
            or configuration.get("scientific_predecessor_execution_id")
        )
        if original and any(configuration.get(k) != original["config"].get(k) for k in ("research_tree", "authorization_scope", "mode")):
            continue
        if item["execution_id"] == origin:
            return origin
        if predecessor:
            try:
                if origin in ancestor_ids(conn, predecessor):
                    return item["execution_id"]
            except FrameworkError:
                continue
    return origin


def observation(conn: sqlite3.Connection, config: dict) -> dict | None:
    if config.get(FIELD) is None:
        return None
    covered = validated_operation_ids(conn, config)
    authorization = config[FIELD]
    return {
        "protocol": PROTOCOL,
        "authorization_id": authorization["authorization_id"],
        "authorization_sha256": authorization["authorization_sha256"],
        "operations": [
            {
                "operation_id": x["operation_id"],
                "attempt_number": x["attempt_number"],
                "origin_execution_id": x["origin_execution_id"],
                "held_microusd": x["held_microusd"],
            }
            for x in authorization["operations"]
        ],
        "authorized_operation_ids": sorted(covered),
        "retained_hold_microusd": sum(x["held_microusd"] for x in authorization["operations"]),
        "liability_does_not_block_new_research": True,
        "billing_status": "billing_unknown",
        "holds_released": False,
        "original_request_replay_allowed": False,
        "future_unknown_operations_authorized": False,
        "guidance": (
            "The user authorized retaining these exact captured-rejection liabilities within the Topic budget, "
            "including separately receipted explicit grants. This liability authorization does not itself grant funds. "
            "Do not resend the rejected requests, treat their responses as scientific output, or release their holds. "
            "Other uncertain operations keep their original recovery gates."
        ),
    }


# ---------------------------------------------------------------------------
# Plan Design Recovery Read-Only Inspection & Verification
# ---------------------------------------------------------------------------

def plan_design_applicable(operation: dict | None) -> bool:
    request = (operation or {}).get("request", {})
    contract = request.get("output_contract", {})
    return contract.get("role") == "policy_author_experiment_plan" and contract.get("version") == "structured-output/v1"


def _plan_invalid(message: str) -> FrameworkError:
    return FrameworkError("plan_design_recovery_invalid", message)


def _plan_origin(conn: sqlite3.Connection, operation_id: str) -> dict:
    from ..execution.operations import OperationService
    from ..policy.authoring import validate_author_payload
    from ..research.policy import PLAN_POLICY

    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation or not plan_design_applicable(operation):
        raise _plan_invalid("Only an original Plan author without new correction rights is eligible")
    proof = operations.saved_result(operation_id)
    packet = json.loads(operation["request"]["user"])
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (operation["job_id"],)) if has_table(conn, "jobs") else None
    frozen = json.loads((job or {}).get("payload") or "{}")
    decision = frozen.get("decision", {})
    step = (
        row(conn, "SELECT * FROM policy_steps WHERE action_job_id=?", ((job or {}).get("parent_job_id"),))
        if has_table(conn, "policy_steps")
        else None
    )
    mandate_row = (
        row(conn, "SELECT data_json FROM policy_science_mandates WHERE mandate_version=?", (decision.get("mandate_version"),))
        if has_table(conn, "policy_science_mandates")
        else None
    )
    mandate = json.loads(mandate_row["data_json"]) if mandate_row else {}
    if (
        not step
        or not job
        or job["kind"] != "policy_author_experiment_plan"
        or job.get("execution_id") != operation["execution_id"]
        or json.loads(step["decision_json"]) != decision
        or decision.get("action") != "author_artifact"
        or decision.get("artifact_kind") != "experiment_plan"
        or decision.get("review_policy_version") != PLAN_POLICY
        or mandate.get("target_stage") != "experiment_plan"
        or decision.get("parent_versions") != [mandate.get("plan_proposal_version_id")]
        or packet.get("mandate_version") != decision.get("mandate_version")
    ):
        raise _plan_invalid("Original task must be the exact authorized Plan-only author step")
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    decoded = decode_output(proof["result"], contract)
    payload = decoded["payload"]
    validate_author_payload("experiment_plan", payload, packet)
    errors = (
        rows(
            conn,
            "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND status='invalid' "
            "AND processor_version LIKE 'output-semantic/%' ORDER BY rowid",
            (operation_id, proof["raw_id"]),
        )
        if has_table(conn, "execution_processing")
        else []
    )
    legacy_failures = []
    for err in errors:
        diagnostic = json.loads(err["error"] or "{}").get("original_error", {})
        if not isinstance(diagnostic, dict):
            continue
        failures = diagnostic.get("failures", [])
        if failures and all(
            f.get("field_path", [])[:1] == ["protocol"]
            and f.get("message", "").endswith("Model nodes require an exact profile version and call bound")
            for f in failures
        ):
            legacy_failures.append(err)
    if not legacy_failures:
        raise _plan_invalid("The preserved execution-binding consumer failure is required")
    identity = "process-" + digest([operation_id, proof["raw_id"], PLAN_DESIGN_PROCESSOR])[:32]
    result = {
        "result": payload,
        "metadata": decoded["metadata"],
        "changes": decoded["changes"],
        "request_hash": proof["request_hash"],
        "raw_hash": proof["raw_hash"],
        "original_errors": errors,
        "scientific_content_equal": True,
        "execution_authorized": False,
        "interpretation": "Validate the same prospective design without assigning execution profiles or call limits",
        "requires": ["current_task_bindings", "independent_stage_review", "separate_execution_binding"],
    }
    return {
        "receipt": proof,
        "proof": {"processing_id": identity, "raw_id": proof["raw_id"], "request_hash": proof["request_hash"]},
        "result": result,
        "operation": operation,
    }


def _plan_request(origin: dict) -> dict:
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "interpretation_hash": digest(origin["result"])}


def _plan_preview(origin: dict, saved: Any) -> dict:
    return {
        **_plan_request(origin),
        "status": "ready",
        "recovery_kind": "plan_design",
        "existing_processing": bool(saved),
        "consumer_valid": True,
        "scientific_content_equal": True,
        "execution_authorized": False,
        "publication_allowed": False,
        "scientific_qualification": "not_granted",
        "paid_correction_authority_added": False,
        "model_calls_required_for_recovery": 0,
        "cost_microusd": 0,
        "required_rechecks": origin["result"]["requires"],
        "original_errors": origin["result"]["original_errors"],
        "allowed_actions": [] if saved else ["apply_local_recovery"],
    }


def _plan_saved(conn: sqlite3.Connection, origin: dict) -> dict | None:
    from ..execution.service import RuntimeService

    if not has_table(conn, "execution_processing"):
        return None
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if saved and (
        saved["operation_id"] != origin["receipt"]["operation_id"]
        or saved["raw_id"] != origin["proof"]["raw_id"]
        or saved["processor_version"] != PLAN_DESIGN_PROCESSOR
        or saved["status"] != "valid"
        or saved["result_json"] != canonical(origin["result"])
        or saved["error_code"] != "plan_execution_binding_deferred"
        or saved["error"] != canonical(origin["result"]["original_errors"])
        or RuntimeService(conn)._command("plan-design-recovery:" + origin["receipt"]["operation_id"], _plan_request(origin))
        != _plan_preview(origin, True)
    ):
        raise _plan_invalid("The interpretation differs from its immutable original response or command")
    return saved


def preview_plan_design_recovery(conn: sqlite3.Connection, operation_id: str) -> dict:
    origin = _plan_origin(conn, operation_id)
    return _plan_preview(origin, _plan_saved(conn, origin))


def verified_plan_design_output(
    conn: sqlite3.Connection,
    operation_id: str,
    *,
    job_id: str | None = None,
    request: Any = None,
) -> dict | None:
    from ..execution.operations import OperationService

    if not has_table(conn, "execution_processing") or not row(
        conn,
        "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?",
        (operation_id, PLAN_DESIGN_PROCESSOR),
    ):
        return None
    origin = _plan_origin(conn, operation_id)
    _plan_saved(conn, origin)
    if job_id:
        OperationService(conn).verify_receipt(operation_id, job_id, request)
    elif request is not None:
        OperationService(conn).saved_result(operation_id, request=request)
    return {
        **origin["receipt"],
        **origin["result"],
        "raw_result": origin["receipt"]["result"],
        "processing_id": origin["proof"]["processing_id"],
        "semantic_validation_required": True,
    }


def require_plan_design_interpretation(conn: sqlite3.Connection, job_id: str) -> None:
    from ..execution.operations import OperationService

    if not has_table(conn, "execution_operations") or not has_table(conn, "execution_processing"):
        return
    for item in rows(conn, "SELECT operation_id FROM execution_operations WHERE job_id=?", (job_id,)):
        operation = OperationService(conn).get(item["operation_id"])
        if plan_design_applicable(operation) and row(
            conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? "
            "AND status='invalid' AND processor_version LIKE 'output-semantic/%'",
            (item["operation_id"],),
        ):
            if not verified_plan_design_output(conn, item["operation_id"], job_id=job_id):
                raise OutputIssue(
                    "The original Plan needs explicit local design interpretation before its consumer resumes",
                    classification="consumer_contract",
                    final_reason="apply_original_plan_design_recovery",
                )


# ---------------------------------------------------------------------------
# Source Review Reference Recovery Read-Only Inspection & Verification
# ---------------------------------------------------------------------------

class _CoverageGap(Contract):
    rq_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class _CoreSourceChoice(Contract):
    candidate_id: str = Field(min_length=1)
    role: Literal["core", "auxiliary", "reserve"]
    reason: str = Field(min_length=1)
    rq_ids: tuple[str, ...] = ()
    technical_approach: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()


class _CoreSourcesDraft(Contract):
    items: tuple[_CoreSourceChoice, ...]
    coverage_gaps: tuple[_CoverageGap, ...] = ()


class _CoreSourceFinding(Contract):
    criterion: Literal["topic_relevance", "technical_coverage", "redundancy", "selection_bound"]
    candidate_ids: tuple[str, ...]
    verdict: Literal["accepted", "needs_revision"]
    reason: str = Field(min_length=1)


class _CoreSourcesReview(Contract):
    verdict: Literal["accepted", "needs_revision"]
    findings: tuple[_CoreSourceFinding, ...] = Field(min_length=1)


def _ro_source_keys(hit: dict) -> list[str]:
    values = [str(hit.get(k) or "") for k in ("doi", "external_id", "url")]
    for value in values:
        value = unquote(value).lower().strip()
        doi = re.search(r"10\.\d{4,9}/[^\s?#]+", value)
        if doi:
            return ["doi:" + doi.group(0).rstrip("./")]
        arxiv = re.search(r"(?:arxiv[:/]|abs/|pdf/)(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", value)
        if arxiv:
            return ["arxiv:" + arxiv.group(1)]
    return [str(hit.get("source", "source")) + ":" + str(hit.get("external_id") or hit.get("url") or hit.get("hit_id"))]


def _tc_fail(message: str) -> None:
    raise FrameworkError("topic_core_contract_invalid", message)


def _tc_unique(values: Any, label: str) -> set[str]:
    vals = list(values)
    if any(not isinstance(v, str) or not v.strip() for v in vals) or len(vals) != len(set(vals)):
        _tc_fail(label + " must contain distinct nonempty identities")
    return set(vals)


def _tc_subset(values: Any, allowed: Any, label: str) -> None:
    if not _tc_unique(values, label) <= set(allowed):
        _tc_fail(label + " escapes the frozen packet")


def _tc_binding(packet: dict) -> dict:
    body = {k: v for k, v in packet.items() if k not in {"packet_id", "packet_sha256"}}
    sha = digest(body)
    if (
        packet.get("protocol") != TOPIC_CORE_PROTOCOL
        or packet.get("packet_sha256") != sha
        or packet.get("packet_id") != "topic-core-packet-" + sha[:24]
    ):
        _tc_fail("Packet identity differs from its frozen scope")
    return {
        key: packet[key]
        for key in ("packet_id", "packet_sha256", "round_id", "core_set_id", "core_set_sha256", "target_sha256")
    }


def _tc_validate_core_sources_choices(raw: dict, material: dict, allowed_rq_ids: Any) -> _CoreSourcesDraft:
    policy = material.get("source_selection_policy")
    if (
        not isinstance(policy, dict)
        or set(policy) != {"protocol", "max_sources"}
        or policy.get("protocol") != SOURCE_POLICY_PROTOCOL
        or type(policy.get("max_sources")) is not int
        or not 1 <= policy["max_sources"] <= 12
    ):
        _tc_fail("Source selection requires an explicitly frozen paper limit between one and twelve")
    result = _CoreSourcesDraft.model_validate(raw)
    known = {v["candidate_id"]: v for v in material["candidates"]}
    if not _tc_unique([v.candidate_id for v in result.items], "Source choices") <= set(known):
        _tc_fail("Source choices must reference distinct frozen candidates")
    selected = [item for item in result.items if item.role == "core"]
    if not 1 <= len(selected) <= policy["max_sources"]:
        _tc_fail("Select nonempty core source papers within the frozen limit, including any selected seed")
    source_ids = [known[item.candidate_id].get("source_identity", item.candidate_id) for item in selected]
    _tc_unique([digest(value) if isinstance(value, dict) else value for value in source_ids], "Selected source identities")
    chosen = {item.candidate_id for item in selected}
    unavailable = {item["candidate_id"] for item in material.get("source_recovery", {}).get("blocked_sources", [])}
    if chosen & unavailable:
        _tc_fail("Unavailable sources cannot remain core in the recovery proposal; choose alternatives or disclose reduced coverage")
    if any(len(chosen & set(group["candidate_ids"])) > 1 for group in material.get("source_equivalences", [])):
        _tc_fail("The same paper cannot take multiple core source slots through different candidate identities")
    allowed = set(allowed_rq_ids)
    covered: set[str] = set()
    for item in result.items:
        _tc_subset(item.rq_ids, allowed, "Source question coverage")
        if item.role == "core":
            if not item.rq_ids:
                _tc_fail("Every selected source needs explicit Topic question coverage")
            covered.update(item.rq_ids)
    gaps = _tc_unique({gap.rq_id for gap in result.coverage_gaps}, "Source coverage gaps")
    if gaps | covered != allowed:
        _tc_fail("Source choice must cover or explicitly disclose every scoped question")
    return result


def _tc_validate_core_sources(raw: dict, packet: dict) -> _CoreSourcesDraft:
    _tc_binding(packet)
    if packet["kind"] != "core_sources_draft":
        _tc_fail("Output belongs to a different task")
    material = packet["review_packet"]["artifact"]
    return _tc_validate_core_sources_choices(raw, material, packet["review_packet"]["allowed_rq_ids"])


def _tc_validate_core_sources_review(raw: dict, packet: dict) -> _CoreSourcesReview:
    _tc_binding(packet)
    if packet["kind"] != "core_sources_review":
        _tc_fail("Output belongs to a different task")
    material = packet["review_packet"]["artifact"]
    proposal = material["core_sources"]
    draft = _tc_validate_core_sources_choices(
        {k: proposal[k] for k in ("items", "coverage_gaps")},
        material,
        packet["review_packet"]["allowed_rq_ids"],
    )
    result = _CoreSourcesReview.model_validate(raw)
    known = {item["candidate_id"] for item in material["candidates"]}
    selected = {item.candidate_id for item in draft.items if item.role == "core"}
    checked = {criterion: set() for criterion in SOURCE_CRITERIA}
    for finding in result.findings:
        _tc_subset(finding.candidate_ids, known, "Source Review candidates")
        checked[finding.criterion].update(finding.candidate_ids)
    negative = any(f.verdict == "needs_revision" for f in result.findings)
    if result.verdict == "needs_revision" and negative:
        return result
    if any(not selected <= ids for ids in checked.values()):
        _tc_fail(COVERAGE_ERROR)
    if (result.verdict == "accepted") == negative:
        _tc_fail("Source Review verdict differs from its findings")
    return result


def source_review_applicable(operation: dict | None) -> bool:
    contract = (operation or {}).get("request", {}).get("output_contract", {})
    return contract.get("role") == "topic_core_sources_review" and contract.get("version") == "structured-output/v1"


def _source_invalid(message: str) -> FrameworkError:
    return FrameworkError("source_review_reference_recovery_invalid", message)


def _candidate_work(candidate: dict) -> tuple[str, str | None] | None:
    found: set[tuple[str, str | None]] = set()
    for field in ("url", "external_id"):
        value = candidate.get(field)
        if not isinstance(value, str):
            continue
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
            match = re.fullmatch(r"/(?:abs|pdf)/(" + ARXIV_ID + r")(v[0-9]+)?(?:[.]pdf)?/?", parsed.path, re.IGNORECASE)
        else:
            match = re.fullmatch(r"arxiv:(" + ARXIV_ID + r")(v[0-9]+)?", value, re.IGNORECASE)
        if match:
            work = _ro_source_keys({"url": "https://arxiv.org/abs/" + match.group(1)})[0]
            found.add((work, match.group(2).lower() if match.group(2) else None))
    if len(found) > 1:
        raise _source_invalid("Candidate arXiv identifiers or versions conflict")
    return next(iter(found), None)


def _input_work(conn: sqlite3.Connection, packet: dict, candidate: dict) -> dict:
    from ..p1a.ingest import processing_workspace
    from ..policy import research_rounds

    identity = candidate["candidate_id"]
    if candidate.get("source") != "original_input" or not identity.startswith("input-document:"):
        raise _source_invalid("Only a frozen original-input candidate may be interpreted")
    sha = identity.split(":", 1)[1]
    if not re.fullmatch("[0-9a-f]{64}", sha) or candidate.get("source_identity") != sha:
        raise _source_invalid("The input reference lost its frozen raw SHA256")
    rid = packet["round_id"]
    stored = research_rounds.get(conn, rid)
    inputs = [item for item in (stored or {}).get("original_inputs", []) if item.get("document_sha256") == sha]
    if len(inputs) != 1:
        raise _source_invalid("The original input is not uniquely owned by this round")
    if not has_table(conn, "papers"):
        raise _source_invalid("A unique same-round parsed paper is required")
    papers = [
        paper
        for paper in rows(conn, "SELECT paper_id,raw_sha256,raw_path FROM papers WHERE raw_sha256=?", (sha,))
        if research_rounds.paper_processing_scope(conn, paper["paper_id"]) == rid
        and research_rounds.allows_paper(conn, paper["paper_id"], round_id=rid)
    ]
    if len(papers) != 1:
        raise _source_invalid("A unique same-round parsed paper is required")
    paper = papers[0]
    db_file = conn.execute("PRAGMA database_list").fetchone()[2]
    if not db_file:
        raise _source_invalid("Original source proof requires a file-backed workspace")
    workspace = Path(db_file).resolve().parent
    blob = (workspace / "blobs" / paper["raw_path"]).resolve()
    if blob.parent != (workspace / "blobs").resolve() or not blob.is_file():
        raise _source_invalid("The bound source blob is unavailable")
    raw = blob.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise _source_invalid("Original source bytes changed")
    ingests = []
    if has_table(conn, "events") and has_table(conn, "jobs"):
        for event in rows(
            conn,
            "SELECT event_id,payload FROM events WHERE paper_id=? AND reference=? AND kind='paper_ingested'",
            (paper["paper_id"], paper["paper_id"]),
        ):
            receipt = json.loads(event["payload"])
            job = row(conn, "SELECT execution_id,status FROM jobs WHERE job_id=?", (receipt.get("job_id"),))
            if (
                receipt.get("raw_sha256") == sha
                and receipt.get("processing_scope") == rid
                and job
                and job["execution_id"] == receipt.get("execution_id")
                and job["status"] == "done"
                and research_rounds.execution_round(conn, job["execution_id"]) == rid
            ):
                ingests.append((event, receipt))
    if len(ingests) != 1:
        raise _source_invalid("The exact completed ingestion provenance is missing or ambiguous")
    event, ingest = ingests[0]
    expected = processing_workspace(workspace, rid).resolve()
    if Path(ingest.get("parser_workspace", "")).resolve() != expected:
        raise _source_invalid("The parser artifact directory escaped its recorded round")
    artifacts = []
    for path in (expected / "parser-cache").glob("*.json"):
        payload = path.read_bytes()
        try:
            value = json.loads(payload)
        except (ValueError, UnicodeError):
            continue
        parser_ident = value.get("parser") if isinstance(value, dict) else None
        if not isinstance(parser_ident, dict):
            continue
        key = hashlib.sha256(raw + json.dumps(parser_ident, sort_keys=True).encode()).hexdigest()
        if path.stem != key:
            continue
        try:
            ParsedDocument.model_validate(value)
        except ValueError as error:
            raise _source_invalid("The bound parser artifact violates its saved contract") from error
        headers = []
        for index, item in enumerate(value.get("structure", {}).get("document", {}).get("texts", [])):
            if item.get("label") != "page_header" or not any(p.get("page_no") == 1 for p in item.get("prov", [])):
                continue
            text = item.get("text")
            match = HEADER.match(text) if isinstance(text, str) else None
            if not match:
                continue
            if item.get("orig", text) != text or text not in value["text"]:
                raise _source_invalid("The first-page arXiv header is inconsistent")
            work = _ro_source_keys({"url": "https://arxiv.org/abs/" + match.group(1)})[0]
            headers.append(
                {
                    "work_key": work,
                    "version": match.group(2).lower() if match.group(2) else None,
                    "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                    "path": "/structure/document/texts/" + str(index),
                    "page": 1,
                    "label": "page_header",
                }
            )
        identities = {(h["work_key"], h["version"]) for h in headers}
        if len(identities) != 1:
            raise _source_invalid("No unique explicit first-page arXiv header is bound to this source")
        work, version = next(iter(identities))
        artifacts.append(
            {
                "work_key": work,
                "version": version,
                "parser_cache_key": key,
                "parser_artifact_sha256": hashlib.sha256(payload).hexdigest(),
                "parser_identity_sha256": digest(parser_ident),
                "parser_artifact": str(path.relative_to(workspace)),
                "headers": headers,
            }
        )
    if len(artifacts) != 1:
        raise _source_invalid("The original raw/parser artifact binding is missing or ambiguous")
    return {
        "input_candidate_id": candidate["candidate_id"],
        "paper_id": paper["paper_id"],
        "raw_sha256": sha,
        "round_id": rid,
        "paper_ingested_event_id": event["event_id"],
        "paper_ingested_receipt_sha256": digest(ingest),
        "ingestion_job_id": ingest["job_id"],
        "ingestion_execution_id": ingest["execution_id"],
        **artifacts[0],
    }


def _source_origin(conn: sqlite3.Connection, operation_id: str) -> dict:
    from ..execution.operations import OperationService
    from ..policy import research_rounds

    operations = OperationService(conn)
    operation = operations.get(operation_id)
    if not operation or not source_review_applicable(operation):
        raise _source_invalid("Only an original source-selection Review may use this interpretation")
    captured = operations.captured_response(operation_id)
    if captured["finish_reason"] != "stop" or captured["billing_status"] != "settled":
        raise _source_invalid("The original complete response and settlement are required")
    proof = operations.saved_result(operation_id)
    packet = json.loads(operation["request"]["user"])
    _tc_binding(packet)
    if packet["kind"] != "core_sources_review" or research_rounds.execution_round(conn, operation["execution_id"]) != packet["round_id"]:
        raise _source_invalid("The original operation does not own this frozen source Review")
    material = packet["review_packet"]["artifact"]
    saved = material.get("core_sources") or {}
    draft = (
        row(
            conn,
            "SELECT packet_json,result_json FROM policy_topic_core_records WHERE record_id=? AND round_id=? AND kind='core_sources_draft'",
            (saved.get("record_id"), packet["round_id"]),
        )
        if has_table(conn, "policy_topic_core_records")
        else None
    )
    if not draft:
        raise _source_invalid("The exact frozen source proposal is missing")
    draft_packet = json.loads(draft["packet_json"])
    draft_body = json.loads(draft["result_json"])
    typed = _tc_validate_core_sources(draft_body, draft_packet).model_dump(mode="json")
    if saved != {"record_id": saved["record_id"], "packet_sha256": draft_packet["packet_sha256"], **typed} or packet.get("core_sources_id") != saved["record_id"]:
        raise _source_invalid("The Review proposal differs from its original source draft")
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    decoded = decode_output(proof["result"], contract)
    body = decoded["payload"]
    _CoreSourcesReview.model_validate(body)
    try:
        _tc_validate_core_sources_review(body, packet)
    except FrameworkError as error:
        if error.code != "topic_core_contract_invalid" or str(error) != COVERAGE_ERROR:
            raise _source_invalid("The original failure is not solely incomplete source-reference coverage") from error
    else:
        if not (
            has_table(conn, "execution_processing")
            and row(
                conn,
                "SELECT 1 FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                (operation_id, proof["raw_id"], SOURCE_REVIEW_PROCESSOR),
            )
        ):
            raise _source_invalid("A valid source Review must not be reinterpreted")
    errors = (
        rows(
            conn,
            "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? "
            "AND status='invalid' AND processor_version LIKE 'output-semantic/%' ORDER BY rowid",
            (operation_id, proof["raw_id"]),
        )
        if has_table(conn, "execution_processing")
        else []
    )
    if not errors or any(
        json.loads(item["error"] or "{}").get("original_error")
        != {"code": "topic_core_contract_invalid", "message": COVERAGE_ERROR}
        for item in errors
    ):
        raise _source_invalid("Preserve the exact original reference-coverage consumer diagnostic")
    candidates = {item["candidate_id"]: item for item in material["candidates"]}
    selected = {item["candidate_id"] for item in saved["items"] if item["role"] == "core"}
    referenced = {identity for finding in body["findings"] for identity in finding["candidate_ids"]}
    if not referenced <= set(candidates):
        raise _source_invalid("Foreign Review references cannot be interpreted")
    aliases: dict[str, str] = {}
    facts: list[dict] = []
    for alias in sorted(referenced - selected):
        fact = _input_work(conn, packet, candidates[alias])
        matching = [
            (identity, _candidate_work(candidate))
            for identity, candidate in candidates.items()
            if _candidate_work(candidate) and _candidate_work(candidate)[0] == fact["work_key"]
        ]
        if len(matching) != 1 or matching[0][0] not in selected:
            raise _source_invalid("The original directory does not identify a unique selected work")
        target, (_, version) = matching[0]
        if version is not None and version != fact["version"]:
            raise _source_invalid("A conflicting or unproved pinned version cannot replace a Review reference")
        aliases[alias] = target
        facts.append(
            {
                **fact,
                "selected_candidate_id": target,
                "selected_reference_version": version,
                "selected_reference": {k: candidates[target][k] for k in ("url", "external_id") if k in candidates[target]},
            }
        )
    if not aliases:
        raise _source_invalid("No strongly bound original-input reference needs interpretation")
    mapped, changes = project_references(body, aliases, REFERENCE_FIELDS)
    if not changes:
        raise _source_invalid("No declared Review reference position changed")
    _tc_validate_core_sources_review(mapped, packet)
    identity = "process-" + digest([operation_id, proof["raw_id"], SOURCE_REVIEW_PROCESSOR])[:32]
    interpretation = {
        "scope": "source_selection_review_only",
        "equivalence": "bibliographic_work_only",
        "version_not_established": True,
        "byte_equivalence": False,
        "atom_evidence_authority": False,
        "source_processing_reuse_authority": False,
        "selected_source_read_identity_unchanged": True,
        "strong_identity_facts": facts,
        "strong_identity_facts_sha256": digest(facts),
    }
    result = {
        "result": mapped,
        "metadata": decoded["metadata"],
        "changes": [*decoded["changes"], *changes],
        "request_hash": proof["request_hash"],
        "raw_hash": proof["raw_hash"],
        "original_errors": errors,
        "output_contract": operation["request"]["output_contract"],
        "source_reference_interpretation": interpretation,
        "reference_fields": list(REFERENCE_FIELDS),
        "non_reference_scientific_fields_equal": True,
        "scientific_qualification": "not_granted",
        "publication_allowed": False,
    }
    return {
        "receipt": proof,
        "proof": {"processing_id": identity, "raw_id": proof["raw_id"], "request_hash": proof["request_hash"]},
        "result": result,
        "operation": operation,
    }


def _source_request(origin: dict) -> dict:
    return {**origin["proof"], "operation_id": origin["receipt"]["operation_id"], "interpretation_hash": digest(origin["result"])}


def _source_preview(origin: dict, saved: Any) -> dict:
    return {
        **_source_request(origin),
        "status": "ready",
        "recovery_kind": "source_review_reference",
        "existing_processing": bool(saved),
        "consumer_valid": True,
        "publication_allowed": False,
        "scientific_qualification": "not_granted",
        "model_calls_required_for_recovery": 0,
        "cost_microusd": 0,
        "source_reference_interpretation": origin["result"]["source_reference_interpretation"],
        "changes": origin["result"]["changes"],
        "original_errors": origin["result"]["original_errors"],
        "allowed_actions": [] if saved else ["apply_local_recovery"],
    }


def _source_saved(conn: sqlite3.Connection, origin: dict) -> dict | None:
    from ..execution.service import RuntimeService

    if not has_table(conn, "execution_processing"):
        return None
    saved = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (origin["proof"]["processing_id"],))
    if saved and (
        saved["operation_id"] != origin["receipt"]["operation_id"]
        or saved["raw_id"] != origin["proof"]["raw_id"]
        or saved["processor_version"] != SOURCE_REVIEW_PROCESSOR
        or saved["status"] != "valid"
        or saved["result_json"] != canonical(origin["result"])
        or saved["error_code"] != "source_review_work_reference_interpreted"
        or saved["error"] != canonical(origin["result"]["original_errors"])
        or RuntimeService(conn)._command(
            "source-review-reference-recovery:" + origin["receipt"]["operation_id"],
            _source_request(origin),
        )
        != _source_preview(origin, True)
    ):
        raise _source_invalid("The saved interpretation differs from its original response, provenance or explicit command")
    return saved


def preview_source_review_recovery(conn: sqlite3.Connection, operation_id: str) -> dict:
    origin = _source_origin(conn, operation_id)
    return _source_preview(origin, _source_saved(conn, origin))


def verified_source_review_output(
    conn: sqlite3.Connection,
    operation_id: str,
    *,
    job_id: str | None = None,
    request: Any = None,
) -> dict | None:
    from ..execution.operations import OperationService

    if not has_table(conn, "execution_processing") or not row(
        conn,
        "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?",
        (operation_id, SOURCE_REVIEW_PROCESSOR),
    ):
        return None
    origin = _source_origin(conn, operation_id)
    _source_saved(conn, origin)
    if job_id:
        OperationService(conn).verify_receipt(operation_id, job_id, request)
    elif request is not None:
        OperationService(conn).saved_result(operation_id, request=request)
    return {
        **origin["receipt"],
        **origin["result"],
        "raw_result": origin["receipt"]["result"],
        "processing_id": origin["proof"]["processing_id"],
        "semantic_validation_required": True,
    }


# ---------------------------------------------------------------------------
# Unified Read-Only Adapter Class (Path | str or existing sqlite3.Connection)
# ---------------------------------------------------------------------------

class LegacyReadOnlyAdapter:
    """Strictly read-only facade over core_v2, r1_policy_v1, and legacy_p3 databases."""

    def __init__(self, target: str | Path | sqlite3.Connection, *, readonly_static: bool = False) -> None:
        self._conn: sqlite3.Connection | None = target if isinstance(target, sqlite3.Connection) else None
        self._path: Path | None = None if self._conn is not None else _resolve_db_path(target)
        self._readonly_static = bool(readonly_static)

    def _run(self, fn: Any) -> Any:
        if self._conn is not None:
            return fn(self._conn)
        assert self._path is not None
        with readonly_connection(self._path, readonly_static=self._readonly_static) as conn:
            return fn(conn)

    def schema_era(self) -> Literal["core_v2", "r1_policy_v1", "legacy_p3", "unknown"]:
        return self._run(detect_schema_era)

    def unresolved_operations(
        self,
        *,
        covered: Any = (),
        include_not_sent: bool = False,
        job_ids: Any = None,
    ) -> list[dict]:
        return self._run(
            lambda conn: unresolved(conn, covered=covered, include_not_sent=include_not_sent, job_ids=job_ids)
        )

    def preview_retained_liabilities(self, config: dict) -> dict:
        return self._run(lambda conn: preview_retained_liabilities(conn, config))

    def carryover_preview(self, authorization: dict | None, predecessor_execution_id: str | None) -> dict:
        return self._run(lambda conn: carryover_preview(conn, authorization, predecessor_execution_id))

    def preview_plan_design_recovery(self, operation_id: str) -> dict:
        return self._run(lambda conn: preview_plan_design_recovery(conn, operation_id))

    def verified_plan_design_output(self, operation_id: str, *, job_id: str | None = None, request: Any = None) -> dict | None:
        return self._run(lambda conn: verified_plan_design_output(conn, operation_id, job_id=job_id, request=request))

    def preview_source_review_recovery(self, operation_id: str) -> dict:
        return self._run(lambda conn: preview_source_review_recovery(conn, operation_id))

    def verified_source_review_output(self, operation_id: str, *, job_id: str | None = None, request: Any = None) -> dict | None:
        return self._run(lambda conn: verified_source_review_output(conn, operation_id, job_id=job_id, request=request))

    def inspect_summary(self) -> dict[str, Any]:
        def _inspect(conn: sqlite3.Connection) -> dict[str, Any]:
            era = detect_schema_era(conn)
            counts: dict[str, int] = {}
            for table in (
                "papers",
                "evidence",
                "research_versions",
                "research_tree_branches",
                "research_tree_checkpoints",
                "execution_state",
                "execution_operations",
                "execution_attempts",
                "policy_runs",
                "p3_proposals",
            ):
                if has_table(conn, table):
                    counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            return {
                "schema_era": era,
                "counts": counts,
                "unresolved_operations": unresolved(conn),
            }

        return self._run(_inspect)
