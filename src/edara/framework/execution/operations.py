"""Durable model operations over calls, with separate transport, billing and parsing facts.

Adapted from archived storage/resources.py and storage/live_calls.py. This module
uses explicit bounded pure-model recovery and is not a second budget authority.
"""
from __future__ import annotations

from .read_scope import memoized_read

import base64
import hashlib
import json
import time

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile, PreparedModelCall, RawModelResponse
from .context import current_context, require_job
from .service import RuntimeService
from .store import canonical, digest, has_table, now, row, rows, transaction


PROCESSOR_VERSION = "model-json/v1"
JSON_RECOVERY_PROCESSOR = "model-json-single-closure/v1"
JSON_FENCED_RECOVERY_PROCESSOR = "model-json-fenced-object-notes/v1"
JSON_CONTRACT_RECOVERY_PROCESSOR = "model-json-contract-closure/v1"
JSON_REDUNDANT_RECOVERY_PROCESSOR = "model-json-redundant-closures/v1"
JSON_IDENTICAL_RECOVERY_PROCESSOR = "model-json-identical-members/v1"
JSON_EMPTY_RECOVERY_PROCESSOR = "model-json-empty-members/v1"
JSON_EMPTY_KEY_RECOVERY_PROCESSOR = "model-json-empty-key-member/v1"
JSON_FIELD_HEADER_RECOVERY_PROCESSOR = "model-json-schema-field-header/v1"
JSON_LITERAL_RECOVERY_PROCESSOR = "model-json-literal-syntax/v1"
JSON_COMPOSED_RECOVERY_PROCESSOR = "model-json-composed-syntax/v1"
JSON_RECOVERY_CODES = {
    JSON_RECOVERY_PROCESSOR: 'single_closure_interpretation',
    JSON_FENCED_RECOVERY_PROCESSOR: 'fenced_object_notes',
    JSON_CONTRACT_RECOVERY_PROCESSOR: 'single_closure_interpretation',
    JSON_REDUNDANT_RECOVERY_PROCESSOR: 'redundant_closures_interpretation',
    JSON_IDENTICAL_RECOVERY_PROCESSOR: 'identical_members_interpretation',
    JSON_EMPTY_RECOVERY_PROCESSOR: 'empty_members_interpretation',
    JSON_EMPTY_KEY_RECOVERY_PROCESSOR: 'empty_key_member_interpretation',
    JSON_FIELD_HEADER_RECOVERY_PROCESSOR: 'schema_field_header_interpretation',
    JSON_LITERAL_RECOVERY_PROCESSOR: 'literal_syntax_interpretation',
    JSON_COMPOSED_RECOVERY_PROCESSOR: 'composed_syntax_interpretation',
}
JSON_RECOVERY_PROCESSORS = tuple(JSON_RECOVERY_CODES)
SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_operations (
 operation_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
 execution_id TEXT NOT NULL, action_scope_id TEXT NOT NULL, work_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 request_json TEXT NOT NULL, prepared_json TEXT NOT NULL, profile_json TEXT NOT NULL,
 recovery_policy_json TEXT NOT NULL, created_at TEXT NOT NULL,
 kind TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT 'live', model TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS execution_attempts (
 operation_id TEXT NOT NULL REFERENCES execution_operations(operation_id), number INTEGER NOT NULL,
 execution_id TEXT NOT NULL, action_scope_id TEXT NOT NULL, job_id TEXT NOT NULL,
 owner_json TEXT NOT NULL, quote_microusd INTEGER NOT NULL,
 cost_microusd INTEGER NOT NULL DEFAULT 0, held_microusd INTEGER NOT NULL,
 transport_status TEXT NOT NULL, billing_status TEXT NOT NULL,
 retry_at REAL, created_at TEXT NOT NULL, PRIMARY KEY(operation_id,number));
CREATE TABLE IF NOT EXISTS execution_raw_responses (
 raw_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL,
 raw_hash TEXT NOT NULL, raw_json TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(operation_id,attempt_number));
"""


def _prefix_bounds(prefix: str) -> tuple[str, str]:
    assert prefix.endswith(":")
    return prefix, prefix[:-1] + ";"


def _load_cmd_json(item: dict | None) -> dict | None:
    if not item or not item.get("result_json"):
        return None
    return json.loads(item["result_json"])


def get_response_selection(conn, operation_id: str) -> dict | None:
    if has_table(conn, "execution_commands"):
        cmd = row(
            conn,
            "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='operation_response_selection'",
            (f"response-selection:{operation_id}",),
        )
        loaded = _load_cmd_json(cmd)
        if loaded is not None:
            return loaded
    if has_table(conn, "execution_response_selections"):
        return row(conn, "SELECT raw_id, attempt_number, created_at FROM execution_response_selections WHERE operation_id=?", (operation_id,))
    return None


def get_transport_receipt(conn, operation_id: str, attempt_number: int, statuses: tuple[str, ...]) -> dict | None:
    if has_table(conn, "execution_commands") and statuses:
        keys = tuple(f"transport-receipt:{operation_id}:{attempt_number}:{st}" for st in statuses)
        marks = ",".join("?" for _ in keys)
        cmd = row(
            conn,
            f"SELECT result_json, created_at FROM execution_commands WHERE kind='operation_transport_receipt' AND idempotency_key IN ({marks}) ORDER BY rowid DESC LIMIT 1",
            keys,
        )
        loaded = _load_cmd_json(cmd)
        if loaded is not None:
            if "evidence_json" not in loaded and "evidence" in loaded:
                loaded["evidence_json"] = canonical(loaded["evidence"])
            if "created_at" not in loaded:
                loaded["created_at"] = cmd["created_at"]
            return loaded
    if has_table(conn, "execution_transport_receipts") and statuses:
        marks = ",".join("?" for _ in statuses)
        return row(
            conn,
            f"SELECT * FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status IN ({marks}) ORDER BY rowid DESC LIMIT 1",
            (operation_id, attempt_number, *statuses),
        )
    return None


def get_settlement(conn, operation_id: str, attempt_number: int, status: str) -> dict | None:
    if has_table(conn, "execution_commands"):
        cmd = row(
            conn,
            "SELECT result_json, created_at FROM execution_commands WHERE idempotency_key=? AND kind='operation_settlement'",
            (f"settlement:{operation_id}:{attempt_number}:{status}",),
        )
        loaded = _load_cmd_json(cmd)
        if loaded is not None:
            if "metering_json" not in loaded and "metering" in loaded:
                loaded["metering_json"] = canonical(loaded["metering"])
            if "created_at" not in loaded:
                loaded["created_at"] = cmd["created_at"]
            return loaded
    if has_table(conn, "execution_settlements"):
        return row(
            conn,
            "SELECT * FROM execution_settlements WHERE operation_id=? AND attempt_number=? AND status=?",
            (operation_id, attempt_number, status),
        )
    return None


def get_processing(conn, operation_id: str, raw_id: str | None, processor_version: str) -> dict | None:
    if not raw_id:
        return None
    if has_table(conn, "execution_commands"):
        cmd = row(
            conn,
            "SELECT result_json, created_at FROM execution_commands WHERE idempotency_key=? AND kind='operation_processing'",
            (f"processing:{operation_id}:{raw_id}:{processor_version}",),
        )
        loaded = _load_cmd_json(cmd)
        if loaded is not None:
            if "created_at" not in loaded:
                loaded["created_at"] = cmd["created_at"]
            return loaded
    if has_table(conn, "execution_processing"):
        return row(
            conn,
            "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
            (operation_id, raw_id, processor_version),
        )
    return None


def list_processing_for_operation(conn, operation_id: str) -> list[dict]:
    records = []
    seen_ids = set()
    if has_table(conn, "execution_commands"):
        lo, hi = _prefix_bounds(f"processing:{operation_id}:")
        for item in rows(
            conn,
            "SELECT result_json, created_at FROM execution_commands WHERE kind='operation_processing' AND idempotency_key>=? AND idempotency_key<? ORDER BY rowid ASC",
            (lo, hi),
        ):
            loaded = _load_cmd_json(item)
            if loaded is not None:
                if "created_at" not in loaded:
                    loaded["created_at"] = item["created_at"]
                pid = loaded.get("processing_id")
                if pid:
                    seen_ids.add(pid)
                records.append(loaded)
    if has_table(conn, "execution_processing"):
        for item in rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? ORDER BY rowid ASC", (operation_id,)):
            if item.get("processing_id") not in seen_ids:
                records.append(item)
    return records


def get_continuation(conn, operation_id: str, job_id: str) -> dict | None:
    if has_table(conn, "execution_commands"):
        lo, hi = _prefix_bounds(f"continuation:{operation_id}:{job_id}:")
        cmd = row(
            conn,
            "SELECT result_json, created_at FROM execution_commands WHERE kind='operation_continuation' AND idempotency_key>=? AND idempotency_key<? ORDER BY rowid DESC LIMIT 1",
            (lo, hi),
        )
        loaded = _load_cmd_json(cmd)
        if loaded is not None:
            if "created_at" not in loaded:
                loaded["created_at"] = cmd["created_at"]
            return loaded
    if has_table(conn, "execution_continuations"):
        return row(
            conn,
            "SELECT * FROM execution_continuations WHERE operation_id=? AND job_id=? ORDER BY rowid DESC LIMIT 1",
            (operation_id, job_id),
        )
    return None


def ensure_schema(conn):
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    op_cols = {item[1] for item in conn.execute("PRAGMA table_info(execution_operations)")}
    for name, column_def in (
        ("kind", "TEXT NOT NULL DEFAULT ''"),
        ("provider", "TEXT NOT NULL DEFAULT 'live'"),
        ("model", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in op_cols:
            conn.execute(f"ALTER TABLE execution_operations ADD COLUMN {name} {column_def}")
    # Transactional, lossless migration of the old one-response-per-operation table.
    unique_operation = any(index[2] and [column[2] for column in conn.execute(
        'PRAGMA index_info("' + index[1].replace('"', '""') + '")')] == ['operation_id']
        for index in conn.execute('PRAGMA index_list(execution_raw_responses)').fetchall())
    if unique_operation:
        def fingerprint(table):
            checksum=hashlib.sha256();count=0
            for value in conn.execute('SELECT * FROM '+table+' ORDER BY raw_id'):
                checksum.update(canonical(list(value)).encode('utf-8'));checksum.update(b'\n');count+=1
            return count,checksum.hexdigest()
        original = fingerprint('execution_raw_responses')
        conn.execute('CREATE TABLE execution_raw_responses_v2 (raw_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, '
                     'attempt_number INTEGER NOT NULL, raw_hash TEXT NOT NULL, raw_json TEXT NOT NULL, created_at TEXT NOT NULL, '
                     'UNIQUE(operation_id,attempt_number))')
        conn.execute('INSERT INTO execution_raw_responses_v2 SELECT * FROM execution_raw_responses')
        copied = fingerprint('execution_raw_responses_v2')
        if original != copied:
            raise FrameworkError('response_migration_invalid', 'Raw response migration must preserve every byte and identity')
        conn.execute('DROP TABLE execution_raw_responses')
        conn.execute('ALTER TABLE execution_raw_responses_v2 RENAME TO execution_raw_responses')
    for table in ("execution_operations", "execution_raw_responses"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()} "
                         f"BEFORE {operation} ON {table} BEGIN "
                         "SELECT RAISE(ABORT,'immutable execution fact'); END")


def confirmed_not_sent(error) -> dict | None:
    """Only the stock transport's exact pre-HTTP connection proof authorizes retry."""
    if not isinstance(error, FrameworkError) or error.code != "not_sent":
        return None
    try:
        from ..providers.live import _json
        value = _json(str(error))
    except (TypeError, ValueError):
        return None
    if (isinstance(value, dict) and set(value) == {"rule_version", "phase", "exception_class"}
            and value["rule_version"] == "edara.connect-before-http/v1" and value["phase"] == "connect"
            and isinstance(value["exception_class"], str)
            and value["exception_class"] in {"ConnectError", "ConnectTimeout"}):
        return value
    return None


def _strip_leading_think_blocks(content: str) -> str:
    """Strip one or more leading, explicitly closed <think>...</think> reasoning envelopes.

    Unclosed <think> blocks (e.g., truncated responses) are left untouched so downstream
    parsing still rejects them cleanly without salvaging partial output.
    """
    value = content.strip()
    while value[:7].casefold() == "<think>":
        end = value.casefold().find("</think>", 7)
        if end == -1:
            return value
        value = value[end + len("</think>") :].strip()
    return value


def parse_json_object(content: str) -> dict:
    """A complete object or one complete JSON fence; never salvage an arbitrary substring."""
    from ..providers.live import _json
    value = _strip_leading_think_blocks(content)
    if value.startswith("```"):
        lines = value.splitlines()
        if len(lines) < 3 or lines[0].strip().casefold() not in {"```", "```json"} or lines[-1].strip() != "```":
            raise ValueError("Incomplete or ambiguous JSON fence")
        value = "\n".join(lines[1:-1])
    parsed = _json(value)
    if not isinstance(parsed, dict):
        raise ValueError("Model response must be one complete JSON object")
    return parsed


def _legacy_complete(call, request) -> bool:
    """Distinguish a captured legacy response from an uncertain send without rewriting it."""
    try:
        from ..providers.live import parse_response
        prepared = PreparedModelCall.model_validate(request["prepared"])
        response = RawModelResponse.model_validate_json(call["response_json"])
        if not call["request_sha256"] or call["request_sha256"] != prepared.request_fingerprint:
            return False
        parsed = parse_response(response, prepared=prepared, tools=[], operation_id=call["call_id"])
        return str(parsed.response_metadata.get("model", "")).casefold() == prepared.body["model"].casefold()
    except (FrameworkError, ValueError, TypeError, KeyError):
        return False


def _configured_profiles(value) -> list[dict]:
    profiles = []
    if isinstance(value, dict):
        if {"profile_id", "model", "base_url", "pricing"} <= set(value):
            profiles.append(ModelProfile.model_validate(value).model_dump(mode="json"))
        else:
            for item in value.values():
                profiles.extend(_configured_profiles(item))
    elif isinstance(value, list):
        for item in value:
            profiles.extend(_configured_profiles(item))
    return profiles


def _profile_authorized(conn, config, profile, request):
    """Dispatch and receipt replay share one child-profile authority check."""
    profiles = _configured_profiles(config)
    if not profiles and config.get('runtime_config_schema') != 'execution-config/v1':
        return True
    if profile.model_dump(mode='json') in profiles:
        return True
    if request.get('output_contract', {}).get('role') == 'output_correction':
        try:
            origin_id = json.loads(request['user']).get('origin_operation_id')
        except (ValueError, TypeError):
            origin_id = None
        if isinstance(origin_id, str) and origin_id:
            origin = OperationService(conn).get(origin_id)
            if origin:
                return _profile_authorized(conn, config, ModelProfile.model_validate(origin['profile']), origin['request'])
    return False


class OperationService:
    def __init__(self, conn, clock=time.time):
        self.conn = conn
        self.clock = clock
        self.runtime = RuntimeService(conn, clock=clock)

    def initialize(self):
        self.runtime.initialize()
        with transaction(self.conn):
            ensure_schema(self.conn)

    def get(self, operation_id):
        if not has_table(self.conn, "execution_operations"):
            return None
        operation = row(self.conn, "SELECT * FROM execution_operations WHERE operation_id=?", (operation_id,))
        if operation is None:
            return None
        value = {**operation, "request": json.loads(operation["request_json"]),
                 "prepared": json.loads(operation["prepared_json"]), "profile": json.loads(operation["profile_json"]),
                 "recovery_policy": json.loads(operation["recovery_policy_json"])}
        value["attempts"] = rows(self.conn, "SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY number", (operation_id,))
        value['responses'] = rows(self.conn, 'SELECT * FROM execution_raw_responses WHERE operation_id=? ORDER BY attempt_number', (operation_id,))
        selected = get_response_selection(self.conn, operation_id)
        successful = next((r for r in value['responses'] if
            (r['raw_id'] == selected['raw_id'] if selected else
             value['profile'].get('effect_type') or 200 <= json.loads(r['raw_json']).get('status_code', 0) < 300)), None)
        if selected and successful is None:
            raise FrameworkError('raw_identity_conflict', 'Selected response is missing')
        value['selected_raw_id'] = successful['raw_id'] if successful else None
        value['raw'] = successful or (value['responses'][-1] if value['responses'] else None)
        raw_id = value['raw']['raw_id'] if value['raw'] else None
        processor = "effect/v1" if value["profile"].get("effect_type") else PROCESSOR_VERSION
        if value['request'].get('response_mode') == 'text/v1' and not value['profile'].get('effect_type'):
            from .output_wire import TEXT_PROCESSING_VERSION
            processor = TEXT_PROCESSING_VERSION
        value["processing"] = get_processing(self.conn, operation_id, raw_id, processor)
        if processor == PROCESSOR_VERSION:
            value["original_processing"] = value["processing"]
            recovered = None
            if raw_id:
                if has_table(self.conn, "execution_commands"):
                    rec_keys = tuple(f"processing:{operation_id}:{raw_id}:{pv}" for pv in JSON_RECOVERY_PROCESSORS)
                    rec_cmd = row(
                        self.conn,
                        "SELECT result_json, created_at FROM execution_commands WHERE kind='operation_processing' "
                        "AND idempotency_key IN (" + ",".join("?" for _ in rec_keys) + ") ORDER BY rowid DESC LIMIT 1",
                        rec_keys,
                    )
                    recovered = _load_cmd_json(rec_cmd)
                    if recovered is not None and "created_at" not in recovered:
                        recovered["created_at"] = rec_cmd["created_at"]
                if recovered is None and has_table(self.conn, "execution_processing"):
                    recovered = row(
                        self.conn,
                        "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version IN ("
                        + ",".join("?" for _ in JSON_RECOVERY_PROCESSORS) + ") ORDER BY rowid DESC LIMIT 1",
                        (operation_id, raw_id, *JSON_RECOVERY_PROCESSORS),
                    )
            if recovered:
                value["processing"] = recovered
        latest = (next(a for a in value['attempts'] if a['number'] == successful['attempt_number']) if successful
                  else value["attempts"][-1] if value["attempts"] else {})
        value.update(transport_status=latest.get("transport_status", "prepared"),
                     billing_status=latest.get("billing_status", "not_reserved"),
                     processing_status=(value["processing"] or {}).get("status", "pending"))
        if value.get("verified_receipt_sha256") is None and has_table(self.conn, "execution_commands"):
            cmd = row(self.conn, "SELECT request_hash,result_json FROM execution_commands WHERE idempotency_key=? AND kind='operation_verified_receipt'",
                      (f"verified-receipt:{operation_id}",))
            if cmd and cmd["request_hash"] == value["request_hash"]:
                receipt_data = json.loads(cmd["result_json"])
                if receipt_data.get("operation_id") == operation_id:
                    value["verified_receipt_sha256"] = receipt_data.get("verified_receipt_sha256")
        return value

    def _operation(self, operation_id):
        operation = self.get(operation_id)
        if operation is None:
            raise FrameworkError("operation_missing", "No bound R2 operation exists")
        return operation

    def _binding(self, operation, job_id, *, publish=False):
        job_id = job_id or operation["job_id"]
        if not has_table(self.conn, "jobs") or not row(self.conn, "SELECT 1 FROM jobs WHERE job_id=?", (job_id,)):
            raise FrameworkError("operation_job_missing", "Operation consumer job is missing")
        if not publish:
            continuation = None if job_id == operation["job_id"] else get_continuation(self.conn, operation["operation_id"], job_id)
            if job_id != operation["job_id"] and continuation is None:
                raise FrameworkError("operation_owner_mismatch", "Consumer has no continuation receipt")
            return continuation
        context = require_job(self.conn, job_id, publish=True)
        self.runtime.assert_dispatch(context["execution_id"], context["owner_token"],
                                     expected_control_revision=context["control_revision"])
        if job_id != operation["job_id"]:
            identity = "cont-" + digest([operation["operation_id"], job_id, context["execution_id"]])[:32]
            cmd_key = f"continuation:{operation['operation_id']}:{job_id}:{context['execution_id']}"
            stamp = now()
            record = {
                "continuation_id": identity,
                "operation_id": operation["operation_id"],
                "origin_job_id": operation["job_id"],
                "origin_execution_id": operation["execution_id"],
                "job_id": job_id,
                "execution_id": context["execution_id"],
                "action_scope_id": context["action_scope_id"],
                "owner_json": canonical(context["owner_token"]),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (cmd_key, operation["request_hash"], "operation_continuation", context["execution_id"], canonical(record), stamp),
            )
        elif context["execution_id"] != operation["execution_id"]:
            raise FrameworkError("operation_owner_mismatch", "Origin job cannot be rebound to a different execution")
        return context

    def prepare(self, operation_id, *, job_id, kind, profile, prepared, request):
        profile = ModelProfile.model_validate(profile)
        prepared = PreparedModelCall.model_validate(prepared)
        from ..providers.live import verify_prepared_call
        from .output_wire import wire_messages, verify_output_wire
        if (not isinstance(request, dict) or not isinstance(request.get("system"), str) or
                not isinstance(request.get("user"), str) or request.get("prepared") != prepared.model_dump(mode="json")):
            raise FrameworkError("operation_input_invalid", "The complete logical messages and prepared wire must be recorded together")
        verify_output_wire(profile, prepared, request)
        verify_prepared_call(profile, prepared, messages=wire_messages(request), tools=[])
        with transaction(self.conn):
            cont_ops = set()
            if has_table(self.conn, "execution_commands"):
                cont_ops.update(
                    json.loads(r["result_json"])["operation_id"]
                    for r in rows(
                        self.conn,
                        "SELECT result_json FROM execution_commands WHERE kind='operation_continuation' "
                        "AND json_extract(result_json,'$.job_id')=?",
                        (job_id,),
                    )
                    if r.get("result_json")
                )
            if has_table(self.conn, "execution_continuations"):
                cont_ops.update(
                    r["operation_id"]
                    for r in rows(self.conn, "SELECT operation_id FROM execution_continuations WHERE job_id=?", (job_id,))
                )
            op_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_operations)")}
            has_op_kind = "kind" in op_cols
            has_calls = has_table(self.conn, "calls")
            if cont_ops:
                marks = ",".join("?" for _ in cont_ops)
                candidates = rows(
                    self.conn,
                    f"SELECT operation_id{', kind' if has_op_kind else ''} FROM execution_operations "
                    f"WHERE job_id=? OR operation_id IN ({marks})",
                    (job_id, *sorted(cont_ops)),
                )
            else:
                candidates = rows(
                    self.conn,
                    f"SELECT operation_id{', kind' if has_op_kind else ''} FROM execution_operations WHERE job_id=?",
                    (job_id,),
                )
            bound = []
            for cand in candidates:
                cand_kind = cand.get("kind") or ""
                if not cand_kind and has_calls:
                    c = row(self.conn, "SELECT kind FROM calls WHERE call_id=?", (cand["operation_id"],))
                    cand_kind = c["kind"] if c else ""
                if cand_kind == kind:
                    bound.append(cand)
            if any(item["operation_id"] != operation_id for item in bound):
                raise FrameworkError("operation_identity_conflict", "This job/kind already owns a different logical operation")
            existing = self.get(operation_id)
            if existing:
                context = current_context(self.conn)
                active_cfg = (self.runtime.get_execution(context["execution_id"]) or {}).get("config", {}) if context else {}
                self._reject_retained_original(active_cfg, work_key=existing["work_key"],
                                               request_fingerprint=prepared.request_fingerprint, operation_id=operation_id)
                if (existing["request"] != request
                        or ModelProfile.model_validate(existing["profile"]).model_dump(mode="json") != profile.model_dump(mode="json")
                        or existing["prepared"] != prepared.model_dump(mode="json")):
                    raise FrameworkError("operation_identity_conflict", "Operation input/profile differs from its frozen request")
                self._binding(existing, job_id, publish=True)
                return existing
            if has_calls and row(self.conn, "SELECT 1 FROM calls WHERE call_id=?", (operation_id,)):
                raise FrameworkError("legacy_operation_unbound", "Historical calls cannot acquire a new execution identity")
            context = require_job(self.conn, job_id, publish=True)
            self.runtime.assert_dispatch(context["execution_id"], context["owner_token"],
                                         expected_control_revision=context["control_revision"])
            job = row(self.conn, "SELECT payload FROM jobs WHERE job_id=?", (job_id,))
            payload = json.loads(job["payload"])
            if kind == "output_correction":
                from .correction import validate_correction_request
                validate_correction_request(self.conn, job_id, request)
            slot = "author"
            if kind in {"research_reviewer", "research_arbiter"}:
                identity = (payload.get("reviewer") or {}).get("reviewer_id") or payload.get("reviewer_id")
                if not isinstance(identity, str) or not identity:
                    raise FrameworkError("review_slot_missing", "A review operation must identify its persisted reviewer slot")
                slot = "reviewer:" + identity
            work_key = digest([slot, kind, request["system"], request["user"]])
            active_cfg = (self.runtime.get_execution(context["execution_id"]) or {}).get("config", {})
            self._reject_retained_original(active_cfg, work_key=work_key,
                                           request_fingerprint=prepared.request_fingerprint, operation_id=operation_id)
            unresolved = rows(self.conn, "SELECT o.operation_id,o.job_id FROM execution_operations o "
                             "WHERE o.work_key=? AND NOT EXISTS (SELECT 1 FROM execution_raw_responses r WHERE r.operation_id=o.operation_id) "
                             "AND (NOT EXISTS (SELECT 1 FROM execution_attempts a WHERE a.operation_id=o.operation_id) "
                             "OR EXISTS (SELECT 1 FROM execution_attempts a WHERE a.operation_id=o.operation_id "
                             "AND a.transport_status IN ('dispatching','outcome_unknown','not_sent')))", (work_key,))
            unresolved = next((op for op in unresolved if not (
                self.runtime.supersession(op['job_id']) and not row(self.conn,
                    'SELECT 1 FROM execution_attempts WHERE operation_id=?', (op['operation_id'],)))), None)
            if unresolved:
                raise FrameworkError("operation_continuation_required", "Continue the original unresolved operation " + unresolved["operation_id"])
            exclude_origin = ((request.get('capacity_recovery') or {}).get('rejection', {}).get('operation_id')
                              or (request.get('wire_downgrade') or {}).get('origin_operation_id') or '')
            blocked = None
            for cand_op in rows(self.conn, "SELECT operation_id FROM execution_operations WHERE work_key=? AND operation_id<>?", (work_key, exclude_origin)):
                proc_rows = list_processing_for_operation(self.conn, cand_op["operation_id"])
                has_valid_struct = any(
                    q.get("status") == "valid" and str(q.get("processor_version") or "").startswith("structured-output-processing/v1:")
                    for q in proc_rows
                )
                for p in proc_rows:
                    if p.get("status") != "invalid":
                        continue
                    pv = str(p.get("processor_version") or "")
                    if pv.startswith("output-semantic/") or ((pv == "model-json/v1" or pv.startswith("structured-output-processing/v1:")) and not has_valid_struct):
                        blocked = {"operation_id": cand_op["operation_id"], "error": p.get("error")}
                        break
                if blocked:
                    break
            if blocked:
                from .output_contract import OutputIssue
                error = OutputIssue("Continue the original blocked output " + blocked["operation_id"],
                                    original_error=blocked["error"], classification="original_output_pending")
                error.operation_id = blocked["operation_id"]
                raise error
            if has_calls:
                legacy = rows(self.conn, "SELECT c.* FROM calls c WHERE c.kind=? AND c.provider='live' "
                              "AND c.phase IN ('unknown','dispatching','received_raw') "
                              "AND NOT EXISTS (SELECT 1 FROM execution_operations o WHERE o.operation_id=c.call_id)", (kind,))
                for old in legacy:
                    try:
                        old_request = json.loads(old["request_json"])
                    except (ValueError, TypeError):
                        continue
                    if (isinstance(old_request, dict) and old_request.get("system") == request["system"] and
                            old_request.get("user") == request["user"] and not _legacy_complete(old, old_request)):
                        raise FrameworkError("legacy_unknown_dependency", "An identical historical request has an unresolved outcome: " + old["call_id"])
            execution = self.runtime.get_execution(context["execution_id"])
            config = execution.get("config", {})
            if not _profile_authorized(self.conn, config, profile, request):
                raise FrameworkError("operation_profile_not_authorized", "Actual model profile is absent from this execution's frozen configuration")
            from ..providers.resilience import execution_policy, validate_policy
            recovery = execution_policy(self.conn, execution['execution_id'], config)
            policy = validate_policy(recovery.get('model_transport', recovery.get('confirmed_not_sent', {})))
            stamp = now()
            if has_calls:
                self.conn.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,phase,attempt,"
                                  "cost_microusd,held_microusd,request_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (operation_id, job_id, kind, "live", profile.model, prepared.request_fingerprint,
                                   "prepared", 0, 0, 0, canonical(request), stamp, stamp))
            self.conn.execute(
                "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,"
                "request_hash,request_json,prepared_json,profile_json,recovery_policy_json,created_at,kind,provider,model) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (operation_id, job_id, context["execution_id"], context["action_scope_id"], work_key, digest(request),
                 canonical(request), canonical(prepared.model_dump(mode="json")),
                 canonical(profile.model_dump(mode="json")), canonical(policy), stamp, kind, "live", profile.model))
        return self._operation(operation_id)

    def claim(self, operation_id, *, job_id=None):
        if self.conn.in_transaction:
            raise FrameworkError("operation_transaction_open", "A send claim requires its own durable transaction; commit or roll back caller work first")
        with transaction(self.conn):
            operation = self._operation(operation_id)
            context = self._binding(operation, job_id, publish=True)
            self.runtime.assert_job_dispatchable(operation['job_id'])
            self.runtime.assert_job_dispatchable(context['job_id'])
            from ..providers.resilience import state
            recovery = state(self.conn, operation, clock=self.clock())
            previous = operation["attempts"][-1] if operation["attempts"] else None
            if operation['selected_raw_id'] or (operation['raw'] and recovery['status'] == 'not_retryable'
                    and operation['raw']['attempt_number'] == previous['number']):
                return {"status": "received", "operation_id": operation_id,
                        "attempt_number": operation["raw"]["attempt_number"]}
            number = previous["number"] + 1 if previous else 1
            if previous:
                if recovery['status'] == 'retry_exhausted':
                    raise FrameworkError('model_retry_exhausted' if operation['recovery_policy'].get('protocol') else 'not_sent_exhausted', canonical(recovery))
                if recovery['status'] == 'not_retryable':
                    raise FrameworkError('not_sent_exhausted' if previous['transport_status'] == 'not_sent' else 'outcome_unknown', canonical(recovery))
                if previous['retry_at'] is None or self.clock() < previous['retry_at']:
                    raise FrameworkError('retry_waiting', canonical(recovery))
            quote = int(operation["prepared"]["quote"]["cost_bound_microusd"])
            self.runtime.check_job_dependencies(context["job_id"])
            op_kind = operation.get("kind") or ""
            if not op_kind and has_table(self.conn, "calls"):
                c = row(self.conn, "SELECT kind FROM calls WHERE call_id=?", (operation_id,))
                op_kind = c["kind"] if c else ""
            if op_kind == "output_correction":
                from .correction import check_original_action_budget
                check_original_action_budget(self.conn, operation, quote)
            # Scientific verification can take time even without DB changes.
            # Never reserve or send on an owner lease checked before that work.
            self.runtime.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
            from .dispatch_deadline import check as check_deadline
            check_deadline(self.runtime.get_execution(context['execution_id'])['config'], self.clock())
            self.runtime.check_budget(context["execution_id"], context["action_scope_id"], quote)
            from .control_cost import check as check_control_cost
            check_control_cost(self.conn, self.runtime.get_execution(context['execution_id'])['config'],
                               operation_id, number, quote)
            self.conn.execute("INSERT INTO execution_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (operation_id, number, context["execution_id"], context["action_scope_id"],
                               job_id or operation["job_id"], canonical(context["owner_token"]), quote, 0, quote,
                               "dispatching", "reserved", None, now()))
            self._project(operation_id)
            return {"status": "granted", "operation_id": operation_id, "attempt_number": number}

    def _project(self, operation_id):
        if not has_table(self.conn, "calls"):
            return
        attempts = rows(self.conn, "SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY number", (operation_id,))
        operation = self.get(operation_id)
        raw = operation['raw']
        latest = (next(a for a in attempts if a['number'] == raw['attempt_number'])
                  if operation['selected_raw_id'] else attempts[-1])
        if raw:
            response = json.loads(raw['raw_json'])
            self.conn.execute('UPDATE calls SET response_sha256=?,response_json=? WHERE call_id=?',
                (hashlib.sha256(base64.b64decode(response['body_base64'])).hexdigest() if 'body_base64' in response else raw['raw_hash'],
                 raw['raw_json'], operation_id))
        phase = {"dispatching": "dispatching", "not_sent": "not_sent", "outcome_unknown": "unknown",
                 "response_captured": "received" if latest["billing_status"] == "settled" else "received_raw"}[latest["transport_status"]]
        self.conn.execute("UPDATE calls SET phase=?,attempt=?,cost_microusd=?,held_microusd=?,updated_at=? WHERE call_id=?",
                          (phase, attempts[-1]["number"], sum(item["cost_microusd"] for item in attempts),
                           sum(item["held_microusd"] for item in attempts), now(), operation_id))

    def record_failure(self, operation_id, attempt_number, error):
        complete = getattr(error, "complete_raw_response", None)
        if complete is not None:
            return self.capture_raw(operation_id, attempt_number, complete)
        proof = confirmed_not_sent(error)
        status = "not_sent" if proof else "outcome_unknown"
        evidence = {"code": getattr(error, "code", type(error).__name__), "message": str(error),
                    "proof": proof, "transfer": getattr(error, "transfer_evidence", None)}
        with transaction(self.conn):
            operation = self._operation(operation_id)
            captured = next((r for r in operation['responses'] if r['attempt_number'] == attempt_number), None)
            if captured:
                return captured
            attempt = row(self.conn, "SELECT * FROM execution_attempts WHERE operation_id=? AND number=?", (operation_id, attempt_number))
            if attempt is None:
                raise FrameworkError("attempt_missing", "Failure has no durable send claim")
            prior = get_transport_receipt(self.conn, operation_id, attempt_number, ("not_sent", "outcome_unknown"))
            if prior:
                prior_ev = prior.get("evidence") if "evidence" in prior else json.loads(prior["evidence_json"])
                if prior["status"] != status or prior_ev != evidence:
                    raise FrameworkError("attempt_identity_conflict", "A saved transport failure cannot be rewritten")
                return prior
            retry_at = None
            from ..providers.resilience import operation_policy, PROTOCOL
            policy = operation_policy(self.conn, operation)
            if proof and policy.get('protocol') != PROTOCOL and policy.get("enabled") and attempt_number < policy["max_attempts"]:
                retry_at = self.clock() + policy["backoff_seconds"][attempt_number - 1]
            stamp = now()
            receipt_id = "tr-" + digest([operation_id, attempt_number, status])[:32]
            cmd_key = f"transport-receipt:{operation_id}:{attempt_number}:{status}"
            receipt_payload = {
                "receipt_id": receipt_id,
                "operation_id": operation_id,
                "attempt_number": attempt_number,
                "status": status,
                "evidence": evidence,
                "evidence_json": canonical(evidence),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (cmd_key, operation["request_hash"], "operation_transport_receipt",
                 operation["execution_id"], canonical(receipt_payload), stamp),
            )
            self.conn.execute("UPDATE execution_attempts SET transport_status=?,billing_status=?,held_microusd=?,retry_at=? "
                              "WHERE operation_id=? AND number=?",
                              (status, "not_due" if proof else "billing_unknown", 0 if proof else attempt["held_microusd"],
                               retry_at, operation_id, attempt_number))
            if has_table(self.conn, "calls"):
                self.conn.execute("UPDATE calls SET error=? WHERE call_id=?", (str(error), operation_id))
            self._project(operation_id)

    def capture_raw(self, operation_id, attempt_number, raw_response):
        response = RawModelResponse.model_validate(raw_response)
        value = response.model_dump(mode="json")
        with transaction(self.conn):
            operation = self._operation(operation_id)
            if response.request_fingerprint != operation["prepared"]["request_fingerprint"]:
                raise FrameworkError("identity_conflict", "Raw response belongs to a different frozen request")
            attempt = row(self.conn, "SELECT * FROM execution_attempts WHERE operation_id=? AND number=?", (operation_id, attempt_number))
            if attempt is None or attempt["transport_status"] == "not_sent":
                raise FrameworkError("attempt_missing", "Raw response requires a possibly-sent attempt")
            captured = next((r for r in operation['responses'] if r['attempt_number'] == attempt_number), None)
            if captured:
                if json.loads(captured['raw_json']) != value:
                    raise FrameworkError("raw_identity_conflict", "A captured attempt response cannot be replaced")
                return captured
            stamp = now()
            raw_id = "raw-" + digest([operation_id, attempt_number, value])[:32]
            self.conn.execute("INSERT INTO execution_raw_responses VALUES(?,?,?,?,?,?)",
                              (raw_id, operation_id, attempt_number, digest(value), canonical(value), stamp))
            self.conn.execute("UPDATE execution_attempts SET transport_status='response_captured',billing_status='billing_unknown' "
                              "WHERE operation_id=? AND number=?", (operation_id, attempt_number))
            if 200 <= response.status_code < 300:
                sel_payload = {
                    "operation_id": operation_id,
                    "raw_id": raw_id,
                    "attempt_number": attempt_number,
                    "created_at": stamp,
                }
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"response-selection:{operation_id}", operation["request_hash"], "operation_response_selection",
                     operation["execution_id"], canonical(sel_payload), stamp),
                )
            self._project(operation_id)
        captured = row(self.conn, 'SELECT * FROM execution_raw_responses WHERE raw_id=?', (raw_id,))
        latest = self._operation(operation_id)
        if not 200 <= response.status_code < 300 or latest['selected_raw_id'] != raw_id:
            self._settle(latest, captured)
        return captured

    def retry_state(self, operation_id, *, schedule=False):
        from ..providers import resilience
        operation = self._operation(operation_id)
        return (resilience.schedule(self.conn, operation, clock=self.clock()) if schedule else
                resilience.state(self.conn, operation, clock=self.clock()))

    def _settle(self, operation, raw_record):
        from ..providers.live import meter_response
        profile = ModelProfile.model_validate(operation["profile"])
        raw_response = RawModelResponse.model_validate_json(raw_record["raw_json"])
        metering = meter_response(raw_response, profile)
        payload = metering.model_dump(mode="json")
        status = "settled" if metering.status == "metered" else "billing_unknown"
        identity = "settle-" + digest([operation["operation_id"], raw_record["raw_id"], payload])[:32]
        with transaction(self.conn):
            prior = get_settlement(self.conn, operation["operation_id"], raw_record["attempt_number"], status)
            if prior:
                if json.loads(prior["metering_json"]) != payload:
                    raise FrameworkError("settlement_conflict", "Frozen pricing settlement cannot be rewritten")
                return prior
            stamp = now()
            settlement_record = {
                "settlement_id": identity,
                "operation_id": operation["operation_id"],
                "attempt_number": raw_record["attempt_number"],
                "raw_id": raw_record["raw_id"],
                "status": status,
                "metering_json": canonical(payload),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"settlement:{operation['operation_id']}:{raw_record['attempt_number']}:{status}",
                 operation["request_hash"], "operation_settlement",
                 operation["execution_id"], canonical(settlement_record), stamp),
            )
            if metering.status == "metered":
                self.conn.execute("UPDATE execution_attempts SET cost_microusd=?,held_microusd=0,billing_status='settled' "
                                  "WHERE operation_id=? AND number=?",
                                  (metering.cost_microusd, operation["operation_id"], raw_record["attempt_number"]))
                attempt = row(self.conn, "SELECT * FROM execution_attempts WHERE operation_id=? AND number=?",
                              (operation["operation_id"], raw_record["attempt_number"]))
                if metering.cost_microusd > attempt["quote_microusd"]:
                    for scope in ("topic", "run:" + attempt["execution_id"], attempt["action_scope_id"]):
                        self.conn.execute("UPDATE execution_scopes SET blocked=1 WHERE scope_id=?", (scope,))
            self._project(operation["operation_id"])
        return settlement_record

    def process_saved(self, operation_id, *, job_id=None):
        operation = self._operation(operation_id)
        with transaction(self.conn):
            needs_continuation = bool(job_id and job_id != operation["job_id"] and get_continuation(self.conn, operation_id, job_id) is None)
            self._binding(operation, job_id, publish=needs_continuation)
        if operation["profile"].get("effect_type"):
            from ..experiments.effects import EffectService
            return EffectService(self.conn).receipt(operation_id, job_id=job_id)
        raw_record = operation["raw"]
        if raw_record is None:
            raise FrameworkError("outcome_unknown", "No complete raw response is saved; processing never resends")
        self._settle(operation, raw_record)
        existing = operation["processing"]
        text_mode = operation['request'].get('response_mode') == 'text/v1'
        from .output_wire import TEXT_PROCESSING_VERSION
        processor_version = TEXT_PROCESSING_VERSION if text_mode else PROCESSOR_VERSION
        if existing is None:
            result, code, error = None, None, None
            try:
                from ..providers.live import parse_response
                raw_response = RawModelResponse.model_validate_json(raw_record["raw_json"])
                prepared = PreparedModelCall.model_validate(operation["prepared"])
                response = parse_response(raw_response, prepared=prepared, tools=[], operation_id=operation_id)
                allowed_models = [operation['profile']['model']]
                if text_mode:
                    allowed_models += list(operation['profile'].get('text_response_model_aliases') or ())
                if str(response.response_metadata.get("model", "")).casefold() not in {m.casefold() for m in allowed_models}:
                    raise FrameworkError("response_model_mismatch", "Response model differs from the frozen reviewer identity")
                if not isinstance(response.content, str) or not response.content.strip():
                    raise FrameworkError("invalid_model_output", "No completed assistant content" if text_mode else "No completed assistant JSON content")
                if text_mode:
                    if response.response_metadata.get('finish_reason') != 'stop':
                        raise FrameworkError('invalid_model_output', 'Text consumer requires a completed final response')
                    result = response.content
                else:
                    try:
                        result = parse_json_object(response.content)
                    except (ValueError, TypeError) as exc:
                        raise FrameworkError("model_json_shape", "Completed model content is not one unambiguous JSON object") from exc
            except Exception as exc:
                code, error = getattr(exc, "code", "invalid_model_output"), str(exc)
            identity = "process-" + digest([operation_id, raw_record["raw_id"], processor_version])[:32]
            stamp = now()
            proc_record = {
                "processing_id": identity,
                "operation_id": operation_id,
                "raw_id": raw_record["raw_id"],
                "processor_version": processor_version,
                "status": "valid" if result is not None else "invalid",
                "result_json": canonical(result) if result is not None else None,
                "error_code": code,
                "error": error,
                "created_at": stamp,
            }
            with transaction(self.conn):
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"processing:{operation_id}:{raw_record['raw_id']}:{processor_version}",
                     operation["request_hash"], "operation_processing",
                     operation["execution_id"], canonical(proc_record), stamp),
                )
        processed = self._operation(operation_id)["processing"]
        if processed["status"] != "valid":
            raise FrameworkError(processed["error_code"] or "invalid_model_output", processed["error"] or "Saved response is invalid")
        return self.verify_receipt(operation_id, job_id or operation["job_id"])

    def bound_result(self, operation_id, *, job_id=None):
        operation = self.get(operation_id)
        if operation is None or not operation["processing"] or operation["processing"]["status"] != "valid":
            return None
        return self.verify_receipt(operation_id, job_id or operation["job_id"])

    def reconcile_evidence(self, operation_id, evidence, *, job_id=None):
        """Only replay already durable raw evidence; no external billing verifier is installed."""
        operation = self._operation(operation_id)
        if (not isinstance(evidence, dict) or set(evidence) != {"kind", "raw_id"} or
                evidence["kind"] != "saved_raw" or not operation["raw"] or
                evidence["raw_id"] != operation["raw"]["raw_id"]):
            raise FrameworkError("unsupported_evidence", "Only this operation's persisted raw receipt is verifiable; external cost assertions are unsupported")
        return self.process_saved(operation_id, job_id=job_id)

    def verify_receipt(self, operation_id, job_id, request=None):
        operation = self._operation(operation_id)
        if operation["profile"].get("effect_type"):
            from ..experiments.effects import EffectService
            return EffectService(self.conn).receipt(operation_id, job_id=job_id, request=request)
        continuation = self._binding(operation, job_id, publish=False)
        receipt = self.saved_result(operation_id, request=request)
        return {**receipt, "job_id": job_id, "continuation_id": continuation["continuation_id"] if continuation else None}

    @memoized_read
    def captured_response(self, operation_id, request=None):
        """Read and verify original complete provider text, before JSON interpretation."""
        return self._captured_response(operation_id, request=request, allow_aborted_empty=False)

    @memoized_read
    def captured_empty_response(self, operation_id, request=None):
        """Read and verify a settled response whose final content is empty, including aborted empty finish_reason."""
        return self._captured_response(operation_id, request=request, allow_aborted_empty=True)

    def _captured_response(self, operation_id, request=None, *, allow_aborted_empty=False):
        operation = self._operation(operation_id)
        if operation["profile"].get("effect_type"):
            raise FrameworkError("operation_receipt_invalid", "A non-model effect is not a saved model result")
        call = row(self.conn, "SELECT * FROM calls WHERE call_id=?", (operation_id,)) if has_table(self.conn, "calls") else None
        origin = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (operation["job_id"],)) if has_table(self.conn, "jobs") else None
        execution = row(self.conn, "SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?", (operation["execution_id"],))
        if (operation.get("provider", "live") != "live"
                or not origin or origin["execution_id"] != operation["execution_id"] or not execution):
            raise FrameworkError("operation_receipt_invalid", "Call origin or provider receipt is missing")
        if call is not None:
            if call["job_id"] != operation["job_id"] or call["provider"] != "live":
                raise FrameworkError("operation_receipt_invalid", "Call origin or provider receipt is missing")
            if digest(json.loads(call["request_json"])) != operation["request_hash"]:
                raise FrameworkError("operation_receipt_invalid", "Call request differs from immutable operation")
        if digest(operation["request"]) != operation["request_hash"]:
            raise FrameworkError("operation_receipt_invalid", "Call request differs from immutable operation")
        if request is not None and any(operation["request"].get(key) != value for key, value in request.items()):
            raise FrameworkError("operation_receipt_invalid", "Actual request differs from expected review input")
        raw_record = operation["raw"]
        if raw_record is None:
            raise FrameworkError("operation_not_received", "No complete raw response is saved")
        if digest(json.loads(raw_record["raw_json"])) != raw_record["raw_hash"]:
            raise FrameworkError("operation_receipt_invalid", "Captured raw identity does not match")
        attempt = next((item for item in operation["attempts"] if item["number"] == raw_record["attempt_number"]), None)
        if attempt is None or attempt["transport_status"] != "response_captured":
            raise FrameworkError("operation_not_received", "Transport has no complete response")
        try:
            from ..providers.live import parse_response, verify_prepared_call
            from .output_wire import wire_messages, verify_output_wire
            profile = ModelProfile.model_validate(operation["profile"])
            prepared = PreparedModelCall.model_validate(operation["prepared"])
            raw_response = RawModelResponse.model_validate_json(raw_record["raw_json"])
            config = json.loads(execution["config_json"])
            if digest(config) != execution["config_sha256"]:
                raise ValueError("Frozen execution configuration hash differs")
            if not _profile_authorized(self.conn, config, profile, operation['request']):
                raise ValueError("Operation profile is absent from the original frozen configuration")
            if ((operation.get("model") and operation["model"] != profile.model)
                    or operation["request"].get("prepared") != operation["prepared"]
                    or raw_response.request_fingerprint != prepared.request_fingerprint):
                raise ValueError("Model, wire or captured response projection differs")
            if call is not None and (
                call["model"] != profile.model
                or call["request_sha256"] != prepared.request_fingerprint
                or call["response_sha256"] != hashlib.sha256(base64.b64decode(raw_response.body_base64, validate=True)).hexdigest()
                or json.loads(call["response_json"]) != json.loads(raw_record["raw_json"])
            ):
                raise ValueError("Model, wire or captured response projection differs")
            verify_output_wire(profile, prepared, operation["request"])
            verify_prepared_call(profile, prepared, messages=wire_messages(operation["request"]), tools=[])
            try:
                parsed = parse_response(raw_response, prepared=prepared, tools=[], operation_id=operation_id)
                parsed_content = parsed.content
                parsed_model = parsed.response_metadata.get("model", "")
                parsed_finish = parsed.response_metadata.get("finish_reason")
            except FrameworkError as parse_error:
                if (not allow_aborted_empty or parse_error.code != "invalid_model_output"
                        or not 200 <= raw_response.status_code < 300):
                    raise
                raw_body = json.loads(base64.b64decode(raw_response.body_base64, validate=True).decode("utf-8"))
                choices = raw_body.get("choices")
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                    raise
                choice = choices[0]
                finish = choice.get("finish_reason")
                message = choice.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if (finish not in {"", None} or not isinstance(message, dict)
                        or message.get("role") != "assistant"
                        or not isinstance(content, str) or content.strip()
                        or message.get("tool_calls")):
                    raise
                parsed_content = content
                parsed_model = raw_body.get("model", "")
                parsed_finish = finish
            allowed_models = [profile.model]
            if operation['request'].get('response_mode') == 'text/v1':
                allowed_models += list(profile.text_response_model_aliases or ())
            if str(parsed_model).casefold() not in {m.casefold() for m in allowed_models}:
                raise ValueError("Captured provider model differs from the frozen identity")
            if not isinstance(parsed_content, str):
                raise ValueError("Captured content is not a completed string" if operation['request'].get('response_mode') == 'text/v1' else "Captured content is not a completed JSON string")
        except (ValueError, TypeError, KeyError, FrameworkError) as error:
            raise FrameworkError("operation_receipt_invalid", "Saved result proof failed: " + str(error)) from error
        return {"operation_id": operation_id, "call_id": operation_id, "raw_id": raw_record["raw_id"],
                "raw_hash": raw_record["raw_hash"], "content": parsed_content,
                "finish_reason": parsed_finish, "transport_status": "response_captured",
                "billing_status": attempt["billing_status"],
                "job_id": operation["job_id"], "origin_job_id": operation["job_id"],
                "origin_execution_id": operation["execution_id"], "request_hash": operation["request_hash"],
                "profile_hash": digest(operation["profile"]), "config_hash": execution["config_sha256"],
                "model": profile.model, "model_family": profile.model_family,
                "continuation_id": None,
                **({'response_model': parsed_model} if operation['request'].get('response_mode') == 'text/v1' else {})}

    def preview_json_recovery(self, operation_id, request=None):
        """Multi-pass heuristic JSON syntax recovery is retired."""
        raise FrameworkError("json_recovery_ineligible", "Multi-pass JSON syntax recovery is retired; use bounded repair")

    def recover_json(self, operation_id, *, job_id):
        """Multi-pass heuristic JSON syntax recovery is retired."""
        raise FrameworkError("json_recovery_ineligible", "Multi-pass JSON syntax recovery is retired; use bounded repair")

    @memoized_read
    def saved_result(self, operation_id, request=None):
        """Read a verified original or explicitly persisted syntax result, never perform recovery."""
        operation = self._operation(operation_id)
        processing = operation["processing"]
        if not operation["raw"] or not processing or processing["status"] != "valid" or processing["raw_id"] != operation["raw"]["raw_id"]:
            raise FrameworkError("operation_not_processed", "No valid complete response has been locally processed")
        captured = self.captured_response(operation_id, request=request)
        if processing["processor_version"] in JSON_RECOVERY_PROCESSORS:
            payload = json.loads(processing["result_json"])
            return {**{key: value for key, value in captured.items() if key not in {"content", "finish_reason"}},
                    "processing_id": processing["processing_id"], "processing_status": "valid",
                    "json_processor_version": processing["processor_version"],
                    "result": payload["result"], "json_recovery": payload}
        try:
            if operation['request'].get('response_mode') == 'text/v1':
                from .output_wire import TEXT_PROCESSING_VERSION
                if processing['processor_version'] != TEXT_PROCESSING_VERSION or captured['finish_reason'] != 'stop':
                    raise ValueError('Plain text processor/finish reason differs')
                result = captured['content']
            else:
                result = parse_json_object(captured["content"])
            if result != json.loads(processing["result_json"]):
                raise ValueError("Saved parsed result differs from original raw content")
        except (ValueError, TypeError) as error:
            raise FrameworkError("operation_receipt_invalid", "Saved result proof failed: " + str(error)) from error
        return {**{key: value for key, value in captured.items() if key not in {"content", "finish_reason"}},
                "processing_id": processing["processing_id"], "processing_status": "valid", "result": result}

    def reconcile(self, operation_id):
        """A new fenced owner may classify an abandoned send, but never resend it."""
        with transaction(self.conn):
            context = current_context(self.conn)
            owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
            token = context.get("owner_token") if context else None
            if (not token or not owner or owner["owner_id"] != token["owner_id"] or
                    owner["epoch"] != token["epoch"] or (owner["expires_at"] or 0) <= self.clock()):
                raise FrameworkError("runtime_lease_lost", "Reconciliation requires the current topic owner")
            operation = self._operation(operation_id)
            if operation["raw"]:
                return operation
            for attempt in operation["attempts"]:
                if attempt["transport_status"] == "dispatching" and json.loads(attempt["owner_json"]) != token:
                    self.record_failure(operation_id, attempt["number"], FrameworkError(
                        "outcome_unknown", "Previous owner lost before a complete response was captured"))
            return self._operation(operation_id)

    def commit_receipt(self, operation_id, *, job_id=None, selection=None, offer=None, observation=None, repair_error=None):
        """Verify selection/output receipt once at write time and persist an immutable digest."""
        operation = self._operation(operation_id)
        target_job_id = job_id or operation["job_id"]
        from .correction import consumed_output_receipt
        saved = consumed_output_receipt(self.conn, operation_id, job_id=target_job_id)
        if selection is not None and saved["result"] != selection:
            raise FrameworkError("operation_receipt_invalid", "Selection does not match consumed output receipt")
        selected_value = selection if selection is not None else saved["result"]
        if (offer is None) != (observation is None):
            raise FrameworkError("operation_receipt_invalid", "Both offer and observation are required when verifying a packet")
        offer_sha256 = None
        if offer is not None and observation is not None:
            offer_payload = offer.model_dump(mode="json") if hasattr(offer, "model_dump") else offer
            if not isinstance(offer_payload, dict) or not isinstance(observation, dict):
                raise FrameworkError("operation_receipt_invalid", "Offer and observation receipts must be structured objects")
            offer_sha256 = digest(offer_payload)
        selection_sha256 = digest(selected_value)
        verified_receipt_sha256 = digest([operation_id, operation["request_hash"], selection_sha256])
        receipt_record = {
            "operation_id": operation_id,
            "job_id": target_job_id,
            "request_hash": operation["request_hash"],
            "selection_sha256": selection_sha256,
            "verified_receipt_sha256": verified_receipt_sha256,
            **({"offer_sha256": offer_sha256} if offer_sha256 is not None else {}),
            **({"processing_id": saved.get("processing_id")} if saved.get("processing_id") else {}),
        }
        key = f"verified-receipt:{operation_id}"
        with transaction(self.conn):
            if not has_table(self.conn, "execution_commands"):
                self.runtime.initialize()
            existing = row(self.conn, "SELECT request_hash,kind,result_json FROM execution_commands WHERE idempotency_key=?", (key,))
            if existing:
                prior = json.loads(existing["result_json"])
                if (existing["kind"] != "operation_verified_receipt"
                        or existing["request_hash"] != operation["request_hash"]
                        or prior.get("verified_receipt_sha256") != verified_receipt_sha256
                        or (offer_sha256 is not None and prior.get("offer_sha256") != offer_sha256)):
                    raise FrameworkError("operation_receipt_invalid", "Persisted verified receipt conflicts with new selection")
                return prior
            self.conn.execute(
                "INSERT INTO execution_commands VALUES(?,?,?,?,?,?)",
                (key, operation["request_hash"], "operation_verified_receipt",
                 operation["execution_id"], canonical(receipt_record), now()),
            )
        return receipt_record

    def _reject_retained_original(self, config, *, work_key, request_fingerprint, operation_id=None):
        liability = (config or {}).get("retained_billing_liabilities")
        if not isinstance(liability, dict):
            return
        for item in liability.get("operations") or ():
            if not isinstance(item, dict):
                continue
            ident = item.get("operation_id")
            orig = self.get(ident) if ident else None
            if (
                ident == operation_id
                or item.get("request_fingerprint") == request_fingerprint
                or (orig is not None and (
                    orig.get("work_key") == work_key
                    or orig.get("prepared", {}).get("request_fingerprint") == request_fingerprint
                ))
            ):
                raise FrameworkError(
                    "retained_rejection_replay_forbidden",
                    "The carried rejection is audit-only; never resend or repurpose its original request",
                )

    @staticmethod
    def unresolved_operations(conn, *, covered=(), include_not_sent=False, job_ids=None) -> list[dict]:
        """State-based check for unresolved model operations and legacy calls."""
        covered_set = set(covered)
        result = []
        scoped = None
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
            if has_table(conn, "execution_commands"):
                scoped.update(
                    json.loads(x["result_json"])["operation_id"]
                    for x in rows(
                        conn,
                        f"SELECT result_json FROM execution_commands WHERE kind='operation_continuation' "
                        f"AND json_extract(result_json,'$.job_id') IN ({marks})",
                        job_ids_tuple,
                    )
                    if x.get("result_json")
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
            from ..providers.resilience import retained_transport
            ops = OperationService(conn)
            for item in rows(
                conn,
                "SELECT DISTINCT operation_id FROM execution_attempts WHERE billing_status='billing_unknown' "
                "OR transport_status IN ('dispatching','outcome_unknown')",
            ):
                op_id = item["operation_id"]
                if scoped is not None and op_id not in scoped:
                    continue
                op = ops.get(op_id)
                if op and (
                    retained_transport(conn, op)
                    or OperationService._retained_panel_or_schema_rejection(conn, op)
                ):
                    covered_set.add(op_id)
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

    @staticmethod
    def _retained_panel_or_schema_rejection(conn, operation) -> bool:
        if not operation or operation["profile"].get("effect_type"):
            return False
        attempts = operation.get("attempts") or []
        if not attempts or any(a["transport_status"] in {"dispatching", "outcome_unknown"} for a in attempts):
            return False
        raw = operation.get("raw") or {}
        try:
            response = json.loads(raw.get("raw_json") or "{}") if raw else {}
        except ValueError:
            return False
        status_code = response.get("status_code")
        processing = operation.get("original_processing") or operation.get("processing") or {}
        if (
            response.get("status_code") == 400
            and processing.get("raw_id") == raw.get("raw_id")
            and processing.get("status") == "invalid"
            and processing.get("error_code") == "provider_http_error"
            and processing.get("result_json") is None
            and has_table(conn, "execution_commands")
            and row(
                conn,
                "SELECT 1 FROM execution_commands WHERE idempotency_key LIKE ? LIMIT 1",
                (f"output-correction:{operation['operation_id']}:%",),
            )
        ):
            return True
        role = (operation["request"].get("output_contract") or {}).get("role")
        if role not in {"research_reviewer", "output_correction"}:
            return False
        if any(
            a["billing_status"] == "billing_unknown"
            and (a["transport_status"] != "response_captured" or a["held_microusd"] != a["quote_microusd"])
            for a in attempts
        ):
            return False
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
