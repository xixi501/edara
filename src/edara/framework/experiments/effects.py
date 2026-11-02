"""Typed external effects using R2 attempts, holds and immutable receipts.

The archived ResourceLedger's claim-before-send rule is retained. There is no
experiment balance: RuntimeService sums these same execution_attempts.
"""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import current_context, require_job
from ..execution.operations import OperationService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction


class EffectRequest(Contract):
    kind: Literal["docker", "local_process", "resource_download", "resource_copy", "environment_probe", "environment_prepare"]
    request: dict
    quote_microusd: int = Field(default=0, ge=0, strict=True)
    capacity_key: str | None = None
    capacity_limit: int = Field(default=1, ge=1, le=64, strict=True)
    # Omitted for historical effects: only the new read-only acquisition
    # protocol may repeat a confirmed failure, never an unknown external run.
    retry_policy: dict | None = Field(default=None, exclude_if=lambda value: value is None)


SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_effects (
 operation_id TEXT PRIMARY KEY, definition_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_capacity_claims (
 operation_id TEXT PRIMARY KEY, capacity_key TEXT NOT NULL, capacity_limit INTEGER NOT NULL,
 created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_capacity_releases (
 operation_id TEXT PRIMARY KEY, raw_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS execution_effect_intents (
 operation_id TEXT NOT NULL, action TEXT NOT NULL, owner_json TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(operation_id,action));
CREATE TABLE IF NOT EXISTS execution_effect_observations (
 observation_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""


class EffectService:
    def __init__(self, conn):
        self.conn = conn
        self.operations = OperationService(conn)
        self.runtime = self.operations.runtime

    def initialize(self):
        self.operations.initialize()
        with transaction(self.conn):
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    self.conn.execute(statement)
            for table in ("execution_effects", "execution_capacity_claims", "execution_capacity_releases",
                          "execution_effect_intents", "execution_effect_observations"):
                for action in ("UPDATE", "DELETE"):
                    self.conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} BEFORE {action} ON {table} "
                                      "BEGIN SELECT RAISE(ABORT,'immutable execution fact'); END")

    def get(self, effect_id):
        if not has_table(self.conn, "execution_effects"):
            return None
        effect = row(self.conn, "SELECT * FROM execution_effects WHERE operation_id=?", (effect_id,))
        if not effect:
            return None
        operation = self.operations.get(effect_id)
        processing = row(self.conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version='effect/v1'", (effect_id,))
        return {**operation, "effect_id": effect_id, "definition": json.loads(effect["definition_json"]),
                "processing": processing, "processing_status": (processing or {}).get("status", "pending"),
                "result": json.loads(processing["result_json"]) if processing else None,
                "intents": rows(self.conn, "SELECT * FROM execution_effect_intents WHERE operation_id=? ORDER BY rowid", (effect_id,)),
                "observations": [json.loads(r["payload_json"]) for r in rows(self.conn,
                    "SELECT payload_json FROM execution_effect_observations WHERE operation_id=? ORDER BY rowid", (effect_id,))]}

    def _effect(self, effect_id):
        effect = self.get(effect_id)
        if not effect:
            raise FrameworkError("effect_missing", effect_id)
        return effect

    def prepare(self, effect_id, *, job_id, kind, request, quote_microusd=0, capacity_key=None, capacity_limit=1, retry_policy=None):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        if retry_policy is not None and (kind != "resource_download" or retry_policy.get("schema_version") != "preparation-read-retry/v1"
                or type(retry_policy.get("max_attempts")) is not int or not 1 <= retry_policy["max_attempts"] <= 20):
            raise FrameworkError("effect_retry_invalid", "Only an explicitly bounded preparation read may retry")
        definition = EffectRequest(kind=kind, request=request, quote_microusd=quote_microusd,
                                   capacity_key=capacity_key, capacity_limit=capacity_limit, retry_policy=retry_policy).model_dump(mode="json")
        if not isinstance(effect_id, str) or not effect_id:
            raise FrameworkError("effect_identity_required", "An external effect needs a stable identity")
        with transaction(self.conn):
            existing = self.get(effect_id)
            if existing:
                if existing["definition"] != definition:
                    raise FrameworkError("effect_identity_conflict", "The effect's frozen definition changed")
                self.operations._binding(existing, job_id, publish=True)
                return self._effect(effect_id)
            context = require_job(self.conn, job_id)
            if row(self.conn, "SELECT 1 FROM calls WHERE call_id=?", (effect_id,)):
                raise FrameworkError("effect_identity_conflict", "This identity already belongs to another operation")
            work_key = digest([kind, request])
            duplicate = row(self.conn, "SELECT operation_id FROM execution_operations WHERE work_key=?", ("effect:" + work_key,))
            if duplicate:
                raise FrameworkError("effect_continuation_required", duplicate["operation_id"])
            stamp = now()
            self.conn.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,phase,attempt,cost_microusd,held_microusd,request_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (effect_id, job_id, "experiment_" + kind, "local_effect", kind, digest(request), "prepared", 0, 0, 0, canonical(request), stamp, stamp))
            self.conn.execute("INSERT INTO execution_operations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                              (effect_id, job_id, context["execution_id"], context["action_scope_id"], "effect:" + work_key,
                               digest(request), canonical(request), canonical({"effect_type": kind, "quote": {"cost_bound_microusd": quote_microusd}}),
                               canonical({"effect_type": kind}), canonical({"enabled": False}), stamp))
            self.conn.execute("INSERT INTO execution_effects VALUES(?,?,?)", (effect_id, canonical(definition), stamp))
        return self._effect(effect_id)

    def claim(self, effect_id, *, job_id=None):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        if self.conn.in_transaction:
            raise FrameworkError("operation_transaction_open", "Effect claim requires its own durable transaction")
        from ..execution.shared_capacity import effect_gate
        effect = self._effect(effect_id)
        gate = None if effect['raw'] or effect['attempts'] else effect_gate(self.conn, job_id or effect['job_id'], effect['definition'])
        if gate:
            queue, binding, resources, parent = gate
            queue.acquire(self.conn, effect_id, len(effect['attempts']) + 1, resources, binding,
                          job_id=job_id or effect['job_id'], parent_operation_id=parent)
        try:
            return self._claim_local(effect_id, job_id=job_id)
        except BaseException:
            if gate:
                queue.release(self.conn, effect_id, unclaimed=True)
            raise

    def _claim_local(self, effect_id, *, job_id=None):
        if self.conn.in_transaction:
            raise FrameworkError("operation_transaction_open", "Effect claim requires its own durable transaction")
        with transaction(self.conn):
            effect = self._effect(effect_id)
            context = self.operations._binding(effect, job_id, publish=True)
            if effect["raw"]:
                return {"status": "received", "effect_id": effect_id, "attempt_number": effect["raw"]["attempt_number"]}
            if effect["attempts"]:
                previous = effect["attempts"][-1]
                proof = row(self.conn, "SELECT * FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status='effect_confirmed_failure'",
                            (effect_id, previous["number"]))
                policy = effect["definition"].get("retry_policy") or {}
                if not proof or previous["transport_status"] != "response_captured":
                    raise FrameworkError("outcome_unknown", "Observe the original effect; never send it again")
                if previous["number"] >= policy.get("max_attempts", 1) or not json.loads(proof["evidence_json"]).get("retryable"):
                    raise FrameworkError("effect_retry_exhausted", "Confirmed preparation failure exhausted its frozen retry policy")
            definition = effect["definition"]
            number = len(effect["attempts"]) + 1
            key = definition["capacity_key"]
            if key:
                occupied = rows(self.conn, "SELECT c.* FROM execution_capacity_claims c WHERE c.capacity_key=? AND c.operation_id<>? AND NOT EXISTS "
                                "(SELECT 1 FROM execution_capacity_releases r WHERE r.operation_id=c.operation_id)", (key, effect_id))
                limit = min([definition["capacity_limit"], *(r["capacity_limit"] for r in occupied)])
                if len(occupied) >= limit:
                    raise FrameworkError("resource_capacity_wait", "Capacity is held by an active or unknown operation")
            quote = definition["quote_microusd"]
            self.runtime.check_job_dependencies(context["job_id"])
            self.runtime.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
            # Zero-cost local computation needs no monetary grant; paid effects do.
            if quote:
                self.runtime.check_budget(context["execution_id"], context["action_scope_id"], quote)
            self.conn.execute("INSERT INTO execution_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (effect_id, number, context["execution_id"], context["action_scope_id"], job_id or effect["job_id"],
                               canonical(context["owner_token"]), quote, 0, quote, "dispatching", "reserved", None, now()))
            if key:
                self.conn.execute("INSERT OR IGNORE INTO execution_capacity_claims VALUES(?,?,?,?)", (effect_id, key, definition["capacity_limit"], now()))
            self.operations._project(effect_id)
        return {"status": "granted", "effect_id": effect_id, "attempt_number": number}

    def confirmed_failure(self, effect_id, evidence, *, retryable=False):
        """Save a failed idempotent GET attempt without overwriting its evidence.

        This is deliberately unavailable to Docker effects. Their lost outcome
        must be observed through the original process identity.
        """
        with transaction(self.conn):
            effect = self._effect(effect_id)
            if not effect["definition"].get("retry_policy") or effect["definition"]["kind"] != "resource_download":
                raise FrameworkError("effect_retry_invalid", "Historical effects do not gain retry permission")
            if not effect["attempts"] or effect["raw"]:
                raise FrameworkError("effect_not_dispatchable", "A claimed uncaptured preparation read is required")
            attempt = effect["attempts"][-1]
            payload = {"schema_version": "preparation-read-failure/v1", "retryable": bool(retryable), "evidence": evidence}
            old = row(self.conn, "SELECT * FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status='effect_confirmed_failure'",
                      (effect_id, attempt["number"]))
            if old:
                if json.loads(old["evidence_json"]) != payload:
                    raise FrameworkError("attempt_identity_conflict", "The original failed read cannot be rewritten")
                return old
            if attempt["transport_status"] != "dispatching":
                raise FrameworkError("outcome_unknown", "An unresolved effect cannot be reclassified as a retryable read")
            identity = "effect-failed-" + digest([effect_id, attempt["number"], payload])[:32]
            self.conn.execute("INSERT INTO execution_transport_receipts VALUES(?,?,?,?,?,?)",
                (identity, effect_id, attempt["number"], "effect_confirmed_failure", canonical(payload), now()))
            self.conn.execute("INSERT INTO execution_settlements VALUES(?,?,?,?,?,?,?)", ("settle-" + identity, effect_id,
                attempt["number"], identity, "settled", canonical({"cost_microusd": 0, "source": "public_read_failure"}), now()))
            self.conn.execute("UPDATE execution_attempts SET transport_status='response_captured',billing_status='settled',cost_microusd=0,held_microusd=0 WHERE operation_id=? AND number=?",
                              (effect_id, attempt["number"]))
            self.operations._project(effect_id)
        return payload

    def intent(self, effect_id, action, *, job_id=None):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        """Durable one-time intent for a subeffect; unknown never grants a new send."""
        if action not in {"create", "start", "cancel"}:
            raise FrameworkError("effect_action_invalid", action)
        if self.conn.in_transaction:
            raise FrameworkError("operation_transaction_open", "Subeffect intent must commit before external dispatch")
        with transaction(self.conn):
            effect = self._effect(effect_id)
            if action == "cancel":
                context = current_context(self.conn)
                owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
                token = context.get("owner_token") if context else None
                consumer = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (job_id or effect["job_id"],))
                if (not token or not owner or owner["owner_id"] != token["owner_id"] or owner["epoch"] != token["epoch"]
                        or (owner["expires_at"] or 0) <= self.runtime.clock() or not consumer
                        or consumer["execution_id"] != context["execution_id"]):
                    raise FrameworkError("runtime_lease_lost", "Cancellation requires the current owner and bound consumer")
                self.operations._binding(effect, job_id, publish=False)
            else:
                context = self.operations._binding(effect, job_id, publish=True)
            if not effect["attempts"] or effect["raw"]:
                raise FrameworkError("effect_not_dispatchable", "No active claimed effect")
            if action != "cancel":
                self.runtime.check_job_dependencies(context["job_id"])
                self.runtime.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
            inserted = self.conn.execute("INSERT OR IGNORE INTO execution_effect_intents VALUES(?,?,?,?)",
                                         (effect_id, action, canonical(context["owner_token"]), now())).rowcount
            return bool(inserted)

    def observe(self, effect_id, value):
        self._effect(effect_id)
        identity = "effect-observation-" + digest([effect_id, value])[:32]
        with transaction(self.conn):
            self.conn.execute("INSERT OR IGNORE INTO execution_effect_observations VALUES(?,?,?,?)", (identity, effect_id, canonical(value), now()))
        return value

    def fail_unknown(self, effect_id, reason):
        with transaction(self.conn):
            effect = self._effect(effect_id)
            if not effect["attempts"] or effect["raw"]:
                return effect
            identity = "effect-unknown-" + digest([effect_id, reason])[:32]
            self.conn.execute("INSERT OR IGNORE INTO execution_transport_receipts VALUES(?,?,?,?,?,?)",
                              (identity, effect_id, effect["attempts"][-1]["number"], "outcome_unknown", canonical({"reason": reason}), now()))
            self.conn.execute("UPDATE execution_attempts SET transport_status='outcome_unknown' WHERE operation_id=? AND number=?", (effect_id, effect["attempts"][-1]["number"]))
            self.operations._project(effect_id)
        return self._effect(effect_id)

    def capture(self, effect_id, raw, *, cost_microusd=0):
        """Capture may finish after pause/stop. It never grants scientific publication."""
        if not isinstance(raw, dict) or raw.get("status") not in {"succeeded", "failed", "cancelled"}:
            raise FrameworkError("effect_not_terminal", "Only a confirmed terminal effect can release its capacity and hold")
        if cost_microusd is not None and (type(cost_microusd) is not int or cost_microusd < 0):
            raise FrameworkError("invalid_cost", "Cost is nonnegative integer microUSD or unknown")
        value = {"schema": "effect-raw/v1", "effect_id": effect_id, "body": raw}
        with transaction(self.conn):
            effect = self._effect(effect_id)
            if not effect["attempts"]:
                raise FrameworkError("attempt_missing", "Raw needs the original durable effect claim")
            if effect["raw"]:
                if json.loads(effect["raw"]["raw_json"]) != value:
                    raise FrameworkError("raw_identity_conflict", "Original effect raw cannot be replaced")
                settled = row(self.conn, "SELECT metering_json FROM execution_settlements WHERE operation_id=? AND attempt_number=?", (effect_id, effect["raw"]["attempt_number"]))
                if settled and json.loads(settled["metering_json"])["cost_microusd"] != cost_microusd:
                    raise FrameworkError("settlement_conflict", "Original effect cost cannot be rewritten")
                return effect
            attempt = effect["attempts"][-1]
            number = attempt["number"]
            raw_id = "raw-" + digest([effect_id, value])[:32]
            self.conn.execute("INSERT INTO execution_raw_responses VALUES(?,?,?,?,?,?)", (raw_id, effect_id, number, digest(value), canonical(value), now()))
            status = "billing_unknown" if cost_microusd is None else "settled"
            settled = row(self.conn, "SELECT metering_json FROM execution_settlements WHERE operation_id=? AND attempt_number=?", (effect_id, number))
            if settled:
                if json.loads(settled["metering_json"])["cost_microusd"] != cost_microusd:
                    raise FrameworkError("settlement_conflict", "A confirmed read failure cannot acquire a different charge")
            else:
                self.conn.execute("INSERT INTO execution_settlements VALUES(?,?,?,?,?,?,?)",
                                  ("settle-" + digest([effect_id, raw_id])[:32], effect_id, number, raw_id, status,
                                   canonical({"cost_microusd": cost_microusd, "source": "frozen_effect_contract"}), now()))
            self.conn.execute("UPDATE execution_attempts SET transport_status='response_captured',billing_status=?,cost_microusd=?,held_microusd=? WHERE operation_id=? AND number=?",
                              (status, cost_microusd or 0, attempt["quote_microusd"] if cost_microusd is None else 0, effect_id, number))
            if cost_microusd is not None and cost_microusd > effect["definition"]["quote_microusd"]:
                for scope in ("topic", "run:" + attempt["execution_id"], attempt["action_scope_id"]):
                    self.conn.execute("UPDATE execution_scopes SET blocked=1 WHERE scope_id=?", (scope,))
            self.conn.execute("UPDATE calls SET response_sha256=?,response_json=? WHERE call_id=?", (digest(value), canonical(value), effect_id))
            self.conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)",
                              ("processed-" + digest([effect_id, raw_id])[:32], effect_id, raw_id, "effect/v1", "valid", canonical(raw), None, None, now()))
            if effect["definition"]["capacity_key"]:
                self.conn.execute("INSERT INTO execution_capacity_releases VALUES(?,?,?)", (effect_id, raw_id, now()))
            self.operations._project(effect_id)
        result = self._effect(effect_id)
        # The registry reconciles the immutable local raw before releasing a
        # transport slot. Billing responsibility remains in the original R2.
        from ..execution.shared_capacity import release_operation
        release_operation(self.conn, effect_id)
        return result

    def receipt(self, effect_id, *, job_id=None, request=None):
        effect = self._effect(effect_id)
        self.operations._binding(effect, job_id, publish=False)
        call = row(self.conn, "SELECT * FROM calls WHERE call_id=?", (effect_id,))
        raw = effect["raw"]
        if not call or call["job_id"] != effect["job_id"] or call["provider"] != "local_effect" or json.loads(call["request_json"]) != effect["request"]:
            raise FrameworkError("effect_receipt_invalid", "Effect origin/request no longer matches its call")
        if request is not None and any(effect["request"].get(key) != value for key, value in request.items()):
            raise FrameworkError("effect_receipt_invalid", "Effect differs from requested frozen input")
        if not raw or digest(json.loads(raw["raw_json"])) != raw["raw_hash"] or not effect["processing"] or effect["result"] != json.loads(raw["raw_json"])["body"]:
            raise FrameworkError("effect_pending", "Effect has no intact terminal raw receipt")
        return {"operation_id": effect_id, "raw_id": raw["raw_id"], "processing_id": effect["processing"]["processing_id"],
                "result": effect["result"], "transport_status": effect["transport_status"], "billing_status": effect["billing_status"], "processing_status": "valid"}
