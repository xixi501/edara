"""Model clients for the P1a slice.

Fake clients are deterministic test fixtures. The live client reuses the
existing prepared-wire/raw-capture/metering boundary, but keeps only the small
ledger needed by a single-paper slice. It does not retry unknown outcomes and
does not execute LangGraph or a hidden agent loop.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from langchain_core.messages import HumanMessage, SystemMessage

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..providers.capacity import MAXIMUM_POLICIES
from .db import Database


def _sha(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json_content(content: str) -> dict:
    """Apply the recorded, content-preserving R2 local JSON parser."""
    from ..execution.operations import parse_json_object
    return parse_json_object(content)


class BudgetExceeded(FrameworkError):
    def __init__(self, message: str):
        super().__init__("budget_exceeded", message)


class ModelOutputError(FrameworkError):
    def __init__(self, message: str):
        super().__init__("invalid_model_output", message)


@dataclass
class ModelReply:
    content: str
    cost_microusd: int = 0
    call_id: str | None = None


class FakeModelClient:
    """Scripted atomizer/linker outputs, recorded as zero-cost fake calls."""

    def __init__(self, db: Database, *, atomizer: Callable[[str], dict] | None = None,
                 linker: Callable[[str], dict] | None = None):
        self.db = db
        self.atomizer = atomizer or (lambda _prompt: {"atoms": [], "statements": []})
        self.linker = linker or (lambda _prompt: {"relations": []})
        self.last_call_id: str | None = None

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        if kind == "atomize":
            value = self.atomizer(user)
        elif kind == "link":
            value = self.linker(user)
        else:
            raise FrameworkError("unsupported_model_task", "Fake client only supports atomize/link")
        call_id = "call-" + _sha(f"{job_id}:{kind}:{user}")[:20]
        response = json.dumps(value, ensure_ascii=False, sort_keys=True)
        self.db.execute(
            "INSERT OR IGNORE INTO calls(call_id,job_id,kind,provider,model,request_sha256,response_sha256,"
            "phase,attempt,cost_microusd,held_microusd,request_json,response_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (call_id, job_id, kind, "fake", "fixture", _sha(system + "\n" + user), _sha(response),
             "fake", 1, 0, 0, json.dumps({"system": system, "user": user}, ensure_ascii=False),
             response, _now(), _now()))
        self.db.conn.commit()
        self.last_call_id = call_id
        return value


def heuristic_fake_atomizer(prompt: str) -> dict:
    """A deterministic non-scientific fixture for the CLI demo/test.

    It selects an exact sentence from the section and emits one atom and one
    statement. It is not a claim about the paper's science.
    """
    data = json.loads(prompt)
    text = data["section_text"]
    title = data["section_title"]
    import re
    sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", text) if item.strip()]
    quote = next((item for item in sentences if 40 <= len(item) <= 500), sentences[0] if sentences else text[:300])
    return {
        "atoms": [{"claim": quote, "mechanism": f"Mechanism described in {title}",
                   "conditions": [], "effect": quote, "limitations": [], "quote": quote}],
        "statements": [{"claim": quote, "dataset": "", "metric": "", "baseline": "",
                        "result": quote, "conditions": [], "limitations": [], "quote": quote}],
    }


def heuristic_fake_linker(prompt: str) -> dict:
    data = json.loads(prompt)
    atoms = data.get("atoms", [])
    statements = data.get("statements", [])
    if not atoms or not statements:
        return {"relations": []}
    return {"relations": [{"atom_id": atoms[0]["evidence_id"], "statement_id": statements[0]["evidence_id"],
                           "relation": "supports", "reason": "Fixture relation between the first atom and statement.",
                           "conditions": []}]}


class LiveModelClient:
    """Fixed-profile calls through the shared operation and authorized budget ledger."""

    def __init__(self, db: Database, profile: ModelProfile, *, budget_microusd: int, phase: str = "p1a"):
        self.db = db
        # Normalize typed defaults before freezing a capacity decision: a
        # persisted float field must not hash as 900 now and 900.0 on replay.
        value = profile.model_dump(mode="json") if isinstance(profile, ModelProfile) else profile
        self.profile = ModelProfile.model_validate(value)
        self.budget_microusd = int(budget_microusd)
        self.phase = phase
        self.last_call_id: str | None = None
        if self.profile.capacity_policy in MAXIMUM_POLICIES and "max_tokens" in self.profile.parameters:
            raise FrameworkError("capacity_override", "Maximum capacity cannot inherit a fixed max_tokens allocation")
        if not self.profile.credential_env:
            raise FrameworkError("credential_reference_required", "Model profile requires credential_env")

    def reserved(self) -> int:
        from ..execution.service import RuntimeService
        value = RuntimeService(self.db.conn).budget("topic")
        return int(value["settled_cost_microusd"]) + int(value["outstanding_hold_microusd"])

    def _reserve(self, call_id: str, job_id: str, kind: str, prepared, request: str):
        """Prepare immutable input, then atomically claim its budget and transport attempt."""
        from ..execution.operations import OperationService
        operations = OperationService(self.db.conn)
        operations.initialize()
        operations.prepare(call_id, job_id=job_id, kind=kind, profile=self.profile, prepared=prepared,
                           request=json.loads(request))
        return operations.claim(call_id, job_id=job_id)

    def resume_operation(self, operation_id: str, *, job_id: str) -> dict:
        """Explicitly continue one original operation, never regenerate its wire request."""
        from ..execution.operations import OperationService
        original = OperationService(self.db.conn).get(operation_id)
        if original is None:
            raise FrameworkError("operation_missing", "No saved operation can be resumed")
        request = original["request"]
        complete = self.complete_text if request.get('response_mode') == 'text/v1' else self.complete_json
        return complete(request["system"], request["user"], job_id=job_id,
                                  kind=self.db.fetchone("SELECT kind FROM calls WHERE call_id=?", (operation_id,))["kind"],
                                  operation_id=operation_id)

    def _consume(self, result: dict, *, job_id: str, kind: str) -> dict:
        if kind not in {"research_reviewer", "research_arbiter"}:
            from ..execution.context import require_job
            require_job(self.db.conn, job_id, publish=True)
        return result

    def _processed(self, operations, operation_id, *, job_id: str, kind: str) -> dict | str:
        if operations.get(operation_id)['request'].get('response_mode') == 'text/v1':
            self.last_output_receipt = operations.process_saved(operation_id, job_id=job_id)
            self.last_raw_result = self.last_output_receipt['result']
            return self._consume(self.last_raw_result, job_id=job_id, kind=kind)
        from ..execution.output import process_captured
        from ..execution.output_contract import OutputIssue
        from ..execution.shape_recovery import receipt as shape_receipt, eligible, correct
        from ..execution.output_contract import OutputContract
        try:
            from ..execution.capacity_recovery import receipt as capacity_receipt
            from ..execution.wire_downgrade import receipt as wire_downgrade_receipt
            self.last_output_receipt = capacity_receipt(self.db.conn, operation_id, job_id=job_id)
            if self.last_output_receipt is None:
                self.last_output_receipt = wire_downgrade_receipt(self.db.conn, operation_id, job_id=job_id)
            if self.last_output_receipt is None:
                self.last_output_receipt = shape_receipt(self.db.conn, operation_id, job_id=job_id)
            if self.last_output_receipt is None:
                self.last_output_receipt = process_captured(self.db.conn, operation_id, job_id=job_id)
        except OutputIssue as error:
            try:
                self.last_raw_result = operations.saved_result(operation_id)["result"]
            except FrameworkError:
                from ..execution.shape_recovery import empty_review_proof, prose_adaptation_proof
                if empty_review_proof(self.db.conn, operation_id):
                    self.last_raw_result = operations.captured_empty_response(operation_id)['content']
                else:
                    adapted = prose_adaptation_proof(self.db.conn, operation_id)
                    if not adapted:
                        raise error  # Nonempty ambiguous JSON retains its existing recovery.
                    self.last_raw_result = adapted['unstructured_source']['content']
            contract = OutputContract.model_validate(operations.get(operation_id)['request']['output_contract'])
            if not eligible(contract):
                raise
            result = correct(self, operation_id, job_id=job_id, error=error)
            return self._consume(result, job_id=job_id, kind=kind)
        except FrameworkError as error:
            if error.code == 'operation_receipt_invalid' and kind != 'output_correction':
                from ..execution.shape_recovery import empty_review_proof
                if empty_review_proof(self.db.conn, operation_id):
                    self.last_raw_result = operations.captured_empty_response(operation_id)['content']
                    result = correct(self, operation_id, job_id=job_id, error=error)
                    return self._consume(result, job_id=job_id, kind=kind)
            if error.code == 'provider_http_error' and kind != 'output_correction':
                from ..execution.wire_downgrade import captured_wire_rejection, correct as recover_wire
                if captured_wire_rejection(self.db.conn, operations.get(operation_id)):
                    self.last_output_receipt = recover_wire(self, operation_id, job_id=job_id)
                    self.last_raw_result = self.last_output_receipt["raw_result"]
                    return self._consume(self.last_output_receipt["result"], job_id=job_id, kind=kind)
            if error.code != 'model_context_exceeded' or kind == 'output_correction':
                raise
            from ..execution.correction import captured_capacity_failure
            if not captured_capacity_failure(self.db.conn, operations.get(operation_id)):
                raise
            from ..execution.capacity_recovery import correct as recover_capacity
            self.last_output_receipt = recover_capacity(self, operation_id, job_id=job_id)
        self.last_raw_result = self.last_output_receipt["raw_result"]
        return self._consume(self.last_output_receipt["result"], job_id=job_id, kind=kind)

    def _logical_operation_id(self, system: str, user: str, job_id: str, kind: str, output_contract=None) -> str:
        value = [job_id, kind, system, user, self.profile.model_dump(mode="json")]
        if output_contract is not None:
            value.append(output_contract)
        return "call-" + _sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))[:24]

    def capacity_snapshot(self, system: str, user: str, *, job_id: str | None = None,
                          kind: str | None = None, output_contract=None) -> dict:
        """Read existing R2 scopes; a quote neither binds a job nor grants money."""
        from ..execution.context import current_context
        from ..execution.service import RuntimeService
        from ..execution.store import row, has_table
        from ..providers.capacity import BUDGET_SCHEMA
        context = current_context(self.db.conn)
        if context is None or not has_table(self.db.conn, "execution_scopes"):
            raise FrameworkError("capacity_budget_required", "Maximum preflight requires an explicit snapshot or an active R2 job")
        job_id = job_id or context.get("parent_job_id") or context["execution_id"]
        job = row(self.db.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
        if not job or job.get("execution_id") != context["execution_id"] or not job.get("action_scope_id"):
            raise FrameworkError("capacity_budget_required", "Maximum preflight requires an existing job bound to the current action and run")
        service = RuntimeService(self.db.conn)
        scopes = [service.budget(scope) for scope in
                  ("topic", "run:" + job["execution_id"], job["action_scope_id"])]
        if any(not scope["initialized"] or scope["available_microusd"] is None for scope in scopes):
            raise FrameworkError("budget_scope_missing", "Maximum capacity requires all three authorized R2 budget scopes")
        if any(scope["blocked"] for scope in scopes):
            raise FrameworkError("budget_exceeded", "An authorized R2 budget scope is blocked")
        available = min(scope["available_microusd"] for scope in scopes)
        if available < 0:
            raise FrameworkError("budget_exceeded", "An authorized R2 budget scope has no available capacity")
        kind = kind or job["kind"]
        from ..execution.capacity_recovery import observed_bound
        observed = observed_bound(self.db.conn, self.profile.model_dump(mode="json"))
        return {"schema_version": BUDGET_SCHEMA,
                "operation_id": self._logical_operation_id(system, user, job_id, kind, output_contract),
                "run_id": job["execution_id"], "task_id": job_id, "campaign_id": "topic",
                "available_microusd": available, "task_calls_remaining": None,
                "action_scope_id": job["action_scope_id"], "scopes": scopes,
                **({"observed_output_bound": observed} if observed else {})}

    def prepare_json(self, system: str, user: str, *, job_id: str | None = None,
                     kind: str | None = None, capacity_budget: dict | None = None, output_contract=None):
        """Pure wire/quote preparation shared by preflight and actual dispatch."""
        request = self._output_request(system, user, kind, output_contract) if kind or output_contract else {
            "system": system, "user": user}
        return self._prepare_request(request, job_id=job_id, kind=kind, capacity_budget=capacity_budget)

    def _text_request(self, system, user):
        from ..execution.output_wire import TEXT_PROCESSING_VERSION
        if self.profile.parameters.get('response_format') is not None:
            raise FrameworkError('output_capability_invalid', 'Plain text cannot inherit a JSON response_format')
        return {'system':system, 'user':user, 'response_mode':'text/v1', 'processing_version':TEXT_PROCESSING_VERSION}

    def prepare_text(self, system, user, *, job_id=None, kind=None, capacity_budget=None):
        return self._prepare_request(self._text_request(system, user), job_id=job_id, kind=kind, capacity_budget=capacity_budget)

    def _prepare_request(self, request, *, job_id=None, kind=None, capacity_budget=None):
        from ..providers.live import prepare_call
        from ..execution.output_wire import wire_messages, wire_parameters
        messages = wire_messages(request)
        parameters = wire_parameters(request)
        identity_contract = ({'response_mode':'text/v1'} if request.get('response_mode') == 'text/v1' else request.get('output_contract'))
        if self.profile.capacity_policy in MAXIMUM_POLICIES:
            snapshot = capacity_budget if capacity_budget is not None else self.capacity_snapshot(
                request['system'], request['user'], job_id=job_id, kind=kind, output_contract=identity_contract)
            return prepare_call(self.profile, messages, [], capacity_budget=snapshot, parameters=parameters)
        if capacity_budget is not None:
            raise FrameworkError("invalid_capacity_budget", "Fixed historical profiles do not accept maximum-capacity snapshots")
        output_limit = int(self.profile.parameters.get("max_tokens", 4096))
        if output_limit > (self.profile.max_output_tokens or output_limit):
            output_limit = int(self.profile.max_output_tokens or output_limit)
        return prepare_call(self.profile, messages, [], output_limit=output_limit, parameters=parameters)

    def _output_request(self, system, user, kind, output_contract=None):
        from ..execution.output_contract import OutputContract
        from ..execution.output_wire import channel_for, PROCESSING_VERSION, wire_parameters
        if output_contract is not None:
            contract = OutputContract.model_validate(output_contract)
        else:
            from ..execution.output_catalog import contract_for_call
            contract = contract_for_call(kind, user)
        request = {"system": system, "user": user, "output_contract": contract.model_dump(mode="json", by_alias=True),
                   "output_channel": channel_for(self.profile), "processing_version": PROCESSING_VERSION}
        existing = self.profile.parameters.get("response_format")
        if existing is not None and existing != wire_parameters(request).get("response_format"):
            raise FrameworkError("output_capability_invalid", "Configured response_format lacks a matching endpoint capability")
        return request

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str,
                      operation_id: str | None = None, output_contract=None, capacity_recovery=None,
                      wire_downgrade=None) -> dict:
        return self._complete(system, user, job_id=job_id, kind=kind, operation_id=operation_id,
                              output_contract=output_contract, capacity_recovery=capacity_recovery,
                              wire_downgrade=wire_downgrade)

    async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str,
                             operation_id: str | None = None, output_contract=None, capacity_recovery=None,
                             wire_downgrade=None) -> dict:
        return await self._acomplete(system, user, job_id=job_id, kind=kind, operation_id=operation_id,
                                     output_contract=output_contract, capacity_recovery=capacity_recovery,
                                     wire_downgrade=wire_downgrade)

    def complete_text(self, system: str, user: str, *, job_id: str, kind: str,
                      operation_id: str | None = None) -> str:
        """Preserve exact plain prompts/response through the existing R2 ledger.

        Complete but unparseable judge answers are the caller's invalid records;
        this channel never performs output correction or semantic resampling.
        """
        return self._complete(system, user, job_id=job_id, kind=kind, operation_id=operation_id, response_mode='text/v1')

    @staticmethod
    def _invoke_send_raw(live_module, prepared, profile, *, client=None, skip_verify: bool = True):
        send_fn = live_module.send_raw
        if send_fn is getattr(live_module, "_ORIGINAL_SEND_RAW", None):
            return send_fn(prepared, profile, client=client, skip_verify=skip_verify)
        params = inspect.signature(send_fn).parameters
        accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs = {}
        if accepts_var_kw or "client" in params:
            kwargs["client"] = client
        if accepts_var_kw or "skip_verify" in params:
            kwargs["skip_verify"] = skip_verify
        return send_fn(prepared, profile, **kwargs)

    def _prepare_operation_slot(self, system: str, user: str, *, job_id: str, kind: str,
                                operation_id=None, output_contract=None, capacity_recovery=None,
                                response_mode=None, wire_downgrade=None):
        from ..providers.live import _ready
        from ..execution.operations import OperationService
        from ..execution.store import rows, has_table
        from ..domain.live import PreparedModelCall
        _ready(self.profile)
        self.last_call_id = None
        self.last_raw_result = None
        self.last_output_receipt = None
        operations = OperationService(self.db.conn)
        # Locate the logical slot before consulting today's balances. Its saved
        # quote and allocation remain binding after holds, grants and restarts.
        existing = operations.get(operation_id) if operation_id else None
        if operation_id and existing is None:
            raise FrameworkError("operation_missing", "An explicit continuation requires its original R2 operation")
        if not operation_id and has_table(self.db.conn, "execution_operations"):
            bound = rows(self.db.conn, "SELECT o.operation_id FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
                         "WHERE c.kind=? AND (o.job_id=? OR EXISTS (SELECT 1 FROM execution_continuations x "
                         "WHERE x.operation_id=o.operation_id AND x.job_id=?))", (kind, job_id, job_id))
            if len(bound) > 1:
                raise FrameworkError("operation_identity_conflict", "This job/kind has multiple saved operations")
            if bound:
                existing = operations.get(bound[0]["operation_id"])
        if existing and (existing["request"].get("system") != system or existing["request"].get("user") != user
                         or existing['request'].get('response_mode') != response_mode
                         or existing["profile"] != self.profile.model_dump(mode="json")
                         or self.db.fetchone("SELECT kind FROM calls WHERE call_id=?", (existing["operation_id"],))["kind"] != kind):
            raise FrameworkError("operation_identity_conflict", "Logical messages or model profile differ from the saved operation")
        if (existing is None or operations.retry_state(existing['operation_id'])['status'] in
                {'ready', 'retry_ready', 'retry_waiting'}) and not os.environ.get(self.profile.credential_env):
            raise FrameworkError("credential_missing", "The explicitly referenced model credential is unavailable")
        if existing:
            if output_contract is not None:
                from ..execution.output_contract import OutputContract
                expected = OutputContract.model_validate(output_contract).model_dump(mode="json", by_alias=True)
                if existing["request"].get("output_contract") != expected:
                    raise FrameworkError("output_contract_conflict", "Cannot replace an original frozen output contract")
            prepared = PreparedModelCall.model_validate(existing["prepared"])
            call_id = existing["operation_id"]
            request = existing["request"]
        else:
            text_mode = response_mode == 'text/v1'
            request = self._text_request(system, user) if text_mode else self._output_request(system, user, kind, output_contract)
            prepare = self.prepare_text if text_mode else self.prepare_json
            contract_kwargs = {} if text_mode else {'output_contract':request['output_contract']}
            if self.profile.capacity_policy in MAXIMUM_POLICIES:
                from ..execution.context import require_job
                require_job(self.db.conn, job_id)
                prepared = prepare(system, user, job_id=job_id, kind=kind, **contract_kwargs)
                call_id = self._logical_operation_id(system, user, job_id, kind,
                    {'response_mode':'text/v1'} if text_mode else request['output_contract'])
            else:
                prepared = prepare(system, user, kind=kind, **contract_kwargs)
                call_id = "call-" + _sha(f"{job_id}:{kind}:{prepared.request_fingerprint}")[:24]
            request["prepared"] = prepared.model_dump(mode="json")
        if capacity_recovery is not None:
            if existing and request.get('capacity_recovery') != capacity_recovery:
                raise FrameworkError('capacity_recovery_unbound', 'Cannot change a frozen capacity authority')
            request['capacity_recovery'] = capacity_recovery
        if wire_downgrade is not None:
            if existing and request.get('wire_downgrade') != wire_downgrade:
                raise FrameworkError('wire_downgrade_unbound', 'Cannot change a frozen wire downgrade authority')
            request['wire_downgrade'] = wire_downgrade
        operations.initialize()
        operations.prepare(call_id, job_id=job_id, kind=kind, profile=self.profile, prepared=prepared, request=request)
        self.last_call_id = call_id
        return operations, call_id, prepared

    def _complete(self, system: str, user: str, *, job_id: str, kind: str,
                  operation_id=None, output_contract=None, capacity_recovery=None, response_mode=None,
                  wire_downgrade=None):
        from ..providers import live
        from ..execution.shared_capacity import model_gate
        from ..execution.context import require_job
        from ..execution.service import RuntimeControlError
        operations, call_id, prepared = self._prepare_operation_slot(
            system, user, job_id=job_id, kind=kind, operation_id=operation_id,
            output_contract=output_contract, capacity_recovery=capacity_recovery,
            response_mode=response_mode, wire_downgrade=wire_downgrade)
        gate = model_gate(self.db.conn, job_id, self.profile)
        while True:
            original = operations.get(call_id)
            recovery = operations.retry_state(call_id, schedule=True)
            status = recovery['status']
            if status == 'response_ready':
                return self._processed(operations, call_id, job_id=job_id, kind=kind)
            if status == 'retry_exhausted':
                code = ('model_retry_exhausted' if original['recovery_policy'].get('protocol') or
                        recovery['last_failure']['code'] != 'not_sent' else 'not_sent_retry_exhausted')
                raise RuntimeControlError(code, json.dumps(recovery, sort_keys=True))
            if status == 'not_retryable':
                detail = recovery.get('last_failure') or {}
                if detail.get('http_status'):
                    # Preserve the existing provider-envelope classification and
                    # processing receipt (notably explicit context rejection).
                    return self._processed(operations, call_id, job_id=job_id, kind=kind)
                raise RuntimeControlError('not_sent_retry_exhausted' if detail.get('code') == 'not_sent' else
                                          'outcome_unknown', json.dumps(recovery, sort_keys=True))
            # This execution_scope's heartbeat thread remains active. Control is
            # rechecked throughout backoff, without holding a capacity ticket.
            while recovery.get('retry_at') is not None and operations.clock() < recovery['retry_at']:
                require_job(self.db.conn, job_id, publish=True)
                remaining_wait = recovery['retry_at'] - operations.clock()
                if remaining_wait > 0:
                    time.sleep(min(1.0, remaining_wait))
            require_job(self.db.conn, job_id, publish=True)
            if not os.environ.get(self.profile.credential_env):
                raise FrameworkError('credential_missing', 'The explicitly referenced model credential is unavailable')
            if gate:
                queue, binding, resources = gate
                queue.acquire(self.db.conn, call_id, len(operations.get(call_id)['attempts']) + 1,
                              resources, binding, job_id=job_id)
            try:
                claim = operations.claim(call_id, job_id=job_id)
            except BaseException:
                if gate:
                    queue.release(self.db.conn, call_id, unclaimed=True)
                raise
            if claim['status'] == 'received':
                if gate:
                    queue.release(self.db.conn, call_id, unclaimed=True)
                return self._processed(operations, call_id, job_id=job_id, kind=kind)
            if self.db.conn.in_transaction:
                raise FrameworkError('operation_transaction_open', 'Network dispatch cannot occur inside a caller transaction')
            try:
                try:
                    raw = asyncio.run(self._invoke_send_raw(live, prepared, self.profile, skip_verify=True))
                except BaseException as error:
                    operations.record_failure(call_id, claim['attempt_number'], error)
                    if not isinstance(error, Exception) or getattr(error, 'complete_raw_response', None) is not None:
                        raise  # Cancellation and cleanup errors never trigger another send.
                    continue  # Classification and durable limits own the next iteration.
                operations.capture_raw(call_id, claim['attempt_number'], raw)
                if gate and raw.status_code == 429:
                    headers = {str(key).lower(): value for key, value in raw.headers.items()}
                    queue.cooldown(resources[0], headers.get('retry-after'))
            finally:
                if gate:
                    queue.release(self.db.conn, call_id)

    async def _acomplete(self, system: str, user: str, *, job_id: str, kind: str,
                         operation_id=None, output_contract=None, capacity_recovery=None, response_mode=None,
                         wire_downgrade=None):
        from ..providers import live
        from ..execution.shared_capacity import model_gate
        from ..execution.context import require_job
        from ..execution.service import RuntimeControlError
        operations, call_id, prepared = self._prepare_operation_slot(
            system, user, job_id=job_id, kind=kind, operation_id=operation_id,
            output_contract=output_contract, capacity_recovery=capacity_recovery,
            response_mode=response_mode, wire_downgrade=wire_downgrade)
        gate = model_gate(self.db.conn, job_id, self.profile)
        while True:
            original = operations.get(call_id)
            recovery = operations.retry_state(call_id, schedule=True)
            status = recovery['status']
            if status == 'response_ready':
                return self._processed(operations, call_id, job_id=job_id, kind=kind)
            if status == 'retry_exhausted':
                code = ('model_retry_exhausted' if original['recovery_policy'].get('protocol') or
                        recovery['last_failure']['code'] != 'not_sent' else 'not_sent_retry_exhausted')
                raise RuntimeControlError(code, json.dumps(recovery, sort_keys=True))
            if status == 'not_retryable':
                detail = recovery.get('last_failure') or {}
                if detail.get('http_status'):
                    return self._processed(operations, call_id, job_id=job_id, kind=kind)
                raise RuntimeControlError('not_sent_retry_exhausted' if detail.get('code') == 'not_sent' else
                                          'outcome_unknown', json.dumps(recovery, sort_keys=True))
            while recovery.get('retry_at') is not None and operations.clock() < recovery['retry_at']:
                require_job(self.db.conn, job_id, publish=True)
                remaining_wait = recovery['retry_at'] - operations.clock()
                if remaining_wait > 0:
                    await asyncio.sleep(min(1.0, remaining_wait))
            require_job(self.db.conn, job_id, publish=True)
            if not os.environ.get(self.profile.credential_env):
                raise FrameworkError('credential_missing', 'The explicitly referenced model credential is unavailable')
            if gate:
                queue, binding, resources = gate
                queue.acquire(self.db.conn, call_id, len(operations.get(call_id)['attempts']) + 1,
                              resources, binding, job_id=job_id)
            try:
                claim = operations.claim(call_id, job_id=job_id)
            except BaseException:
                if gate:
                    queue.release(self.db.conn, call_id, unclaimed=True)
                raise
            if claim['status'] == 'received':
                if gate:
                    queue.release(self.db.conn, call_id, unclaimed=True)
                return self._processed(operations, call_id, job_id=job_id, kind=kind)
            if self.db.conn.in_transaction:
                raise FrameworkError('operation_transaction_open', 'Network dispatch cannot occur inside a caller transaction')
            try:
                try:
                    raw = await self._invoke_send_raw(live, prepared, self.profile, skip_verify=True)
                except BaseException as error:
                    operations.record_failure(call_id, claim['attempt_number'], error)
                    if not isinstance(error, Exception) or getattr(error, 'complete_raw_response', None) is not None:
                        raise
                    continue
                operations.capture_raw(call_id, claim['attempt_number'], raw)
                if gate and raw.status_code == 429:
                    headers = {str(key).lower(): value for key, value in raw.headers.items()}
                    queue.cooldown(resources[0], headers.get('retry-after'))
            finally:
                if gate:
                    queue.release(self.db.conn, call_id)
