"""Native source Evidence: execution-derived versions, never model-written authority."""
from __future__ import annotations

import json
from .contracts import _created_at, _identifier, _revision
from .model_budget_state import read_model_authorization
from .plan_state import read_plan
from .research_contracts import validate_research_model_call
from .research_evidence_contracts import (
    validate_evidence_relation, validate_evidence_statement, validate_evidence_query_plan,
    validate_research_artifact_collection, validate_technical_atom_set,
    validate_parsed_paper, validate_source_chunk_index,
)
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .task_state import read_task_root

EVIDENCE_SCHEMA = "edara.agent-evidence/v2"
RELATION_CAPABILITY = "evidence.relation.review"
_BINDINGS = {"statement", "atom_set", "query_plan", "reviewer_receipt", "source_objects"}


def validate_source_evidence(value):
    fields = {"schema_version", "evidence_id", "revision", "previous_revision", "created_at",
              "artifact", "source_attempt", "source_state_ref", "target_atom_id", "bindings",
              "dependency_node_ids", "status", "reason_code", "invalidation_trigger"}
    if not isinstance(value, dict) or set(value) != fields or value["schema_version"] != EVIDENCE_SCHEMA:
        raise StateStoreError("Native Evidence fields or schema differ.")
    state = StateRef.parse(value["source_state_ref"])
    artifact = ObjectRef.parse(value["artifact"])
    attempt = ObjectRef.parse(value["source_attempt"])
    if artifact.kind != "research_artifact" or attempt.kind != "action_attempt":
        raise StateStoreError("Evidence requires its relation and native attempt.")
    _created_at(value["created_at"], "Evidence time")
    _identifier(value["target_atom_id"], "Evidence atom")
    revision = _revision(value["revision"], "Evidence revision")
    bindings = value["bindings"]
    if not isinstance(bindings, dict) or set(bindings) != _BINDINGS or not isinstance(bindings["source_objects"], list):
        raise StateStoreError("Evidence source bindings differ.")
    refs = [artifact, attempt, *(ObjectRef.parse(bindings[k]) for k in _BINDINGS - {"source_objects"}),
            *(ObjectRef.parse(ref) for ref in bindings["source_objects"])]
    nodes = value["dependency_node_ids"]
    if not isinstance(nodes, list) or not nodes or nodes != sorted(set(nodes)):
        raise StateStoreError("Evidence requires ordered dependency nodes.")
    for node in nodes:
        _identifier(node, "Evidence dependency")
    if value["status"] == "active":
        if revision != 1 or any(value[k] is not None for k in ("previous_revision", "reason_code", "invalidation_trigger")):
            raise StateStoreError("Active Evidence must be its original version.")
    elif value["status"] == "invalidated":
        if revision != 2:
            raise StateStoreError("Evidence can only append its invalidation version.")
        previous, trigger = ObjectRef.parse(value["previous_revision"]), ObjectRef.parse(value["invalidation_trigger"])
        if previous.kind != "evidence" or trigger.kind not in {
            "action_attempt",
            "plan_header",
        }:
            raise StateStoreError("Evidence invalidation lacks its predecessor and cause.")
        refs.extend((previous, trigger))
        _identifier(value["reason_code"], "Evidence invalidation reason")
    else:
        raise StateStoreError("Evidence status is invalid.")
    if any(ref.run_id != state.run_id for ref in refs):
        raise StateStoreError("Evidence crosses run identity.")
    identity = {"run_id": state.run_id, "artifact": artifact.as_dict(), "source_attempt": attempt.as_dict()}
    if value["evidence_id"] != "evidence-" + digest(identity):
        raise StateStoreError("Evidence identity differs from its source attempt.")
    return value


EVIDENCE_CODEC = ObjectCodec("evidence", EVIDENCE_SCHEMA, validate_source_evidence, "artifact_json")


def _materials(view, extra=()):
    refs = {ref.sha256: ref for _, ref in view.references("research_artifacts")}
    for ref in extra:
        if ref.kind in {"research_artifact", "research_text", "research_pdf"}:
            refs[ref.sha256] = ref

    def get(sha, *, binary=False):
        ref = refs.get(sha)
        if ref is None:
            raise StateStoreError("Evidence source is outside the fixed committed materials.")
        return ref, view.read_blob(ref) if binary else view.read_object(ref)
    return get


def _source_objects(get, *, parsed_sha, candidate_id, chunk_id, quote, start=None, end=None):
    paper_ref, value = get(parsed_sha)
    paper = validate_parsed_paper(value)
    if paper["status"] != "parsed" or paper["candidate_id"] != candidate_id:
        raise StateStoreError("Evidence parsed source belongs to another candidate.")
    chunk_ref, value = get(paper["chunk_index_sha256"])
    index = validate_source_chunk_index(value)
    pdf_ref, _ = get(paper["pdf_sha256"], binary=True)
    text_ref, raw = get(paper["document_text_sha256"], binary=True)
    if (index["candidate_id"] != candidate_id or index["pdf_sha256"] != pdf_ref.sha256
            or index["document_text_sha256"] != text_ref.sha256):
        raise StateStoreError("Evidence parsed paper and chunk index are cross-bound.")
    text = raw.decode("utf-8")
    chunks = [item for item in index["chunks"] if item["chunk_id"] == chunk_id]
    if len(chunks) != 1:
        raise StateStoreError("Evidence source chunk is absent.")
    chunk = chunks[0]
    if text[chunk["char_start"]:chunk["char_end"]] != chunk["text"] or quote not in chunk["text"]:
        raise StateStoreError("Evidence quote differs from its original source chunk.")
    if start is not None and (not chunk["char_start"] <= start < end <= chunk["char_end"] or text[start:end] != quote):
        raise StateStoreError("Evidence quote offsets differ from the original source.")
    return (paper_ref, chunk_ref, pdf_ref, text_ref)


def _review_response(view, execution, relation, receipt, batch, *, require_consumption):
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256

    prepared = view.read_object(ObjectRef.parse(execution["prepared_ref"]))
    invocation = prepared["invocation"]["invocation_id"]
    identity = relation["reviewer_identity"]
    root = read_task_root(view)
    authorization = read_model_authorization(view, root)
    reviewer = authorization["roles"].get("scientific_reviewer")
    if reviewer is None or reviewer["identity"] != identity:
        raise StateStoreError("Evidence reviewer differs from the frozen authorization.")
    for other in (root["policy_identity"], root["reviewer_identity"]):
        if all(other[key] == identity[key] for key in ("model_id", "provider_endpoint_id")):
            raise StateStoreError("Evidence scientific reviewer is not independent.")
    matches = []
    calls = [u.value for u in batch.updates if u.collection == "model_calls"] if require_consumption else [ref for _, ref in view.references("model_calls")]
    for ref in calls:
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call["request_ref"]))
        context = view.read_object(ObjectRef.parse(request["context_ref"]))
        if (request["operation_id"].startswith(invocation + ":model:")
                and context["role"] == "scientific_reviewer" and request["model_identity"] == identity
                and call["phase"] == ("committed" if require_consumption else "received")
                and receipt["request_sha256"] == research_request_sha256(identity, request["messages"])):
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call["response_ref"])),
                                                  model_id=identity["model_id"], usage=call["usage"], view=view)
            from .output_composition import effective_payload
            matches.append(effective_payload(view,call['call_id'],batch.audit_refs))
    if len(matches) != 1:
        raise StateStoreError("Evidence lacks its atomic reviewer response consumption.")
    assessment = {k: v for k, v in relation.items()
                  if k not in {"schema_version", "relation_id", "reviewer_identity", "reviewer_receipt_sha256"}}
    if matches[0].get("relations", []).count(assessment) != 1:
        raise StateStoreError("Evidence relation differs from the original reviewer response.")


def _derive_sources(view, batch, execution_ref, attempt_ref, *, require_consumption):
    execution = view.read_object(execution_ref)
    prepared = view.read_object(ObjectRef.parse(execution["prepared_ref"]))
    call, result = prepared["invocation"], execution["skill_result"]
    if call["capability_id"] != RELATION_CAPABILITY or result['status'] != 'completed':
        return []
    attempt = view.read_object(attempt_ref)
    outputs = set(result["output_artifact_sha256"])
    get = _materials(view, (ref for ref in batch.audit_refs if ref.sha256 in outputs))
    _, index_value = get(result["outputs"]["relation_index_sha256"])
    index = validate_research_artifact_collection(index_value)
    if index["collection_kind"] != "evidence_relations" or index["source_sha256"] != call["inputs"]["statement_index_sha256"]:
        raise StateStoreError("Evidence relation collection differs from the invocation.")
    _, statement_index = get(call["inputs"]["statement_index_sha256"])
    statement_index = validate_research_artifact_collection(statement_index)
    atom_ref, atom_set = get(call["inputs"]["atom_set_sha256"])
    atoms = {item["atom_id"]: item for item in validate_technical_atom_set(atom_set)["atoms"]}
    query_ref, query = get(call["inputs"]["evidence_plan_sha256"])
    query = validate_evidence_query_plan(query)
    nodes = {node["node_id"]: node for node in read_plan(view)["nodes"]}
    dependencies = {call["plan_node_id"]}
    while True:
        expanded = dependencies | {dep for key in dependencies for dep in nodes[key]["dependencies"]}
        if expanded == dependencies:
            break
        dependencies = expanded
    if any(nodes[key]["state"] in {"invalidated", "superseded", "failed"} for key in dependencies):
        raise StateStoreError("Evidence depends on inactive research work.")
    available_sources = set()
    for _, ref in view.references("executions"):
        prior = view.read_object(ref)
        preparation = view.read_object(ObjectRef.parse(prior["prepared_ref"]))
        if (preparation["invocation"]["plan_node_id"] in dependencies
                and prior["skill_result"]["status"] == "completed"):
            available_sources.update(prior["skill_result"]["output_artifact_sha256"])
    records = []
    for sha in index["items"]:
        if sha not in outputs:
            raise StateStoreError("Evidence relation is not this execution's output.")
        relation_ref, relation = get(sha)
        relation = validate_evidence_relation(relation)
        if relation["status"] != "accepted":
            continue
        if attempt["result"]["state"] != "completed":
            raise StateStoreError("Evidence source attempt did not complete.")
        if relation["statement_sha256"] not in statement_index["items"] or relation["target_atom_id"] not in atoms:
            raise StateStoreError("Evidence source or atom was not supplied to review.")
        atom = atoms[relation["target_atom_id"]]
        if atom["atom_id"] not in {need["atom_id"] for need in query["needs"]}:
            raise StateStoreError("Evidence atom is outside the research query scope.")
        statement_ref, value = get(relation["statement_sha256"])
        statement = validate_evidence_statement(value)
        receipt_ref, value = get(relation["reviewer_receipt_sha256"])
        receipt = validate_research_model_call(value)
        if receipt_ref.sha256 not in outputs or receipt["role"] != "research_reviewer":
            raise StateStoreError("Evidence reviewer receipt is not its execution output.")
        _review_response(view, execution, relation, receipt, batch, require_consumption=require_consumption)
        sources = _source_objects(get, parsed_sha=statement["parsed_paper_sha256"],
            candidate_id=statement["candidate_id"], chunk_id=statement["chunk_id"], quote=statement["exact_quote"],
            start=statement["char_start"], end=statement["char_end"])
        if sources[-1].sha256 != statement["document_text_sha256"]:
            raise StateStoreError("Evidence statement document differs from its parsed source.")
        sources += _source_objects(get, parsed_sha=atom["parsed_paper_sha256"],
            candidate_id=atom["candidate_id"], chunk_id=atom["chunk_id"], quote=atom["technical_atom"]["source_clause"])
        required_sources = {ref.sha256 for ref in (*sources, statement_ref, atom_ref, query_ref)}
        from .research_checkpoint import checkpoint_artifact_sha256s

        imported_sources = checkpoint_artifact_sha256s(
            view, plan_node_id=call["plan_node_id"]
        )
        if not required_sources <= available_sources | imported_sources:
            raise StateStoreError(
                "Evidence materials lack execution provenance in the declared "
                "dependencies: "
                + ",".join(sorted(required_sources - available_sources - imported_sources))
            )
        identity = {"run_id": view.state_ref.run_id, "artifact": relation_ref.as_dict(), "source_attempt": attempt_ref.as_dict()}
        record = dict(schema_version=EVIDENCE_SCHEMA, evidence_id="evidence-" + digest(identity), revision=1,
            previous_revision=None, created_at=result["created_at"], **{k: v for k, v in identity.items() if k != "run_id"},
            source_state_ref=call["source_state_ref"], target_atom_id=atom["atom_id"],
            bindings={"statement": statement_ref.as_dict(), "atom_set": atom_ref.as_dict(), "query_plan": query_ref.as_dict(),
                      "reviewer_receipt": receipt_ref.as_dict(), "source_objects": [ref.as_dict() for ref in sorted(set(sources), key=lambda r: r.sha256)]},
            dependency_node_ids=sorted(dependencies), status="active", reason_code=None, invalidation_trigger=None)
        records.append(validate_source_evidence(record))
    if len(records) != result["outputs"]["accepted_count"]:
        raise StateStoreError("Evidence accepted count differs from reviewed relations.")
    return records


def derive_evidence_updates(view, batch, *, require_consumption=True):
    executions = [u.value for u in batch.updates if u.collection == "executions"]
    attempts = [u.value for u in batch.updates if u.collection == "action_attempts"]
    changes = {}
    if executions and attempts:
        if len(executions) != 1 or len(attempts) != 1:
            raise StateStoreError("Evidence requires one sibling execution and attempt.")
        for record in _derive_sources(view, batch, executions[0], attempts[0], require_consumption=require_consumption):
            if view.reference("evidence", record["evidence_id"]) is not None:
                raise StateStoreError("Evidence source attempt has already been recorded.")
            changes[record["evidence_id"]] = record
    retired = {u.key for u in batch.updates if u.collection == "plan_nodes"
               and view.read_object(u.value)["node"]["state"] in {"invalidated", "superseded"}}
    if any(retired.intersection(record["dependency_node_ids"]) for record in changes.values()):
        raise StateStoreError("New Evidence cannot depend on work retired in the same transaction.")
    for key, ref in view.references("evidence"):
        record = validate_source_evidence(view.read_object(ref))
        if record["status"] != "active" or not retired.intersection(record["dependency_node_ids"]):
            continue
        if attempts or executions:
            if len(attempts) != 1 or len(executions) != 1:
                raise StateStoreError("Evidence invalidation requires its atomic triggering execution.")
            trigger_ref = attempts[0]
        else:
            headers = [
                update.value
                for update in batch.updates
                if update.collection == "plan"
            ]
            if len(headers) != 1:
                raise StateStoreError(
                    "Evidence invalidation requires its atomic triggering execution or plan revision."
                )
            trigger_ref = headers[0]
        trigger = view.read_object(trigger_ref)
        changes[key] = validate_source_evidence(dict(record, revision=2, previous_revision=ref.as_dict(),
            status="invalidated", reason_code="source_dependency_retired",
            invalidation_trigger=trigger_ref.as_dict(),
            created_at=trigger["created_at"]))
    return changes


def validate_evidence_transition(view, batch):
    expected = derive_evidence_updates(view, batch)
    actual = [u for u in batch.updates if u.collection == "evidence"]
    if {u.key for u in actual} != set(expected):
        raise StateStoreError("Evidence updates differ from the required execution-derived set.")
    for update in actual:
        if update.value.kind != "evidence" or view.read_object(update.value) != expected[update.key]:
            raise StateStoreError("Evidence version differs from its source or invalidation cause.")


def prepare_evidence_updates(store, batch):
    view = store.view(staged_refs=(*(u.value for u in batch.updates), *batch.audit_refs))
    expected = derive_evidence_updates(view, batch, require_consumption=False)
    return tuple(StateUpdate("evidence", key, store.put_object("evidence", record)) for key, record in sorted(expected.items()))


def read_evidence(view, *, target_atom_id=None, include_invalidated=False):
    """Read only this fixed state's set; use store.view(old_ref) for history."""
    result = []
    for key, ref in view.references("evidence"):
        record = validate_source_evidence(view.read_object(ref))
        if key != record["evidence_id"] or StateRef.parse(record["source_state_ref"]).run_id != view.state_ref.run_id:
            raise StateStoreError("Evidence lookup identity differs.")
        if target_atom_id is not None and record["target_atom_id"] != target_atom_id:
            continue
        if not include_invalidated and record["status"] != "active":
            continue
        for field in ("artifact", "source_attempt"):
            view.read_object(ObjectRef.parse(record[field]))
        for field, binding in record["bindings"].items():
            for value in binding if field == "source_objects" else [binding]:
                ref = ObjectRef.parse(value)
                (view.read_blob if ref.kind in {"research_pdf", "research_text"} else view.read_object)(ref)
        if record["status"] == "active" and any(view.get("plan_nodes", key)["node"]["state"] in {"invalidated", "superseded"}
                                                  for key in record["dependency_node_ids"]):
            raise StateStoreError("Active Evidence depends on retired work.")
        result.append(record)
    return result
