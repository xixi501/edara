from __future__ import annotations

from .skill_contracts import SKILL_INVOCATION_V2_SCHEMA, build_observation, validate_observation, validate_skill_invocation, validate_skill_result, validate_skill_spec
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef, StateReadView, StateStoreError, StateUpdate

PREPARED_SCHEMA = "edara.agent-prepared-skill/v2"


EXECUTION_SCHEMA = "edara.agent-skill-execution/v2"


def validate_prepared_skill(value):
    if not isinstance(value, dict) or set(value) != {"schema_version", "node_ref", "skill_spec", "invocation"}:
        raise StateStoreError("Prepared Skill fields differ.")
    if value["schema_version"] != PREPARED_SCHEMA:
        raise StateStoreError("Unsupported prepared Skill version.")
    node = ObjectRef.parse(value["node_ref"])
    if node.kind != "plan_node":
        raise StateStoreError("Prepared Skill lacks its plan node.")
    spec = validate_skill_spec(value["skill_spec"])
    call = validate_skill_invocation(value["invocation"], skill_spec=spec)
    if call["schema_version"] != SKILL_INVOCATION_V2_SCHEMA:
        raise StateStoreError("Native execution requires a v2 SkillInvocation.")
    return {"schema_version": PREPARED_SCHEMA, "node_ref": node.as_dict(), "skill_spec": spec, "invocation": call}


def validate_execution_record(value):
    if not isinstance(value, dict) or set(value) != {"schema_version", "prepared_ref", "skill_result", "observation"}:
        raise StateStoreError("Skill execution fields differ.")
    if value["schema_version"] != EXECUTION_SCHEMA:
        raise StateStoreError("Unsupported Skill execution version.")
    prepared = ObjectRef.parse(value["prepared_ref"])
    if prepared.kind != "prepared_skill" or prepared.object_schema != PREPARED_SCHEMA:
        raise StateStoreError("Execution requires its prepared Skill identity.")
    if not isinstance(value["skill_result"], dict) or not isinstance(value["observation"], dict):
        raise StateStoreError("Execution lacks its result and observation.")
    return value


EXECUTION_CODECS = (
    ObjectCodec("prepared_skill", PREPARED_SCHEMA, validate_prepared_skill, "artifact_json"),
    ObjectCodec("skill_execution", EXECUTION_SCHEMA, validate_execution_record, "artifact_json"),
)


def validate_execution_transition(view: StateReadView, batch: CommitBatch) -> None:
    updates = [u for u in batch.updates if u.collection in {"skill_invocations", "executions"}]
    if not updates:
        return
    if len(updates) != 1:
        raise StateStoreError("Preparation and execution are separate persistent boundaries.")
    update = updates[0]
    if view.reference(update.collection, update.key) is not None:
        raise StateStoreError("Prepared Skills and results cannot be overwritten or committed twice.")
    if update.collection == "skill_invocations":
        pending = {key for key, _ in view.references("skill_invocations")} - {key for key, _ in view.references("executions")}
        from .engineering_repair import superseded_invocations
        from .review_trial_closure import closed_invocations
        from .preparation_holds import held_invocations
        pending -= superseded_invocations(view) | closed_invocations(view) | held_invocations(view)
        if pending:
            raise StateStoreError("Resume the pending Skill before preparing another execution.")
        if update.value.kind != "prepared_skill":
            raise StateStoreError("Preparation contains another object kind.")
        prepared = validate_prepared_skill(view.read_object(update.value))
        from .stage_checkpoints import continued_skill_specs
        frozen = continued_skill_specs(view)
        if frozen is not None and prepared['skill_spec'] not in frozen:
            raise StateStoreError('Prepared Skill differs from the frozen continuation registry.')
        call = prepared["invocation"]
        if call["source_state_ref"] != view.state_ref.as_dict():
            raise StateStoreError("Skill preparation uses another source state.")
        node_ref = view.reference("plan_nodes", call["plan_node_id"])
        if node_ref is None or node_ref.as_dict() != prepared["node_ref"]:
            raise StateStoreError("Skill preparation uses another plan node version.")
        node = view.read_object(node_ref)["node"]
        if node["state"] != "ready" or node["capability_id"] != call["capability_id"]:
            raise StateStoreError("Skill is not the ready node's capability.")
    else:
        if update.value.kind != "skill_execution":
            raise StateStoreError("Execution contains another object kind.")
        from .preparation_holds import held_invocations
        if update.key in held_invocations(view):
            raise StateStoreError("Held preparation cannot commit a downstream execution.")
        execution = validate_execution_record(view.read_object(update.value))
        prepared_ref = ObjectRef.parse(execution["prepared_ref"])
        if view.reference("skill_invocations", update.key) != prepared_ref:
            raise StateStoreError("Execution has no matching durable preparation.")
        prepared = validate_prepared_skill(view.read_object(prepared_ref))
        call, spec = prepared["invocation"], prepared["skill_spec"]
        if view.reference("plan_nodes", call["plan_node_id"]) != ObjectRef.parse(prepared["node_ref"]):
            raise StateStoreError("The prepared plan node changed before execution commit.")
        result = validate_skill_result(execution["skill_result"], skill_spec=spec, invocation=call)
        validate_observation(execution["observation"], skill_spec=spec, invocation=call, skill_result=result)
        outputs = {ref.sha256 for ref in batch.audit_refs}
        if not set(result["output_artifact_sha256"]) <= outputs:
            raise StateStoreError("Execution omits its output artifacts from the commit.")
    if update.key != call["invocation_id"]:
        raise StateStoreError("Execution key differs from its invocation identity.")


def read_skill_execution(view: StateReadView, ref: ObjectRef) -> dict[str, object]:
    execution = validate_execution_record(view.read_object(ref))
    prepared = validate_prepared_skill(view.read_object(ObjectRef.parse(execution["prepared_ref"])))
    spec, call = prepared["skill_spec"], prepared["invocation"]
    result = validate_skill_result(execution["skill_result"], skill_spec=spec, invocation=call)
    observation = validate_observation(execution["observation"], skill_spec=spec, invocation=call, skill_result=result)
    return {"skill_spec": spec, "skill_invocation": call, "skill_result": result, "observation": observation}


def read_skill_executions(view: StateReadView) -> list[dict[str, object]]:
    history = [read_skill_execution(view, ref) for _, ref in view.references("executions")]
    return sorted(history, key=lambda item: item["skill_invocation"]["source_state_ref"]["sequence"])


def prepare_skill(store: AgentStateStoreV2, *, skill_spec, invocation, turn_id: str | None = None) -> ObjectRef:
    if validate_execution_transition not in store._validators.values():
        raise StateStoreError("The run lacks its execution transition validator.")
    spec = validate_skill_spec(skill_spec)
    call = validate_skill_invocation(invocation, skill_spec=spec)
    view = store.view()
    existing = view.reference("skill_invocations", call["invocation_id"])
    if existing is not None:
        saved = validate_prepared_skill(view.read_object(existing))
        if saved["skill_spec"] != spec or saved["invocation"] != call:
            raise StateStoreError("Prepared Skill identity differs.")
        if turn_id is not None and view.reference("turn_invocations", turn_id) != existing:
            raise StateStoreError("Prepared Skill belongs to another turn decision.")
        return existing
    node_ref = view.reference("plan_nodes", call["plan_node_id"])
    if node_ref is None:
        raise StateStoreError("Skill preparation lacks its plan node.")
    ref = store.put_object("prepared_skill", {"schema_version": PREPARED_SCHEMA, "node_ref": node_ref.as_dict(),
                                              "skill_spec": spec, "invocation": call})
    bindings = () if turn_id is None else (StateUpdate("turn_invocations", turn_id, ref),)
    store.commit(view.state_ref, CommitBatch((StateUpdate("skill_invocations", call["invocation_id"], ref), *bindings),
                                            reason="skill_prepared"))
    return ref


def prepare_skill_execution_batch(store: AgentStateStoreV2, *, prepared_ref: ObjectRef, result,
                                  updates=(), audit_refs=()) -> CommitBatch:
    """Stage a result for one atomic commit, optionally with model-call consumption."""
    if validate_execution_transition not in store._validators.values():
        raise StateStoreError("The run lacks its execution transition validator.")
    prepared = validate_prepared_skill(store.read_object(prepared_ref))
    spec, call = prepared["skill_spec"], prepared["invocation"]
    result = validate_skill_result(result, skill_spec=spec, invocation=call)
    observation = build_observation(skill_spec=spec, invocation=call, skill_result=result, created_at=result["created_at"])
    ref = store.put_object("skill_execution", {"schema_version": EXECUTION_SCHEMA, "prepared_ref": prepared_ref.as_dict(),
                                               "skill_result": result, "observation": observation})
    outputs = {ref.sha256: ref for ref in audit_refs}
    outputs.update({sha: store.object_ref(sha) for sha in result["output_artifact_sha256"]})
    outcomes = tuple(StateUpdate("turn_outcomes", key, ref) for key, saved in store.view().references("turn_invocations")
                     if saved == prepared_ref)
    return CommitBatch(
        (*updates, StateUpdate("executions", call["invocation_id"], ref), *outcomes), tuple(outputs.values()), reason="skill_executed")


def commit_skill_execution(store: AgentStateStoreV2, *, prepared_ref: ObjectRef, result,
                           expected_head, updates=(), audit_refs=()):
    batch = prepare_skill_execution_batch(store, prepared_ref=prepared_ref, result=result,
                                          updates=updates, audit_refs=audit_refs)
    return store.commit(expected_head, batch)
