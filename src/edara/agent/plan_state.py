from __future__ import annotations

from typing import Mapping
from .contracts import NODE_STATE_TRANSITIONS, _created_at, _exact, _identifier, _revision, validate_plan_nodes
from .store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, StateReadView, StateRef, StateStoreError, StateUpdate

PLAN_SCHEMA = "edara.agent-plan-graph/v2"


HEADER_SCHEMA = "edara.agent-plan-header/v2"


NODE_SCHEMA = "edara.agent-plan-node/v2"


COLLECTIONS = frozenset({"plan", "plan_nodes"})


def validate_plan_header(value: object) -> dict[str, object]:
    item = _exact(value, {"schema_version", "plan_id", "revision", "created_at", "previous_state"}, "Plan header")
    if item["schema_version"] != HEADER_SCHEMA:
        raise StateStoreError("Unsupported plan header schema.")
    revision = _revision(item["revision"], "Plan revision")
    previous = item["previous_state"]
    if (revision == 1) != (previous is None):
        raise StateStoreError("Plan revision lacks its predecessor state.")
    return {"schema_version": HEADER_SCHEMA, "plan_id": _identifier(item["plan_id"], "Plan ID"),
            "revision": revision, "created_at": _created_at(item["created_at"], "Plan creation time"),
            "previous_state": None if previous is None else StateRef.parse(previous).as_dict()}


def validate_plan_node_record(value: object) -> dict[str, object]:
    item = _exact(value, {"schema_version", "node"}, "Plan node record")
    if item["schema_version"] != NODE_SCHEMA or not isinstance(item["node"], Mapping):
        raise StateStoreError("Unsupported plan node record.")
    # Full node and dependency validation occurs on the assembled graph, since
    # an individual node may depend on nodes already committed in this run.
    _identifier(item["node"].get("node_id"), "Plan node ID")
    return {"schema_version": NODE_SCHEMA, "node": dict(item["node"])}


PLAN_CODECS = (
    ObjectCodec("plan_header", HEADER_SCHEMA, validate_plan_header),
    ObjectCodec("plan_node", NODE_SCHEMA, validate_plan_node_record),
)


def validate_projected_plan(value: object) -> dict[str, object]:
    item = _exact(value, {"schema_version", "plan_id", "revision", "created_at", "previous_state",
                          "authority", "nodes"}, "Projected plan")
    if item["schema_version"] != PLAN_SCHEMA or item["authority"] != "agent":
        raise StateStoreError("Projected plan requires native Agent authority.")
    header = validate_plan_header({k: v for k, v in item.items() if k not in {"authority", "nodes"}}
                                  | {"schema_version": HEADER_SCHEMA})
    return {**header, "schema_version": PLAN_SCHEMA, "authority": "agent",
            "nodes": validate_plan_nodes(item["nodes"])}


def read_plan(view: StateReadView) -> dict[str, object] | None:
    header = view.get("plan", "current")
    if header is None:
        return None
    header = validate_plan_header(header)
    nodes = [validate_plan_node_record(view.read_object(ref))["node"]
             for _, ref in view.references("plan_nodes")]
    return {**header, "schema_version": PLAN_SCHEMA, "authority": "agent",
            "nodes": validate_plan_nodes(nodes)}


def validate_plan_transition(view: StateReadView, batch: CommitBatch) -> None:
    updates = [item for item in batch.updates if item.collection in COLLECTIONS]
    if not updates:
        return
    headers = [item for item in updates if item.collection == "plan"]
    if len(headers) != 1 or headers[0].key != "current" or headers[0].value.kind != "plan_header":
        raise StateStoreError("Plan change requires its single current header.")
    header = validate_plan_header(view.read_object(headers[0].value))
    prior = view.get("plan", "current")
    if prior is None:
        if header["revision"] != 1:
            raise StateStoreError("Initial plan revision must be one.")
    elif (header["plan_id"] != prior["plan_id"] or header["revision"] != prior["revision"] + 1
          or header["previous_state"] != view.state_ref.as_dict()):
        raise StateStoreError("Plan change does not extend the fixed source state.")
    nodes = {key: view.read_object(ref)["node"] for key, ref in view.references("plan_nodes")}
    changes = [item for item in updates if item.collection == "plan_nodes"]
    if not changes:
        raise StateStoreError("Plan revision must contain a node change.")
    for change in changes:
        if change.value.kind != "plan_node" or change.value.object_schema != NODE_SCHEMA:
            raise StateStoreError("Plan change contains another object kind.")
        node = validate_plan_node_record(view.read_object(change.value))["node"]
        if change.key != node["node_id"]:
            raise StateStoreError("Plan node key differs from its identity.")
        old = nodes.get(change.key)
        if old is None:
            if node.get("state") not in {"pending", "ready", "blocked"}:
                raise StateStoreError("A new node cannot claim execution-derived state.")
        else:
            if {k: v for k, v in node.items() if k != "state"} != {k: v for k, v in old.items() if k != "state"}:
                raise StateStoreError("Existing node identity or dependencies changed.")
            if node.get("state") not in NODE_STATE_TRANSITIONS[old["state"]]:
                raise StateStoreError("Plan node cannot be revived or rolled back.")
            if node == old:
                raise StateStoreError("Plan delta repeats an unchanged node.")
        nodes[change.key] = node
    validate_plan_nodes(list(nodes.values()))


def prepare_plan_updates(store: AgentStateStoreV2, *, expected_head: StateRef,
                         plan_id: str, nodes: list[dict[str, object]], created_at: str) -> tuple[StateUpdate, ...]:
    """Stage only changed nodes; the caller atomically commits them with its turn."""
    if validate_plan_transition not in store._validators.values():
        raise StateStoreError("The run lacks its plan transition validator.")
    nodes = validate_plan_nodes(nodes)
    view = store.view(expected_head)
    prior = read_plan(view)
    old = {} if prior is None else {item["node_id"]: item for item in prior["nodes"]}
    if not set(old) <= {item["node_id"] for item in nodes}:
        raise StateStoreError("Plan change cannot remove historical nodes.")
    changed = [node for node in nodes if node != old.get(node["node_id"])]
    if not changed:
        return ()
    header = {"schema_version": HEADER_SCHEMA, "plan_id": plan_id,
              "revision": 1 if prior is None else prior["revision"] + 1, "created_at": created_at,
              "previous_state": None if prior is None else expected_head.as_dict()}
    updates = [StateUpdate("plan", "current", store.put_object("plan_header", header))]
    for node in changed:
        ref = store.put_object("plan_node", {"schema_version": NODE_SCHEMA, "node": node})
        updates.append(StateUpdate("plan_nodes", node["node_id"], ref))
    return tuple(updates)
