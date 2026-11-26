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
 operation_id TEXT PRIMARY KEY REFERENCES calls(call_id), job_id TEXT NOT NULL,
 execution_id TEXT NOT NULL, action_scope_id TEXT NOT NULL, work_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 request_json TEXT NOT NULL, prepared_json TEXT NOT NULL, profile_json TEXT NOT NULL,
 recovery_policy_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_attempts (
 operation_id TEXT NOT NULL REFERENCES execution_operations(operation_id), number INTEGER NOT NULL,
 execution_id TEXT NOT NULL, action_scope_id TEXT NOT NULL, job_id TEXT NOT NULL,
 owner_json TEXT NOT NULL, quote_microusd INTEGER NOT NULL,
 cost_microusd INTEGER NOT NULL DEFAULT 0, held_microusd INTEGER NOT NULL,
 transport_status TEXT NOT NULL, billing_status TEXT NOT NULL,
 retry_at REAL, created_at TEXT NOT NULL, PRIMARY KEY(operation_id,number));
CREATE TABLE IF NOT EXISTS execution_transport_receipts (
 receipt_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL,
 status TEXT NOT NULL, evidence_json TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(operation_id,attempt_number,status));
CREATE TABLE IF NOT EXISTS execution_raw_responses (
 raw_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL,
 raw_hash TEXT NOT NULL, raw_json TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(operation_id,attempt_number));
CREATE TABLE IF NOT EXISTS execution_response_selections (
 operation_id TEXT PRIMARY KEY, raw_id TEXT NOT NULL UNIQUE, attempt_number INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_settlements (
 settlement_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL,
 raw_id TEXT NOT NULL, status TEXT NOT NULL, metering_json TEXT NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(operation_id,attempt_number,status));
CREATE TABLE IF NOT EXISTS execution_processing (
 processing_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, raw_id TEXT NOT NULL,
 processor_version TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT,
 error_code TEXT, error TEXT, created_at TEXT NOT NULL,
 UNIQUE(operation_id,raw_id,processor_version));
CREATE TABLE IF NOT EXISTS execution_continuations (
 continuation_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL,
 origin_job_id TEXT NOT NULL, origin_execution_id TEXT NOT NULL,
 job_id TEXT NOT NULL, execution_id TEXT NOT NULL, action_scope_id TEXT NOT NULL,
 owner_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(operation_id,job_id,execution_id));
"""


def ensure_schema(conn):
    selection_backfill = not has_table(conn, 'execution_response_selections')
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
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
    if selection_backfill or unique_operation:
        conn.execute("INSERT OR IGNORE INTO execution_response_selections SELECT r.operation_id,r.raw_id,r.attempt_number,r.created_at "
                     "FROM execution_raw_responses r JOIN execution_operations o ON o.operation_id=r.operation_id "
                     "WHERE json_extract(r.raw_json,'$.status_code') BETWEEN 200 AND 299 "
                     "OR json_extract(o.profile_json,'$.effect_type') IS NOT NULL ORDER BY r.rowid")
    for table in ("execution_operations", "execution_transport_receipts", "execution_raw_responses",
                  "execution_settlements", "execution_processing", "execution_continuations", "execution_response_selections"):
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


def parse_json_object(content: str) -> dict:
    """A complete object or one complete JSON fence; never salvage an arbitrary substring."""
    from ..providers.live import _json
    value = content.strip()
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
    from .capacity_recovery import validate_observed_bound
    validate_observed_bound(conn, profile.model_dump(mode='json'), request)
    profiles = _configured_profiles(config)
    if request.get('capacity_recovery'):
        from .capacity_recovery import validate_request
        material = request['capacity_recovery']
        slot = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                   (f"output-correction:{material['origin_operation_id']}:{material['correction_number']}",))
        if not slot:
            return False
        original = validate_request(conn, json.loads(slot['result_json'])['job_id'], request, profile)
        return original in profiles or not profiles and config.get('runtime_config_schema') != 'execution-config/v1'
    if request.get('wire_downgrade'):
        from .wire_downgrade import validate_request as validate_wire_downgrade
        material = request['wire_downgrade']
        slot = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                   (f"output-correction:{material['origin_operation_id']}:1",))
        if not slot:
            return False
        original = validate_wire_downgrade(conn, json.loads(slot['result_json'])['job_id'], request, profile)
        return original in profiles or not profiles and config.get('runtime_config_schema') != 'execution-config/v1'
    if not profiles and config.get('runtime_config_schema') != 'execution-config/v1':
        return True
    if profile.model_dump(mode='json') in profiles:
        return True
    if request.get('output_contract', {}).get('role') == 'output_correction':
        from .review_reference_recovery import profile_authority
        original = profile_authority(conn, request, profile)
        if original is not None:
            return _profile_authorized(conn, config, ModelProfile.model_validate(original),
                OperationService(conn).get(json.loads(request['user'])['origin_operation_id'])['request'])
        from .shape_recovery import validate_profile, validate_request, PROTOCOLS
        if json.loads(request['user']).get('protocol') in PROTOCOLS:
            material = json.loads(request['user'])
            slot = row(conn, 'SELECT result_json FROM execution_commands WHERE idempotency_key=?',
                       (f"output-correction:{material['origin_operation_id']}:{material['correction_number']}",))
            if slot:
                validate_request(conn, json.loads(slot['result_json'])['job_id'], request)
                validate_profile(conn, request, profile)
                origin = OperationService(conn).get(material['origin_operation_id'])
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
        selected = (row(self.conn, 'SELECT raw_id FROM execution_response_selections WHERE operation_id=?', (operation_id,))
                    if has_table(self.conn, 'execution_response_selections') else None)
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
        value["processing"] = row(self.conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                                  (operation_id, raw_id, processor))
        if processor == PROCESSOR_VERSION:
            value["original_processing"] = value["processing"]
            recovered = row(self.conn, "SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version IN (" +
                            ','.join('?' for _ in JSON_RECOVERY_PROCESSORS) + ") ORDER BY rowid DESC LIMIT 1",
                            (operation_id, raw_id, *JSON_RECOVERY_PROCESSORS))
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
        if not row(self.conn, "SELECT 1 FROM jobs WHERE job_id=?", (job_id,)):
            raise FrameworkError("operation_job_missing", "Operation consumer job is missing")
        if not publish:
            continuation = None if job_id == operation["job_id"] else row(self.conn,
                "SELECT * FROM execution_continuations WHERE operation_id=? AND job_id=? ORDER BY rowid DESC LIMIT 1",
                (operation["operation_id"], job_id))
            if job_id != operation["job_id"] and continuation is None:
                raise FrameworkError("operation_owner_mismatch", "Consumer has no continuation receipt")
            return continuation
        context = require_job(self.conn, job_id, publish=True)
        self.runtime.assert_dispatch(context["execution_id"], context["owner_token"],
                                     expected_control_revision=context["control_revision"])
        if job_id != operation["job_id"]:
            identity = "cont-" + digest([operation["operation_id"], job_id, context["execution_id"]])[:32]
            self.conn.execute("INSERT OR IGNORE INTO execution_continuations VALUES(?,?,?,?,?,?,?,?,?)",
                              (identity, operation["operation_id"], operation["job_id"], operation["execution_id"],
                               job_id, context["execution_id"], context["action_scope_id"], canonical(context["owner_token"]), now()))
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
            bound = rows(self.conn, "SELECT o.operation_id FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
                         "WHERE c.kind=? AND (o.job_id=? OR EXISTS (SELECT 1 FROM execution_continuations x "
                         "WHERE x.operation_id=o.operation_id AND x.job_id=?))", (kind, job_id, job_id))
            if any(item["operation_id"] != operation_id for item in bound):
                raise FrameworkError("operation_identity_conflict", "This job/kind already owns a different logical operation")
            existing = self.get(operation_id)
            if existing:
                from .retained_liabilities import active_config, reject_original_request
                reject_original_request(self.conn, active_config(self.conn), work_key=existing['work_key'],
                                        request_fingerprint=prepared.request_fingerprint, operation_id=operation_id)
                if (existing["request"] != request or existing["profile"] != profile.model_dump(mode="json") or
                        existing["prepared"] != prepared.model_dump(mode="json")):
                    raise FrameworkError("operation_identity_conflict", "Operation input/profile differs from its frozen request")
                self._binding(existing, job_id, publish=True)
                return existing
            if row(self.conn, "SELECT 1 FROM calls WHERE call_id=?", (operation_id,)):
                raise FrameworkError("legacy_operation_unbound", "Historical calls cannot acquire a new execution identity")
            context = require_job(self.conn, job_id, publish=True)
            self.runtime.assert_dispatch(context["execution_id"], context["owner_token"],
                                         expected_control_revision=context["control_revision"])
            job = row(self.conn, "SELECT payload FROM jobs WHERE job_id=?", (job_id,))
            payload = json.loads(job["payload"])
            if kind == "output_correction":
                from .correction import validate_correction_request
                validate_correction_request(self.conn, job_id, request)
                if not request.get('capacity_recovery') and not request.get('wire_downgrade'):
                    from .shape_recovery import validate_profile
                    validate_profile(self.conn, request, profile)
            slot = "author"
            if kind in {"research_reviewer", "research_arbiter"}:
                identity = (payload.get("reviewer") or {}).get("reviewer_id") or payload.get("reviewer_id")
                if not isinstance(identity, str) or not identity:
                    raise FrameworkError("review_slot_missing", "A review operation must identify its persisted reviewer slot")
                slot = "reviewer:" + identity
            work_key = digest([slot, kind, request["system"], request["user"]])
            from .retained_liabilities import active_config, reject_original_request
            reject_original_request(self.conn, active_config(self.conn), work_key=work_key,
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
            blocked = row(self.conn, "SELECT o.operation_id,p.error FROM execution_operations o "
                "JOIN execution_processing p ON p.operation_id=o.operation_id "
                "WHERE o.work_key=? AND o.operation_id<>? AND p.status='invalid' "
                "AND (p.processor_version LIKE 'output-semantic/%' OR ((p.processor_version='model-json/v1' "
                "OR p.processor_version LIKE 'structured-output-processing/v1:%') "
                "AND NOT EXISTS (SELECT 1 FROM execution_processing q WHERE q.operation_id=o.operation_id "
                "AND q.status='valid' AND q.processor_version LIKE 'structured-output-processing/v1:%'))) LIMIT 1",
                (work_key, exclude_origin))
            if blocked:
                from .output_contract import OutputIssue
                error = OutputIssue("Continue the original blocked output " + blocked["operation_id"],
                                    original_error=blocked["error"], classification="original_output_pending")
                error.operation_id = blocked["operation_id"]
                raise error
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
            from .model_recovery import execution_policy, validate_policy
            recovery = execution_policy(self.conn, execution['execution_id'], config)
            policy = validate_policy(recovery.get('model_transport', recovery.get('confirmed_not_sent', {})))
            stamp = now()
            self.conn.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,phase,attempt,"
                              "cost_microusd,held_microusd,request_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (operation_id, job_id, kind, "live", profile.model, prepared.request_fingerprint,
                               "prepared", 0, 0, 0, canonical(request), stamp, stamp))
            self.conn.execute(
                "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,"
                "request_hash,request_json,prepared_json,profile_json,recovery_policy_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (operation_id, job_id, context["execution_id"], context["action_scope_id"], work_key, digest(request),
                 canonical(request), canonical(prepared.model_dump(mode="json")),
                 canonical(profile.model_dump(mode="json")), canonical(policy), stamp))
        return self._operation(operation_id)

    def claim(self, operation_id, *, job_id=None):
        if self.conn.in_transaction:
            raise FrameworkError("operation_transaction_open", "A send claim requires its own durable transaction; commit or roll back caller work first")
        with transaction(self.conn):
            operation = self._operation(operation_id)
            context = self._binding(operation, job_id, publish=True)
            self.runtime.assert_job_dispatchable(operation['job_id'])
            self.runtime.assert_job_dispatchable(context['job_id'])
            from .model_recovery import state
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
            if row(self.conn, "SELECT kind FROM calls WHERE call_id=?", (operation_id,))["kind"] == "output_correction":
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
            prior = row(self.conn, "SELECT * FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status IN ('not_sent','outcome_unknown')",
                        (operation_id, attempt_number))
            if prior:
                if prior["status"] != status or json.loads(prior["evidence_json"]) != evidence:
                    raise FrameworkError("attempt_identity_conflict", "A saved transport failure cannot be rewritten")
                return prior
            retry_at = None
            from .model_recovery import operation_policy, PROTOCOL
            policy = operation_policy(self.conn, operation)
            if proof and policy.get('protocol') != PROTOCOL and policy.get("enabled") and attempt_number < policy["max_attempts"]:
                retry_at = self.clock() + policy["backoff_seconds"][attempt_number - 1]
            self.conn.execute("INSERT INTO execution_transport_receipts VALUES(?,?,?,?,?,?)",
                              ("tr-" + digest([operation_id, attempt_number, status])[:32], operation_id,
                               attempt_number, status, canonical(evidence), now()))
            self.conn.execute("UPDATE execution_attempts SET transport_status=?,billing_status=?,held_microusd=?,retry_at=? "
                              "WHERE operation_id=? AND number=?",
                              (status, "not_due" if proof else "billing_unknown", 0 if proof else attempt["held_microusd"],
                               retry_at, operation_id, attempt_number))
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
            raw_id = "raw-" + digest([operation_id, attempt_number, value])[:32]
            self.conn.execute("INSERT INTO execution_raw_responses VALUES(?,?,?,?,?,?)",
                              (raw_id, operation_id, attempt_number, digest(value), canonical(value), now()))
            self.conn.execute("UPDATE execution_attempts SET transport_status='response_captured',billing_status='billing_unknown' "
                              "WHERE operation_id=? AND number=?", (operation_id, attempt_number))
            if 200 <= response.status_code < 300:
                self.conn.execute('INSERT OR IGNORE INTO execution_response_selections VALUES(?,?,?,?)',
                                  (operation_id, raw_id, attempt_number, now()))
            self._project(operation_id)
        captured = row(self.conn, 'SELECT * FROM execution_raw_responses WHERE raw_id=?', (raw_id,))
        latest = self._operation(operation_id)
        if not 200 <= response.status_code < 300 or latest['selected_raw_id'] != raw_id:
            self._settle(latest, captured)
        return captured

    def retry_state(self, operation_id, *, schedule=False):
        from . import model_recovery
        operation = self._operation(operation_id)
        return (model_recovery.schedule(self.conn, operation, clock=self.clock()) if schedule else
                model_recovery.state(self.conn, operation, clock=self.clock()))

    def _settle(self, operation, raw_record):
        from ..providers.live import meter_response
        profile = ModelProfile.model_validate(operation["profile"])
        raw_response = RawModelResponse.model_validate_json(raw_record["raw_json"])
        metering = meter_response(raw_response, profile)
        payload = metering.model_dump(mode="json")
        status = "settled" if metering.status == "metered" else "billing_unknown"
        identity = "settle-" + digest([operation["operation_id"], raw_record["raw_id"], payload])[:32]
        with transaction(self.conn):
            prior = row(self.conn, "SELECT * FROM execution_settlements WHERE operation_id=? AND attempt_number=? AND status=?",
                        (operation["operation_id"], raw_record["attempt_number"], status))
            if prior:
                if json.loads(prior["metering_json"]) != payload:
                    raise FrameworkError("settlement_conflict", "Frozen pricing settlement cannot be rewritten")
                return prior
            self.conn.execute("INSERT INTO execution_settlements VALUES(?,?,?,?,?,?,?)",
                              (identity, operation["operation_id"], raw_record["attempt_number"], raw_record["raw_id"],
                               status, canonical(payload), now()))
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
        return row(self.conn, "SELECT * FROM execution_settlements WHERE settlement_id=?", (identity,))

    def process_saved(self, operation_id, *, job_id=None):
        operation = self._operation(operation_id)
        with transaction(self.conn):
            needs_continuation = bool(job_id and job_id != operation["job_id"] and not row(
                self.conn, "SELECT 1 FROM execution_continuations WHERE operation_id=? AND job_id=?", (operation_id, job_id)))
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
            with transaction(self.conn):
                self.conn.execute("INSERT OR IGNORE INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)",
                                  (identity, operation_id, raw_record["raw_id"], processor_version,
                                   "valid" if result is not None else "invalid", canonical(result) if result is not None else None,
                                   code, error, now()))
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
        from .capacity_recovery import receipt as capacity_receipt
        from .wire_downgrade import receipt as wire_downgrade_receipt
        receipt = capacity_receipt(self.conn, operation_id, job_id=job_id)
        if receipt is None:
            receipt = wire_downgrade_receipt(self.conn, operation_id, job_id=job_id)
        if receipt is not None and request is not None and any(operation['request'].get(k) != v for k, v in request.items()):
            raise FrameworkError('operation_receipt_invalid', 'Actual request differs from expected consumer input')
        if receipt is None:
            try:
                receipt = self.saved_result(operation_id, request=request)
            except FrameworkError as error:
                if error.code != 'operation_not_processed' or not operation['request'].get('output_contract'):
                    raise
                from .shape_recovery import empty_review_proof, prose_adaptation_proof, receipt as shape_receipt
                if not empty_review_proof(self.conn, operation_id) and not prose_adaptation_proof(self.conn, operation_id):
                    raise
                receipt = shape_receipt(self.conn, operation_id, job_id=job_id)
                if receipt is None:
                    raise
                if request is not None and any(operation['request'].get(k) != v for k, v in request.items()):
                    raise FrameworkError('operation_receipt_invalid', 'Actual request differs from expected consumer input')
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
        call = row(self.conn, "SELECT * FROM calls WHERE call_id=?", (operation_id,))
        origin = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (operation["job_id"],))
        execution = row(self.conn, "SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?", (operation["execution_id"],))
        if (call is None or call["job_id"] != operation["job_id"] or call["provider"] != "live"
                or not origin or origin["execution_id"] != operation["execution_id"] or not execution):
            raise FrameworkError("operation_receipt_invalid", "Call origin or provider receipt is missing")
        if digest(operation["request"]) != operation["request_hash"] or digest(json.loads(call["request_json"])) != operation["request_hash"]:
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
            if (call["model"] != profile.model or call["request_sha256"] != prepared.request_fingerprint
                    or operation["request"].get("prepared") != operation["prepared"]
                    or raw_response.request_fingerprint != prepared.request_fingerprint
                    or call["response_sha256"] != hashlib.sha256(base64.b64decode(raw_response.body_base64, validate=True)).hexdigest()
                    or json.loads(call["response_json"]) != json.loads(raw_record["raw_json"])):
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
        """Read-only proof using syntax first, then original field shape if needed."""
        from .json_syntax import (recover_container_syntax, recover_contract_closure, recover_redundant_closures,
                                  recover_identical_members, recover_empty_members, recover_empty_key_array_member,
                                  recover_fenced_object, recover_field_header,
                                  recover_literal_syntax, recover_composed_syntax)
        operation = self._operation(operation_id)
        original = operation.get("original_processing")
        if not original or original["status"] != "invalid" or original["error_code"] != "model_json_shape":
            raise FrameworkError("json_recovery_ineligible", "Only an original JSON-shape failure can receive a syntax interpretation")
        captured = self.captured_response(operation_id, request=request)
        if captured["finish_reason"] != "stop" or original["raw_id"] != captured["raw_id"]:
            raise FrameworkError("json_recovery_ineligible", "Recovery needs the exact complete, nontruncated original response")
        saved_processor = (operation.get('processing') or {}).get('processor_version')
        processor_version = JSON_RECOVERY_PROCESSOR
        frozen = operation['request'].get('output_contract')

        def frozen_schema():
            if not frozen:
                return None
            from .output_contract import OutputContract
            return OutputContract.model_validate(frozen).output_schema

        identical = None
        empty_key = None
        fenced = None
        if saved_processor not in JSON_RECOVERY_PROCESSORS or saved_processor == JSON_FENCED_RECOVERY_PROCESSOR:
            try:
                fenced = recover_fenced_object(captured['content'])
            except FrameworkError:
                if saved_processor == JSON_FENCED_RECOVERY_PROCESSOR:
                    raise
        if fenced is None and (saved_processor not in JSON_RECOVERY_PROCESSORS or saved_processor == JSON_IDENTICAL_RECOVERY_PROCESSOR):
            try:
                identical = recover_identical_members(captured['content'])
            except FrameworkError as error:
                if saved_processor not in JSON_RECOVERY_PROCESSORS and error.code == 'json_recovery_ambiguous' and frozen:
                    from .output_contract import OutputContract
                    identical = recover_empty_members(captured['content'], OutputContract.model_validate(frozen).output_schema)
                    processor_version = JSON_EMPTY_RECOVERY_PROCESSOR
                elif saved_processor == JSON_IDENTICAL_RECOVERY_PROCESSOR or error.code != 'json_recovery_ineligible':
                    raise
        if fenced is None and identical is None and saved_processor not in JSON_RECOVERY_PROCESSORS:
            try:
                empty_key = recover_empty_key_array_member(captured['content'])
            except FrameworkError as error:
                if error.code != 'json_recovery_ineligible':
                    raise
        if fenced is not None:
            repaired = fenced
            processor_version = JSON_FENCED_RECOVERY_PROCESSOR
        elif identical is not None:
            repaired = identical
            if processor_version != JSON_EMPTY_RECOVERY_PROCESSOR:
                processor_version = JSON_IDENTICAL_RECOVERY_PROCESSOR
        elif empty_key is not None:
            repaired = empty_key
            processor_version = JSON_EMPTY_KEY_RECOVERY_PROCESSOR
        elif saved_processor == JSON_EMPTY_RECOVERY_PROCESSOR:
            from .output_contract import OutputContract
            repaired = recover_empty_members(captured['content'], OutputContract.model_validate(frozen).output_schema)
            processor_version = JSON_EMPTY_RECOVERY_PROCESSOR
        elif saved_processor == JSON_EMPTY_KEY_RECOVERY_PROCESSOR:
            repaired = recover_empty_key_array_member(captured['content'])
            processor_version = JSON_EMPTY_KEY_RECOVERY_PROCESSOR
        elif saved_processor == JSON_REDUNDANT_RECOVERY_PROCESSOR:
            repaired = recover_redundant_closures(captured['content'])
            processor_version = JSON_REDUNDANT_RECOVERY_PROCESSOR
        elif saved_processor == JSON_CONTRACT_RECOVERY_PROCESSOR:
            from .output_contract import OutputContract
            contract = OutputContract.model_validate(frozen)
            repaired = recover_contract_closure(captured['content'],contract.model_dump(mode='json',by_alias=True)['schema'])
            processor_version = JSON_CONTRACT_RECOVERY_PROCESSOR
        elif saved_processor == JSON_FIELD_HEADER_RECOVERY_PROCESSOR:
            repaired = recover_field_header(captured['content'], frozen_schema())
            processor_version = JSON_FIELD_HEADER_RECOVERY_PROCESSOR
        elif saved_processor == JSON_LITERAL_RECOVERY_PROCESSOR:
            repaired = recover_literal_syntax(captured['content'])
            processor_version = JSON_LITERAL_RECOVERY_PROCESSOR
        elif saved_processor == JSON_COMPOSED_RECOVERY_PROCESSOR:
            repaired = recover_composed_syntax(captured['content'], frozen_schema())
            processor_version = JSON_COMPOSED_RECOVERY_PROCESSOR
        else:
            resolved = False
            pending_error = None
            try:
                repaired = recover_container_syntax(captured['content'])
                resolved = True
            except FrameworkError as error:
                if saved_processor == JSON_RECOVERY_PROCESSOR:
                    raise  # A persisted v1 proof never acquires a newer algorithm.
                contract_failure = None
                if error.code in {'json_recovery_ambiguous', 'json_recovery_ineligible'} and frozen:
                    from .output_contract import OutputContract
                    contract = OutputContract.model_validate(frozen)
                    try:
                        repaired = recover_contract_closure(captured['content'], contract.model_dump(mode='json', by_alias=True)['schema'])
                        processor_version = JSON_CONTRACT_RECOVERY_PROCESSOR
                        resolved = True
                    except FrameworkError as strict:
                        if strict.code == 'json_recovery_resource_limit':
                            raise
                        contract_failure = strict
                if not resolved and error.code == 'json_recovery_ambiguous':
                    pending_error = contract_failure or error
                if not resolved and pending_error is None:
                    # A bounded missing-closure proof under the frozen field
                    # structure is preferred; syntax-only deletions remain the
                    # historical fallback for contracts that cannot be shaped.
                    try:
                        repaired = recover_redundant_closures(captured['content'])
                        processor_version = JSON_REDUNDANT_RECOVERY_PROCESSOR
                        resolved = True
                    except FrameworkError as redundant:
                        if redundant.code != 'json_recovery_ineligible':
                            if redundant.code == 'json_recovery_resource_limit':
                                raise
                            pending_error = redundant
                        if pending_error is None:
                            try:
                                repaired = recover_empty_key_array_member(captured['content'])
                                processor_version = JSON_EMPTY_KEY_RECOVERY_PROCESSOR
                                resolved = True
                            except FrameworkError as empty:
                                if empty.code != 'json_recovery_ineligible':
                                    if empty.code == 'json_recovery_resource_limit':
                                        raise
                                    pending_error = empty
                                if pending_error is None and frozen:
                                    try:
                                        repaired = recover_field_header(captured['content'], frozen_schema())
                                        processor_version = JSON_FIELD_HEADER_RECOVERY_PROCESSOR
                                        resolved = True
                                    except FrameworkError as header_err:
                                        if header_err.code != 'json_recovery_ineligible':
                                            if header_err.code == 'json_recovery_resource_limit':
                                                raise
                                            pending_error = header_err
                if not resolved and pending_error is None:
                    try:
                        repaired = recover_literal_syntax(captured['content'])
                        processor_version = JSON_LITERAL_RECOVERY_PROCESSOR
                        resolved = True
                    except FrameworkError as lit_err:
                        if lit_err.code == 'json_recovery_resource_limit':
                            raise
                        if lit_err.code != 'json_recovery_ineligible':
                            pending_error = lit_err
                if not resolved:
                    try:
                        repaired = recover_composed_syntax(captured['content'], frozen_schema())
                        processor_version = JSON_COMPOSED_RECOVERY_PROCESSOR
                        resolved = True
                    except FrameworkError as composed_err:
                        if composed_err.code == 'json_recovery_resource_limit':
                            raise
                        if pending_error is not None:
                            raise pending_error from composed_err
                        raise
        interpretation = JSON_RECOVERY_CODES[processor_version]
        payload = {"result": repaired["result"], "syntax": repaired["proof"], "request_hash": captured["request_hash"],
                   "raw_hash": captured["raw_hash"], "original_processing_id": original["processing_id"],
                   "original_error": {"code": original["error_code"], "message": original["error"]}}
        identity = "process-" + digest([operation_id, captured["raw_id"], processor_version])[:32]
        saved = row(self.conn, "SELECT * FROM execution_processing WHERE processing_id=?", (identity,))
        if saved and (saved["status"] != "valid" or saved["raw_id"] != captured["raw_id"] or
                      saved["operation_id"] != operation_id or saved["processor_version"] != processor_version or
                      saved["result_json"] != canonical(payload) or saved["error_code"] != interpretation):
            raise FrameworkError("operation_receipt_invalid", "Syntax interpretation differs from the original captured characters")
        return {**{key: value for key, value in captured.items() if key not in {"content", "finish_reason"}},
                "processing_id": identity, "processing_status": "valid" if saved else "preview",
                "json_processor_version": processor_version,
                "result": repaired["result"], "json_recovery": payload, "existing_processing": bool(saved)}

    def recover_json(self, operation_id, *, job_id):
        """Append local syntax proof; retain the original failed processor and every raw byte."""
        with transaction(self.conn):
            require_job(self.conn, job_id, publish=True)
            preview = self.preview_json_recovery(operation_id)
            operation = self._operation(operation_id)
            self._binding(operation, job_id, publish=True)
            self._settle(operation, operation["raw"])
            if not preview["existing_processing"]:
                self.conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (
                    preview["processing_id"], operation_id, preview["raw_id"], preview["json_processor_version"], "valid",
                    canonical(preview["json_recovery"]), JSON_RECOVERY_CODES[preview['json_processor_version']],
                    canonical(preview["json_recovery"]["original_error"]), now()))
        return self.verify_receipt(operation_id, job_id)

    @memoized_read
    def saved_result(self, operation_id, request=None):
        """Read a verified original or explicitly persisted syntax result, never perform recovery."""
        operation = self._operation(operation_id)
        processing = operation["processing"]
        if not operation["raw"] or not processing or processing["status"] != "valid" or processing["raw_id"] != operation["raw"]["raw_id"]:
            raise FrameworkError("operation_not_processed", "No valid complete response has been locally processed")
        if processing["processor_version"] in JSON_RECOVERY_PROCESSORS:
            preview = self.preview_json_recovery(operation_id, request=request)
            if not preview["existing_processing"]:
                raise FrameworkError("operation_not_processed", "Syntax recovery has not been explicitly recorded")
            return {key: value for key, value in preview.items() if key != "existing_processing"}
        captured = self.captured_response(operation_id, request=request)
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
            from ..policy.selection_packet import verify_selected_packet
            verify_selected_packet(operation["request"], offer, observation, repair_error)
            offer_payload = offer.model_dump(mode="json") if hasattr(offer, "model_dump") else offer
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
