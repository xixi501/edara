from __future__ import annotations

from typing import Mapping
from .kernel_contracts import _validate_task_root_fields, derive_task_id
from .research_evidence_skills import RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef, StateReadView, StateStoreError, StateUpdate

TASK_SCHEMA = "edara.agent-task-root/v2"


CAPSULE_SCHEMA = "edara.agent-run-capsule/v1"


CAPSULE_FIELDS = ("prompt_capsule", "config_capsule", "budget_capsule", "kernel_capsule",
                  "skill_capsule", "evaluator_capsule")


def _capsule_ref(value: object, context: str) -> dict[str, object]:
    ref = ObjectRef.parse(value)
    if ref.kind != "run_capsule" or ref.object_schema != CAPSULE_SCHEMA:
        raise StateStoreError(f"{context} requires a native run capsule.")
    return ref.as_dict()


def _input_refs(value: object, context: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise StateStoreError(f"{context} must be a list.")
    refs = [ObjectRef.parse(item) for item in value]
    if any(ref.kind != "research_artifact" or ref.object_schema not in {
            RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3} for ref in refs):
        raise StateStoreError("Native research input requires a captured topic.")
    if len({ref.sha256 for ref in refs}) != len(refs):
        raise StateStoreError("Native research inputs are duplicated.")
    return [ref.as_dict() for ref in sorted(refs, key=lambda ref: ref.sha256)]


def validate_task_root_v2(value: object) -> dict[str, object]:
    root = _validate_task_root_fields(value, schema=TASK_SCHEMA, capsule_ref=_capsule_ref, input_refs=_input_refs)
    if len({ref.run_id for ref in task_references(root)}) != 1:
        raise StateStoreError("Task authority references more than one run.")
    return root


def task_references(root: Mapping[str, object]) -> tuple[ObjectRef, ...]:
    return tuple(ObjectRef.parse(item) for item in
                 [*(root[field] for field in CAPSULE_FIELDS), *root["initial_input_capsules"]])


def _capsule_bytes(value: object) -> bytes:
    if not isinstance(value, bytes) or not value:
        raise StateStoreError("Run capsule bytes must be nonempty.")
    return value


TASK_CODECS = (
    ObjectCodec("task_root", TASK_SCHEMA, validate_task_root_v2, "artifact_json"),
    ObjectCodec("run_capsule", CAPSULE_SCHEMA, _capsule_bytes, "bytes"),
)


def read_task_root(view: StateReadView) -> dict[str, object]:
    root = view.get("task", "root")
    if root is None:
        raise StateStoreError("Native run lacks its immutable task authority.")
    return validate_task_root_v2(root)


def validate_task_transition(view: StateReadView, batch: CommitBatch) -> None:
    task_updates = [update for update in batch.updates if update.collection == "task"]
    if task_updates:
        if (view.state_ref.sequence != 0 or len(task_updates) != 1 or task_updates[0].key != "root"
                or task_updates[0].value.kind != "task_root"):
            raise StateStoreError("Task authority must be initialized once at the first commit.")
        root = validate_task_root_v2(view.read_object(task_updates[0].value))
        refs = task_references(root)
        for ref in refs:
            if ref.run_id != view.state_ref.run_id:
                raise StateStoreError("Task authority belongs to another run.")
            if ref.kind == "run_capsule":
                view.read_blob(ref)
            else:
                view.read_object(ref)
        if root["permission_ceiling"]["model_calls"]:
            from .model_budget_state import read_model_authorization

            read_model_authorization(view, root)
        expected = {("task", "root"): task_updates[0].value}
        expected.update({("inputs" if ref.kind == "research_artifact" else "run_capsules", ref.sha256): ref for ref in refs})
        if {(u.collection, u.key): u.value for u in batch.updates} != expected:
            raise StateStoreError("Task initialization must capture only its declared inputs and root.")
        return
    root = read_task_root(view)
    from .stage_checkpoints import validate_continuation_transition
    validate_continuation_transition(view, batch)
    if any(update.collection in {"inputs", "run_capsules"} for update in batch.updates):
        raise StateStoreError("Captured task inputs cannot change after initialization.")
    from .preparation_authority import capabilities
    allowed_capabilities = capabilities(view)
    nodes = {key for key, _ in view.references("plan_nodes")}
    for update in batch.updates:
        if update.collection == "plan":
            if view.read_object(update.value)["plan_id"] != "plan-" + root["task_id"].removeprefix("task-"):
                raise StateStoreError("Plan identity differs from its immutable task.")
        elif update.collection == "plan_nodes":
            node = view.read_object(update.value)["node"]
            if node["capability_id"] not in allowed_capabilities:
                raise StateStoreError("Plan capability exceeds the task allowlist.")
            nodes.add(update.key)
        elif update.collection == "skill_invocations":
            invocation = view.read_object(update.value)["invocation"]
            if invocation["capability_id"] not in allowed_capabilities:
                raise StateStoreError("Skill capability exceeds the task allowlist.")
            if any(not root["permission_ceiling"].get(permission, False)
                   for permission in invocation["granted_permissions"]):
                raise StateStoreError("Skill permission exceeds the task ceiling.")
        elif update.collection == "model_calls":
            call = view.read_object(update.value)
            if call["phase"] == "prepared":
                if not root["permission_ceiling"]["model_calls"]:
                    raise StateStoreError("Task does not authorize model calls.")
                from .model_capacity import cost_only
                if (not cost_only(view)
                        and len(view.references("model_calls")) >= root["hard_budget"]["max_model_calls"]):
                    raise StateStoreError("Task model-call budget is exhausted.")
    if len(nodes) > root["hard_budget"]["max_plan_nodes"]:
        raise StateStoreError("Task plan-node budget is exhausted.")


def initialize_task(store: AgentStateStoreV2, payload: Mapping[str, object]):
    if validate_task_transition not in store._validators.values():
        raise StateStoreError("The run lacks its task authority validator.")
    root = dict(payload) | {"schema_version": TASK_SCHEMA}
    root["task_id"] = derive_task_id(root)
    root = validate_task_root_v2(root)
    if root["permission_ceiling"]["model_calls"]:
        from .model_budget_state import validate_model_budget_transition

        if validate_model_budget_transition not in store._validators.values():
            raise StateStoreError("The run lacks its model budget validator.")
    ref = store.put_object("task_root", root)
    refs = task_references(root)
    updates = (StateUpdate("task", "root", ref),
               *(StateUpdate("inputs" if item.kind == "research_artifact" else "run_capsules", item.sha256, item)
                 for item in {ref.sha256: ref for ref in refs}.values()))
    return store.commit(store.head(), CommitBatch(updates, refs, reason="task_initialized"))
