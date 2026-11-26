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


class EffectService:
    def __init__(self, conn):
        self.conn = conn
        self.operations = OperationService(conn)
        self.runtime = self.operations.runtime

    def initialize(self):
        self.operations.initialize()

    def _transport_receipt(self, operation_id, attempt_number, status):
        if has_table(self.conn, "execution_commands"):
            cmd = row(
                self.conn,
                "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='operation_transport_receipt'",
                (f"transport-receipt:{operation_id}:{attempt_number}:{status}",),
            )
            if cmd:
                return json.loads(cmd["result_json"])
        if has_table(self.conn, "execution_transport_receipts"):
            legacy = row(
                self.conn,
                "SELECT * FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status=?",
                (operation_id, attempt_number, status),
            )
            if legacy:
                return {**legacy, "evidence": json.loads(legacy["evidence_json"])}
        return None

    def _settlement(self, operation_id, attempt_number):
        if has_table(self.conn, "execution_commands"):
            cmd = row(
                self.conn,
                "SELECT result_json FROM execution_commands WHERE idempotency_key IN (?,?) AND kind='operation_settlement'",
                (f"settlement:{operation_id}:{attempt_number}:settled", f"settlement:{operation_id}:{attempt_number}:billing_unknown"),
            )
            if cmd:
                return json.loads(cmd["result_json"])
        if has_table(self.conn, "execution_settlements"):
            legacy = row(
                self.conn,
                "SELECT * FROM execution_settlements WHERE operation_id=? AND attempt_number=?",
                (operation_id, attempt_number),
            )
            if legacy:
                return {**legacy, "metering": json.loads(legacy["metering_json"])}
        return None

    def _processing(self, effect_id, raw_id):
        if raw_id and has_table(self.conn, "execution_commands"):
            cmd = row(
                self.conn,
                "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='operation_processing'",
                (f"processing:{effect_id}:{raw_id}:effect/v1",),
            )
            if cmd:
                return json.loads(cmd["result_json"])
        if has_table(self.conn, "execution_processing"):
            return row(
                self.conn,
                "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version='effect/v1'",
                (effect_id,),
            )
        return None

    def get(self, effect_id):
        if not has_table(self.conn, "execution_operations"):
            return None
        operation = self.operations.get(effect_id)
        if not operation:
            return None
        definition = (operation.get("prepared") or {}).get("definition")
        if definition is None and has_table(self.conn, "execution_effects"):
            effect_row = row(self.conn, "SELECT * FROM execution_effects WHERE operation_id=?", (effect_id,))
            if effect_row:
                definition = json.loads(effect_row["definition_json"])
        if definition is None:
            return None
        raw_id = operation["raw"]["raw_id"] if operation.get("raw") else None
        processing = self._processing(effect_id, raw_id)
        intents = []
        seen_actions = set()
        if has_table(self.conn, "execution_commands"):
            for r in rows(
                self.conn,
                "SELECT result_json FROM execution_commands WHERE kind='effect_intent' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid",
                (effect_id,),
            ):
                item = json.loads(r["result_json"])
                if item.get("action") not in seen_actions:
                    seen_actions.add(item.get("action"))
                    intents.append(item)
        if has_table(self.conn, "execution_effect_intents"):
            for r in rows(self.conn, "SELECT * FROM execution_effect_intents WHERE operation_id=? ORDER BY rowid", (effect_id,)):
                if r.get("action") not in seen_actions:
                    seen_actions.add(r.get("action"))
                    intents.append(r)
        observations = []
        seen_obs = set()
        if has_table(self.conn, "execution_commands"):
            for r in rows(
                self.conn,
                "SELECT idempotency_key, result_json FROM execution_commands WHERE kind='effect_observation' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid",
                (effect_id,),
            ):
                item = json.loads(r["result_json"])
                obs_id = item.get("observation_id") or r["idempotency_key"]
                if obs_id not in seen_obs:
                    seen_obs.add(obs_id)
                    observations.append(item.get("payload"))
        if has_table(self.conn, "execution_effect_observations"):
            for r in rows(self.conn, "SELECT observation_id, payload_json FROM execution_effect_observations WHERE operation_id=? ORDER BY rowid", (effect_id,)):
                if r["observation_id"] not in seen_obs:
                    seen_obs.add(r["observation_id"])
                    observations.append(json.loads(r["payload_json"]))
        proc_result = (processing.get("result") if processing and "result" in processing
                       else json.loads(processing["result_json"]) if processing and processing.get("result_json")
                       else None)
        return {
            **operation,
            "effect_id": effect_id,
            "definition": definition,
            "processing": processing,
            "processing_status": (processing or {}).get("status", "pending"),
            "result": proc_result,
            "intents": intents,
            "observations": observations,
        }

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
            if (has_table(self.conn, "calls") and row(self.conn, "SELECT 1 FROM calls WHERE call_id=?", (effect_id,))) or row(
                self.conn, "SELECT 1 FROM execution_operations WHERE operation_id=?", (effect_id,)
            ):
                raise FrameworkError("effect_identity_conflict", "This identity already belongs to another operation")
            work_key = digest([kind, request])
            duplicate = row(self.conn, "SELECT operation_id FROM execution_operations WHERE work_key=?", ("effect:" + work_key,))
            if duplicate:
                raise FrameworkError("effect_continuation_required", duplicate["operation_id"])
            stamp = now()
            if has_table(self.conn, "calls"):
                self.conn.execute(
                    "INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,phase,attempt,cost_microusd,held_microusd,request_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (effect_id, job_id, "experiment_" + kind, "local_effect", kind, digest(request), "prepared", 0, 0, 0, canonical(request), stamp, stamp),
                )
            prepared_payload = {"effect_type": kind, "quote": {"cost_bound_microusd": quote_microusd}, "definition": definition}
            op_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_operations)")}
            if {"kind", "provider", "model"} <= op_cols:
                self.conn.execute(
                    "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,"
                    "kind,provider,model,request_hash,request_json,prepared_json,profile_json,recovery_policy_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (effect_id, job_id, context["execution_id"], context["action_scope_id"], "effect:" + work_key,
                     "experiment_" + kind, "local_effect", kind, digest(request), canonical(request),
                     canonical(prepared_payload), canonical({"effect_type": kind}), canonical({"enabled": False}), stamp),
                )
            else:
                self.conn.execute(
                    "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,"
                    "request_hash,request_json,prepared_json,profile_json,recovery_policy_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (effect_id, job_id, context["execution_id"], context["action_scope_id"], "effect:" + work_key,
                     digest(request), canonical(request), canonical(prepared_payload),
                     canonical({"effect_type": kind}), canonical({"enabled": False}), stamp),
                )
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

    def _occupied_capacity(self, key, exclude_op_id):
        occupied = {}
        released_ids = set()
        if has_table(self.conn, "execution_commands"):
            for r in rows(self.conn, "SELECT result_json FROM execution_commands WHERE kind='capacity_release'"):
                released_ids.add(json.loads(r["result_json"]).get("operation_id"))
        if has_table(self.conn, "execution_capacity_releases"):
            for r in rows(self.conn, "SELECT operation_id FROM execution_capacity_releases"):
                released_ids.add(r["operation_id"])
        if has_table(self.conn, "execution_commands"):
            for r in rows(
                self.conn,
                "SELECT result_json FROM execution_commands WHERE kind='capacity_claim' AND json_extract(result_json,'$.capacity_key')=?",
                (key,),
            ):
                claim = json.loads(r["result_json"])
                op_id = claim.get("operation_id")
                if op_id and op_id != exclude_op_id and op_id not in released_ids:
                    occupied[op_id] = claim
        if has_table(self.conn, "execution_capacity_claims"):
            for r in rows(self.conn, "SELECT * FROM execution_capacity_claims WHERE capacity_key=? AND operation_id<>?", (key, exclude_op_id)):
                op_id = r["operation_id"]
                if op_id not in released_ids and op_id not in occupied:
                    occupied[op_id] = r
        return list(occupied.values())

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
                proof = self._transport_receipt(effect_id, previous["number"], "effect_confirmed_failure")
                policy = effect["definition"].get("retry_policy") or {}
                evidence = (proof.get("evidence") if isinstance(proof.get("evidence"), dict)
                            else json.loads(proof["evidence_json"]) if proof and proof.get("evidence_json")
                            else {}) if proof else {}
                if not proof or previous["transport_status"] != "response_captured":
                    raise FrameworkError("outcome_unknown", "Observe the original effect; never send it again")
                if previous["number"] >= policy.get("max_attempts", 1) or not evidence.get("retryable"):
                    raise FrameworkError("effect_retry_exhausted", "Confirmed preparation failure exhausted its frozen retry policy")
            definition = effect["definition"]
            number = len(effect["attempts"]) + 1
            key = definition["capacity_key"]
            if key:
                occupied = self._occupied_capacity(key, effect_id)
                limit = min([definition["capacity_limit"], *(r["capacity_limit"] for r in occupied)])
                if len(occupied) >= limit:
                    raise FrameworkError("resource_capacity_wait", "Capacity is held by an active or unknown operation")
            quote = definition["quote_microusd"]
            self.runtime.check_job_dependencies(context["job_id"])
            self.runtime.assert_dispatch(context["execution_id"], context["owner_token"], context["control_revision"])
            # Zero-cost local computation needs no monetary grant; paid effects do.
            if quote:
                self.runtime.check_budget(context["execution_id"], context["action_scope_id"], quote)
            stamp = now()
            self.conn.execute("INSERT INTO execution_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (effect_id, number, context["execution_id"], context["action_scope_id"], job_id or effect["job_id"],
                               canonical(context["owner_token"]), quote, 0, quote, "dispatching", "reserved", None, stamp))
            if key:
                claim_payload = {"operation_id": effect_id, "capacity_key": key, "capacity_limit": definition["capacity_limit"], "created_at": stamp}
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                    (f"cap-claim:{effect_id}", digest(claim_payload), "capacity_claim", context["execution_id"], canonical(claim_payload), stamp),
                )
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
            old = self._transport_receipt(effect_id, attempt["number"], "effect_confirmed_failure")
            if old:
                old_evidence = old["evidence"] if isinstance(old.get("evidence"), dict) else json.loads(old["evidence_json"])
                if old_evidence != payload:
                    raise FrameworkError("attempt_identity_conflict", "The original failed read cannot be rewritten")
                return old
            if attempt["transport_status"] != "dispatching":
                raise FrameworkError("outcome_unknown", "An unresolved effect cannot be reclassified as a retryable read")
            identity = "effect-failed-" + digest([effect_id, attempt["number"], payload])[:32]
            stamp = now()
            receipt_record = {
                "receipt_id": identity,
                "operation_id": effect_id,
                "attempt_number": attempt["number"],
                "status": "effect_confirmed_failure",
                "evidence": payload,
                "evidence_json": canonical(payload),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"transport-receipt:{effect_id}:{attempt['number']}:effect_confirmed_failure",
                 digest([effect_id, attempt["number"], "effect_confirmed_failure"]),
                 "operation_transport_receipt", effect["execution_id"], canonical(receipt_record), stamp),
            )
            metering = {"cost_microusd": 0, "source": "public_read_failure"}
            settlement_record = {
                "settlement_id": "settle-" + identity,
                "operation_id": effect_id,
                "attempt_number": attempt["number"],
                "raw_id": identity,
                "status": "settled",
                "metering": metering,
                "metering_json": canonical(metering),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"settlement:{effect_id}:{attempt['number']}:settled",
                 digest([effect_id, attempt["number"], "settled"]),
                 "operation_settlement", effect["execution_id"], canonical(settlement_record), stamp),
            )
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
            if has_table(self.conn, "execution_effect_intents") and row(
                self.conn, "SELECT 1 FROM execution_effect_intents WHERE operation_id=? AND action=?", (effect_id, action)
            ):
                return False
            stamp = now()
            intent_payload = {"operation_id": effect_id, "action": action, "owner_json": canonical(context["owner_token"]), "created_at": stamp}
            inserted = self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"effect-intent:{effect_id}:{action}", digest([effect_id, action]), "effect_intent",
                 context["execution_id"], canonical(intent_payload), stamp),
            ).rowcount
            return bool(inserted)

    def observe(self, effect_id, value):
        effect = self._effect(effect_id)
        obs_digest = digest([effect_id, value])[:32]
        identity = "effect-observation-" + obs_digest
        stamp = now()
        obs_payload = {"observation_id": identity, "operation_id": effect_id, "payload": value, "created_at": stamp}
        with transaction(self.conn):
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"effect-obs:{effect_id}:{obs_digest}", digest([effect_id, value]), "effect_observation",
                 effect["execution_id"], canonical(obs_payload), stamp),
            )
        return value

    def fail_unknown(self, effect_id, reason):
        with transaction(self.conn):
            effect = self._effect(effect_id)
            if not effect["attempts"] or effect["raw"]:
                return effect
            attempt_number = effect["attempts"][-1]["number"]
            identity = "effect-unknown-" + digest([effect_id, reason])[:32]
            stamp = now()
            evidence = {"reason": reason}
            receipt_record = {
                "receipt_id": identity,
                "operation_id": effect_id,
                "attempt_number": attempt_number,
                "status": "outcome_unknown",
                "evidence": evidence,
                "evidence_json": canonical(evidence),
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"transport-receipt:{effect_id}:{attempt_number}:outcome_unknown",
                 digest([effect_id, attempt_number, "outcome_unknown"]),
                 "operation_transport_receipt", effect["execution_id"], canonical(receipt_record), stamp),
            )
            self.conn.execute("UPDATE execution_attempts SET transport_status='outcome_unknown' WHERE operation_id=? AND number=?", (effect_id, attempt_number))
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
                settled = self._settlement(effect_id, effect["raw"]["attempt_number"])
                settled_cost = (settled["metering"]["cost_microusd"] if settled and isinstance(settled.get("metering"), dict)
                                else json.loads(settled["metering_json"])["cost_microusd"] if settled and settled.get("metering_json")
                                else None)
                if settled and settled_cost != cost_microusd:
                    raise FrameworkError("settlement_conflict", "Original effect cost cannot be rewritten")
                return effect
            attempt = effect["attempts"][-1]
            number = attempt["number"]
            stamp = now()
            raw_id = "raw-" + digest([effect_id, value])[:32]
            self.conn.execute("INSERT INTO execution_raw_responses VALUES(?,?,?,?,?,?)", (raw_id, effect_id, number, digest(value), canonical(value), stamp))
            status = "billing_unknown" if cost_microusd is None else "settled"
            settled = self._settlement(effect_id, number)
            if settled:
                settled_cost = (settled["metering"]["cost_microusd"] if isinstance(settled.get("metering"), dict)
                                else json.loads(settled["metering_json"])["cost_microusd"])
                if settled_cost != cost_microusd:
                    raise FrameworkError("settlement_conflict", "A confirmed read failure cannot acquire a different charge")
            else:
                metering = {"cost_microusd": cost_microusd, "source": "frozen_effect_contract"}
                settlement_record = {
                    "settlement_id": "settle-" + digest([effect_id, raw_id])[:32],
                    "operation_id": effect_id,
                    "attempt_number": number,
                    "raw_id": raw_id,
                    "status": status,
                    "metering": metering,
                    "metering_json": canonical(metering),
                    "created_at": stamp,
                }
                self.conn.execute(
                    "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                    (f"settlement:{effect_id}:{number}:{status}", digest([effect_id, number, status]),
                     "operation_settlement", attempt["execution_id"], canonical(settlement_record), stamp),
                )
            self.conn.execute("UPDATE execution_attempts SET transport_status='response_captured',billing_status=?,cost_microusd=?,held_microusd=? WHERE operation_id=? AND number=?",
                              (status, cost_microusd or 0, attempt["quote_microusd"] if cost_microusd is None else 0, effect_id, number))
            if cost_microusd is not None and cost_microusd > effect["definition"]["quote_microusd"]:
                for scope in ("topic", "run:" + attempt["execution_id"], attempt["action_scope_id"]):
                    self.conn.execute("UPDATE execution_scopes SET blocked=1 WHERE scope_id=?", (scope,))
            if has_table(self.conn, "calls"):
                self.conn.execute("UPDATE calls SET response_sha256=?,response_json=? WHERE call_id=?", (digest(value), canonical(value), effect_id))
            proc_id = "processed-" + digest([effect_id, raw_id])[:32]
            proc_record = {
                "processing_id": proc_id,
                "operation_id": effect_id,
                "raw_id": raw_id,
                "processor_version": "effect/v1",
                "status": "valid",
                "result": raw,
                "result_json": canonical(raw),
                "error_code": None,
                "error": None,
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"processing:{effect_id}:{raw_id}:effect/v1", digest([effect_id, raw_id, "effect/v1"]),
                 "operation_processing", attempt["execution_id"], canonical(proc_record), stamp),
            )
            receipt_record = {
                "operation_id": effect_id,
                "raw_id": raw_id,
                "processing_id": proc_id,
                "result": raw,
                "status": status,
                "cost_microusd": cost_microusd,
                "created_at": stamp,
            }
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"effect-receipt:{effect_id}", digest([effect_id, raw_id]),
                 "effect_receipt", attempt["execution_id"], canonical(receipt_record), stamp),
            )
            if effect["definition"]["capacity_key"]:
                rel_record = {"operation_id": effect_id, "raw_id": raw_id, "created_at": stamp}
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                    (f"cap-release:{effect_id}", digest([effect_id, raw_id]),
                     "capacity_release", attempt["execution_id"], canonical(rel_record), stamp),
                )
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
        raw = effect["raw"]
        if digest(effect["request"]) != effect["request_hash"] or effect["profile"].get("effect_type") != effect["definition"]["kind"]:
            raise FrameworkError("effect_receipt_invalid", "Effect origin/request no longer matches its operation")
        if effect.get("provider") not in {None, "local_effect"}:
            raise FrameworkError("effect_receipt_invalid", "Effect origin/request no longer matches its operation")
        if has_table(self.conn, "calls"):
            call = row(self.conn, "SELECT * FROM calls WHERE call_id=?", (effect_id,))
            if call and (call["job_id"] != effect["job_id"] or call["provider"] != "local_effect" or json.loads(call["request_json"]) != effect["request"]):
                raise FrameworkError("effect_receipt_invalid", "Effect origin/request no longer matches its call")
        if request is not None and any(effect["request"].get(key) != value for key, value in request.items()):
            raise FrameworkError("effect_receipt_invalid", "Effect differs from requested frozen input")
        if not raw or digest(json.loads(raw["raw_json"])) != raw["raw_hash"] or not effect["processing"] or effect["result"] != json.loads(raw["raw_json"])["body"]:
            raise FrameworkError("effect_pending", "Effect has no intact terminal raw receipt")
        return {"operation_id": effect_id, "raw_id": raw["raw_id"], "processing_id": effect["processing"]["processing_id"],
                "result": effect["result"], "transport_status": effect["transport_status"], "billing_status": effect["billing_status"], "processing_status": "valid"}
