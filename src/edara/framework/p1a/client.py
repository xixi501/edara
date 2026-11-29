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
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Sequence

from langchain_core.messages import HumanMessage, SystemMessage

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..providers.capacity import MAXIMUM_POLICIES
from .db import Database, has_table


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


class _BoundaryPassthrough(BaseException):
    """Carry pre-send or post-capture errors past invoke_with_resilience unchanged."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        super().__init__(str(error))


@dataclass
class ModelReply:
    content: str
    cost_microusd: int = 0
    call_id: str | None = None


def _operation_kind(conn: sqlite3.Connection, operation_id: str) -> str | None:
    if has_table(conn, "execution_operations"):
        cols = {row[1] for row in conn.execute("PRAGMA table_info(execution_operations)")}
        if "kind" in cols:
            row = conn.execute(
                "SELECT kind FROM execution_operations WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if row and row[0]:
                return row[0]
    if has_table(conn, "calls"):
        row = conn.execute("SELECT kind FROM calls WHERE call_id=?", (operation_id,)).fetchone()
        if row:
            return row[0]
    if has_table(conn, "execution_operations"):
        row = conn.execute(
            "SELECT request_json, job_id FROM execution_operations WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if row:
            try:
                req = json.loads(row[0] or "{}")
                role = (req.get("output_contract") or {}).get("role")
                if role:
                    return role
            except (ValueError, TypeError):
                pass
            if has_table(conn, "jobs") and row[1]:
                jrow = conn.execute("SELECT kind FROM jobs WHERE job_id=?", (row[1],)).fetchone()
                if jrow:
                    return jrow[0]
    return None


def _bound_operations(conn: sqlite3.Connection, kind: str, job_id: str) -> list[dict]:
    if not has_table(conn, "execution_operations"):
        return []
    cols = {row[1] for row in conn.execute("PRAGMA table_info(execution_operations)")}
    cont_clauses: list[str] = []
    cont_args_list: list[str] = []
    if has_table(conn, "execution_continuations"):
        cont_clauses.append("EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=o.operation_id AND x.job_id=?)")
        cont_args_list.append(job_id)
    if has_table(conn, "execution_commands"):
        cont_clauses.append(
            "EXISTS (SELECT 1 FROM execution_commands x "
            "WHERE x.kind='operation_continuation' "
            "AND json_extract(x.result_json,'$.operation_id')=o.operation_id "
            "AND json_extract(x.result_json,'$.job_id')=?)"
        )
        cont_args_list.append(job_id)
    if cont_clauses:
        cont_sql = "(" + " OR ".join(cont_clauses) + ")"
        cont_args: tuple = tuple(cont_args_list)
    else:
        cont_sql = "0"
        cont_args = ()
    if "kind" in cols:
        cursor = conn.execute(
            f"SELECT o.operation_id FROM execution_operations o "
            f"WHERE o.kind=? AND (o.job_id=? OR {cont_sql})",
            (kind, job_id, *cont_args),
        )
        found = [{"operation_id": r[0]} for r in cursor.fetchall()]
        if found:
            return found
    if has_table(conn, "calls"):
        cursor = conn.execute(
            f"SELECT o.operation_id FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
            f"WHERE c.kind=? AND (o.job_id=? OR {cont_sql})",
            (kind, job_id, *cont_args),
        )
        return [{"operation_id": r[0]} for r in cursor.fetchall()]
    cursor = conn.execute(
        f"SELECT o.operation_id FROM execution_operations o WHERE (o.job_id=? OR {cont_sql})",
        (job_id, *cont_args),
    )
    return [{"operation_id": r[0]} for r in cursor.fetchall() if _operation_kind(conn, r[0]) == kind]


def _is_unsettled_fallback_op(op: dict) -> bool:
    attempts = op.get("attempts") or []
    captured_nums = {r.get("attempt_number") for r in (op.get("responses") or [])}
    if any(
        att.get("transport_status") in {"outcome_unknown", "dispatching"}
        and att.get("number") not in captured_nums
        for att in attempts
    ):
        return True
    if op.get("transport_status") in {"outcome_unknown", "dispatching"} and op.get("raw") is None:
        return True
    return False


def _is_fallback_chain_for_job(
    conn: sqlite3.Connection,
    operations,
    bound: list[dict],
    job_id: str,
) -> tuple[bool, dict | None]:
    """Verify whether multiple bound ops on (job_id, kind) form a fallback_of chain and return the preferred op."""
    if not bound:
        return False, None
    op_map: dict[str, dict] = {}
    for entry in bound:
        op_id = entry["operation_id"]
        op = operations.get(op_id)
        if op is None:
            return False, None
        op_map[op_id] = op
    if len(op_map) <= 1:
        return True, next(iter(op_map.values()), None)
    root_ops = [op for op in op_map.values() if op.get("job_id") == job_id]
    if len(root_ops) > 1:
        return False, None
    if not has_table(conn, "jobs"):
        return False, None
    fb_children: list[dict] = []
    for op in op_map.values():
        if op.get("job_id") == job_id:
            continue
        jrow = conn.execute("SELECT payload FROM jobs WHERE job_id=?", (op.get("job_id"),)).fetchone()
        if not jrow or not jrow[0]:
            return False, None
        try:
            payload = json.loads(jrow[0])
        except (TypeError, ValueError):
            return False, None
        if not isinstance(payload, dict):
            return False, None
        if payload.get("parent_job_id") != job_id or payload.get("fallback_of") not in op_map:
            return False, None
        fb_children.append(op)
    if not fb_children:
        return False, None
    for candidate in reversed(fb_children):
        if _is_unsettled_fallback_op(candidate):
            return True, candidate
    for candidate in reversed(fb_children):
        if operations.retry_state(candidate["operation_id"], schedule=True)["status"] == "response_ready":
            return True, candidate
    for candidate in reversed(fb_children):
        if candidate.get("raw") is not None:
            return True, candidate
    return True, fb_children[-1]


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
        req_json = json.dumps({"system": system, "user": user}, ensure_ascii=False)
        req_sha = _sha(system + "\n" + user)
        resp_sha = _sha(response)
        stamp = _now()
        if has_table(self.db.conn, "calls"):
            self.db.execute(
                "INSERT OR IGNORE INTO calls(call_id,job_id,kind,provider,model,request_sha256,response_sha256,"
                "phase,attempt,cost_microusd,held_microusd,request_json,response_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (call_id, job_id, kind, "fake", "fixture", req_sha, resp_sha,
                 "fake", 1, 0, 0, req_json, response, stamp, stamp))
        payload = {
            "call_id": call_id,
            "job_id": job_id,
            "kind": kind,
            "provider": "fake",
            "model": "fixture",
            "phase": "fake",
            "attempt": 1,
            "cost_microusd": 0,
            "held_microusd": 0,
            "request_sha256": req_sha,
            "response_sha256": resp_sha,
            "request_json": req_json,
            "response_json": response,
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if has_table(self.db.conn, "events"):
            existing_event = self.db.fetchone(
                "SELECT 1 FROM events WHERE kind='fake_call' AND reference=?",
                (call_id,),
            )
            if not existing_event:
                paper_id = "fake"
                if has_table(self.db.conn, "jobs"):
                    jrow = self.db.fetchone("SELECT paper_id FROM jobs WHERE job_id=?", (job_id,))
                    if jrow and jrow[0]:
                        paper_id = jrow[0]
                self.db.execute(
                    "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                    (paper_id, "fake_call", call_id, payload_json, stamp),
                )
        if has_table(self.db.conn, "execution_state") and has_table(self.db.conn, "execution_commands"):
            exec_id = None
            if has_table(self.db.conn, "jobs"):
                jrow = self.db.fetchone("SELECT execution_id FROM jobs WHERE job_id=?", (job_id,))
                if jrow:
                    exec_id = jrow[0]
            self.db.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"fake-call:{call_id}", req_sha, "fake_call", exec_id, payload_json, stamp),
            )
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

    def __init__(
        self,
        db: Database,
        profile: ModelProfile,
        *,
        budget_microusd: int,
        phase: str = "p1a",
        fallback_profiles: Sequence[ModelProfile | dict] = (),
    ):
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
        seen_dumps = {json.dumps(self.profile.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))}
        validated_fallbacks: list[ModelProfile] = []
        for fb in fallback_profiles or ():
            fb_val = fb.model_dump(mode="json") if isinstance(fb, ModelProfile) else fb
            fb_prof = ModelProfile.model_validate(fb_val)
            if fb_prof.capacity_policy in MAXIMUM_POLICIES and "max_tokens" in fb_prof.parameters:
                raise FrameworkError("capacity_override", "Maximum capacity cannot inherit a fixed max_tokens allocation")
            if not fb_prof.credential_env:
                raise FrameworkError("credential_reference_required", "Model profile requires credential_env")
            fb_key = json.dumps(fb_prof.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
            if fb_key not in seen_dumps:
                seen_dumps.add(fb_key)
                validated_fallbacks.append(fb_prof)
        self.fallback_profiles: tuple[ModelProfile, ...] = tuple(validated_fallbacks)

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
        kind = _operation_kind(self.db.conn, operation_id)
        return complete(request["system"], request["user"], job_id=job_id,
                                  kind=kind,
                                  operation_id=operation_id)

    async def aresume_operation(self, operation_id: str, *, job_id: str) -> dict:
        """Async continuation of one original operation without nested asyncio.run()."""
        from ..execution.operations import OperationService
        original = OperationService(self.db.conn).get(operation_id)
        if original is None:
            raise FrameworkError("operation_missing", "No saved operation can be resumed")
        request = original["request"]
        kind = _operation_kind(self.db.conn, operation_id)
        if request.get("response_mode") == "text/v1":
            return await self._acomplete(request["system"], request["user"], job_id=job_id, kind=kind,
                                         operation_id=operation_id, response_mode="text/v1")
        return await self.acomplete_json(request["system"], request["user"], job_id=job_id,
                                         kind=kind, operation_id=operation_id)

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
        try:
            self.last_output_receipt = process_captured(self.db.conn, operation_id, job_id=job_id)
        except OutputIssue:
            try:
                self.last_raw_result = operations.saved_result(operation_id)["result"]
            except FrameworkError:
                pass
            raise
        self.last_raw_result = self.last_output_receipt["raw_result"]
        return self._consume(self.last_output_receipt["result"], job_id=job_id, kind=kind)

    def _logical_operation_id(self, system: str, user: str, job_id: str, kind: str, output_contract=None,
                              *, profile: ModelProfile | None = None) -> str:
        prof = profile or self.profile
        value = [job_id, kind, system, user, prof.model_dump(mode="json")]
        if output_contract is not None:
            value.append(output_contract)
        return "call-" + _sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))[:24]

    def capacity_snapshot(self, system: str, user: str, *, job_id: str | None = None,
                          kind: str | None = None, output_contract=None,
                          profile: ModelProfile | None = None) -> dict:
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
        return {"schema_version": BUDGET_SCHEMA,
                "operation_id": self._logical_operation_id(system, user, job_id, kind, output_contract, profile=profile),
                "run_id": job["execution_id"], "task_id": job_id, "campaign_id": "topic",
                "available_microusd": available, "task_calls_remaining": None,
                "action_scope_id": job["action_scope_id"], "scopes": scopes}

    def prepare_json(self, system: str, user: str, *, job_id: str | None = None,
                     kind: str | None = None, capacity_budget: dict | None = None, output_contract=None,
                     output_limit: int | None = None, profile: ModelProfile | None = None):
        """Pure wire/quote preparation shared by preflight and actual dispatch."""
        request = self._output_request(system, user, kind, output_contract, profile=profile) if kind or output_contract else {
            "system": system, "user": user}
        return self._prepare_request(
            request, job_id=job_id, kind=kind, capacity_budget=capacity_budget,
            output_limit=output_limit, profile=profile,
        )

    def _text_request(self, system, user, *, profile: ModelProfile | None = None):
        from ..execution.output_wire import TEXT_PROCESSING_VERSION
        prof = profile or self.profile
        if prof.parameters.get('response_format') is not None:
            raise FrameworkError('output_capability_invalid', 'Plain text cannot inherit a JSON response_format')
        return {'system':system, 'user':user, 'response_mode':'text/v1', 'processing_version':TEXT_PROCESSING_VERSION}

    def prepare_text(self, system, user, *, job_id=None, kind=None, capacity_budget=None,
                     profile: ModelProfile | None = None):
        return self._prepare_request(
            self._text_request(system, user, profile=profile),
            job_id=job_id, kind=kind, capacity_budget=capacity_budget, profile=profile,
        )

    def _prepare_request(self, request, *, job_id=None, kind=None, capacity_budget=None,
                         output_limit: int | None = None, profile: ModelProfile | None = None):
        from ..providers.live import prepare_call
        from ..execution.output_wire import wire_messages, wire_parameters
        prof = profile or self.profile
        messages = wire_messages(request)
        parameters = wire_parameters(request)
        identity_contract = ({'response_mode':'text/v1'} if request.get('response_mode') == 'text/v1' else request.get('output_contract'))
        if prof.capacity_policy in MAXIMUM_POLICIES:
            if output_limit is not None:
                raise FrameworkError("capacity_override", "Maximum capacity cannot inherit a fixed max_tokens allocation")
            snapshot = capacity_budget if capacity_budget is not None else self.capacity_snapshot(
                request['system'], request['user'], job_id=job_id, kind=kind,
                output_contract=identity_contract, profile=prof)
            return prepare_call(prof, messages, [], capacity_budget=snapshot, parameters=parameters)
        if capacity_budget is not None:
            raise FrameworkError("invalid_capacity_budget", "Fixed historical profiles do not accept maximum-capacity snapshots")
        if output_limit is not None:
            resolved_limit = int(output_limit)
            if resolved_limit < 1:
                raise FrameworkError("invalid_capacity_policy", "output_limit must be positive")
        else:
            resolved_limit = int(prof.parameters.get("max_tokens", 4096))
        if prof.max_output_tokens and resolved_limit > prof.max_output_tokens:
            resolved_limit = int(prof.max_output_tokens)
        return prepare_call(prof, messages, [], output_limit=resolved_limit, parameters=parameters)

    def _output_request(self, system, user, kind, output_contract=None, *, profile: ModelProfile | None = None):
        from ..execution.output_contract import OutputContract
        from ..execution.output_wire import channel_for, PROCESSING_VERSION, wire_parameters
        prof = profile or self.profile
        if output_contract is not None:
            contract = OutputContract.model_validate(output_contract)
        else:
            from ..execution.output_catalog import contract_for_call
            contract = contract_for_call(kind, user)
        request = {"system": system, "user": user, "output_contract": contract.model_dump(mode="json", by_alias=True),
                   "output_channel": channel_for(prof), "processing_version": PROCESSING_VERSION}
        existing = prof.parameters.get("response_format")
        if existing is not None and existing != wire_parameters(request).get("response_format"):
            raise FrameworkError("output_capability_invalid", "Configured response_format lacks a matching endpoint capability")
        return request

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str,
                      operation_id: str | None = None, output_contract=None,
                      output_limit: int | None = None) -> dict:
        return self._complete(system, user, job_id=job_id, kind=kind, operation_id=operation_id,
                              output_contract=output_contract, output_limit=output_limit)

    async def acomplete_json(self, system: str, user: str, *, job_id: str, kind: str,
                             operation_id: str | None = None, output_contract=None,
                             output_limit: int | None = None) -> dict:
        return await self._acomplete(system, user, job_id=job_id, kind=kind, operation_id=operation_id,
                                     output_contract=output_contract, output_limit=output_limit)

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
                                operation_id=None, output_contract=None, response_mode=None,
                                output_limit: int | None = None, profile: ModelProfile | None = None):
        from ..providers.live import _ready
        from ..execution.operations import OperationService
        from ..execution.store import rows, has_table
        from ..domain.live import PreparedModelCall
        prof = profile or self.profile
        _ready(prof)
        self.last_call_id = None
        self.last_raw_result = None
        self.last_output_receipt = None
        operations = OperationService(self.db.conn)
        existing = operations.get(operation_id) if operation_id else None
        if operation_id and existing is None:
            raise FrameworkError("operation_missing", "An explicit continuation requires its original R2 operation")
        is_fallback_chain = False
        if not operation_id and has_table(self.db.conn, "execution_operations"):
            bound = _bound_operations(self.db.conn, kind, job_id)
            if len(bound) > 1:
                is_fallback_chain, existing = _is_fallback_chain_for_job(self.db.conn, operations, bound, job_id)
                if not is_fallback_chain or existing is None:
                    raise FrameworkError("operation_identity_conflict", "This job/kind has multiple saved operations")
            elif bound:
                existing = operations.get(bound[0]["operation_id"])
        elif operation_id and has_table(self.db.conn, "execution_operations"):
            bound = _bound_operations(self.db.conn, kind, job_id)
            if len(bound) > 1:
                is_fallback_chain, _ = _is_fallback_chain_for_job(self.db.conn, operations, bound, job_id)
        if existing:
            allowed_profiles = (self.profile, *self.fallback_profiles) if profile is None else (profile,)
            existing_prof_dump = ModelProfile.model_validate(existing["profile"]).model_dump(mode="json")
            matched_prof = next(
                (cand for cand in allowed_profiles if cand.model_dump(mode="json") == existing_prof_dump),
                None,
            )
            if (existing["request"].get("system") != system or existing["request"].get("user") != user
                    or existing["request"].get("response_mode") != response_mode
                    or matched_prof is None
                    or _operation_kind(self.db.conn, existing["operation_id"]) != kind):
                raise FrameworkError("operation_identity_conflict", "Logical messages or model profile differ from the saved operation")
            prof = matched_prof
            _ready(prof)
        from ..providers.credentials import resolve_credential
        if (existing is None or operations.retry_state(existing['operation_id'])['status'] in
                {'ready', 'retry_ready', 'retry_waiting'}) and not resolve_credential(prof.credential_env):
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
            request = (
                self._text_request(system, user, profile=prof)
                if text_mode
                else self._output_request(system, user, kind, output_contract, profile=prof)
            )
            prepare = self.prepare_text if text_mode else self.prepare_json
            contract_kwargs = {} if text_mode else {'output_contract': request['output_contract']}
            if not text_mode and output_limit is not None:
                contract_kwargs['output_limit'] = output_limit
            if prof.capacity_policy in MAXIMUM_POLICIES:
                if text_mode and output_limit is not None:
                    raise FrameworkError("capacity_override", "Maximum capacity cannot inherit a fixed max_tokens allocation")
                from ..execution.context import require_job
                require_job(self.db.conn, job_id)
                prepared = prepare(system, user, job_id=job_id, kind=kind, profile=prof, **contract_kwargs)
                call_id = self._logical_operation_id(system, user, job_id, kind,
                    {'response_mode': 'text/v1'} if text_mode else request['output_contract'], profile=prof)
            else:
                prepared = prepare(system, user, kind=kind, profile=prof, **contract_kwargs)
                call_id = "call-" + _sha(f"{job_id}:{kind}:{prepared.request_fingerprint}")[:24]
            request["prepared"] = prepared.model_dump(mode="json")
        if kind in {"research_reviewer", "research_arbiter"} and has_table(self.db.conn, "jobs"):
            from ..execution.store import row as db_row, transaction as db_transaction
            job_row = db_row(self.db.conn, "SELECT kind, payload FROM jobs WHERE job_id=?", (job_id,))
            if job_row and job_row.get("payload"):
                try:
                    t_payload = json.loads(job_row.get("payload") or "{}")
                except (TypeError, ValueError):
                    t_payload = {}
                if (
                    isinstance(t_payload, dict)
                    and not (isinstance(t_payload.get("reviewer"), dict) and t_payload["reviewer"].get("reviewer_id"))
                    and not t_payload.get("reviewer_id")
                ):
                    orig_row = None
                    if job_row.get("kind") == "truncation_retry" and t_payload.get("truncation_of"):
                        orig_row = db_row(
                            self.db.conn,
                            "SELECT j.payload FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id WHERE o.operation_id=?",
                            (t_payload["truncation_of"],),
                        )
                    elif t_payload.get("fallback_of"):
                        if t_payload.get("parent_job_id"):
                            orig_row = db_row(
                                self.db.conn,
                                "SELECT payload FROM jobs WHERE job_id=?",
                                (t_payload["parent_job_id"],),
                            )
                        if not orig_row:
                            orig_row = db_row(
                                self.db.conn,
                                "SELECT j.payload FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id WHERE o.operation_id=?",
                                (t_payload["fallback_of"],),
                            )
                    if orig_row and orig_row.get("payload"):
                        try:
                            o_payload = json.loads(orig_row["payload"])
                        except (TypeError, ValueError):
                            o_payload = {}
                        if isinstance(o_payload, dict):
                            if isinstance(o_payload.get("reviewer"), dict):
                                t_payload["reviewer"] = o_payload["reviewer"]
                            if o_payload.get("reviewer_id"):
                                t_payload["reviewer_id"] = o_payload["reviewer_id"]
                            if "reviewer" in t_payload or "reviewer_id" in t_payload:
                                with db_transaction(self.db.conn):
                                    self.db.conn.execute(
                                        "UPDATE jobs SET payload=? WHERE job_id=?",
                                        (json.dumps(t_payload, ensure_ascii=False, sort_keys=True), job_id),
                                    )
        operations.initialize()
        prep_job_id = existing["job_id"] if (existing and is_fallback_chain and existing["job_id"] != job_id) else job_id
        operations.prepare(call_id, job_id=prep_job_id, kind=kind, profile=prof, prepared=prepared, request=request)
        if existing and prep_job_id != job_id:
            from ..execution.store import transaction as db_transaction
            with db_transaction(self.db.conn):
                operations._binding(operations._operation(call_id), job_id, publish=True)
        self.last_call_id = call_id
        return operations, call_id, prepared

    def _complete(self, system: str, user: str, *, job_id: str, kind: str,
                  operation_id=None, output_contract=None, response_mode=None,
                  output_limit: int | None = None):
        return asyncio.run(self._acomplete(
            system, user, job_id=job_id, kind=kind, operation_id=operation_id,
            output_contract=output_contract, response_mode=response_mode,
            output_limit=output_limit,
        ))

    async def _acomplete(self, system: str, user: str, *, job_id: str, kind: str,
                         operation_id=None, output_contract=None, response_mode=None,
                         output_limit: int | None = None):
        from ..domain.live import RawModelResponse
        from ..providers import live
        from ..providers.resilience import RetryBackoffConfig, execution_policy, invoke_with_resilience, validate_policy
        from ..execution.shared_capacity import model_gate
        from ..execution.context import require_job
        from ..execution.operations import OperationService
        from ..execution.service import RuntimeControlError, RuntimeService
        from ..execution.store import row as db_row, transaction as db_transaction

        has_existing = bool(operation_id) or (
            has_table(self.db.conn, "execution_operations")
            and bool(_bound_operations(self.db.conn, kind, job_id))
        )
        use_fallbacks = bool(self.fallback_profiles) and not has_existing
        profiles_to_try = [self.profile, *self.fallback_profiles] if use_fallbacks else [self.profile]

        operations = OperationService(self.db.conn)
        slot_state: dict = {
            "call_id": None,
            "job_id": job_id,
            "gate": None,
            "primary_call_id": None,
            "child_jobs": [],
            "prepared_for_call": False,
        }

        def _child_job_terminal_status(op_row: dict | None) -> str:
            if op_row is None:
                return "failed"
            if _is_unsettled_fallback_op(op_row):
                return "blocked"
            if op_row.get("raw"):
                return "done"
            return "failed"

        def _finalize_superseded_children(exclude_job_id: str | None = None) -> None:
            for child_job_id in slot_state["child_jobs"]:
                if not child_job_id or child_job_id == job_id or child_job_id == exclude_job_id:
                    continue
                with db_transaction(self.db.conn):
                    self.db.conn.execute(
                        "UPDATE jobs SET status='failed', finished_at=COALESCE(finished_at,?) WHERE job_id=? AND status='running'",
                        (_now(), child_job_id),
                    )

        def _finalize_child_fallback(
            active_call_id: str | None,
            active_job_id: str | None,
            *,
            bind_continuation: bool = True,
        ) -> None:
            _finalize_superseded_children(exclude_job_id=active_job_id)
            if not active_call_id or not active_job_id or active_job_id == job_id:
                return
            op_row = operations.get(active_call_id)
            if op_row is None:
                return
            target_status = _child_job_terminal_status(op_row)
            with db_transaction(self.db.conn):
                self.db.conn.execute(
                    "UPDATE jobs SET status=?, finished_at=COALESCE(finished_at,?) WHERE job_id=? AND status='running'",
                    (target_status, _now(), active_job_id),
                )
            if bind_continuation:
                with db_transaction(self.db.conn):
                    operations._binding(operations._operation(active_call_id), job_id, publish=True)

        def _is_child_fallback_job(cand_job_id: str | None) -> bool:
            if not cand_job_id or cand_job_id == job_id or not has_table(self.db.conn, "jobs"):
                return False
            jrow = db_row(self.db.conn, "SELECT payload FROM jobs WHERE job_id=?", (cand_job_id,))
            if not jrow or not jrow.get("payload"):
                return False
            try:
                jpayload = json.loads(jrow["payload"])
            except (TypeError, ValueError):
                return False
            return isinstance(jpayload, dict) and jpayload.get("parent_job_id") == job_id and bool(jpayload.get("fallback_of"))

        if not use_fallbacks:
            operations, call_id, prepared = self._prepare_operation_slot(
                system, user, job_id=job_id, kind=kind, operation_id=operation_id,
                output_contract=output_contract, response_mode=response_mode,
                output_limit=output_limit, profile=None,
            )
            original = operations.get(call_id)
            active_profile = (
                ModelProfile.model_validate(original["profile"])
                if original and original.get("profile")
                else self.profile
            )
            active_job_id = (
                original["job_id"]
                if original and _is_child_fallback_job(original.get("job_id"))
                else job_id
            )
            profiles_to_try = [active_profile]
            slot_state["call_id"] = call_id
            slot_state["primary_call_id"] = call_id
            slot_state["job_id"] = active_job_id
            slot_state["gate"] = model_gate(self.db.conn, active_job_id, active_profile)
            slot_state["prepared_for_call"] = True

            recovery = operations.retry_state(call_id, schedule=True)
            status = recovery["status"]
            if status == "response_ready":
                _finalize_child_fallback(call_id, active_job_id)
                return self._processed(operations, call_id, job_id=job_id, kind=kind)
            if status == "retry_exhausted":
                code = ("model_retry_exhausted" if original["recovery_policy"].get("protocol")
                        or recovery["last_failure"]["code"] != "not_sent" else "not_sent_retry_exhausted")
                raise RuntimeControlError(code, json.dumps(recovery, sort_keys=True))
            if status == "not_retryable":
                detail = recovery.get("last_failure") or {}
                if detail.get("http_status"):
                    _finalize_child_fallback(call_id, active_job_id)
                    return self._processed(operations, call_id, job_id=job_id, kind=kind)
                raise RuntimeControlError("not_sent_retry_exhausted" if detail.get("code") == "not_sent" else "outcome_unknown",
                                          json.dumps(recovery, sort_keys=True))
            policy = original["recovery_policy"]
            if policy.get("enabled"):
                remaining = max(1, int(policy.get("max_attempts", 3)) - len(original["attempts"]))
                raw_delays = policy.get("backoff_seconds")
                delays = tuple(float(d) for d in (raw_delays if raw_delays is not None else (2.0, 6.0))[:max(0, remaining - 1)])
            else:
                delays = ()
            prepared_primary = prepared
        else:
            context = require_job(self.db.conn, job_id, publish=True)
            execution = RuntimeService(self.db.conn).get_execution(context["execution_id"])
            rec_cfg = execution_policy(self.db.conn, execution["execution_id"], execution.get("config", {}))
            policy = validate_policy(rec_cfg.get("model_transport", rec_cfg.get("confirmed_not_sent", {})))
            if policy.get("enabled"):
                remaining = max(1, int(policy.get("max_attempts", 3)))
                raw_delays = policy.get("backoff_seconds")
                delays = tuple(float(d) for d in (raw_delays if raw_delays is not None else (2.0, 6.0))[:max(0, remaining - 1)])
            else:
                delays = ()
            prepared_primary = None

        def _prepare_profile_slot(prof: ModelProfile):
            if not use_fallbacks:
                slot_state["prepared_for_call"] = True
                return prepared_primary
            _finalize_superseded_children()
            slot_state["prepared_for_call"] = False
            created_fb_job = False
            if slot_state["primary_call_id"] is None:
                target_job_id = job_id
            else:
                target_job_id = "job-fb-" + _sha(
                    f"{job_id}:{slot_state['primary_call_id']}:{prof.model_dump_json()}"
                )[:24]
                if not db_row(self.db.conn, "SELECT 1 FROM jobs WHERE job_id=?", (target_job_id,)):
                    ctx = require_job(self.db.conn, job_id, publish=True)
                    fb_payload_dict: dict = {
                        "fallback_of": slot_state["primary_call_id"],
                        "parent_job_id": job_id,
                        "profile_id": prof.profile_id,
                    }
                    if kind in {"research_reviewer", "research_arbiter"}:
                        parent_job = db_row(self.db.conn, "SELECT payload FROM jobs WHERE job_id=?", (job_id,))
                        if parent_job and parent_job.get("payload"):
                            try:
                                parent_payload = json.loads(parent_job["payload"])
                            except (TypeError, ValueError):
                                parent_payload = {}
                            if isinstance(parent_payload, dict):
                                if isinstance(parent_payload.get("reviewer"), dict):
                                    fb_payload_dict["reviewer"] = parent_payload["reviewer"]
                                if parent_payload.get("reviewer_id"):
                                    fb_payload_dict["reviewer_id"] = parent_payload["reviewer_id"]
                    fb_payload = json.dumps(fb_payload_dict, ensure_ascii=False, sort_keys=True)
                    stamp = _now()
                    with db_transaction(self.db.conn):
                        self.db.conn.execute(
                            "INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (target_job_id, "execution", kind, self.phase, "running",
                             fb_payload, _sha(system + "\n" + user), 1, stamp, stamp),
                        )
                        RuntimeService(self.db.conn).bind_job(target_job_id, ctx["execution_id"], parent_job_id=job_id)
                    created_fb_job = True
                slot_state["child_jobs"].append(target_job_id)
            try:
                slot_output_limit = (
                    None
                    if (prof != self.profile and prof.capacity_policy in MAXIMUM_POLICIES)
                    else output_limit
                )
                _, cid, prep = self._prepare_operation_slot(
                    system, user, job_id=target_job_id, kind=kind, operation_id=None,
                    output_contract=output_contract, response_mode=response_mode,
                    output_limit=slot_output_limit, profile=prof,
                )
            except BaseException:
                if created_fb_job:
                    with db_transaction(self.db.conn):
                        self.db.conn.execute(
                            "UPDATE jobs SET status='failed', finished_at=COALESCE(finished_at,?) WHERE job_id=? AND status='running'",
                            (_now(), target_job_id),
                        )
                raise
            if slot_state["primary_call_id"] is None:
                slot_state["primary_call_id"] = cid
            slot_state["call_id"] = cid
            slot_state["job_id"] = target_job_id
            slot_state["gate"] = model_gate(self.db.conn, target_job_id, prof)
            slot_state["prepared_for_call"] = True
            return prep

        async def _wait_if_scheduled(recovery_state: dict, active_job_id: str) -> None:
            while recovery_state.get("retry_at") is not None and operations.clock() < recovery_state["retry_at"]:
                require_job(self.db.conn, active_job_id, publish=True)
                remaining_wait = recovery_state["retry_at"] - operations.clock()
                if remaining_wait > 0:
                    await asyncio.sleep(min(1.0, remaining_wait))

        async def _sleep_with_control(delay: float) -> None:
            if delay > 0:
                await asyncio.sleep(delay)
            require_job(self.db.conn, slot_state["job_id"], publish=True)

        async def _send_attempt(prep, prof):
            active_call_id = slot_state["call_id"]
            active_job_id = slot_state["job_id"]
            gate = slot_state["gate"]
            try:
                current_recovery = operations.retry_state(active_call_id, schedule=True)
                if current_recovery["status"] == "response_ready":
                    return RawModelResponse.model_validate_json(operations.get(active_call_id)["raw"]["raw_json"])
                await _wait_if_scheduled(current_recovery, active_job_id)
                require_job(self.db.conn, active_job_id, publish=True)
                from ..providers.credentials import resolve_credential
                if not resolve_credential(prof.credential_env):
                    raise FrameworkError("credential_missing", "The explicitly referenced model credential is unavailable")
                if gate:
                    queue, binding, resources = gate
                    queue.acquire(self.db.conn, active_call_id, len(operations.get(active_call_id)["attempts"]) + 1,
                                  resources, binding, job_id=active_job_id)
                try:
                    claim = operations.claim(active_call_id, job_id=active_job_id)
                except BaseException:
                    if gate:
                        queue.release(self.db.conn, active_call_id, unclaimed=True)
                    raise
                if claim["status"] == "received":
                    if gate:
                        queue.release(self.db.conn, active_call_id, unclaimed=True)
                    return RawModelResponse.model_validate_json(operations.get(active_call_id)["raw"]["raw_json"])
                if self.db.conn.in_transaction:
                    raise FrameworkError("operation_transaction_open", "Network dispatch cannot occur inside a caller transaction")
            except BaseException as pre_err:
                raise _BoundaryPassthrough(pre_err) from None
            try:
                try:
                    raw = await self._invoke_send_raw(live, prep, prof, skip_verify=True)
                except BaseException as error:
                    try:
                        operations.record_failure(active_call_id, claim["attempt_number"], error)
                    except BaseException as record_err:
                        raise _BoundaryPassthrough(record_err) from None
                    raise
                try:
                    operations.capture_raw(active_call_id, claim["attempt_number"], raw)
                    if gate and raw.status_code == 429:
                        headers = {str(key).lower(): value for key, value in raw.headers.items()}
                        queue.cooldown(resources[0], headers.get("retry-after"))
                except BaseException as post_err:
                    raise _BoundaryPassthrough(post_err) from None
                return raw
            finally:
                if gate:
                    try:
                        queue.release(self.db.conn, active_call_id)
                    except BaseException as release_err:
                        raise _BoundaryPassthrough(release_err) from None

        try:
            try:
                await invoke_with_resilience(
                    profiles_to_try,
                    _send_attempt,
                    prepare_fn=_prepare_profile_slot,
                    sleep_fn=_sleep_with_control,
                    config=RetryBackoffConfig(backoff_seconds=delays),
                )
            except _BoundaryPassthrough as passthrough:
                raise passthrough.error
        except FrameworkError as exc:
            if not slot_state.get("prepared_for_call"):
                _finalize_superseded_children()
                raise
            if isinstance(exc, (RuntimeControlError, BudgetExceeded)) or str(exc.code or "").startswith(
                ("credential_", "operation_", "review_", "budget_", "runtime_", "execution_")
            ):
                _finalize_child_fallback(
                    slot_state["call_id"],
                    slot_state["job_id"],
                    bind_continuation=not isinstance(exc, RuntimeControlError),
                )
                raise
            active_call_id = slot_state["call_id"]
            active_job_id = slot_state["job_id"]
            latest_op = operations.get(active_call_id) if active_call_id else None
            if latest_op and latest_op.get("raw") and exc.code in {"model_context_exceeded", "provider_http_error"}:
                _finalize_child_fallback(active_call_id, active_job_id)
                proc_job_id = job_id if active_job_id != job_id else active_job_id
                return self._processed(operations, active_call_id, job_id=proc_job_id, kind=kind)
            if active_call_id:
                latest_recovery = operations.retry_state(active_call_id, schedule=True)
                if latest_recovery["status"] == "retry_exhausted":
                    _finalize_child_fallback(active_call_id, active_job_id)
                    active_policy = (latest_op or {}).get("recovery_policy") or {}
                    code = ("model_retry_exhausted" if active_policy.get("protocol")
                            or (latest_recovery.get("last_failure") or {}).get("code") != "not_sent"
                            else "not_sent_retry_exhausted")
                    raise RuntimeControlError(code, json.dumps(latest_recovery, sort_keys=True)) from exc
                if latest_recovery["status"] == "not_retryable":
                    detail = latest_recovery.get("last_failure") or {}
                    if detail.get("http_status"):
                        _finalize_child_fallback(active_call_id, active_job_id)
                        proc_job_id = job_id if active_job_id != job_id else active_job_id
                        return self._processed(operations, active_call_id, job_id=proc_job_id, kind=kind)
                    _finalize_child_fallback(active_call_id, active_job_id)
                    if detail.get("code") == "not_sent":
                        raise RuntimeControlError("not_sent_retry_exhausted", json.dumps(latest_recovery, sort_keys=True)) from exc
                    raise RuntimeControlError("outcome_unknown", json.dumps(latest_recovery, sort_keys=True)) from exc
            _finalize_child_fallback(active_call_id, active_job_id)
            raise
        active_call_id = slot_state["call_id"]
        active_job_id = slot_state["job_id"]
        _finalize_child_fallback(active_call_id, active_job_id)
        return self._processed(operations, active_call_id, job_id=job_id, kind=kind)
