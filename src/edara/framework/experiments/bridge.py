"""Host-owned model calls for frozen experiment nodes; container has no credentials.

Adapted from archived SubjectService's stable schedule slots and actual-wire
binding. Unlike that fixture transport this uses the current R2 model client.
"""
from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Callable

from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..domain.live import ModelProfile
from ..execution.context import current_context, job_scope, require_job
from ..execution.operations import OperationService
from ..execution.output_contract import OutputContract
from ..execution.store import canonical, digest, now, row, transaction
from ..p1a.client import LiveModelClient
from ..providers.capacity import MAXIMUM_POLICIES


# The bridge transports subject JSON; the frozen experiment consumer owns its
# scientific fields. Do not invent fields or add paid subject repair attempts.
EXPERIMENT_SUBJECT_OUTPUT = OutputContract(
    role="experiment_subject", schema={"type": "object", "additionalProperties": True},
    semantic_validator="experiment-subject-object/v1", representation_rules=(),
    max_format_repairs=0, wire_version="schema-only/v1")


class BridgeNode(Contract):
    node_id: str = Field(min_length=1, max_length=120)
    system: str
    user: str
    profile: ModelProfile
    dependencies: tuple[str, ...] = ()
    max_calls: int = Field(default=1, ge=1, le=100000, strict=True)


class BridgeSlot(BridgeNode):
    slot_id: str = Field(min_length=1, max_length=120)
    profile_version: str = Field(min_length=1)
    participant_id: str = Field(default="", exclude_if=lambda value: not value)
    unit_id: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    round: int = Field(default=0, ge=0, strict=True)
    repetition: int = Field(default=0, ge=0, strict=True)


class BridgeProtocol(Contract):
    commitment_id: str
    nodes: tuple[BridgeNode, ...] = ()
    slots: tuple[BridgeSlot, ...] = Field(default=(), exclude_if=lambda value: not value)
    repetitions: int = Field(default=1, ge=1, le=10000, strict=True)
    unit_ids: tuple[str, ...] = ("unit",)
    conditions: tuple[str, ...] = ("default",)
    unit_inputs: dict = Field(default_factory=dict)
    condition_inputs: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def topology(self):
        seen = set()
        if self.slots:
            if self.nodes:
                raise ValueError("Use explicit slots or the historical Cartesian protocol, not both")
            for slot in self.slots:
                if slot.slot_id in seen or not set(slot.dependencies) <= seen:
                    raise ValueError("Explicit slots require unique IDs and acyclic dependencies")
                seen.add(slot.slot_id)
            return self
        if (not self.unit_ids or not self.conditions or len(set(self.unit_ids)) != len(self.unit_ids)
                or len(set(self.conditions)) != len(self.conditions)):
            raise ValueError("Bridge units/conditions must be nonempty and unique")
        for node in self.nodes:
            if node.node_id in seen or not set(node.dependencies) <= seen:
                raise ValueError("Bridge nodes need unique IDs and an explicit acyclic order")
            seen.add(node.node_id)
            if node.max_calls < len(self.unit_ids) * len(self.conditions) * self.repetitions:
                raise ValueError("Frozen node call cap does not cover the declared schedule")
        return self


class APIBridge:
    def __init__(self, db, protocol, *, client_factory: Callable | None = None):
        self.db, self.conn = db, db.conn
        self.protocol = BridgeProtocol.model_validate(protocol)
        self.client_factory = client_factory
        self._delivered = {}

    def _operation_id(self, node_id, repetition, unit_id="unit", condition="default"):
        return "experiment-model-" + digest([self.protocol.commitment_id, node_id, unit_id, condition, repetition])[:40]

    def invoke(self, node_id=None, *, job_id, repetition=0, unit_id="unit", condition="default", slot_id=None):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        explicit = bool(self.protocol.slots)
        if explicit:
            if node_id is not None or slot_id is None:
                raise FrameworkError("bridge_slot_invalid", "Explicit schedules accept only a declared slot_id")
            node = next((value for value in self.protocol.slots if value.slot_id == slot_id), None)
            if node is None:
                raise FrameworkError("bridge_slot_invalid", "Undeclared experiment slot")
            node_id, repetition, unit_id, condition = node.node_id, node.repetition, node.unit_id, node.condition
        elif slot_id is not None:
            raise FrameworkError("bridge_slot_invalid", "A historical protocol has no explicit slot IDs")
        elif type(repetition) is not int or not 0 <= repetition < self.protocol.repetitions:
            raise FrameworkError("bridge_slot_invalid", "Undeclared experiment repetition")
        if not explicit and (unit_id not in self.protocol.unit_ids or condition not in self.protocol.conditions):
            raise FrameworkError("bridge_slot_invalid", "Undeclared unit or condition")
        if not explicit:
            node = next((value for value in self.protocol.nodes if value.node_id == node_id), None)
        if node is None:
            raise FrameworkError("bridge_node_unauthorized", "Code requested an undeclared model node")
        context = require_job(self.conn, job_id)
        operations = OperationService(self.conn)
        execution = operations.runtime.get_execution(context["execution_id"])
        if execution["config"].get("authorization_scope") in {"preparation", "research_preparation"}:
            raise FrameworkError("experiment_not_authorized", "Preparation cannot invoke experimental subjects")
        from ..policy.science import PolicyScienceService
        mandate = PolicyScienceService(self.conn).mandate()
        if mandate and "execute_experiment" not in mandate.get("allowed_actions", []):
            raise FrameworkError("experiment_not_authorized", "The current mandate does not permit subject calls")
        mode = execution["config"].get("mode", "fake")
        if mode not in {"fake", "live"} or mode == "fake" and self.client_factory is None:
            raise FrameworkError("mode_mismatch", "A fake bridge requires an explicit fixture client factory")
        budget = operations.runtime.budget(context["action_scope_id"])["limit_microusd"]
        client = (self.client_factory(self.db, node.profile, budget) if self.client_factory
                  else LiveModelClient(self.db, node.profile, budget_microusd=budget, phase="experiment"))
        if mode == "live" and (not isinstance(client, LiveModelClient) or client.db.conn is not self.conn
                               or client.profile.model_dump(mode="json") != node.profile.model_dump(mode="json")):
            raise FrameworkError("bridge_live_client_required", "Live bridge requires the bound R2 client and exact frozen node profile")
        if mode == "fake" and isinstance(client, LiveModelClient):
            raise FrameworkError("mode_mismatch", "A fixture bridge cannot use a live model client")
        operations.initialize()
        dependencies = {}
        for dependency in node.dependencies:
            if explicit:
                prior = next(value for value in self.protocol.slots if value.slot_id == dependency)
                dependency_id = self._operation_id("slot:" + prior.slot_id, prior.repetition, prior.unit_id, prior.condition)
            else:
                dependency_id = self._operation_id(dependency, repetition, unit_id, condition)
            op = operations.get(dependency_id)
            if not op or not op.get("processing") or op["processing"]["status"] != "valid":
                raise FrameworkError("bridge_dependency_pending", "An approved upstream node has no complete result")
            from ..execution.output import processed_receipt
            dependencies[dependency] = processed_receipt(self.conn, op["operation_id"], job_id=op["job_id"])["result"]
        # Identities are host-generated. Code cannot inject a new prompt/profile or
        # another condition's history; only frozen direct dependencies are included.
        slot = {"commitment_id": self.protocol.commitment_id, "node_id": node_id,
                "unit_id": unit_id, "condition": condition, "repetition": repetition}
        if explicit:
            slot.update(slot_id=slot_id, round=node.round, profile_version=node.profile_version)
            if node.participant_id:
                slot['participant_id'] = node.participant_id
        def render(text):
            for key in ("unit_id", "condition", "repetition", *(["round", "profile_version"] if explicit else [])):
                text = text.replace("{" + key + "}", str(slot[key]))
            return text
        user = canonical({"input": render(node.user), "dependencies": dependencies, "slot": slot,
                          "unit_material": self.protocol.unit_inputs.get(unit_id),
                          "condition_material": self.protocol.condition_inputs.get(condition)})
        operation_node = "slot:" + slot_id if explicit else node_id
        identity = self._operation_id(operation_node, repetition, unit_id, condition)
        child_id = "experiment-bridge-job-" + digest([context["execution_id"], identity])[:32]
        payload = {"parent_job_id": job_id, "commitment_id": self.protocol.commitment_id,
                   "node_id": node_id, "unit_id": unit_id, "condition": condition, "repetition": repetition, "operation_id": identity,
                   "protocol_sha256": digest(self.protocol.model_dump(mode="json"))}
        with transaction(self.conn):
            existing = row(self.conn, "SELECT payload FROM jobs WHERE job_id=?", (child_id,))
            if existing and json.loads(existing["payload"]) != payload:
                raise FrameworkError("bridge_identity_conflict", "Bridge child already has another frozen node")
            if not existing:
                self.conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                                  (child_id, "experiment", "experiment_subject", "experiment", "running", canonical(payload), now()))
        with (nullcontext() if context.get("parent_job_id") == job_id else job_scope(self.db, job_id)):
            with job_scope(self.db, child_id):
                try:
                    kind = "experiment_subject:" + digest([operation_node, unit_id, condition, repetition])[:24]
                    system = render(node.system)
                    if mode == "live" and operations.get(identity) is None:
                        # An explicit operation ID is a continuation, so freeze a
                        # new host-owned slot before passing it to the R2 client.
                        request = client._output_request(system, user, kind, EXPERIMENT_SUBJECT_OUTPUT)
                        capacity = None
                        if client.profile.capacity_policy in MAXIMUM_POLICIES:
                            capacity = client.capacity_snapshot(system, user, job_id=child_id, kind=kind,
                                                                output_contract=request["output_contract"])
                            capacity["operation_id"] = identity
                        prepared = client.prepare_json(system, user, job_id=child_id, kind=kind,
                            output_contract=request["output_contract"], capacity_budget=capacity)
                        request["prepared"] = prepared.model_dump(mode="json")
                        operations.prepare(identity, job_id=child_id, kind=kind, profile=client.profile,
                                           prepared=prepared, request=request)
                    # Existing slots retain their original contract and quote.
                    # complete_json checks input/profile/kind and claims atomically.
                    result = client.complete_json(system, user, job_id=child_id, kind=kind, operation_id=identity)
                    if mode == "live":
                        from ..execution.output import processed_receipt
                        receipt = processed_receipt(self.conn, identity, job_id=child_id,
                                                    request={"system": system, "user": user})
                        if receipt["result"] != result or receipt["profile_hash"] != digest(node.profile.model_dump(mode="json")):
                            raise FrameworkError("bridge_live_receipt_required", "Client output lacks its exact frozen R2 receipt")
                    with transaction(self.conn):
                        require_job(self.conn, child_id, publish=True)
                        operations.runtime.check_job_dependencies(child_id)
                        completed = canonical({"operation_id": identity, "result": result})
                        saved = row(self.conn, "SELECT status,result FROM jobs WHERE job_id=?", (child_id,))
                        if saved["status"] == "done":
                            if saved["result"] != completed:
                                raise FrameworkError("bridge_receipt_conflict", "Completed child has a different result")
                        elif saved["status"] in {"running", "blocked"}:
                            # A verified original receipt may finish an interrupted
                            # consumer; retain its old error and all operation facts.
                            self.conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                                              (completed, now(), child_id))
                        else:
                            raise FrameworkError("bridge_job_state", "This child cannot publish a result")
                    return {"operation_id": identity, **slot, "result": result}
                except BaseException as error:
                    with transaction(self.conn):
                        self.conn.execute("UPDATE jobs SET status='blocked',error=? WHERE job_id=? AND status='running'", (str(error), child_id))
                    raise

    def exchange(self, backend, effect_id, *, job_id):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        effect, request = backend._request(effect_id)
        if request.commitment_id != self.protocol.commitment_id or request.task_kind != "experiment":
            raise FrameworkError("bridge_scope", "This process is not bound to the experiment's model protocol")
        envelope = backend.exchange_read(effect_id)
        if envelope is None:
            return None
        expected = {"slot_id"} if self.protocol.slots else {"node_id", "unit_id", "condition", "repetition"}
        if not isinstance(envelope, dict) or set(envelope) != expected:
            raise FrameworkError("bridge_request_invalid", "Container may submit only a declared schedule slot")
        context = require_job(self.conn, job_id)
        delivery_key = digest([context["execution_id"], envelope])
        if delivery_key in self._delivered:
            result = self._delivered[delivery_key]
            backend.exchange_write(effect_id, result)
            return result
        result = self.invoke(**envelope, job_id=job_id)
        backend.exchange_write(effect_id, result)
        self._delivered[delivery_key] = result
        return result
