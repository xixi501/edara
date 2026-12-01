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
from datetime import datetime, timezone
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

_LEGACY_V1_RUBRIC_DESCRIPTOR = {
    "protocol": "stage-rubrics/v1",
    "spec_version": "edara.proposal-rubrics/v1",
    "spec_sha256": "5c8002413ef1ca5c93901e3fb24934d56a6c9e430fd2123258fbf3aa16d42bcd",
    "criterion_ids": [
        "prb-01", "prb-02", "bas-01", "bas-02", "att-01", "att-02", "dat-01",
        "dat-02", "ana-01", "ana-02", "res-01", "res-02", "val-01", "val-02",
    ],
}

_PREPARATION_HANDOFF_FIELD = "reviewed_preparation_handoff"
_PREPARATION_HANDOFF_PROTOCOL = "reviewed-preparation-handoff/v1"
_PREPARATION_HANDOFF_FIELDS = {
    "protocol",
    "predecessor_execution_id",
    "predecessor_config_sha256",
    "expected_control_revision",
    "mandate_version",
    "plan_version_id",
}
_FRESH_PROCESSING_POLICY = "fresh-derived/v1"


def _ro_round_list(conn: sqlite3.Connection) -> list[dict]:
    by_id: dict[str, dict] = {}
    if has_table(conn, "policy_research_rounds"):
        for item in rows(conn, "SELECT data_json FROM policy_research_rounds ORDER BY rowid"):
            parsed = json.loads(item["data_json"])
            if parsed.get("round_id"):
                by_id[parsed["round_id"]] = parsed
    if has_table(conn, "research_commands"):
        for item in rows(conn, "SELECT result_json FROM research_commands WHERE kind='research_round' ORDER BY rowid"):
            parsed = json.loads(item["result_json"])
            if parsed.get("round_id"):
                by_id[parsed["round_id"]] = parsed
    return list(by_id.values())


def _ro_round_get(conn: sqlite3.Connection, round_id: str | None) -> dict | None:
    if not round_id:
        return None
    if has_table(conn, "research_commands"):
        saved = row(
            conn,
            "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_round'",
            (f"round:{round_id}",),
        )
        if saved:
            return json.loads(saved["result_json"])
    if has_table(conn, "policy_research_rounds"):
        saved = row(conn, "SELECT data_json FROM policy_research_rounds WHERE round_id=?", (round_id,))
        if saved:
            return json.loads(saved["data_json"])
    return None


def _ro_active_round_id(conn: sqlite3.Connection) -> str | None:
    items = _ro_round_list(conn)
    return items[-1].get("round_id") if items else None


def _ro_execution_round(conn: sqlite3.Connection, execution_id: str | None) -> str | None:
    if not execution_id or not has_table(conn, "execution_state"):
        return None
    rec = row(conn, "SELECT config_json FROM execution_state WHERE execution_id=?", (execution_id,))
    return json.loads(rec["config_json"]).get("round_id") if rec else None


def _ro_paper_processing_scope(conn: sqlite3.Connection, paper_id: str) -> str | None:
    if not has_table(conn, "events") or not has_table(conn, "papers"):
        return None
    p = row(conn, "SELECT raw_sha256 FROM papers WHERE paper_id=?", (paper_id,))
    if not p:
        return None
    for ev in rows(conn, "SELECT payload FROM events WHERE kind='paper_ingested' AND reference=? ORDER BY rowid", (paper_id,)):
        v = json.loads(ev["payload"])
        rid = v.get("processing_scope")
        ex = v.get("execution_id")
        j = row(conn, "SELECT execution_id FROM jobs WHERE job_id=?", (v.get("job_id"),)) if has_table(conn, "jobs") else None
        cur = _ro_round_get(conn, rid)
        if (
            rid
            and v.get("raw_sha256") == p["raw_sha256"]
            and j
            and j["execution_id"] == ex
            and _ro_execution_round(conn, ex) == rid
            and (cur or {}).get("processing_policy") == _FRESH_PROCESSING_POLICY
        ):
            return rid
    return None


def _ro_allows_paper(conn: sqlite3.Connection, paper_id: str, *, round_id: str | None) -> bool:
    if round_id is None:
        return True
    cur = _ro_round_get(conn, round_id)
    p = row(conn, "SELECT raw_sha256, mode FROM papers WHERE paper_id=?", (paper_id,)) if has_table(conn, "papers") else None
    if not cur or not p:
        return False
    has_admission = False
    if has_table(conn, "jobs") and has_table(conn, "execution_state"):
        for j in rows(
            conn,
            "SELECT j.job_id,j.kind,j.parent_job_id,j.payload,e.config_json,"
            "json_extract(j.result,'$.status') st,"
            "json_extract(j.result,'$.source_state.paper_id') sp,"
            "COALESCE(json_extract(j.result,'$.source_state.document_sha256'),"
            "json_extract(j.result,'$.paper_sha256'),json_extract(j.result,'$.document_sha256')) sha "
            "FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id "
            "WHERE j.status='done' AND j.kind IN ('policy_admit_evidence','atom_evidence_source',"
            "'core_source_batch_item','novelty_evidence_source','entry_admission') "
            "AND json_extract(e.config_json,'$.round_id')=? AND json_extract(j.result,'$.paper_id')=?",
            (round_id, paper_id),
        ):
            if j["st"] != "admitted" or j["sp"] not in (None, paper_id) or j["sha"] != p["raw_sha256"]:
                continue
            cfg_obj = json.loads(j["config_json"])
            if cfg_obj.get("mode") != p["mode"]:
                continue
            if j["kind"] == "policy_admit_evidence":
                if json.loads(j["payload"] or "{}").get("decision", {}).get("action") != "admit_evidence":
                    continue
                if not row(
                    conn,
                    "SELECT 1 FROM events WHERE kind='source_action_completed' AND reference=? "
                    "AND json_extract(payload,'$.result.paper_id')=? LIMIT 1",
                    (j["job_id"], paper_id),
                ):
                    continue
            elif j["kind"] == "entry_admission":
                if not (cfg_obj.get("policy_protocol") == "tree-pipeline/v2" or cfg_obj.get("engine") == "tree"):
                    continue
                if not row(
                    conn,
                    "WITH RECURSIVE a(job_id,parent_job_id,kind,execution_id) AS ("
                    "SELECT job_id,parent_job_id,kind,execution_id FROM jobs WHERE job_id=? "
                    "UNION SELECT j2.job_id,j2.parent_job_id,j2.kind,j2.execution_id FROM jobs j2 JOIN a ON j2.job_id=a.parent_job_id) "
                    "SELECT 1 FROM a WHERE kind IN ('execution_root','policy_seek_evidence','policy_organize_evidence','novelty_search') LIMIT 1",
                    (j["parent_job_id"],),
                ):
                    continue
            else:
                if not row(
                    conn,
                    "WITH RECURSIVE a(job_id,parent_job_id,kind,execution_id) AS ("
                    "SELECT job_id,parent_job_id,kind,execution_id FROM jobs WHERE job_id=? "
                    "UNION SELECT j2.job_id,j2.parent_job_id,j2.kind,j2.execution_id FROM jobs j2 JOIN a ON j2.job_id=a.parent_job_id) "
                    "SELECT 1 FROM a WHERE kind IN ('policy_seek_evidence','policy_organize_evidence') LIMIT 1",
                    (j["parent_job_id"],),
                ):
                    continue
            has_admission = True
            break
    if cur.get("processing_policy") == _FRESH_PROCESSING_POLICY:
        return _ro_paper_processing_scope(conn, paper_id) == round_id and has_admission
    mats = cur.get("materials") or {}
    return (
        any(x.get("paper_id") == paper_id and x.get("raw_sha256") == p["raw_sha256"] for x in mats.get("papers", []))
        or p["raw_sha256"] in {d.get("document_sha256") for d in mats.get("documents", [])}
        or has_admission
    )


def _ro_preparation_parent_binding(conn: sqlite3.Connection, config: dict) -> dict:
    marker = config.get(_PREPARATION_HANDOFF_FIELD)
    if (
        not isinstance(marker, dict)
        or set(marker) != _PREPARATION_HANDOFF_FIELDS
        or marker.get("protocol") != _PREPARATION_HANDOFF_PROTOCOL
    ):
        raise FrameworkError("preparation_handoff_invalid", "An exact reviewed-Plan handoff binding is required")
    if config.get("authorization_scope") not in {"preparation", "research_preparation"}:
        raise FrameworkError("preparation_handoff_invalid", "This handoff authorizes preparation only")
    if not has_table(conn, "execution_state") or not has_table(conn, "jobs"):
        raise FrameworkError("preparation_handoff_invalid", "Retain the exact completed Plan execution and frozen configuration")
    parent = row(
        conn,
        "SELECT s.execution_id,s.source,s.config_json,s.config_sha256,s.desired_control,s.owner_epoch,j.status,j.payload "
        "FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?",
        (marker["predecessor_execution_id"],),
    )
    if parent:
        parent["config"] = json.loads(parent["config_json"])
        parent["command"] = json.loads(parent["payload"])
        if digest(parent["config"]) != parent["config_sha256"]:
            raise FrameworkError("retained_billing_authorization_invalid", "The frozen execution configuration hash is invalid")
    if (
        not parent
        or parent["command"].get("kind") != "policy"
        or parent["status"] != "completed"
        or parent["config_sha256"] != marker["predecessor_config_sha256"]
        or parent["config"].get("authorization_scope") != "research_plan"
        or parent["config"].get("research_tree", {}).get("completion_target") != "plan_reviewed"
    ):
        raise FrameworkError("preparation_handoff_invalid", "Retain the exact completed Plan execution and frozen configuration")
    for key in (
        FIELD,
        "round_id",
        "mode",
        "evidence_search_policy",
        "research_scope",
        "processing_policy",
        "source_selection_policy",
    ):
        if config.get(key) != parent["config"].get(key):
            raise FrameworkError("preparation_handoff_invalid", "Preserve the predecessor binding: " + key)
    return parent


def _ro_validate_plan_author_payload(payload: dict, packet: dict) -> dict:
    from ..research.preflight import validate_preflight_v2
    from ..research.service import scientific_payload

    checked = scientific_payload("experiment_plan", payload)
    permitted = {item["evidence_id"] for item in packet.get("evidence", []) if isinstance(item, dict) and item.get("evidence_id")}
    citations = [(key, checked.get(key, [])) for key in ("evidence_ids", "required_evidence")]
    citations.extend(
        (f"claims.{idx}.evidence_ids", claim.get("evidence_ids", []))
        for idx, claim in enumerate(checked.get("claims", []))
    )
    for _, used in citations:
        if not set(used) <= permitted:
            raise _plan_invalid("The author cited evidence outside the delegated packet")
    topic = packet.get("topic", {})
    if "scope_rq_ids" in topic:
        questions = [("rq_ids", checked.get("rq_ids", [])), ("rq_coverage", list(checked.get("rq_coverage", {})))]
        primary = (checked.get("experiment") or {}).get("primary_rq_id")
        if primary:
            questions.append(("experiment.primary_rq_id", [primary]))
        for _, used in questions:
            if not set(used) <= set(topic["scope_rq_ids"]):
                raise _plan_invalid("The author cited a research question outside the delegated scope")
    parents = [item["version_id"] for item in packet.get("upstream", []) if item.get("kind") == "proposal"]
    if not parents or checked.get("proposal_version_id") not in parents or checked.get("mandate_version") != packet.get("mandate_version"):
        raise _plan_invalid("Plan must retain its original task binding")
    selected = (packet.get("experimental_materials") or {}).get("target_rq_ids", [])
    if set(checked.get("rq_ids", [])) != set(selected):
        raise _plan_invalid("Plan must cover exactly its delegated question subset")
    if not (packet.get("plan_completion") or packet.get("source_recovery") or packet.get("external_limit_confirmation")):
        validate_preflight_v2(
            "experiment_plan",
            checked,
            packet,
            raise_on_block=True,
            strict_legacy_feasibility=bool(
                packet.get("design_oversight_protocol") == "research-design/v4"
                or packet.get("preflight_protocol") in {"preflight-audit/v2", "preflight-audit/v3"}
                or (packet.get("authoring_rubrics") or {}).get("protocol") in {"stage-rubrics/v10", "stage-rubrics/v11"}
                or checked.get("purpose") in {"exploratory", "confirmatory"}
            ),
            require_dataset_split_id=(
                "dataset_split_id" in checked
                or packet.get("preflight_protocol") in {"preflight-audit/v2", "preflight-audit/v3"}
                or (packet.get("authoring_rubrics") or {}).get("protocol") in {"stage-rubrics/v10", "stage-rubrics/v11"}
            ),
        )
    return checked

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
        from ..execution.operations import get_settlement
        settlement = get_settlement(conn, item["operation_id"], item["attempt_number"], "billing_unknown")
        if not settlement or settlement["raw_id"] != raw["raw_id"]:
            _fail("The original unconfirmed settlement must remain bound to this raw response")
        covered.add(item["operation_id"])
    return covered


def validated_operation_ids(conn: sqlite3.Connection, config: dict) -> set[str]:
    authorization = validate_config(config)
    if authorization is None:
        return set()
    if config.get(_PREPARATION_HANDOFF_FIELD) is not None:
        predecessor = _ro_preparation_parent_binding(conn, config)
        return validated_operation_ids(conn, predecessor["config"])
    if (
        config.get("authorization_scope") != "research_plan"
        or config.get("research_tree", {}).get("completion_target") != "plan_reviewed"
    ):
        _fail("Retained rejection authority is limited to research ending at plan_reviewed")
    if config.get("round_id"):
        stored = _ro_round_get(conn, config["round_id"])
        if not stored or stored.get("retained_billing_liabilities") != authorization:
            _fail("The round must carry this exact original liability authorization")
        ancestors = _ro_liability_origins(conn, config["round_id"])
    else:
        predecessor = config.get("engineering_predecessor_execution_id")
        if not isinstance(predecessor, str) or not predecessor:
            _fail("Retained billing requires an explicit engineering predecessor or round receipt")
        ancestors = set(ancestor_ids(conn, predecessor))
    return _validate_named(conn, authorization, ancestors)


def _ro_liability_origins(conn: sqlite3.Connection, round_id: str) -> set[str]:
    cur = _ro_round_get(conn, round_id)
    if not cur:
        return set()
    origins: set[str] = set()
    seen: set[str] = set()
    stack = [cur]
    while stack:
        node = stack.pop()
        rid = node.get("round_id")
        if not rid or rid in seen:
            continue
        seen.add(rid)
        if node.get("start_execution_id"):
            origins.update(ancestor_ids(conn, node["start_execution_id"]))
        for ex_id in node.get("execution_ids") or ():
            origins.update(ancestor_ids(conn, ex_id))
        if node.get("previous_round_id"):
            prev = _ro_round_get(conn, node["previous_round_id"])
            if prev:
                stack.append(prev)
    return origins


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
                origins.update(_ro_liability_origins(conn, predecessor["config"]["round_id"]))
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
    active_rid = _ro_active_round_id(conn)
    if identity != active_rid or parent["config"].get("round_id") != identity:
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
                if not predecessor:
                    _fail("The source-policy transition predecessor is missing")
                marker = config["source_selection_transition"]
                if not isinstance(marker, dict) or marker.get("predecessor_execution_id") != predecessor["execution_id"]:
                    _fail("The source-policy transition binding must match its predecessor execution")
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
    _ro_validate_plan_author_payload(payload, packet)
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

    identity = candidate["candidate_id"]
    if candidate.get("source") != "original_input" or not identity.startswith("input-document:"):
        raise _source_invalid("Only a frozen original-input candidate may be interpreted")
    sha = identity.split(":", 1)[1]
    if not re.fullmatch("[0-9a-f]{64}", sha) or candidate.get("source_identity") != sha:
        raise _source_invalid("The input reference lost its frozen raw SHA256")
    rid = packet["round_id"]
    stored = _ro_round_get(conn, rid)
    inputs = [item for item in (stored or {}).get("original_inputs", []) if item.get("document_sha256") == sha]
    if len(inputs) != 1:
        raise _source_invalid("The original input is not uniquely owned by this round")
    if not has_table(conn, "papers"):
        raise _source_invalid("A unique same-round parsed paper is required")
    papers = [
        paper
        for paper in rows(conn, "SELECT paper_id,raw_sha256,raw_path FROM papers WHERE raw_sha256=?", (sha,))
        if _ro_paper_processing_scope(conn, paper["paper_id"]) == rid
        and _ro_allows_paper(conn, paper["paper_id"], round_id=rid)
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
                and _ro_execution_round(conn, job["execution_id"]) == rid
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
    if packet["kind"] != "core_sources_review" or _ro_execution_round(conn, operation["execution_id"]) != packet["round_id"]:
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
# Read-only UI / History / Snapshot / Handoff projections
# ---------------------------------------------------------------------------

_STAGE_ORDER = ("idea", "method", "proposal", "experiment_plan")
_STAGE_LABELS = {
    "evidence": "文献证据",
    "idea": "候选构想 (Idea)",
    "method": "方法设计 (Method)",
    "proposal": "研究提案 (Proposal)",
    "experiment_plan": "实验计划 (Experiment Plan)",
}

_HISTORY_SPECS = {
    "families": ("policy_science_families", "family_id", None),
    "admissions": ("policy_science_admissions", "admission_id", "data_json"),
    "outcomes": ("policy_science_outcomes", "step_id", "data_json"),
    "strategy_windows": ("policy_science_windows", "window_id", "data_json"),
    "conclusions": ("policy_science_conclusions", "conclusion_id", "data_json"),
    "executions": ("execution_state", "execution_id", None),
    "versions": ("research_versions", "version_id", "payload_json"),
    "decisions": ("policy_steps", "step_id", None),
    "operations": ("execution_operations", "operation_id", None),
    "calls": ("calls", "call_id", None),
}


def _safe_json(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _friendly_status_note(policy_status: str | None, last_step: dict | None, highest_stage: str | None) -> str:
    stage_names = {
        "idea": "候选构想 (Idea)",
        "method": "方法设计 (Method)",
        "proposal": "研究提案 (Proposal)",
        "experiment_plan": "实验计划 (Experiment Plan)",
    }
    if policy_status in ("plan_delivered", "plan_reviewed"):
        return "已完成从文献核验到可执行实验计划的全链路闭环交付。"
    if policy_status in ("running", "queued", "draining"):
        act = (last_step or {}).get("action") or "推进研究"
        return f"智能体正在后台推进中（当前动作：{act}）。"
    err = str((last_step or {}).get("error") or "").strip()
    if "sleep length must be non-negative" in err:
        return "模型重试退避时遇到时钟竞态异常并安全停机，已保留此前全部入库文献与阶段成果。"
    if "delegated motivation" in err:
        return "方案修订时动机标识（gap_id）约束冲突导致暂停，已保留原候选版本与评审记录。"
    if "correction/replanning turns" in err:
        stage_txt = stage_names.get(highest_stage or "", "当前阶段")
        return f"已通过 {stage_txt}，下一阶段草稿结构校验达到纠错轮次上限而暂停，可先阅读当前已通过评审的成果。"
    if policy_status == "waiting_reconciliation":
        return "执行等待状态核对，已安全保留历史记录与阶段成果。"
    if policy_status == "stopped":
        return "研究已停止，已保存当前全部已入库文献与阶段成果。"
    if policy_status == "paused":
        if not err and (last_step or {}).get("action") in ("compare_candidates", "seek_evidence", "admit_evidence"):
            return "文献检索与防停滞检查触发暂停，已保存全部已入库文献与候选构想。"
        return f"研究已暂停（{err[:80]}）" if err else "研究已暂停，已保存当前全部阶段成果。"
    if highest_stage:
        return f"当前已形成 {stage_names.get(highest_stage, highest_stage)}。"
    return "课题已初始化，等待启动研究。"


def _iso_to_epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _extract_workspace_timestamps(
    conn: sqlite3.Connection,
    workspace_path: str | None,
) -> tuple[str | None, str | None]:
    """Read-only extraction of ISO UTC created_at and updated_at timestamps."""
    created_candidates: list[tuple[float, str]] = []
    updated_candidates: list[tuple[float, str]] = []

    def _add(bucket: list[tuple[float, str]], val: Any) -> None:
        ts = _iso_to_epoch(val)
        if ts is not None:
            bucket.append((ts, str(val).strip()))

    tj_created: str | None = None
    if workspace_path:
        tj_path = Path(workspace_path) / "topic.json"
        if tj_path.is_file():
            try:
                tj = json.loads(tj_path.read_text(encoding="utf-8"))
                if isinstance(tj, dict) and _iso_to_epoch(tj.get("created_at")) is not None:
                    tj_created = str(tj["created_at"]).strip()
                    _add(created_candidates, tj_created)
                    _add(updated_candidates, tj_created)
            except Exception:
                pass

    def _table_cols(table_name: str) -> set[str]:
        if not has_table(conn, table_name):
            return set()
        return {r["name"] for r in rows(conn, f"PRAGMA table_info({table_name})")}

    if "created_at" in _table_cols("events"):
        ev_row = row(conn, "SELECT MIN(created_at) AS min_t, MAX(created_at) AS max_t FROM events")
        if ev_row:
            _add(created_candidates, ev_row.get("min_t"))
            _add(updated_candidates, ev_row.get("max_t"))
    job_cols = _table_cols("jobs")
    if "created_at" in job_cols:
        max_cols = [c for c in ("finished_at", "started_at", "created_at") if c in job_cols]
        max_expr = f"COALESCE({', '.join(max_cols)})" if len(max_cols) > 1 else max_cols[0]
        jb_row = row(
            conn,
            f"SELECT MIN(created_at) AS min_t, MAX({max_expr}) AS max_t FROM jobs",
        )
        if jb_row:
            _add(created_candidates, jb_row.get("min_t"))
            _add(updated_candidates, jb_row.get("max_t"))
    if "created_at" in _table_cols("research_tree_checkpoints"):
        ck_row = row(conn, "SELECT MAX(created_at) AS max_t FROM research_tree_checkpoints")
        if ck_row:
            _add(updated_candidates, ck_row.get("max_t"))
    if "created_at" in _table_cols("research_versions"):
        rv_row = row(conn, "SELECT MAX(created_at) AS max_t FROM research_versions")
        if rv_row:
            _add(updated_candidates, rv_row.get("max_t"))

    created_at = tj_created or (min(created_candidates, key=lambda x: x[0])[1] if created_candidates else None)
    updated_at = max(updated_candidates, key=lambda x: x[0])[1] if updated_candidates else created_at

    if not created_at and workspace_path:
        db_file = Path(workspace_path) / "research.db"
        if db_file.is_file():
            try:
                fallback = datetime.fromtimestamp(db_file.stat().st_mtime, tz=timezone.utc).isoformat()
                created_at = fallback
                updated_at = updated_at or fallback
            except OSError:
                pass
    return created_at, updated_at


def _is_live_draining(conn: sqlite3.Connection, owner_epoch: int | None = None) -> bool:
    """Return False when a draining execution's worker lease has been released or expired."""
    if not has_table(conn, "execution_owner"):
        return True
    owner = row(conn, "SELECT owner_id, epoch, expires_at FROM execution_owner WHERE singleton=1")
    if not owner:
        return True
    if owner_epoch is not None and int(owner_epoch or 0) > 0 and owner.get("epoch") != owner_epoch:
        return False
    return bool(owner.get("owner_id") and float(owner.get("expires_at") or 0) > time.time())


def _exec_is_effectively_running(execution: dict[str, Any]) -> bool:
    st = execution.get("status")
    if st in ("running", "queued"):
        return True
    if st == "draining":
        worker = execution.get("worker")
        if worker is not None:
            return bool(worker.get("lease_valid"))
        if int(execution.get("owner_epoch") or 0) > 0:
            return False
        return True
    return False


def _str_or_join_ro(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (list, tuple)):
        parts = [_str_or_join_ro(x) for x in val]
        return "\n".join(f"- {p}" if not p.startswith("-") else p for p in parts if p)
    if isinstance(val, dict):
        lines = []
        for k, v in val.items():
            s = _str_or_join_ro(v)
            if s:
                lines.append(f"**{k}**: {s}")
        return "\n".join(lines)
    return str(val).strip()


def _extract_readable_sections_ro(payload: dict[str, Any]) -> list[dict[str, str]]:
    sections: list[dict[str, str]] = []
    used: set[str] = {"title", "design_contract"}
    mapping = (
        ("研究问题与文献空白 (Gap & Problem)", ("literature_gap", "gap", "problem_statement", "motivation", "objective")),
        ("核心科学假说与机制 (Hypothesis & Mechanism)", ("hypothesis", "mechanism", "core_idea", "claim", "thesis")),
        ("预测与可证伪判据 (Prediction & Falsifier)", ("prediction", "supporting_result", "falsifier", "falsifying_result", "decision_rule")),
        ("方法与架构设计 (Methodology & Protocol)", ("approach", "method", "architecture", "protocol", "steps", "procedure", "design_summary")),
        ("最小实验与对照臂 (Minimal Experiment & Controls)", ("minimal_test", "experiments", "experimental_setup", "baselines", "controls", "ablations", "arms")),
        ("决定性指标与统计检验 (Metrics & Evaluation)", ("decisive_metric", "metrics", "primary_metric", "evaluation", "measurements", "datasets")),
        ("已知边界、风险与资源前置条件 (Limitations & Prerequisites)", ("limitations", "risks", "assumptions", "unknown_dependencies", "resource_requirements", "verification_prerequisites")),
    )
    for label, keys in mapping:
        chunks = []
        for k in keys:
            if k in payload and payload[k] not in (None, "", [], {}):
                used.add(k)
                txt = _str_or_join_ro(payload[k])
                if txt:
                    chunks.append(txt)
        if chunks:
            sections.append({"heading": label, "body": "\n\n".join(chunks)})
    skip = used | {"rq_ids", "rq_coverage", "evidence_ids", "source_refs", "schema_version", "version_id", "artifact_id"}
    extra_lines = []
    for k, v in payload.items():
        if k in skip or k.endswith(("_sha256", "_hash", "_id")) or v in (None, "", [], {}):
            continue
        txt = _str_or_join_ro(v)
        if txt:
            extra_lines.append(f"### {k}\n{txt}")
    if extra_lines:
        sections.append({"heading": "补充结构化规格 (Additional Specifications)", "body": "\n\n".join(extra_lines)})
    return sections


def _ro_research_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    from ..research.service import ResearchService

    era = detect_schema_era(conn)
    if has_table(conn, "research_versions") and has_table(conn, "research_contracts"):
        snap = ResearchService(conn).snapshot()
        return {**snap, "schema_era": era}
    return {
        "schema_version": "research-state/v1",
        "schema_era": era,
        "snapshot_token": digest({"schema_era": era, "empty": True}),
        "review_policy_version": None,
        "topic_contract": None,
        "current_selection": None,
        "selection_revision": 0,
        "artifacts": [],
        "candidates": [],
        "legacy_unbound": True,
        "available_actions": [],
    }


def _ro_costs_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    from ..execution.service import RuntimeService

    budget = RuntimeService(conn).budget()
    exclude = (
        " WHERE NOT EXISTS (SELECT 1 FROM execution_operations o WHERE o.operation_id=c.call_id)"
        if has_table(conn, "execution_operations")
        else ""
    )
    sources = []
    if has_table(conn, "calls"):
        sources.append("SELECT c.job_id,c.cost_microusd,c.held_microusd FROM calls c" + exclude)
    if has_table(conn, "execution_attempts"):
        sources.append("SELECT job_id,cost_microusd,held_microusd FROM execution_attempts")
    phase_rows = (
        rows(
            conn,
            "SELECT COALESCE(j.phase,'legacy_unattributed') AS phase, "
            "COALESCE(SUM(c.cost_microusd),0) + COALESCE(SUM(c.held_microusd),0) AS total "
            "FROM (" + " UNION ALL ".join(sources) + ") c "
            "LEFT JOIN jobs j ON j.job_id=c.job_id GROUP BY COALESCE(j.phase,'legacy_unattributed')",
        )
        if sources
        else []
    )
    return {
        "total": budget["settled_cost_microusd"] + budget["outstanding_hold_microusd"],
        "by_phase": {item["phase"]: int(item["total"]) for item in phase_rows},
        "breakdown": {
            key: budget[key]
            for key in (
                "settled_cost_microusd",
                "outstanding_hold_microusd",
                "unknown_hold_microusd",
                "inflight_hold_microusd",
                "legacy_unattributed_microusd",
            )
        },
    }


def _ro_latest_proposal_version(conn: sqlite3.Connection) -> dict | None:
    if not has_table(conn, "research_versions"):
        return None
    from ..research.service import ResearchService
    contract = ResearchService(conn).current_contract()
    if contract:
        v = row(
            conn,
            "SELECT * FROM research_versions WHERE kind='proposal' AND topic_contract_version=? ORDER BY rowid DESC LIMIT 1",
            (contract["version_id"],),
        )
        if v:
            return v
    return row(conn, "SELECT * FROM research_versions WHERE kind='proposal' ORDER BY rowid DESC LIMIT 1")


def _ro_latest_proposal(conn: sqlite3.Connection) -> dict | None:
    if has_table(conn, "p3_proposals"):
        found = row(
            conn,
            "SELECT proposal_id,status,title,content_sha256,created_at,updated_at "
            "FROM p3_proposals ORDER BY rowid DESC LIMIT 1",
        )
        if found:
            return found
    v = _ro_latest_proposal_version(conn)
    if v:
        payload = _safe_json(v.get("payload_json"), {})
        rev = _ro_review(conn, v["version_id"])
        return {
            "proposal_id": v["version_id"],
            "status": (rev or {}).get("verdict") or "draft",
            "title": payload.get("title") or "",
            "content_sha256": v["content_hash"],
            "created_at": v["created_at"],
            "updated_at": v["created_at"],
        }
    return None


def _ro_review(conn: sqlite3.Connection, proposal_id: str | None = None) -> dict | None:
    if proposal_id is None and has_table(conn, "p3_proposals"):
        p = row(conn, "SELECT proposal_id FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        proposal_id = (p or {}).get("proposal_id")
    if proposal_id is None and has_table(conn, "research_versions"):
        v = _ro_latest_proposal_version(conn)
        proposal_id = (v or {}).get("version_id")
    if proposal_id is None:
        return None
    if has_table(conn, "reviews"):
        rec = row(
            conn,
            "SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? ORDER BY rowid DESC LIMIT 1",
            (proposal_id,),
        )
        if rec:
            rec["findings"] = _safe_json(rec.get("findings"), [])
            rec["scores"] = _safe_json(rec.get("scores"), {})
            return rec
    if has_table(conn, "research_review_bundles"):
        from ..research.reviews import evaluate_bundle
        b = row(
            conn,
            "SELECT bundle_id FROM research_review_bundles WHERE json_extract(binding_json,'$.version_id')=? ORDER BY rowid DESC LIMIT 1",
            (proposal_id,),
        )
        if b:
            ev = evaluate_bundle(conn, b["bundle_id"])
            if ev.get("review_completed"):
                verdict = "accepted_with_limits" if ev.get("status") == "pass" else ev.get("status")
                return {
                    "review_id": b["bundle_id"],
                    "target_kind": "proposal",
                    "target_id": proposal_id,
                    "verdict": verdict,
                    "findings": ev.get("findings", []),
                    "scores": {},
                }
    return None


def _ro_rubric_eval(conn: sqlite3.Connection, proposal_id: str | None = None) -> dict | None:
    proposal_id = proposal_id or (_ro_latest_proposal(conn) or {}).get("proposal_id")
    if proposal_id is None or not has_table(conn, "rubric_evaluations"):
        return None
    rec = row(
        conn,
        "SELECT * FROM rubric_evaluations WHERE proposal_id=? ORDER BY rowid DESC LIMIT 1",
        (proposal_id,),
    )
    if rec:
        rec["ratings"] = _safe_json(rec.pop("ratings_json", None), [])
    return rec


def _ro_research_qualification(conn: sqlite3.Connection, proposal_id: str | None) -> dict:
    from ..research.service import ResearchService

    proposal = (
        row(conn, "SELECT content_json FROM p3_proposals WHERE proposal_id=?", (proposal_id,))
        if proposal_id and has_table(conn, "p3_proposals")
        else None
    )
    version_id = _safe_json((proposal or {}).get("content_json"), {}).get("research_version_id")
    return ResearchService(conn).eligibility(version_id or proposal_id or "unbound")


def _ro_summary_projection(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    label: str | None = None,
    workspace_path: str | None = None,
    run_tag: str | None = None,
    sidecar_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from ..execution.read_scope import read_scope

    sidecar = sidecar_meta or {}
    with read_scope(conn):
        era = detect_schema_era(conn)
        proposal = _ro_latest_proposal(conn)
        review = _ro_review(conn, (proposal or {}).get("proposal_id"))
        counts: dict[str, int] = {}
        for key, table in (
            ("papers", "papers"),
            ("evidence", "evidence"),
            ("mechanisms", "p2_mechanisms"),
            ("conditions", "p2_conditions"),
            ("cross_edges", "p2_cross_edges"),
            ("gaps", "p2_gaps"),
            ("ideas", "p2_ideas"),
            ("methods", "p2_methods"),
            ("claims", "p3_claims"),
        ):
            rec = row(conn, f"SELECT COUNT(*) n FROM {table}") if has_table(conn, table) else None
            counts[key] = int(rec["n"]) if rec else 0
        if has_table(conn, "p2_corpus"):
            counts["papers"] = int(conn.execute("SELECT COUNT(*) FROM p2_corpus").fetchone()[0])
            counts["evidence"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id WHERE e.status='admitted'"
                ).fetchone()[0]
            )
        total_papers = (
            int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0])
            if has_table(conn, "papers")
            else counts.get("papers", 0)
        )
        total_evidence = (
            int(conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0])
            if has_table(conn, "evidence")
            else counts.get("evidence", 0)
        )
        if proposal and has_table(conn, "p3_claims"):
            claims_row = row(
                conn,
                "SELECT COUNT(*) n FROM p3_claims WHERE proposal_id=?",
                (proposal["proposal_id"],),
            )
            counts["claims"] = int(claims_row["n"]) if claims_row else 0
        elif proposal and has_table(conn, "research_versions"):
            rv = row(conn, "SELECT payload_json FROM research_versions WHERE version_id=?", (proposal["proposal_id"],))
            if rv:
                counts["claims"] = len(_safe_json(rv.get("payload_json"), {}).get("claims") or ())
        costs = _ro_costs_projection(conn)
        p4b = row(conn, "SELECT COUNT(*) n FROM p4b_reports") if has_table(conn, "p4b_reports") else None
        qualification = _ro_research_qualification(conn, (proposal or {}).get("proposal_id"))
        research = _ro_research_snapshot(conn)
        stage_states: dict[str, str] = {}
        for kind in ("idea", "method", "proposal"):
            values = [a["eligibility"]["qualification"] for a in research["artifacts"] if a["kind"] == kind]
            stage_states[kind] = "eligible" if "eligible" in values else (values[-1] if values else "legacy_unbound")
        effective = qualification["qualification"]
        contract = research.get("topic_contract") or {}
        contract_topic = ((contract.get("payload") or {}).get("topic") or "").strip()
        artifacts_list = research.get("artifacts") or []
        stages_present = [k for k in _STAGE_ORDER if any(a.get("kind") == k for a in artifacts_list)]
        highest_stage = stages_present[-1] if stages_present else None
        latest_by_kind = {a.get("kind"): a for a in artifacts_list}
        highest_art = (
            latest_by_kind.get("proposal")
            or latest_by_kind.get("experiment_plan")
            or latest_by_kind.get("method")
            or latest_by_kind.get("idea")
        )
        highest_title = ""
        if highest_art and isinstance(highest_art.get("payload"), dict):
            highest_title = str(
                highest_art["payload"].get("title") or highest_art["payload"].get("objective") or ""
            ).strip()
        topic_json_title = ""
        if workspace_path:
            tj_path = Path(workspace_path) / "topic.json"
            if tj_path.is_file():
                try:
                    tj = json.loads(tj_path.read_text(encoding="utf-8"))
                    if isinstance(tj, dict):
                        topic_json_title = str(tj.get("topic") or "").strip()
                except Exception:
                    topic_json_title = ""
        resolved_label = label or run_id
        display_title = (
            sidecar.get("title_en")
            or highest_title
            or contract_topic
            or topic_json_title
            or (proposal or {}).get("title")
            or resolved_label
        )
        policy_run = (
            row(conn, "SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1")
            if has_table(conn, "policy_runs")
            else None
        )
        policy_status = (policy_run or {}).get("status")
        if not policy_status and has_table(conn, "research_tree_checkpoints"):
            tree_row = row(
                conn,
                "SELECT stage_status FROM research_tree_checkpoints ORDER BY rowid DESC LIMIT 1",
            )
            if tree_row and tree_row.get("stage_status") == "completed":
                policy_status = "plan_reviewed"
        last_step = (
            row(conn, "SELECT step, action, status, error, created_at FROM policy_steps ORDER BY rowid DESC LIMIT 1")
            if has_table(conn, "policy_steps")
            else None
        )
        step_count_row = row(conn, "SELECT COUNT(*) n FROM policy_steps") if has_table(conn, "policy_steps") else None
        step_count = int(step_count_row["n"]) if step_count_row else 0
        if not step_count and has_table(conn, "research_tree_checkpoints"):
            cp_row = row(conn, "SELECT COUNT(*) n FROM research_tree_checkpoints")
            step_count = int(cp_row["n"]) if cp_row else 0
        exec_running = None
        exec_stale_control: str | None = None
        if has_table(conn, "jobs"):
            if has_table(conn, "execution_state"):
                cand_run = row(
                    conn,
                    "SELECT j.job_id, j.status, s.desired_control, s.owner_epoch "
                    "FROM jobs j LEFT JOIN execution_state s ON s.execution_id=j.job_id "
                    "WHERE j.kind IN ('policy','execution_root') AND j.status IN ('running','queued','draining') "
                    "ORDER BY j.rowid DESC LIMIT 1",
                )
            else:
                cand_run = row(
                    conn,
                    "SELECT job_id, status FROM jobs WHERE kind IN ('policy','execution_root') "
                    "AND status IN ('running','queued','draining') ORDER BY rowid DESC LIMIT 1",
                )
            if cand_run:
                if cand_run["status"] == "draining" and not _is_live_draining(conn, cand_run.get("owner_epoch")):
                    exec_stale_control = str(cand_run.get("desired_control") or "stop")
                else:
                    exec_running = cand_run
        exec_tree_failed = False
        exec_failed = False
        exec_stopped = exec_stale_control == "stop"
        exec_paused = exec_stale_control == "pause"
        if has_table(conn, "execution_state"):
            es_row = row(conn, "SELECT tree_status, error FROM execution_state ORDER BY rowid DESC LIMIT 1")
            if es_row:
                t_st = str(es_row.get("tree_status") or "")
                if t_st in ("exhausted", "failed", "stopped"):
                    exec_tree_failed = True
                if t_st == "failed" or bool(str(es_row.get("error") or "").strip()):
                    exec_failed = True
        if not exec_running and not exec_failed and not exec_stopped and has_table(conn, "jobs"):
            latest_exec_job = row(
                conn,
                "SELECT status FROM jobs WHERE kind IN ('policy','execution_root') ORDER BY rowid DESC LIMIT 1",
            )
            if latest_exec_job:
                lj_st = str(latest_exec_job.get("status") or "")
                if lj_st == "failed":
                    exec_failed = True
                elif lj_st == "stopped":
                    exec_stopped = True
                elif lj_st == "paused":
                    exec_paused = True
        if exec_running:
            display_status = "running"
        elif policy_status in ("plan_delivered", "plan_reviewed"):
            display_status = "delivered"
        elif policy_status == "failed" or exec_failed:
            display_status = "failed"
        elif policy_status == "stopped" or exec_stopped:
            display_status = "stopped"
        elif policy_status in ("paused", "waiting_reconciliation") or exec_paused or exec_tree_failed:
            display_status = "paused"
        elif highest_stage == "experiment_plan":
            display_status = "delivered"
        elif highest_stage:
            display_status = "in_progress"
        else:
            display_status = "draft"
        primary_model_row = None
        if has_table(conn, "execution_operations"):
            op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
            if "request_json" in op_cols:
                primary_model_row = row(
                    conn,
                    "SELECT json_extract(request_json,'$.model') AS model FROM execution_operations "
                    "WHERE json_extract(request_json,'$.model') IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                )
        if (not primary_model_row or not primary_model_row.get("model")) and has_table(conn, "calls"):
            primary_model_row = row(
                conn,
                "SELECT model FROM calls WHERE kind IN ('policy_selection','policy_author_idea',"
                "'policy_author_proposal','policy_author_experiment_plan','policy') ORDER BY rowid DESC LIMIT 1",
            ) or row(conn, "SELECT model FROM calls ORDER BY rowid DESC LIMIT 1")
        primary_model = (primary_model_row or {}).get("model")
        status_note = _friendly_status_note(
            "running" if display_status == "running" else ("stopped" if display_status == "stopped" else policy_status),
            last_step,
            highest_stage,
        )
        created_at, updated_at = _extract_workspace_timestamps(conn, workspace_path)
        return {
            "run_id": run_id,
            "label": resolved_label,
            "workspace": workspace_path or "",
            "schema_era": era,
            "topic": (proposal or {}).get("title") or contract_topic or topic_json_title or resolved_label,
            "display_title": display_title,
            "topic_statement": contract_topic or topic_json_title or display_title,
            "title_zh": sidecar.get("title_zh"),
            "has_zh_translation": bool(sidecar.get("has_zh_translation")),
            "alignment_passed": bool(sidecar.get("alignment_passed")),
            "run_tag": run_tag or resolved_label,
            "policy_status": policy_status,
            "display_status": display_status,
            "status_note": status_note,
            "created_at": created_at,
            "updated_at": updated_at,
            "archived": False,
            "_volatile_draining": bool(exec_running and exec_running.get("status") == "draining"),
            "highest_stage": highest_stage,
            "stages_present": stages_present,
            "primary_model": primary_model,
            "step_count": step_count,
            "total_papers": total_papers,
            "total_evidence": total_evidence,
            "last_error": (last_step or {}).get("error"),
            "proposal_status": (
                (proposal or {}).get("status")
                if effective == "eligible"
                else (effective if proposal else None)
            ),
            "proposal_id": (proposal or {}).get("proposal_id"),
            "review_verdict": (review or {}).get("verdict") if effective == "eligible" else None,
            "historical_review_verdict": (review or {}).get("verdict"),
            "research_qualification": qualification,
            "research_stage_states": stage_states,
            "counts": counts,
            "cost_microusd": costs["total"],
            "cost_by_phase": costs["by_phase"],
            "cost_breakdown": costs["breakdown"],
            "p4b_reports": int(p4b["n"]) if p4b else 0,
            "hash": (proposal or {}).get("content_sha256"),
        }


def _ro_handoff_fallback(
    conn: sqlite3.Connection,
    run_id: str,
    target_version_id: str | None = None,
    *,
    allow_legacy_fallback: bool = True,
) -> dict[str, Any]:
    from ..experiments.downstream_handoff import build_handoff

    try:
        return build_handoff(conn, run_id=run_id, target_version_id=target_version_id)
    except FrameworkError as error:
        if not allow_legacy_fallback or error.code not in {"handoff_missing_design", "handoff_artifact_missing"}:
            raise
        era = detect_schema_era(conn)
        snap = _ro_research_snapshot(conn)
        artifacts = snap.get("artifacts") or []
        latest_rv = None
        if target_version_id:
            latest_rv = next((a for a in artifacts if a.get("version_id") == target_version_id), None)
        if latest_rv is None and artifacts:
            for kind in reversed(_STAGE_ORDER):
                latest_rv = next((a for a in reversed(artifacts) if a.get("kind") == kind), None)
                if latest_rv is not None:
                    break
        legacy_p3 = _ro_latest_proposal(conn)
        legacy_p3_payload: dict[str, Any] = {}
        if legacy_p3 and has_table(conn, "p3_proposals"):
            p_full = row(conn, "SELECT content_json FROM p3_proposals WHERE proposal_id=?", (legacy_p3["proposal_id"],))
            legacy_p3_payload = _safe_json((p_full or {}).get("content_json"), {})
        policy_run = (
            row(conn, "SELECT policy_run_id, status, mode, error, started_at, ended_at FROM policy_runs ORDER BY rowid DESC LIMIT 1")
            if has_table(conn, "policy_runs")
            else None
        )
        topic = (
            ((snap.get("topic_contract") or {}).get("payload") or {}).get("topic")
            or (legacy_p3 or {}).get("title")
            or run_id
        )
        return {
            "schema_version": "edara.downstream-experiment-handoff/v1",
            "handoff_schema_version": "edara.downstream-handoff-legacy-fallback/v1",
            "run_id": run_id,
            "round_id": _ro_active_round_id(conn),
            "schema_era": era,
            "topic": topic,
            "handoff_ready": False,
            "legacy_fallback": True,
            "reason_code": error.code,
            "reason": str(error),
            "source_stage": (latest_rv or {}).get("kind") or ("proposal" if legacy_p3 else None),
            "source_version_id": (latest_rv or {}).get("version_id"),
            "qualification": ((latest_rv or {}).get("eligibility") or {}).get("qualification"),
            "empirically_validated": False,
            "payload": (latest_rv or {}).get("payload") or legacy_p3_payload or {},
            "carried_limits": ((latest_rv or {}).get("eligibility") or {}).get("carried_limits") or [],
            "cited_evidence": [],
            "legacy_proposal": legacy_p3,
            "policy_summary": policy_run,
        }


def _ro_history_scope(conn: sqlite3.Connection, collection: str, alias: str = "") -> tuple[str, tuple]:
    rid = _ro_active_round_id(conn)
    if rid is None:
        return "", ()
    alias = alias or (_HISTORY_SPECS[collection][0] + ".")

    def execution(field: str) -> str:
        return "(SELECT json_extract(e.config_json,'$.round_id') FROM execution_state e WHERE e.execution_id=" + field + ") IS ?"

    def job(field: str) -> str:
        return "(SELECT json_extract(e.config_json,'$.round_id') FROM jobs j LEFT JOIN execution_state e ON e.execution_id=j.execution_id WHERE j.job_id=" + field + ") IS ?"

    if collection == "versions":
        condition = "json_extract(" + alias + "provenance_json,'$.round_id') IS ?"
    elif collection == "executions":
        condition = "json_extract(" + alias + "config_json,'$.round_id') IS ?"
    elif collection == "operations":
        condition = execution(alias + "execution_id")
    elif collection in {"calls", "admissions"}:
        condition = job(alias + "job_id")
    elif collection == "decisions":
        if has_table(conn, "policy_runs"):
            condition = (
                "(SELECT json_extract(e.config_json,'$.round_id') FROM policy_runs p "
                "LEFT JOIN execution_state e ON e.execution_id=p.execution_id WHERE p.policy_run_id=" + alias + "policy_run_id) IS ?"
            )
        else:
            condition = "0 AND ? IS NULL"
    elif collection == "families":
        condition = (
            "(SELECT json_extract(v.provenance_json,'$.round_id') FROM research_versions v "
            "WHERE v.version_id=" + alias + "origin_version_id) IS ?"
        )
    elif collection == "outcomes":
        if has_table(conn, "policy_science_admissions"):
            condition = (
                "(SELECT json_extract(e.config_json,'$.round_id') FROM policy_science_admissions a "
                "JOIN jobs j ON j.job_id=a.job_id LEFT JOIN execution_state e ON e.execution_id=j.execution_id "
                "WHERE a.admission_id=" + alias + "admission_id) IS ?"
            )
        else:
            condition = "0 AND ? IS NULL"
    else:
        condition = "json_extract(" + alias + "data_json,'$.round_id') IS ?"
    return " WHERE " + condition, (rid,)


def _ro_history_projection(
    conn: sqlite3.Connection,
    collection: str,
    cursor: int = 0,
    limit: int = 20,
    *,
    base_url_prefix: str | None = None,
) -> dict[str, Any]:
    from urllib.parse import quote

    if collection not in _HISTORY_SPECS or type(cursor) is not int or cursor < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise FrameworkError("history_page_invalid", "Use a known collection, nonnegative cursor and bounded page size")
    table, key, body = _HISTORY_SPECS[collection]
    where, parameters = _ro_history_scope(conn, collection)
    total = (
        int(conn.execute("SELECT COUNT(*) FROM " + table + where, parameters).fetchone()[0])
        if has_table(conn, table)
        else 0
    )
    if base_url_prefix is None:
        database = next((item[2] for item in conn.execute("PRAGMA database_list") if item[1] == "main"), "")
        name = Path(database).parent.name if database else "run"
        base = "/api/runs/" + quote(name, safe="")
    else:
        base = base_url_prefix

    def _link(coll: str, ident: Any) -> str:
        encoded = quote(str(ident), safe="")
        route = {
            "families": "/families/" + encoded + "/progress",
            "executions": "/executions/" + encoded,
            "versions": "/versions/" + encoded,
            "decisions": "/policy/decisions/" + encoded,
            "operations": "/operations/" + encoded,
        }.get(coll)
        return base + (route or "/workbench-history/" + coll + "/" + encoded)

    selected: list[dict[str, Any]] = []
    if total:
        if body:
            fields = (
                ",json_extract("
                + body
                + ",'$.title','$.status','$.reason','$.created_at','$.decision.action','$.result.status','$.objective','$.execution_result') AS summary"
            )
            if "created_at" in {c[1] for c in conn.execute("PRAGMA table_info(" + table + ")")}:
                fields += ",created_at"
        elif collection == "executions":
            fields = ",desired_control AS status,created_at"
        elif collection == "decisions":
            fields = ",action AS title,status,created_at"
        elif collection == "calls":
            fields = ",kind AS title,phase AS status,created_at"
        else:
            fields = ",created_at"
        query = "SELECT " + key + " AS id" + fields + " FROM " + table + where + " ORDER BY rowid DESC LIMIT ? OFFSET ?"
        if collection == "executions":
            where, parameters = _ro_history_scope(conn, collection, "s.")
            query = (
                "SELECT s.execution_id AS id,j.status,json_extract(j.payload,'$.kind') AS title,s.created_at "
                "FROM execution_state s LEFT JOIN jobs j ON j.job_id=s.execution_id"
                + where
                + " ORDER BY s.rowid DESC LIMIT ? OFFSET ?"
            )
        elif collection == "operations":
            where, parameters = _ro_history_scope(conn, collection, "o.")
            op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
            if "kind" in op_cols:
                query = (
                    "SELECT o.operation_id AS id,o.kind AS title,o.created_at,"
                    "(SELECT a.transport_status FROM execution_attempts a WHERE a.operation_id=o.operation_id ORDER BY a.number DESC LIMIT 1) AS status "
                    "FROM execution_operations o" + where + " ORDER BY o.rowid DESC LIMIT ? OFFSET ?"
                )
            elif has_table(conn, "calls"):
                query = (
                    "SELECT o.operation_id AS id,c.kind AS title,o.created_at,"
                    "(SELECT a.transport_status FROM execution_attempts a WHERE a.operation_id=o.operation_id ORDER BY a.number DESC LIMIT 1) AS status "
                    "FROM execution_operations o LEFT JOIN calls c ON c.call_id=o.operation_id"
                    + where
                    + " ORDER BY o.rowid DESC LIMIT ? OFFSET ?"
                )
            else:
                query = (
                    "SELECT o.operation_id AS id,o.operation_id AS title,o.created_at,"
                    "(SELECT a.transport_status FROM execution_attempts a WHERE a.operation_id=o.operation_id ORDER BY a.number DESC LIMIT 1) AS status "
                    "FROM execution_operations o" + where + " ORDER BY o.rowid DESC LIMIT ? OFFSET ?"
                )
        for item in rows(conn, query, (*parameters, limit, cursor)):
            summary = json.loads(item.pop("summary") or "[null,null,null,null,null,null,null,null]") if body else [None] * 8
            title = item.get("title") or summary[0] or summary[6] or summary[4] or summary[2] or item["id"]
            link = _link(collection, item["id"])
            selected.append(
                {
                    "id": item["id"],
                    "title": str(title)[:240],
                    "title_truncated": len(str(title)) > 240,
                    "status": item.get("status") or summary[1] or summary[5] or summary[7] or "recorded",
                    "created_at": item.get("created_at") or summary[3],
                    "detail_url": link,
                    "url": link,
                }
            )
    return {
        "projection": "history-page/v1",
        "collection": collection,
        "cursor": cursor,
        "limit": limit,
        "total": total,
        "order": "newest_first",
        "cursor_scope": "current_collection_order; refresh to include newly appended records",
        "next_cursor": cursor + limit if cursor + limit < total else None,
        "items": selected,
    }


def _ro_history_detail(conn: sqlite3.Connection, collection: str, identity: str) -> dict[str, Any]:
    if collection not in _HISTORY_SPECS:
        raise FrameworkError("history_page_invalid", "Unknown historical collection")
    table, key, body = _HISTORY_SPECS[collection]
    if not has_table(conn, table):
        raise FrameworkError("history_item_missing", "The exact historical record does not exist")
    record = row(conn, "SELECT * FROM " + table + " WHERE " + key + "=?", (identity,))
    if record is None:
        raise FrameworkError("history_item_missing", "The exact historical record does not exist")
    stored_record = dict(record)
    parsed_record = _safe_json(stored_record[body], stored_record) if body and stored_record.get(body) else dict(stored_record)
    return {"collection": collection, "id": identity, "record": parsed_record, "stored_record": stored_record}


def _decode_raw_llm_json(raw_json_text: str | None) -> dict[str, Any] | None:
    if not raw_json_text:
        return None
    try:
        rj = json.loads(raw_json_text)
    except Exception:
        return None
    text = None
    if isinstance(rj, dict):
        if isinstance(rj.get("body_base64"), str):
            try:
                import base64
                body = json.loads(base64.b64decode(rj["body_base64"]).decode("utf-8", errors="replace"))
                choices = body.get("choices") if isinstance(body, dict) else None
                if isinstance(choices, list) and choices:
                    msg = choices[0].get("message") or {}
                    text = msg.get("content")
            except Exception:
                text = None
        if not text:
            text = rj.get("text") or rj.get("content")
    if not isinstance(text, str) or not text.strip():
        return None
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(s[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _backfill_ideation_summary_matches_readonly(
    conn: sqlite3.Connection,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """Read-only recovery of Elo match titles, winners, and W-L-T counts for historical checkpoints."""
    matches = summary.get("matches") or []
    candidates = summary.get("candidates") or []
    if not matches or not isinstance(matches, list) or not candidates:
        return summary
    needs_backfill = any(
        isinstance(m, dict) and (not m.get("winner") or not m.get("a_title") or not m.get("b_title"))
        for m in matches
    )
    if not needs_backfill:
        return summary
    if not (has_table(conn, "execution_operations") and has_table(conn, "execution_raw_responses")):
        return summary
    op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
    raw_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_raw_responses)")}
    if not {"operation_id", "kind", "request_json"}.issubset(op_cols) or "raw_json" not in raw_cols:
        return summary

    elo_ops = rows(
        conn,
        "SELECT o.operation_id, o.request_json, r.raw_json "
        "FROM execution_operations o "
        "JOIN execution_raw_responses r ON r.operation_id = o.operation_id "
        "WHERE o.kind IN ('pairwise_elo', 'p2_pairwise_elo') "
        "ORDER BY o.rowid ASC",
    )
    if not elo_ops:
        return summary

    cand_by_title: dict[str, int] = {}
    for idx, c in enumerate(candidates):
        if isinstance(c, dict):
            t = str(c.get("title") or "").strip().lower()
            if t and t not in cand_by_title:
                cand_by_title[t] = idx

    def _match_cand_idx(cand_obj: Any) -> int | None:
        if not isinstance(cand_obj, dict):
            return None
        t = str(cand_obj.get("title") or "").strip().lower()
        if not t:
            return None
        if t in cand_by_title:
            return cand_by_title[t]
        for key, idx in cand_by_title.items():
            if t in key or key in t:
                return idx
        return None

    recovered: list[dict[str, Any]] = []
    seen_ops: set[str] = set()
    wins: dict[int, int] = {}
    losses: dict[int, int] = {}
    ties: dict[int, int] = {}
    for op in elo_ops:
        oid = str(op["operation_id"])
        if oid in seen_ops:
            continue
        seen_ops.add(oid)
        parsed = _decode_raw_llm_json(op["raw_json"])
        if not isinstance(parsed, dict):
            continue
        winner = str(parsed.get("winner") or "").strip()
        if winner not in ("A", "B", "tie"):
            continue
        try:
            req = json.loads(op["request_json"]) if isinstance(op["request_json"], str) else {}
            user_obj = json.loads(req.get("user") or "{}") if isinstance(req.get("user"), str) else {}
        except Exception:
            user_obj = {}
        ca = user_obj.get("candidate_A") if isinstance(user_obj, dict) else None
        cb = user_obj.get("candidate_B") if isinstance(user_obj, dict) else None
        ia = _match_cand_idx(ca)
        ib = _match_cand_idx(cb)
        if ia is None or ib is None or ia == ib:
            continue
        if winner == "A":
            wins[ia] = wins.get(ia, 0) + 1
            losses[ib] = losses.get(ib, 0) + 1
        elif winner == "B":
            wins[ib] = wins.get(ib, 0) + 1
            losses[ia] = losses.get(ia, 0) + 1
        else:
            ties[ia] = ties.get(ia, 0) + 1
            ties[ib] = ties.get(ib, 0) + 1
        recovered.append({
            "a_title": str(candidates[ia].get("title") or "")[:140],
            "b_title": str(candidates[ib].get("title") or "")[:140],
            "winner": winner,
            "rationale": str(parsed.get("rationale") or "")[:360],
        })

    if not recovered:
        return summary
    updated_cands = []
    for idx, c in enumerate(candidates):
        if isinstance(c, dict):
            c_copy = dict(c)
            if (c_copy.get("wins") or 0) + (c_copy.get("losses") or 0) + (c_copy.get("ties") or 0) == 0:
                c_copy["wins"] = wins.get(idx, 0)
                c_copy["losses"] = losses.get(idx, 0)
                c_copy["ties"] = ties.get(idx, 0)
            updated_cands.append(c_copy)
        else:
            updated_cands.append(c)
    return {
        **summary,
        "candidates": updated_cands,
        "matches": recovered[:12],
        "matches_count": max(int(summary.get("matches_count") or 0), len(recovered)),
    }


def _extract_ideation_explorer(
    conn: sqlite3.Connection,
    hydrated_chain: dict[str, Any],
) -> dict[str, Any] | None:
    """Extract Stage 3a divergent candidates + Elo tournament summary (new checkpoints & historical runs)."""
    promoted_idea = hydrated_chain.get("idea") or {}
    promoted_title = str(
        (promoted_idea.get("payload") or {}).get("title")
        or promoted_idea.get("title")
        or ""
    ).strip()

    if has_table(conn, "research_tree_checkpoints"):
        cp_cols = {c[1] for c in conn.execute("PRAGMA table_info(research_tree_checkpoints)")}
        if {"stage", "score_metrics_json"}.issubset(cp_cols):
            cp_rows = rows(
                conn,
                "SELECT score_metrics_json FROM research_tree_checkpoints "
                "WHERE stage='stage_3' AND score_metrics_json IS NOT NULL ORDER BY rowid DESC LIMIT 4",
            )
        else:
            cp_rows = []
        for cp in cp_rows:
            try:
                sm = json.loads(cp["score_metrics_json"]) if isinstance(cp["score_metrics_json"], str) else cp["score_metrics_json"]
            except Exception:
                continue
            if isinstance(sm, dict) and isinstance(sm.get("ideation_summary"), dict):
                summary = dict(sm["ideation_summary"])
                if promoted_title and not summary.get("promoted_title"):
                    summary["promoted_title"] = promoted_title
                if summary.get("candidates"):
                    return _backfill_ideation_summary_matches_readonly(conn, summary)

    if not (has_table(conn, "execution_operations") and has_table(conn, "execution_raw_responses")):
        return None
    op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
    if not {"operation_id", "kind", "request_json"}.issubset(op_cols):
        return None
    raw_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_raw_responses)")}
    if "raw_json" not in raw_cols:
        return None

    idea_ops = rows(
        conn,
        "SELECT o.operation_id, o.job_id, o.kind, o.request_json, r.raw_json "
        "FROM execution_operations o "
        "JOIN execution_raw_responses r ON r.operation_id = o.operation_id "
        "WHERE o.kind IN ('divergent_ideation', 'pairwise_elo', 'evolution_refine') "
        "ORDER BY o.rowid ASC",
    )
    if not idea_ops:
        return None

    cand_list: list[dict[str, Any]] = []
    cand_by_title: dict[str, int] = {}
    elo_ops: list[dict[str, Any]] = []
    evolved_title: str | None = None
    seen_op_ids: set[str] = set()

    for op in idea_ops:
        oid = str(op["operation_id"])
        if oid in seen_op_ids:
            continue
        seen_op_ids.add(oid)
        kind = op["kind"]
        parsed = _decode_raw_llm_json(op["raw_json"])
        if not parsed:
            continue
        if kind == "divergent_ideation":
            title = str(parsed.get("title") or "").strip()
            if not title:
                continue
            key = title.lower()
            if key in cand_by_title:
                continue
            cand_by_title[key] = len(cand_list)
            cand_list.append({
                "title": title[:200],
                "operator": str(parsed.get("operator") or ""),
                "mechanism": str(parsed.get("mechanism") or "")[:500],
                "prediction": str(parsed.get("prediction") or "")[:300],
                "falsifier": str(parsed.get("falsifier") or "")[:300],
                "elo": 1500.0,
                "wins": 0,
                "losses": 0,
                "ties": 0,
                "selected": False,
            })
        elif kind == "pairwise_elo":
            elo_ops.append({"request_json": op["request_json"], "parsed": parsed})
        elif kind == "evolution_refine":
            et = str(parsed.get("title") or "").strip()
            if et:
                evolved_title = et[:200]

    if not cand_list:
        return None

    def _find_cand_idx(cand_obj: Any) -> int | None:
        if not isinstance(cand_obj, dict):
            return None
        t = str(cand_obj.get("title") or "").strip().lower()
        if not t:
            return None
        if t in cand_by_title:
            return cand_by_title[t]
        for k, idx in cand_by_title.items():
            if t in k or k in t:
                return idx
        return None

    matches_out: list[dict[str, Any]] = []
    k_factor = 32.0
    for eo in elo_ops:
        parsed = eo["parsed"]
        winner = str(parsed.get("winner") or "").strip()
        if winner not in ("A", "B", "tie"):
            continue
        try:
            req = json.loads(eo["request_json"]) if isinstance(eo["request_json"], str) else {}
            user_obj = json.loads(req.get("user") or "{}") if isinstance(req.get("user"), str) else {}
        except Exception:
            user_obj = {}
        ca = user_obj.get("candidate_A") if isinstance(user_obj, dict) else None
        cb = user_obj.get("candidate_B") if isinstance(user_obj, dict) else None
        ia = _find_cand_idx(ca)
        ib = _find_cand_idx(cb)
        if ia is not None and ib is not None and ia != ib:
            ra = cand_list[ia]["elo"]
            rb = cand_list[ib]["elo"]
            ea = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
            eb = 1.0 - ea
            sa = 1.0 if winner == "A" else (0.0 if winner == "B" else 0.5)
            sb = 1.0 - sa
            cand_list[ia]["elo"] = ra + k_factor * (sa - ea)
            cand_list[ib]["elo"] = rb + k_factor * (sb - eb)
            if winner == "A":
                cand_list[ia]["wins"] += 1
                cand_list[ib]["losses"] += 1
            elif winner == "B":
                cand_list[ib]["wins"] += 1
                cand_list[ia]["losses"] += 1
            else:
                cand_list[ia]["ties"] += 1
                cand_list[ib]["ties"] += 1
            matches_out.append({
                "a_title": cand_list[ia]["title"][:140],
                "b_title": cand_list[ib]["title"][:140],
                "winner": winner,
                "rationale": str(parsed.get("rationale") or "")[:360],
            })

    cand_list.sort(key=lambda c: (-c["elo"], -c["wins"], c["losses"]))
    for rank, item in enumerate(cand_list, start=1):
        item["rank"] = rank
        item["elo"] = round(float(item["elo"]), 1)
        item["selected"] = rank == 1

    return {
        "generated_count": len(cand_list),
        "dedup_kept_count": len(cand_list),
        "matches_count": len(matches_out),
        "evolved": bool(evolved_title),
        "promoted_title": promoted_title or evolved_title or cand_list[0]["title"],
        "candidates": cand_list[:8],
        "matches": matches_out[:12],
    }


def _build_tree_recent_activity(
    conn: sqlite3.Connection,
    *,
    paper_count: int,
    admitted_ev_count: int,
    running_exec: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Build real progression timeline from research_tree_checkpoints (+ live operation when running)."""
    stage_labels = {
        "stage_2": "多源文献检索与全文核验",
        "stage_3": "发散构思、Elo 选优与盲审",
        "stage_4": "核心方法设计与盲审",
        "stage_5": "完整研究提案与盲审",
        "stage_5b": "可执行实验计划与盲审",
    }
    op_labels = {
        "divergent_ideation": "发散生成候选研究方向",
        "pairwise_elo": "多候选方向 Elo 锦标赛对决",
        "evolution_refine": "胜出构思进化精炼",
        "author_method": "撰写核心方法设计",
        "author_proposal": "撰写完整研究提案",
        "author_experiment_plan": "撰写可执行实验计划",
        "review_version": "多家族独立同行盲审",
        "review_arbiter": "跨家族评审仲裁",
        "output_correction": "结构化输出修复",
        "scout_abstract_relevance": "检索文献相关性初筛",
        "entailment_verify": "全文论断溯源蕴含核验",
        "novelty_search": "定向查新检索",
    }
    items: list[dict[str, Any]] = []
    latest_ckpt_ts = ""
    if has_table(conn, "research_tree_checkpoints"):
        cp_cols = {c[1] for c in conn.execute("PRAGMA table_info(research_tree_checkpoints)")}
        if "stage" in cp_cols:
            sel_branch = "branch_id" if "branch_id" in cp_cols else "NULL AS branch_id"
            sel_status = "stage_status" if "stage_status" in cp_cols else "'completed' AS stage_status"
            sel_ver = "version_id" if "version_id" in cp_cols else "NULL AS version_id"
            sel_sm = "score_metrics_json" if "score_metrics_json" in cp_cols else "NULL AS score_metrics_json"
            sel_ts = "created_at" if "created_at" in cp_cols else "NULL AS created_at"
            cp_rows = rows(
                conn,
                f"SELECT checkpoint_id, {sel_branch}, stage, {sel_status}, {sel_ver}, {sel_sm}, {sel_ts} "
                "FROM research_tree_checkpoints ORDER BY rowid DESC LIMIT 12",
            )
        else:
            cp_rows = []
        ver_titles: dict[str, str] = {}
        ver_ids = [r["version_id"] for r in cp_rows if r["version_id"]]
        if ver_ids and has_table(conn, "research_versions"):
            placeholders = ",".join("?" for _ in ver_ids)
            for vr in rows(
                conn,
                f"SELECT version_id, payload_json FROM research_versions WHERE version_id IN ({placeholders})",
                tuple(ver_ids),
            ):
                try:
                    vp = json.loads(vr["payload_json"]) if isinstance(vr["payload_json"], str) else {}
                    t = vp.get("title") or vp.get("objective")
                    if t:
                        ver_titles[vr["version_id"]] = str(t)[:120]
                except Exception:
                    pass
        for cp in cp_rows:
            st = str(cp["stage"] or "")
            ts = str(cp["created_at"] or "")
            if ts > latest_ckpt_ts:
                latest_ckpt_ts = ts
            sm: dict[str, Any] = {}
            try:
                if cp["score_metrics_json"]:
                    sm = json.loads(cp["score_metrics_json"])
            except Exception:
                sm = {}
            detail_parts: list[str] = []
            if st == "stage_2":
                detail_parts.append(f"入库 {paper_count} 篇论文 · {admitted_ev_count} 条可溯源论断")
            else:
                if cp["version_id"] and cp["version_id"] in ver_titles:
                    detail_parts.append(ver_titles[cp["version_id"]])
                if sm.get("elo_score") is not None:
                    detail_parts.append(f"Elo {round(float(sm['elo_score']))}")
                if sm.get("review_score") is not None:
                    detail_parts.append("独立盲审通过" if float(sm["review_score"]) > 0 else "评审待修订")
                if sm.get("novelty_verified") is True:
                    detail_parts.append("查新通过")
            items.append({
                "id": cp["checkpoint_id"],
                "action": st,
                "label": stage_labels.get(st, st),
                "detail": " · ".join(detail_parts) if detail_parts else None,
                "role": "tree_engine",
                "status": "completed" if cp["stage_status"] in ("active", "completed") else str(cp["stage_status"] or "completed"),
                "error": None,
                "created_at": ts or None,
            })

    if running_exec and has_table(conn, "execution_operations"):
        op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
        if {"operation_id", "kind", "created_at"}.issubset(op_cols):
            op_row = row(
                conn,
                "SELECT operation_id, kind, model, created_at FROM execution_operations ORDER BY rowid DESC LIMIT 1",
            )
            if op_row and str(op_row["created_at"] or "") >= latest_ckpt_ts:
                okind = str(op_row["kind"] or "")
                items.insert(0, {
                    "id": op_row["operation_id"],
                    "action": okind,
                    "label": op_labels.get(okind, okind),
                    "detail": f"模型：{op_row['model']}" if op_row.get("model") else None,
                    "role": "live_op",
                    "status": "running",
                    "error": None,
                    "created_at": op_row["created_at"],
                })
    return items[:12]


def _ro_reader_bundle_projection(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    state_snap: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from urllib.parse import quote
    from ..research.service import ResearchService

    snap_state = state_snap or {}
    service = ResearchService(conn)
    research = _ro_research_snapshot(conn)
    contract = research.get("topic_contract")

    all_versions = research.get("artifacts") or []
    by_id = {v["version_id"]: v for v in all_versions}
    tree = (snap_state.get("policy") or {}).get("research_tree") or {}
    chain_map: dict[str, dict[str, Any] | None] = {k: None for k in _STAGE_ORDER}
    if tree.get("enabled") and tree.get("active_version_ids"):
        for vid in tree["active_version_ids"]:
            v = by_id.get(vid)
            if v and v["kind"] in chain_map:
                chain_map[v["kind"]] = v
    if not any(chain_map.values()):
        selected_id = (research.get("current_selection") or {}).get("version_id")
        focus_id = ((snap_state.get("policy") or {}).get("focus") or {}).get("version_id")
        idea = by_id.get(selected_id) if selected_id in by_id else next((v for v in reversed(all_versions) if v["kind"] == "idea"), None)
        chain_map["idea"] = idea
        for kind, parent_kind in (("method", "idea"), ("proposal", "method"), ("experiment_plan", "proposal")):
            parent = chain_map[parent_kind]
            cands = [
                v
                for v in all_versions
                if v["kind"] == kind and (not parent or any(d["version_id"] == parent["version_id"] for d in v.get("dependencies", [])))
            ]
            focused = next((v for v in cands if v["version_id"] == focus_id), None)
            chain_map[kind] = focused or (cands[-1] if cands else None)

    legacy_proposal = None
    if not any(chain_map.values()) and has_table(conn, "p3_proposals"):
        p_row = row(conn, "SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        if p_row:
            legacy_proposal = {
                "proposal_id": p_row["proposal_id"],
                "title": p_row["title"],
                "status": p_row["status"],
                "content": _safe_json(p_row.get("content_json"), {}),
            }

    cited_eids: set[str] = set()
    hydrated_chain: dict[str, Any] = {}
    for kind in _STAGE_ORDER:
        ver = chain_map.get(kind)
        if not ver:
            hydrated_chain[kind] = None
            continue
        eids = [e["evidence_id"] for e in ver.get("evidence", []) if isinstance(e, dict) and e.get("evidence_id")]
        cited_eids.update(eids)
        elig = ver.get("eligibility") or service.eligibility(ver["version_id"])
        hydrated_chain[kind] = {
            "version_id": ver["version_id"],
            "artifact_id": ver["artifact_id"],
            "kind": kind,
            "label": _STAGE_LABELS[kind],
            "revision_number": ver.get("revision_number", 1),
            "created_at": ver.get("created_at"),
            "title": ver["payload"].get("title") or ver["payload"].get("objective") or _STAGE_LABELS[kind],
            "qualification": elig.get("qualification", "pending"),
            "review_completed": bool(elig.get("review_completed")),
            "blocking_reasons": elig.get("blocking_reasons") or [],
            "carried_limits": elig.get("carried_limits") or [],
            **({"panel_degradation": elig["panel_degradation"]} if elig.get("panel_degradation") else {}),
            **({"panel_resilience": elig["panel_resilience"]} if elig.get("panel_resilience") else {}),
            "evidence_ids": eids,
            "sections": _extract_readable_sections_ro(ver["payload"]),
            "raw_payload": ver["payload"],
        }

    evidence_map: dict[str, dict[str, Any]] = {}
    if has_table(conn, "evidence") and has_table(conn, "papers"):
        ev_rows = rows(
            conn,
            "SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.quote,e.status,e.review_status,p.title AS paper_title "
            "FROM evidence e LEFT JOIN papers p ON p.paper_id=e.paper_id "
            "WHERE e.status='admitted' ORDER BY e.rowid DESC LIMIT 80",
        )
        prefix_url = "/api/runs/" + quote(run_id, safe="")
        for er in ev_rows:
            eid = er["evidence_id"]
            if eid in cited_eids or len(evidence_map) < 40:
                evidence_map[eid] = {
                    "evidence_id": eid,
                    "paper_id": er["paper_id"],
                    "paper_title": er["paper_title"] or er["paper_id"],
                    "section_id": er["section_id"],
                    "claim": er["claim"],
                    "quote": er["quote"],
                    "status": er["review_status"] or er["status"],
                    "content_url": f"{prefix_url}/sources/{quote(str(er['paper_id']), safe='')}/content" if er["paper_id"] else None,
                }

    paper_count = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] if has_table(conn, "papers") else 0
    admitted_ev_count = conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0] if has_table(conn, "evidence") else 0
    policy_run_row = row(conn, "SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1") if has_table(conn, "policy_runs") else None
    policy_status = (policy_run_row or {}).get("status")
    tree_status = ((snap_state.get("policy") or {}).get("research_tree") or {}).get("status")
    is_delivered = (
        policy_status in ("plan_delivered", "plan_reviewed")
        or tree_status in ("plan_delivered", "plan_reviewed")
        or (tree_status == "completed" and bool(hydrated_chain.get("experiment_plan")))
    )

    stages_bar: list[dict[str, Any]] = [
        {
            "id": "evidence",
            "label": _STAGE_LABELS["evidence"],
            "state": "done" if admitted_ev_count > 0 else ("active" if paper_count > 0 else "pending"),
            "qualification": f"{paper_count} 篇文献 · {admitted_ev_count} 条证据",
            "version_id": None,
        }
    ]
    has_review_complete: set[str] = set()
    if has_table(conn, "research_review_bundles") and has_table(conn, "research_review_attempts"):
        for rrow in rows(
            conn,
            "SELECT DISTINCT json_extract(b.binding_json,'$.target_version_id') AS vid "
            "FROM research_review_bundles b JOIN research_review_attempts a ON a.bundle_id=b.bundle_id "
            "WHERE a.status='complete'",
        ):
            if rrow.get("vid"):
                has_review_complete.add(str(rrow["vid"]))

    highest_idx = max((i for i, k in enumerate(_STAGE_ORDER) if hydrated_chain.get(k)), default=-1)
    for idx, kind in enumerate(_STAGE_ORDER):
        item = hydrated_chain.get(kind)
        if item:
            qual = item["qualification"]
            reviewed_or_advanced = (
                qual == "eligible"
                or item["review_completed"]
                or item["version_id"] in has_review_complete
                or idx < highest_idx
                or is_delivered
            )
            effective_done = (
                qual == "eligible"
                or (is_delivered and qual in ("stale", "eligible", "undetermined"))
                or idx < highest_idx
                or (item["version_id"] in has_review_complete and not item.get("blocking_reasons"))
            )
            display_qual = (
                "已交付"
                if (is_delivered and kind == "experiment_plan")
                else ("已通过" if effective_done else ("已评审" if reviewed_or_advanced else "待评审"))
            )
            st = "done" if effective_done else ("active" if reviewed_or_advanced else "reviewing")
            stages_bar.append(
                {
                    "id": kind,
                    "label": _STAGE_LABELS[kind],
                    "state": st,
                    "qualification": display_qual,
                    "raw_qualification": qual,
                    "title": item["title"],
                    "version_id": item["version_id"],
                }
            )
        elif kind == "proposal" and legacy_proposal:
            stages_bar.append(
                {
                    "id": kind,
                    "label": _STAGE_LABELS[kind],
                    "state": "done",
                    "qualification": legacy_proposal["status"],
                    "title": legacy_proposal["title"],
                    "version_id": None,
                }
            )
        else:
            stages_bar.append(
                {
                    "id": kind,
                    "label": _STAGE_LABELS[kind],
                    "state": "pending",
                    "qualification": "待生成",
                    "title": None,
                    "version_id": None,
                }
            )

    execs = (snap_state.get("runtime") or {}).get("executions") or []
    running_exec = next((e for e in execs if _exec_is_effectively_running(e)), None)
    latest_exec = execs[-1] if execs else None
    stale_stopped = bool(
        not running_exec
        and latest_exec
        and (
            latest_exec.get("status") == "stopped"
            or (latest_exec.get("status") == "draining" and latest_exec.get("desired_control") == "stop")
        )
    )
    stale_paused = bool(
        not running_exec
        and latest_exec
        and (
            latest_exec.get("status") == "paused"
            or (latest_exec.get("status") == "draining" and latest_exec.get("desired_control") == "pause")
        )
    )
    recent_activity: list[dict[str, Any]] = _build_tree_recent_activity(
        conn,
        paper_count=int(paper_count),
        admitted_ev_count=int(admitted_ev_count),
        running_exec=running_exec,
    )
    if not recent_activity and has_table(conn, "policy_steps"):
        for s_row in rows(conn, "SELECT step_id,action,role,status,error,created_at FROM policy_steps ORDER BY rowid DESC LIMIT 12"):
            recent_activity.append(
                {
                    "id": s_row["step_id"],
                    "action": s_row["action"],
                    "role": s_row["role"],
                    "status": s_row["status"],
                    "error": s_row["error"],
                    "created_at": s_row["created_at"],
                }
            )
    ideation_explorer = _extract_ideation_explorer(conn, hydrated_chain)
    highest_kind = next((k for k in reversed(_STAGE_ORDER) if hydrated_chain.get(k)), None)
    last_act = recent_activity[0] if recent_activity else None
    primary_model_row = None
    if has_table(conn, "execution_operations"):
        op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
        if "request_json" in op_cols:
            primary_model_row = row(
                conn,
                "SELECT json_extract(request_json,'$.model') AS model FROM execution_operations "
                "WHERE json_extract(request_json,'$.model') IS NOT NULL ORDER BY rowid DESC LIMIT 1",
            )
    if (not primary_model_row or not primary_model_row.get("model")) and has_table(conn, "calls"):
        primary_model_row = row(
            conn,
            "SELECT model FROM calls WHERE kind IN ('policy_selection','policy_author_idea',"
            "'policy_author_proposal','policy_author_experiment_plan','policy') ORDER BY rowid DESC LIMIT 1",
        ) or row(conn, "SELECT model FROM calls ORDER BY rowid DESC LIMIT 1")
    step_count_row = row(conn, "SELECT COUNT(*) n FROM policy_steps") if has_table(conn, "policy_steps") else None
    step_count = int(step_count_row["n"]) if step_count_row else 0
    if not step_count and has_table(conn, "research_tree_checkpoints"):
        cp_row = row(conn, "SELECT COUNT(*) n FROM research_tree_checkpoints")
        step_count = int(cp_row["n"]) if cp_row else 0
    if running_exec:
        delivery_state = "running"
        delivery_label = "研究中"
    elif is_delivered:
        delivery_state = "delivered"
        delivery_label = "完整方案已交付"
    elif policy_status == "stopped" or stale_stopped:
        delivery_state = "stopped"
        delivery_label = "已停止（保留阶段成果）"
    elif policy_status in ("paused", "waiting_reconciliation", "failed") or stale_paused:
        delivery_state = "paused"
        delivery_label = "已暂停（保留阶段成果）"
    elif highest_kind:
        delivery_state = "in_progress"
        delivery_label = f"已生成 {_STAGE_LABELS.get(highest_kind, highest_kind)}"
    else:
        delivery_state = "draft"
        delivery_label = "待启动研究"
    effective_policy_status = (
        "running"
        if running_exec
        else ("stopped" if delivery_state == "stopped" else (policy_status or ("plan_delivered" if is_delivered else None)))
    )
    delivery_summary = {
        "status": delivery_state,
        "label": delivery_label,
        "note": _friendly_status_note(effective_policy_status, last_act, highest_kind),
        "policy_status": policy_status,
        "tree_status": tree_status,
        "highest_stage": highest_kind,
        "paper_count": int(paper_count),
        "evidence_count": int(admitted_ev_count),
        "step_count": step_count,
        "primary_model": (primary_model_row or {}).get("model"),
        "last_error": (last_act or {}).get("error"),
    }

    topic_title = (
        ((contract or {}).get("payload") or {}).get("topic")
        or (legacy_proposal or {}).get("title")
        or run_id
    )
    md_lines = [
        f"# {topic_title}",
        "",
        f"- **工作区 ID**: `{run_id}` | **研究轮次**: `{snap_state.get('round_id') or 'default'}`",
        f"- **入库文献与证据**: `{paper_count}` 篇论文 · `{admitted_ev_count}` 条溯源证据论断",
        "",
    ]
    if contract and contract.get("payload"):
        cp = contract["payload"]
        rqs = cp.get("questions") or [
            {"rq_id": rid, "question": q}
            for rid, q in zip(cp.get("rq_ids", []), cp.get("research_questions", []))
        ]
        if rqs:
            md_lines.append("## 研究问题与范围契约 (Topic Contract)")
            for q in rqs:
                md_lines.append(f"- **`{q.get('rq_id', 'RQ')}`**: {q.get('question', '')}")
            md_lines.append("")
    for kind in reversed(_STAGE_ORDER):
        item = hydrated_chain.get(kind)
        if not item:
            continue
        md_lines.append(f"## {item['label']}：{item['title']}")
        md_lines.append(f"> 版本 `{item['version_id'][:16]}` (Rev {item['revision_number']}) · 资格状态：`{item['qualification']}`")
        if item.get("panel_degradation"):
            pd = item["panel_degradation"]
            md_lines.append(
                f"> **评审面板降级披露 (`{pd.get('protocol', 'panel-resilience/v1')}`)**: "
                f"已完成 `{pd.get('completed_reviewers')}/{pd.get('required_reviewers')}` 席位，不可用席位已永久记录于 `carried_limits`。"
            )
        md_lines.append("")
        for sec in item["sections"]:
            md_lines.append(f"### {sec['heading']}")
            md_lines.append(sec["body"])
            md_lines.append("")
        if item["evidence_ids"]:
            md_lines.append("### 绑定溯源证据 (Provenance Citations)")
            for eid in item["evidence_ids"]:
                ev = evidence_map.get(eid)
                if ev:
                    md_lines.append(f"- **`[{eid[:12]}]`** *{ev['paper_title']}*: {ev['claim']}")
                else:
                    md_lines.append(f"- **`[{eid}]`**")
            md_lines.append("")
    if legacy_proposal and not any(hydrated_chain.values()):
        md_lines.append(f"## 历史研究提案：{legacy_proposal['title']}")
        md_lines.append(_str_or_join_ro(legacy_proposal["content"]))
        md_lines.append("")

    highest = (
        hydrated_chain.get("experiment_plan")
        or hydrated_chain.get("proposal")
        or hydrated_chain.get("method")
        or hydrated_chain.get("idea")
    )
    if highest:
        downstream_contract = _ro_handoff_fallback(
            conn,
            run_id,
            target_version_id=highest["version_id"],
            allow_legacy_fallback=True,
        )
    else:
        downstream_contract = {
            "schema_version": "edara.downstream-experiment-handoff/v1",
            "run_id": run_id,
            "round_id": snap_state.get("round_id"),
            "topic": topic_title,
            "source_stage": None,
            "source_version_id": None,
            "qualification": None,
            "empirically_validated": False,
            "payload": legacy_proposal["content"] if legacy_proposal else {},
            "carried_limits": [],
            "cited_evidence": [],
        }

    return {
        "schema_version": "edara.reader-bundle/v1",
        "run_id": run_id,
        "round_id": snap_state.get("round_id"),
        "historical": bool(snap_state.get("historical")),
        "topic_title": topic_title,
        "topic_contract": contract,
        "delivery_summary": delivery_summary,
        "stages": stages_bar,
        "chain": hydrated_chain,
        "legacy_proposal": legacy_proposal,
        "evidence_map": evidence_map,
        "recent_activity": recent_activity,
        "ideation_explorer": ideation_explorer,
        "markdown_report": "\n".join(md_lines).strip() + "\n",
        "downstream_contract": downstream_contract,
    }


def _ro_evidence_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    hidden = has_table(conn, "p2_excluded_papers")
    papers = (
        rows(
            conn,
            "SELECT paper_id,title,status FROM papers "
            "WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x WHERE x.paper_id=papers.paper_id) ORDER BY rowid"
            if hidden
            else "SELECT paper_id,title,status FROM papers ORDER BY rowid",
        )
        if has_table(conn, "papers")
        else []
    )
    corpus = has_table(conn, "p2_corpus")
    if has_table(conn, "evidence"):
        if corpus:
            ev_list = rows(
                conn,
                "SELECT e.evidence_id,e.paper_id,e.kind,e.claim,e.payload,e.quote,e.status "
                "FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                "WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x WHERE x.paper_id=e.paper_id) "
                "ORDER BY e.rowid LIMIT 300"
                if hidden
                else "SELECT e.evidence_id,e.paper_id,e.kind,e.claim,e.payload,e.quote,e.status "
                "FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id ORDER BY e.rowid LIMIT 300",
            )
        else:
            ev_list = rows(
                conn,
                "SELECT evidence_id,paper_id,kind,claim,payload,quote,status FROM evidence "
                "WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x WHERE x.paper_id=evidence.paper_id) "
                "ORDER BY rowid LIMIT 300"
                if hidden
                else "SELECT evidence_id,paper_id,kind,claim,payload,quote,status FROM evidence ORDER BY rowid LIMIT 300",
            )
    else:
        ev_list = []
    current = _ro_latest_proposal(conn)
    claims = (
        rows(
            conn,
            "SELECT claim_id,proposal_id,section,text,evidence_ids FROM p3_claims WHERE proposal_id=? ORDER BY rowid LIMIT 300",
            (current["proposal_id"],),
        )
        if current and has_table(conn, "p3_claims")
        else []
    )
    if not claims and current and has_table(conn, "research_versions"):
        rv = row(conn, "SELECT payload_json FROM research_versions WHERE version_id=?", (current["proposal_id"],))
        for idx, c in enumerate(_safe_json((rv or {}).get("payload_json"), {}).get("claims") or (), 1):
            if isinstance(c, dict):
                claims.append({
                    "claim_id": c.get("claim_id") or f"claim-{idx}",
                    "proposal_id": current["proposal_id"],
                    "section": c.get("section") or "",
                    "text": c.get("text") or "",
                    "evidence_ids": c.get("evidence_ids") or [],
                })
    for item in claims:
        if isinstance(item.get("evidence_ids"), str):
            item["evidence_ids"] = _safe_json(item["evidence_ids"], [])
        elif not isinstance(item.get("evidence_ids"), list):
            item["evidence_ids"] = []
    return {"papers": papers, "evidence": ev_list, "claims": claims}


def _ro_rubrics_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    if not has_table(conn, "rubric_versions"):
        return {"active": {"default": None, "sandbox": None}, "versions": [], "proposals": []}
    versions = rows(conn, "SELECT * FROM rubric_versions ORDER BY rowid DESC")
    for item in versions:
        item["criteria_count"] = len(_safe_json(item.pop("criteria_json", "[]"), []))
        item["validation"] = _safe_json(item.get("validation"), None)
        item["supporting_runs"] = _safe_json(item.get("supporting_runs"), [])
    assignments = (
        {r["scope_key"]: r["version"] for r in rows(conn, "SELECT scope_key,version FROM rubric_assignments")}
        if has_table(conn, "rubric_assignments")
        else {}
    )
    proposals = rows(conn, "SELECT * FROM rubric_proposals ORDER BY rowid DESC") if has_table(conn, "rubric_proposals") else []
    return {"active": {"default": assignments.get("default"), "sandbox": assignments.get("sandbox")}, "versions": versions, "proposals": proposals}


def _ro_proposal_detail_projection(conn: sqlite3.Connection, actions: list[dict]) -> dict[str, Any]:
    proposal = (row(conn, "SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1") or {}) if has_table(conn, "p3_proposals") else {}
    if not proposal:
        v = _ro_latest_proposal_version(conn)
        if v:
            payload = _safe_json(v.get("payload_json"), {})
            rev = _ro_review(conn, v["version_id"])
            title = payload.get("title") or ""
            md_parts = [f"# {title or 'Research Proposal'}"]
            for sec in _extract_readable_sections_ro(payload):
                md_parts.append(f"## {sec['heading']}\n\n{sec['body']}")
            proposal = {
                "proposal_id": v["version_id"],
                "title": title,
                "status": (rev or {}).get("verdict") or "draft",
                "content_sha256": v["content_hash"],
                "content_json": v["payload_json"],
                "content_md": "\n\n".join(md_parts),
            }
    payload = _safe_json(proposal.get("content_json"), {})
    proposal_id = proposal.get("proposal_id")
    latest = next(
        (
            item
            for item in actions
            if item.get("target_kind") == "proposal"
            and item.get("target_sha") == proposal.get("content_sha256")
            and item.get("target_id") in {None, proposal_id}
        ),
        None,
    )
    qualification = _ro_research_qualification(conn, proposal_id)
    return {
        "proposal_id": proposal_id,
        "markdown": proposal.get("content_md", ""),
        "status": proposal.get("status") if qualification["qualification"] == "eligible" else qualification["qualification"],
        "historical_status": proposal.get("status"),
        "research_qualification": qualification,
        "title": proposal.get("title"),
        "claims": payload.get("claims", []),
        "unknowns": payload.get("unknowns", []),
        "review": _ro_review(conn, proposal_id),
        "rubric": _ro_rubric_eval(conn, proposal_id),
        "hash": proposal.get("content_sha256"),
        "human_decision": latest,
        "actions": actions,
    }


def _ro_ledger_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    calls: list[dict] = []
    seen_ids: set[str] = set()
    if has_table(conn, "execution_operations"):
        op_cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_operations)")}
        kind_expr = "o.kind" if "kind" in op_cols else "''"
        for item in rows(
            conn,
            f"SELECT o.operation_id AS call_id, {kind_expr} AS kind, COALESCE(j.phase,'') AS phase, "
            "COALESCE(a.number,1) AS attempt, COALESCE(a.cost_microusd,0) AS cost_microusd, "
            "COALESCE(a.held_microusd,0) AS held_microusd, NULL AS error, o.created_at "
            "FROM execution_operations o "
            "LEFT JOIN jobs j ON j.job_id=o.job_id "
            "LEFT JOIN execution_attempts a ON a.operation_id=o.operation_id "
            "AND a.rowid=(SELECT MAX(a2.rowid) FROM execution_attempts a2 WHERE a2.operation_id=o.operation_id) "
            "ORDER BY o.rowid DESC LIMIT 300",
        ):
            seen_ids.add(item["call_id"])
            calls.append(item)
    if has_table(conn, "calls") and len(calls) < 300:
        for item in rows(
            conn,
            "SELECT c.call_id,c.kind,c.phase,c.attempt,c.cost_microusd,c.held_microusd,c.error,c.created_at "
            "FROM calls c ORDER BY c.rowid DESC LIMIT 300",
        ):
            if item["call_id"] not in seen_ids:
                calls.append(item)
                if len(calls) >= 300:
                    break
    jobs = (
        rows(conn, "SELECT job_id,kind,phase,status,error,created_at,finished_at FROM jobs ORDER BY rowid DESC LIMIT 300")
        if has_table(conn, "jobs")
        else []
    )
    costs = _ro_costs_projection(conn)
    return {"calls": calls, "jobs": jobs, "cost_microusd": costs["total"], "cost_breakdown": costs["breakdown"]}


def _ro_versions_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    if has_table(conn, "p3_proposals"):
        items = rows(conn, "SELECT proposal_id,status,title,content_sha256,created_at FROM p3_proposals ORDER BY rowid DESC")
    elif has_table(conn, "research_versions"):
        items = []
        for v in rows(conn, "SELECT version_id,content_hash,payload_json,created_at FROM research_versions WHERE kind='proposal' ORDER BY rowid DESC"):
            payload = _safe_json(v.get("payload_json"), {})
            rev = _ro_review(conn, v["version_id"])
            items.append({
                "proposal_id": v["version_id"],
                "status": (rev or {}).get("verdict") or "draft",
                "title": payload.get("title") or "",
                "content_sha256": v["content_hash"],
                "created_at": v["created_at"],
            })
    else:
        return {"current": None, "versions": []}
    current = None
    for item in items:
        qualification = _ro_research_qualification(conn, item["proposal_id"])
        item["qualification"] = qualification
        item["current"] = current is None and qualification["qualification"] not in {"stale", "legacy_unbound"}
        if item["current"]:
            current = item["proposal_id"]
        item["readable"] = bool(item["title"])
    return {"current": current, "versions": items}


def _ro_policy_runs_projection(conn: sqlite3.Connection, http_execution_view_fn: Any = None) -> dict[str, Any]:
    from ..execution.service import RuntimeService

    runs = (
        rows(
            conn,
            "SELECT policy_run_id,status,mode,policy_model,audit_model,max_steps,budget_microusd,error,started_at,ended_at,"
            "(config_json IS NOT NULL) AS resumable FROM policy_runs ORDER BY rowid DESC LIMIT 10",
        )
        if has_table(conn, "policy_runs")
        else []
    )
    executions_map: dict[str, dict] = {}
    if http_execution_view_fn is not None:
        execution_views = [
            http_execution_view_fn(conn, value)
            for value in RuntimeService(conn).executions()
            if value["command"].get("kind") == "policy"
        ]
        executions_map = {
            (value.get("resume_target") or {}).get("policy_run_id"): value
            for value in execution_views
            if (value.get("resume_target") or {}).get("policy_run_id")
        }
    known = {r["policy_run_id"] for r in runs}
    for policy_id, execution in executions_map.items():
        if policy_id and policy_id not in known:
            runs.insert(
                0,
                {
                    "policy_run_id": policy_id,
                    "status": execution["status"],
                    "budget_microusd": execution["budget"]["limit_microusd"],
                    "mode": execution["config"].get("mode"),
                    "resumable": False,
                },
            )
    for run in runs:
        run["steps"] = (
            rows(
                conn,
                "SELECT step,action,role,status,error,cost_microusd FROM policy_steps WHERE policy_run_id=? ORDER BY step",
                (run["policy_run_id"],),
            )
            if has_table(conn, "policy_steps")
            else []
        )
        execution = executions_map.get(run["policy_run_id"])
        run.pop("resumable", None)
        run["execution"] = execution
        run["can_pause"] = bool(execution and "pause" in execution["available_actions"])
        run["can_resume"] = bool(execution and "resume" in execution["available_actions"])
        if execution:
            run["historical_policy_status"] = run["status"]
            run["status"] = execution["status"]
    return {"runs": runs, "budget": RuntimeService(conn).budget()}


def _ro_review_inbox_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    if not has_table(conn, "review_panels"):
        return {"panels": []}
    panel_rows = rows(
        conn,
        "SELECT panel_id,target_kind,target_id,aggregate_verdict,created_at FROM review_panels "
        "WHERE aggregate_verdict!='aligned' "
        "AND NOT EXISTS (SELECT 1 FROM review_arbitrations a WHERE a.panel_id=review_panels.panel_id) "
        "ORDER BY rowid DESC LIMIT 30",
    )
    for item in panel_rows:
        item["votes"] = (
            rows(conn, "SELECT reviewer,model_family,verdict,confidence FROM review_votes WHERE panel_id=? ORDER BY rowid", (item["panel_id"],))
            if has_table(conn, "review_votes")
            else []
        )
    return {"panels": panel_rows}


def _ro_policy_statepoints_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    if not has_table(conn, "p2_statepoints"):
        return {"statepoints": []}
    points = rows(conn, "SELECT statepoint_id,label,snapshot,created_at FROM p2_statepoints ORDER BY rowid DESC LIMIT 30")
    for point in points:
        snap = _safe_json(point.pop("snapshot", None), {})
        bound = snap.get("schema_version") == "research-statepoint/v2"
        point["historical_only"] = not bound
        point["selection"] = (snap.get("research_state") or {}).get("current_selection") if bound else None
    return {
        "statepoints": points,
        "usage": "Selection references require rollback preview/apply; status-only snapshots are historical",
    }


def _ro_policy_plan_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    snap = _ro_research_snapshot(conn)
    artifacts = snap.get("artifacts") or []
    papers = (
        int(conn.execute("SELECT COUNT(*) FROM p2_corpus").fetchone()[0])
        if has_table(conn, "p2_corpus")
        else (int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]) if has_table(conn, "papers") else 0)
    )
    evidence = (
        int(conn.execute("SELECT COUNT(*) FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id WHERE e.status='admitted'").fetchone()[0])
        if has_table(conn, "p2_corpus") and has_table(conn, "evidence")
        else (int(conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0]) if has_table(conn, "evidence") else 0)
    )
    p2_brief = bool(has_table(conn, "p2_briefs") and conn.execute("SELECT COUNT(*) FROM p2_briefs").fetchone()[0] > 0)
    p3_prop = _ro_latest_proposal(conn)
    proposals = [a for a in artifacts if a.get("kind") == "proposal"]
    eligible_prop = next((a for a in reversed(proposals) if (a.get("eligibility") or {}).get("qualification") == "eligible"), None)
    research_protocol = has_table(conn, "research_versions") and has_table(conn, "research_contracts")
    blockers: list[str] = []
    if research_protocol:
        if not snap.get("topic_contract"):
            blockers.append("topic_contract_required")
        if not eligible_prop:
            blockers.append("proposal_design_or_review_required")
        if not p2_brief and not artifacts:
            blockers.append("current_decision_brief_required")
    state_dict = {
        "papers": papers,
        "evidence": evidence,
        "p2_brief": p2_brief,
        "p2_promoted": None,
        "p2_method": None,
        "p3_proposal": (eligible_prop or {}).get("version_id") or (p3_prop or {}).get("proposal_id"),
        "p3_promoted": None,
        "p3_method": None,
        "p3_review": "accepted_with_limits" if eligible_prop else None,
        "p3_status": ((eligible_prop or {}).get("eligibility") or {}).get("qualification") if eligible_prop else None,
        "p4b_reports": int(conn.execute("SELECT COUNT(*) FROM p4b_reports").fetchone()[0]) if has_table(conn, "p4b_reports") else 0,
        "pending_supplements": 0,
        "trigger": None,
        "stale_p3": bool(proposals and not eligible_prop),
        "research_protocol": research_protocol,
        "research_blockers": blockers,
    }
    decision = (
        {"action": "stop", "reason": "Research artifacts are present and consistent", "new_version": False}
        if not blockers and (eligible_prop or state_dict["p3_proposal"])
        else {"action": "inspect", "reason": ", ".join(blockers) or "Workspace inspected", "new_version": False}
    )
    state: dict[str, Any] = {
        "schema_version": "policy-research/v2",
        "state": state_dict,
        "observation": state_dict,
        "decision": decision,
        "legal_actions": [],
        "status": "inspected",
        "policy_runs": [],
        "steps": [],
        "research_tree": _ro_research_tree_projection(conn),
    }
    if has_table(conn, "policy_runs"):
        state["policy_runs"] = rows(
            conn,
            "SELECT policy_run_id,execution_id,status,mode,policy_model,audit_model,max_steps,budget_microusd,error,started_at,ended_at "
            "FROM policy_runs ORDER BY rowid DESC LIMIT 20",
        )
    if has_table(conn, "policy_steps"):
        state["steps"] = rows(
            conn,
            "SELECT step_id,policy_run_id,step,action,role,status,error,cost_microusd,created_at "
            "FROM policy_steps ORDER BY rowid DESC LIMIT 50",
        )
    return state


def _ro_research_tree_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    if has_table(conn, "research_tree_branches"):
        branch_rows = rows(conn, "SELECT * FROM research_tree_branches ORDER BY rowid ASC")
        if branch_rows:
            from ..policy.tree_store import is_reopen_trigger_confirmed

            exec_row = None
            round_id = _ro_active_round_id(conn)
            if has_table(conn, "execution_state"):
                cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_state)")}
                if "active_branch_id" in cols:
                    if round_id is not None:
                        exec_row = row(
                            conn,
                            "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL "
                            "AND json_extract(config_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1",
                            (round_id,),
                        )
                    if exec_row is None:
                        exec_row = row(
                            conn,
                            "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                        )
            if exec_row is not None:
                execution_id = exec_row["execution_id"]
                config_dict = _safe_json(exec_row.get("config_json"), {})
                if not isinstance(config_dict, dict):
                    config_dict = {}
                branch_round = config_dict.get("round_id") or None
                scoped_branches = (
                    [
                        b for b in branch_rows
                        if b.get("execution_id") == execution_id
                        and (branch_round is None or b.get("round_id") == branch_round)
                    ]
                    or [b for b in branch_rows if b.get("execution_id") == execution_id]
                    or branch_rows
                )
                active_branch_id = exec_row.get("active_branch_id")
            else:
                latest_branch = branch_rows[-1]
                execution_id = latest_branch.get("execution_id")
                branch_round = latest_branch.get("round_id")
                if execution_id is not None and has_table(conn, "execution_state"):
                    exec_row = row(conn, "SELECT * FROM execution_state WHERE execution_id=?", (execution_id,))
                config_dict = _safe_json((exec_row or {}).get("config_json"), {})
                if not isinstance(config_dict, dict):
                    config_dict = {}
                scoped_branches = (
                    [
                        b for b in branch_rows
                        if b.get("execution_id") == execution_id
                        and (branch_round is None or b.get("round_id") == branch_round)
                    ]
                    or [b for b in branch_rows if b.get("execution_id") == execution_id]
                    or branch_rows
                )
                active_branch_id = (exec_row or {}).get("active_branch_id")

            if has_table(conn, "research_tree_checkpoints"):
                ckpt_cols = {item[1] for item in conn.execute("PRAGMA table_info(research_tree_checkpoints)")}
                ckpt_order = "created_at ASC, rowid ASC" if "created_at" in ckpt_cols else "rowid ASC"
                raw_checkpoints = rows(conn, f"SELECT * FROM research_tree_checkpoints ORDER BY {ckpt_order}")
            else:
                raw_checkpoints = []
            if execution_id is not None:
                ckpt_filtered = (
                    [
                        c for c in raw_checkpoints
                        if c.get("execution_id") == execution_id
                        and (branch_round is None or c.get("round_id") == branch_round)
                    ]
                    or [c for c in raw_checkpoints if c.get("execution_id") == execution_id]
                    or raw_checkpoints
                )
            else:
                ckpt_filtered = raw_checkpoints
            checkpoints: list[dict[str, Any]] = []
            for ckpt in ckpt_filtered:
                decoded = dict(ckpt)
                decoded["world_state_summary"] = _safe_json(decoded.get("world_state_summary_json"), {})
                decoded["score_metrics"] = _safe_json(decoded.get("score_metrics_json"), {})
                checkpoints.append(decoded)

            raw_triggers = (
                rows(conn, "SELECT * FROM reopen_triggers ORDER BY rowid ASC")
                if has_table(conn, "reopen_triggers")
                else []
            )
            if execution_id is not None:
                trig_filtered = (
                    [
                        t for t in raw_triggers
                        if t.get("execution_id") == execution_id
                        and (branch_round is None or t.get("round_id") == branch_round)
                    ]
                    or [t for t in raw_triggers if t.get("execution_id") == execution_id]
                )
            else:
                trig_filtered = raw_triggers
            triggers: list[dict[str, Any]] = []
            for trig in trig_filtered:
                decoded_t = dict(trig)
                decoded_t["affected_fields"] = _safe_json(decoded_t.get("affected_fields_json"), [])
                decoded_t["payload"] = _safe_json(decoded_t.get("payload_json"), {})
                decoded_t["empirically_validated"] = int(decoded_t.get("empirically_validated") or 0)
                decoded_t["confirmed"] = bool(is_reopen_trigger_confirmed(conn, decoded_t["trigger_id"]))
                triggers.append(decoded_t)

            ckpt_by_branch: dict[str, list[dict[str, Any]]] = {}
            for ckpt in checkpoints:
                ckpt_by_branch.setdefault(ckpt["branch_id"], []).append(ckpt)

            enriched_branches: list[dict[str, Any]] = []
            for index, branch in enumerate(scoped_branches, start=1):
                b_ckpts = ckpt_by_branch.get(branch["branch_id"], [])
                latest_ckpt = b_ckpts[-1] if b_ckpts else None
                version_ids = [c["version_id"] for c in b_ckpts if c.get("version_id")]
                enriched_branches.append({
                    **branch,
                    "parent_id": branch.get("parent_branch_id"),
                    "status": (latest_ckpt or {}).get("stage_status") or "active",
                    "version_id": version_ids[-1] if version_ids else branch.get("origin_version_id"),
                    "version_ids": version_ids,
                    "priority": index,
                    "reason": branch.get("fork_reason") or "",
                })

            if not active_branch_id:
                active_candidates = [b for b in enriched_branches if b.get("status") == "active"]
                active_branch_id = (
                    active_candidates[-1]["branch_id"]
                    if active_candidates
                    else enriched_branches[-1].get("branch_id")
                )

            branch_map = {b["branch_id"]: b for b in enriched_branches if b.get("branch_id")}
            active_path: list[str] = []
            seen_b: set[str] = set()
            cursor = active_branch_id
            while cursor and cursor in branch_map and cursor not in seen_b:
                seen_b.add(cursor)
                active_path.append(cursor)
                cursor = branch_map[cursor].get("parent_branch_id")
            active_path.reverse()

            active_ids: list[str] = []
            seen_v: set[str] = set()
            for bid in active_path:
                for ckpt in ckpt_by_branch.get(bid, []):
                    vid = ckpt.get("version_id")
                    if vid and vid not in seen_v:
                        seen_v.add(vid)
                        active_ids.append(vid)

            latest_active = (
                ckpt_by_branch.get(active_branch_id, [])[-1]
                if active_branch_id and ckpt_by_branch.get(active_branch_id)
                else (checkpoints[-1] if checkpoints else None)
            )
            tree_cfg = config_dict.get("research_tree") if isinstance(config_dict.get("research_tree"), dict) else {}
            execution_profile = (
                config_dict.get("execution_profile")
                or tree_cfg.get("execution_profile")
                or (exec_row or {}).get("execution_profile")
                or "tree_research"
            )
            is_completed = (latest_active or {}).get("stage_status") == "completed"
            return {
                "enabled": True,
                "protocol": "tree-pipeline/v2",
                "execution_profile": execution_profile,
                "execution_id": execution_id,
                "round_id": branch_round,
                "status": (latest_active or {}).get("stage_status") or (exec_row or {}).get("tree_status") or ("active" if active_branch_id else "selecting"),
                "completion_target": tree_cfg.get("completion_target") or config_dict.get("completion_target"),
                "authorization_scope": (exec_row or {}).get("authorization_scope") or config_dict.get("authorization_scope"),
                "active_branch_id": active_branch_id,
                "active_path": active_path,
                "active_path_revision": len(checkpoints),
                "active_version_ids": active_ids,
                "final_version_id": (latest_active or {}).get("version_id") if is_completed else None,
                "branches": enriched_branches,
                "checkpoints": checkpoints,
                "reopen_triggers": triggers,
                "total_branches": len(enriched_branches),
            }
    if has_table(conn, "policy_research_trees"):
        t_row = row(conn, "SELECT * FROM policy_research_trees ORDER BY rowid DESC LIMIT 1")
        if t_row:
            data = _safe_json(t_row.get("data_json"), {})
            return {**data, "enabled": True}
    return {}


def _ro_science_observation_projection(conn: sqlite3.Connection, *, include_history: bool = False) -> dict[str, Any]:
    rid = _ro_active_round_id(conn)
    mandate = None
    if has_table(conn, "policy_science_mandates"):
        m_rows = [_safe_json(r["data_json"], None) for r in rows(conn, "SELECT data_json FROM policy_science_mandates ORDER BY rowid")]
        m_rows = [m for m in m_rows if isinstance(m, dict)]
        if rid is not None:
            scoped = [m for m in m_rows if m.get("round_id") == rid]
            if scoped:
                m_rows = scoped
        mandate = m_rows[-1] if m_rows else None
    if mandate is None and has_table(conn, "research_commands"):
        m_rows = [_safe_json(r["result_json"], None) for r in rows(conn, "SELECT result_json FROM research_commands WHERE kind IN ('research_mandate','policy_mandate') ORDER BY rowid")]
        m_rows = [m for m in m_rows if isinstance(m, dict)]
        if rid is not None:
            scoped = [m for m in m_rows if m.get("round_id") == rid]
            if scoped:
                m_rows = scoped
        mandate = m_rows[-1] if m_rows else None
    if isinstance(mandate, dict):
        mandate = {k: v for k, v in mandate.items() if k != "execution_window_steps"}

    families: list[dict] = []
    if has_table(conn, "policy_science_families"):
        fam_rows = rows(conn, "SELECT * FROM policy_science_families ORDER BY rowid")
        bindings = rows(conn, "SELECT * FROM policy_science_family_bindings") if has_table(conn, "policy_science_family_bindings") else []
        for f in fam_rows:
            fid = f.get("family_id")
            vids = [b["version_id"] for b in bindings if b.get("family_id") == fid]
            families.append({**f, "version_ids": vids})

    reqs: list[dict] = []
    if has_table(conn, "policy_science_requests"):
        for r in rows(conn, "SELECT request_id, data_json, created_at FROM policy_science_requests ORDER BY rowid"):
            parsed = _safe_json(r["data_json"], {})
            if isinstance(parsed, dict):
                reqs.append({**parsed, "request_id": parsed.get("request_id") or r["request_id"], "created_at": parsed.get("created_at") or r["created_at"]})
    if has_table(conn, "research_commands"):
        reqs.extend(_safe_json(r["result_json"], {}) for r in rows(conn, "SELECT result_json FROM research_commands WHERE kind='research_request' ORDER BY rowid"))
    if has_table(conn, "execution_commands"):
        reqs.extend(_safe_json(r["result_json"], {}) for r in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='research_request' ORDER BY rowid"))
    if rid is not None:
        reqs = [r for r in reqs if r.get("round_id") == rid]

    resps: list[dict] = []
    if has_table(conn, "policy_science_responses"):
        for r in rows(conn, "SELECT response_id, request_id, data_json, created_at FROM policy_science_responses ORDER BY rowid"):
            parsed = _safe_json(r["data_json"], {})
            if isinstance(parsed, dict):
                resps.append({**parsed, "response_id": parsed.get("response_id") or r["response_id"], "request_id": parsed.get("request_id") or r["request_id"], "created_at": parsed.get("created_at") or r["created_at"]})
    if has_table(conn, "research_commands"):
        resps.extend(_safe_json(r["result_json"], {}) for r in rows(conn, "SELECT result_json FROM research_commands WHERE kind='research_response' ORDER BY rowid"))
    if has_table(conn, "execution_commands"):
        resps.extend(_safe_json(r["result_json"], {}) for r in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='research_response' ORDER BY rowid"))
    if rid is not None:
        resps = [r for r in resps if r.get("round_id") == rid]

    resp_by_req = {
        r.get("request_id"): r
        for r in resps
        if isinstance(r, dict) and r.get("request_id")
    }
    reqs = [
        {**r, "answered": bool(resp_by_req.get(r.get("request_id")))}
        for r in reqs
        if isinstance(r, dict)
    ]

    outcomes: list[dict] = []
    if has_table(conn, "policy_science_outcomes"):
        if include_history:
            outcomes = [_safe_json(r["data_json"], {}) for r in rows(conn, "SELECT data_json FROM policy_science_outcomes ORDER BY rowid DESC")]
            if rid is not None:
                outcomes = [o for o in outcomes if o.get("round_id") == rid]
        else:
            item = row(
                conn,
                "SELECT step_id,admission_id,json_extract(data_json,'$.family_id') AS family_id, "
                "json_extract(data_json,'$.round_id') AS round_id, "
                "COALESCE(json_extract(data_json,'$.created_at'),created_at) AS created_at, "
                "json_extract(data_json,'$.result.author_result') AS author_result, "
                "json_extract(data_json,'$.result.status') AS result_status "
                "FROM policy_science_outcomes ORDER BY rowid DESC LIMIT 1",
            )
            if item is not None and (rid is None or item.get("round_id") == rid):
                outcomes = [
                    {
                        **{k: item[k] for k in ("step_id", "admission_id", "family_id", "created_at")},
                        "result": {
                            k: v
                            for k, v in (("author_result", item["author_result"]), ("status", item["result_status"]))
                            if v is not None
                        },
                    }
                ]

    windows: list[dict] = []
    if include_history and has_table(conn, "policy_science_windows"):
        windows = [_safe_json(r["data_json"], {}) for r in rows(conn, "SELECT data_json FROM policy_science_windows ORDER BY rowid DESC")]
        if rid is not None:
            windows = [w for w in windows if w.get("round_id") == rid]

    exec_windows: list[dict] = []
    if include_history and has_table(conn, "policy_science_execution_windows"):
        exec_windows = [_safe_json(r["data_json"], {}) for r in rows(conn, "SELECT data_json FROM policy_science_execution_windows ORDER BY rowid DESC")]

    current_head_ids: set[str] = set()
    if has_table(conn, "research_heads"):
        current_head_ids = {r["version_id"] for r in rows(conn, "SELECT version_id FROM research_heads") if r.get("version_id")}

    conclusions: list[dict] = []
    if has_table(conn, "policy_science_conclusions"):
        for r in rows(conn, "SELECT data_json FROM policy_science_conclusions ORDER BY rowid"):
            rep = _safe_json(r["data_json"], {})
            if not rep:
                continue
            if rid is not None and rep.get("round_id") != rid:
                continue
            vid = rep.get("version_id")
            applicable = bool(vid and vid in current_head_ids) and (not mandate or rep.get("mandate_version") == mandate.get("mandate_version"))
            conclusions.append({**rep, "current_applicable": applicable})

    focus = None
    if has_table(conn, "policy_science_focus"):
        f_row = row(conn, "SELECT data_json FROM policy_science_focus ORDER BY rowid DESC LIMIT 1")
        focus = _safe_json((f_row or {}).get("data_json"), None)

    value: dict[str, Any] = {
        "mandate": mandate,
        "families": families,
        "problems": [],
        "active_candidate_artifact_ids": [],
        "strategy_windows": windows,
        "outcomes": outcomes,
        "execution_windows": exec_windows,
        "requests": reqs,
        "responses": resps,
        "conclusions": conclusions,
        "focus": focus,
        "legacy_unbound": mandate is None,
    }
    if not include_history:
        value["history_projection"] = "current-only/v1"
    return value


def _ro_recent_steps_projection(conn: sqlite3.Connection, *, limit: int = 20) -> dict[str, Any]:
    if not has_table(conn, "policy_steps"):
        return {"recent_steps": []}
    return {
        "recent_steps": rows(
            conn,
            "SELECT step_id,policy_run_id,action,role,status,error FROM policy_steps ORDER BY rowid DESC LIMIT ?",
            (limit,),
        )
    }


def _ro_decision_detail_projection(conn: sqlite3.Connection, step_id: str) -> dict[str, Any] | None:
    if not has_table(conn, "policy_steps"):
        return None
    item = row(conn, "SELECT * FROM policy_steps WHERE step_id=?", (step_id,))
    if item is None:
        return None
    value = dict(item)
    for key in list(value):
        if key.endswith("_json") and value[key]:
            value[key.removesuffix("_json")] = _safe_json(value.pop(key), {})
    return value


def _ro_family_progress_projection(conn: sqlite3.Connection, family_id: str) -> dict[str, Any] | None:
    if not has_table(conn, "policy_science_families"):
        return None
    fam = row(conn, "SELECT * FROM policy_science_families WHERE family_id=?", (family_id,))
    if fam is None:
        return None
    versions = (
        rows(
            conn,
            "SELECT version_id,artifact_id,kind,revision_number,parent_version_id,content_hash,created_at "
            "FROM research_versions WHERE lineage_id=? ORDER BY rowid",
            (family_id,),
        )
        if has_table(conn, "research_versions")
        else []
    )
    return {"family_id": family_id, "family": fam, "versions": versions}


def _ro_delivery_snapshot_projection(conn: sqlite3.Connection) -> dict[str, Any]:
    snap = _ro_research_snapshot(conn)
    tree = _ro_research_tree_projection(conn)
    artifacts = snap.get("artifacts") or []
    by_kind = {k: [a for a in artifacts if a.get("kind") == k] for k in _STAGE_ORDER}
    plan = (by_kind["experiment_plan"][-1] if by_kind["experiment_plan"] else None)
    proposal = (by_kind["proposal"][-1] if by_kind["proposal"] else None)
    return {
        "schema_version": "research-delivery/v1",
        "topic_contract": snap.get("topic_contract"),
        "current_selection": snap.get("current_selection"),
        "research_tree": tree,
        "experiment_plan": plan,
        "proposal": proposal,
        "artifacts": artifacts,
        "legacy_proposal": _ro_latest_proposal(conn),
    }


def _ro_atom_evidence_needs_projection(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    if not has_table(conn, "policy_evidence_needs"):
        return []
    needs = []
    for item in rows(conn, "SELECT need_id, target_json, created_at FROM policy_evidence_needs ORDER BY created_at, need_id"):
        target = _safe_json(item.get("target_json"), {})
        rounds_rows = (
            rows(
                conn,
                "SELECT job_id, ordinal, status, result_json FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal",
                (target.get("need_id", item["need_id"]),),
            )
            if has_table(conn, "policy_evidence_rounds")
            else []
        )
        needs.append(
            {
                "need_id": target.get("need_id", item["need_id"]),
                "target": target,
                "rounds": len(rounds_rows),
                "status": "retired",
                "history": [
                    {**{k: v for k, v in r.items() if k != "result_json"}, "result": _safe_json(r.get("result_json"), {})}
                    for r in rounds_rows
                ],
            }
        )
    return needs


# ---------------------------------------------------------------------------
# Unified Read-Only Adapter Class (Path | str or existing sqlite3.Connection)
# ---------------------------------------------------------------------------

class LegacyReadOnlyAdapter:
    """Strictly read-only facade over core_v2, r1_policy_v1, and legacy_p3 databases."""

    def __init__(self, target: str | Path | sqlite3.Connection, *, readonly_static: bool = True) -> None:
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

    def rounds_projection(self) -> list[dict[str, Any]]:
        return self._run(_ro_round_list)

    def round_detail(self, round_id: str | None) -> dict[str, Any] | None:
        return self._run(lambda conn: _ro_round_get(conn, round_id))

    def round_allows_evidence(self, evidence_id: str, *, round_id: str | None = None) -> bool:
        def _check(conn: sqlite3.Connection) -> bool:
            rid = round_id if round_id is not None else _ro_active_round_id(conn)
            if rid is None:
                return True
            ev = row(conn, "SELECT paper_id FROM evidence WHERE evidence_id=?", (evidence_id,)) if has_table(conn, "evidence") else None
            return bool(ev and _ro_allows_paper(conn, ev["paper_id"], round_id=rid))

        return self._run(_check)

    def research_snapshot(self) -> dict[str, Any]:
        return self._run(_ro_research_snapshot)

    def summary_projection(
        self,
        run_id: str,
        *,
        label: str | None = None,
        workspace_path: str | None = None,
        run_tag: str | None = None,
        sidecar_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._run(
            lambda conn: _ro_summary_projection(
                conn,
                run_id,
                label=label,
                workspace_path=workspace_path,
                run_tag=run_tag,
                sidecar_meta=sidecar_meta,
            )
        )

    def reader_bundle_projection(self, run_id: str, *, state_snap: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._run(lambda conn: _ro_reader_bundle_projection(conn, run_id, state_snap=state_snap))

    def history_projection(
        self,
        collection: str,
        cursor: int = 0,
        limit: int = 20,
        *,
        base_url_prefix: str | None = None,
    ) -> dict[str, Any]:
        return self._run(
            lambda conn: _ro_history_projection(conn, collection, cursor, limit, base_url_prefix=base_url_prefix)
        )

    def history_detail(self, collection: str, identity: str) -> dict[str, Any]:
        return self._run(lambda conn: _ro_history_detail(conn, collection, identity))

    def handoff_fallback(
        self,
        run_id: str,
        target_version_id: str | None = None,
        *,
        allow_legacy_fallback: bool = True,
    ) -> dict[str, Any]:
        return self._run(
            lambda conn: _ro_handoff_fallback(
                conn,
                run_id,
                target_version_id,
                allow_legacy_fallback=allow_legacy_fallback,
            )
        )

    def evidence_projection(self) -> dict[str, Any]:
        return self._run(_ro_evidence_projection)

    def rubrics_projection(self) -> dict[str, Any]:
        return self._run(_ro_rubrics_projection)

    def proposal_detail_projection(self, actions: list[dict] | None = None) -> dict[str, Any]:
        return self._run(lambda conn: _ro_proposal_detail_projection(conn, actions or []))

    def ledger_projection(self) -> dict[str, Any]:
        return self._run(_ro_ledger_projection)

    def versions_projection(self) -> dict[str, Any]:
        return self._run(_ro_versions_projection)

    def policy_runs_projection(self, http_execution_view_fn: Any = None) -> dict[str, Any]:
        return self._run(lambda conn: _ro_policy_runs_projection(conn, http_execution_view_fn=http_execution_view_fn))

    def review_inbox_projection(self) -> dict[str, Any]:
        return self._run(_ro_review_inbox_projection)

    def policy_statepoints_projection(self) -> dict[str, Any]:
        return self._run(_ro_policy_statepoints_projection)

    def policy_plan_projection(self) -> dict[str, Any]:
        return self._run(_ro_policy_plan_projection)

    def research_tree_projection(self) -> dict[str, Any]:
        return self._run(_ro_research_tree_projection)

    def science_observation_projection(self, *, include_history: bool = False) -> dict[str, Any]:
        return self._run(lambda conn: _ro_science_observation_projection(conn, include_history=include_history))

    def recent_steps_projection(self, *, limit: int = 20) -> dict[str, Any]:
        return self._run(lambda conn: _ro_recent_steps_projection(conn, limit=limit))

    def decision_detail_projection(self, step_id: str) -> dict[str, Any] | None:
        return self._run(lambda conn: _ro_decision_detail_projection(conn, step_id))

    def family_progress_projection(self, family_id: str) -> dict[str, Any] | None:
        return self._run(lambda conn: _ro_family_progress_projection(conn, family_id))

    def delivery_snapshot_projection(self) -> dict[str, Any]:
        return self._run(_ro_delivery_snapshot_projection)

    def atom_evidence_needs_projection(self) -> list[dict[str, Any]]:
        return self._run(_ro_atom_evidence_needs_projection)

    def latest_legacy_proposal(self) -> dict | None:
        return self._run(_ro_latest_proposal)

    def latest_policy_mandate(self) -> dict | None:
        def _read_m(conn: sqlite3.Connection) -> dict | None:
            if has_table(conn, "policy_science_mandates"):
                r = row(conn, "SELECT data_json FROM policy_science_mandates ORDER BY rowid DESC LIMIT 1")
                if r and r.get("data_json"):
                    return _safe_json(r["data_json"], None)
            if has_table(conn, "research_commands"):
                r = row(conn, "SELECT result_json FROM research_commands WHERE kind='policy_mandate' ORDER BY rowid DESC LIMIT 1")
                if r and r.get("result_json"):
                    return _safe_json(r["result_json"], None)
            return None

        return self._run(_read_m)

    def legacy_request_by_id(self, request_id: str) -> dict | None:
        def _read_req(conn: sqlite3.Connection) -> dict | None:
            if has_table(conn, "policy_science_requests"):
                r = row(conn, "SELECT data_json FROM policy_science_requests WHERE request_id=?", (request_id,))
                if r and r.get("data_json"):
                    return _safe_json(r["data_json"], None)
            if has_table(conn, "research_commands"):
                r = row(
                    conn,
                    "SELECT result_json FROM research_commands WHERE kind='research_request' AND idempotency_key=?",
                    (f"research-request:{request_id}",),
                )
                if r and r.get("result_json"):
                    return _safe_json(r["result_json"], None)
            return None

        return self._run(_read_req)

    def costs_projection(self) -> dict[str, Any]:
        return self._run(_ro_costs_projection)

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
