"""Deterministic rules for promoting supplemental literature."""
from __future__ import annotations

from typing import Iterable, Mapping

from edara.errors import ArtifactValidationError
from .store_v2 import StateStoreError


class SupplementStateError(StateStoreError):
    """An active supplement could not read or commit its bound state."""


class _SupplementNotApplicable:
    pass


NOT_APPLICABLE = _SupplementNotApplicable()


TERMINAL_FAILURES = frozenset(
    {
        "inconclusive_provider",
        "no_seed_found",
        "no_relevant_candidate",
        "partial_fulltext_unavailable",
        "plan_error",
    }
)


def promotion_scope(review: Mapping[str, object], *, requested: str) -> str:
    """Return the only scope a screened candidate may receive.

    Metadata and triage records remain outside the evidence graph.  A source
    bound promotion requires an accepted screening verdict and an available
    full-text route; support-only material is explicitly proxy-scoped.
    """
    verdict = str(review.get("verdict", ""))
    if requested == "triage" or verdict == "rejected":
        return "triage"
    if verdict == "support_only":
        return "proxy"
    if verdict == "accepted" and requested == "evidence":
        locations = review.get("access_locations")
        if not isinstance(locations, list) or not locations:
            raise ArtifactValidationError("Evidence promotion requires a full-text route.")
        return "evidence"
    if requested == "identity":
        return "identity"
    raise ArtifactValidationError("Supplemental candidate cannot be promoted.")


def gap_status_after_attempt(*, candidate_count: int, unavailable_count: int) -> str:
    if candidate_count > 0:
        return "candidates_found"
    if unavailable_count > 0:
        return "inconclusive_provider"
    return "no_seed_found"


def can_close_gap(status: str, *, atoms_reviewed: bool, relations_reviewed: bool) -> bool:
    return status == "evidence_reviewed" and atoms_reviewed and relations_reviewed


def downstream_recompute_required(*, old_gap_status: str, new_gap_status: str) -> bool:
    """Only a scientific status change invalidates dependent downstream nodes."""
    return old_gap_status != new_gap_status and (
        old_gap_status in TERMINAL_FAILURES
        or new_gap_status in TERMINAL_FAILURES
        or new_gap_status in {"evidence_reviewed", "closed"}
    )


def transition_state(
    state: Mapping[str, object],
    *,
    status: str,
    candidate_ids: Iterable[str] | None = None,
    evidence_candidate_ids: Iterable[str] | None = None,
    failure_class: str | None = None,
) -> dict[str, object]:
    """Return an append-only state transition without changing its identity.

    The caller persists the returned object as a new artifact.  Keeping the
    request and gap bindings unchanged makes resume idempotent and lets a
    reviewer compare every state revision without mutating the old graph.
    """
    from .research_evidence_contracts import (
        SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA,
        build_supplement_retrieval_state,
        build_supplement_retrieval_state_v2,
    )

    candidates = list(state.get("candidate_ids", [])) if candidate_ids is None else list(candidate_ids)
    evidence = (
        list(state.get("evidence_candidate_ids", []))
        if evidence_candidate_ids is None
        else list(evidence_candidate_ids)
    )
    failure = failure_class
    if status in TERMINAL_FAILURES and failure is None:
        failure = status
    if status not in TERMINAL_FAILURES:
        failure = None
    builder = (build_supplement_retrieval_state_v2
               if state.get("schema_version") == SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA
               else build_supplement_retrieval_state)
    fields = dict(
        gap_id=str(state["gap_id"]),
        request_sha256=str(state["request_sha256"]),
        status=status,
        candidate_ids=sorted(set(str(item) for item in candidates)),
        evidence_candidate_ids=sorted(set(str(item) for item in evidence)),
        failure_class=failure,
    )
    if builder is build_supplement_retrieval_state_v2:
        fields["source_state_ref"] = state["source_state_ref"]
    return builder(**fields)


def fulltext_status(
    *,
    evidence_candidate_ids: Iterable[str],
    acquired_candidate_ids: Iterable[str],
    attempted_candidate_ids: Iterable[str],
) -> tuple[str, str | None]:
    """Classify bounded full-text acquisition for a supplement."""
    required = set(str(item) for item in evidence_candidate_ids)
    acquired = set(str(item) for item in acquired_candidate_ids)
    attempted = set(str(item) for item in attempted_candidate_ids)
    if required and required <= acquired:
        return "evidence_pending", None
    if required & attempted or required:
        return "partial_fulltext_unavailable", "fulltext_unavailable"
    return "no_relevant_candidate", "no_relevant_candidate"


def latest_state(workspace, *, request_id, reference=None):
    """Read exactly one request cursor from the requested committed view."""
    from .store_v2 import ObjectRef
    from .research_evidence_contracts import (
        validate_supplement_retrieval_state_v2, validate_supplement_request_cursor,
        validate_literature_retrieval_request_v2,
    )

    view = workspace.store.view(reference)
    cursor = view.get("supplement_requests", request_id)
    if cursor is None:
        return NOT_APPLICABLE
    try:
        cursor = validate_supplement_request_cursor(cursor)
        ref = ObjectRef.parse(cursor["current_state_ref"])
        state = validate_supplement_retrieval_state_v2(view.read_object(ref))
        request_ref = view.reference("research_artifacts", cursor["request_sha256"])
        if request_ref is None:
            raise StateStoreError("Supplement request is outside the fixed view.")
        request = validate_literature_retrieval_request_v2(view.read_object(request_ref))
        if (request_id != cursor["request_id"] or request_id != request["request_id"]
                or any(cursor[k] != request[k] for k in _BINDINGS)
                or state["gap_id"] != cursor["gap_id"]
                or state["request_sha256"] != cursor["request_sha256"]
                or state["state_id"] != cursor["last_state_id"]):
            raise StateStoreError("Supplement cursor binding differs.")
        return ref.sha256, state
    except (ArtifactValidationError, StateStoreError, KeyError, ValueError) as error:
        raise SupplementStateError(
            f"Supplement request={request_id} gap={cursor.get('gap_id', 'unknown')} status=read failed."
        ) from error


def requests_for_call(workspace, call):
    """Bind requests through the invocation's fixed dependency lineage."""
    from .store_v2 import StateRef
    from .execution_state import read_skill_executions
    from .research_evidence_contracts import SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA

    store = getattr(workspace, "store", None)
    if store is None:
        # Non-native isolated Skill fixtures have no committed requests.
        return ()
    view = store.view(StateRef.parse(call["source_state_ref"]))
    executions = {}
    for execution in read_skill_executions(view):
        executions[execution["skill_invocation"]["plan_node_id"]] = execution
    pending, ancestors = [call["plan_node_id"]], set()
    request_hashes = set()
    while pending:
        key = pending.pop()
        if key in ancestors:
            continue
        ancestors.add(key)
        node = view.get("plan_nodes", key)
        if node is None:
            raise SupplementStateError(f"Supplement invocation has missing plan node={key}.")
        execution = executions.get(key)
        bound = set()
        if execution is not None:
            for sha in execution["skill_result"]["output_artifact_sha256"]:
                ref = view.reference("research_artifacts", sha)
                if ref is not None and ref.object_schema == SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA:
                    bound.add(view.read_object(ref)["request_sha256"])
        if bound:
            # A newer supplemental request cuts off the historical request
            # ancestry for this dependency branch.
            request_hashes.update(bound)
            continue
        pending.extend(node["node"]["dependencies"])
    matched = {view.read_object(ref)["request_sha256"]: key
               for key, ref in view.references("supplement_requests")
               if view.read_object(ref)["request_sha256"] in request_hashes}
    if set(matched) != request_hashes:
        raise SupplementStateError("Supplement invocation's bound request has no current cursor.")
    return tuple(sorted(matched.values()))


def advance_state(workspace, *, request_id, source_state_ref, status,
                  candidate_ids=None, evidence_candidate_ids=None, failure_class=None):
    """Stage a state; the execution reducer atomically commits its cursor."""
    from .store_v2 import StateRef
    from .research_evidence_contracts import (
        build_supplement_retrieval_state_v2, validate_literature_retrieval_request_v2,
    )

    previous = {"gap_id": "unknown"}
    try:
        reference = StateRef.parse(source_state_ref)
        current = latest_state(workspace, request_id=request_id, reference=reference)
        if current is NOT_APPLICABLE:
            raise SupplementStateError("Required request has no cursor.")
        _, previous = current
        view = workspace.store.view(reference)
        request_ref = view.reference("research_artifacts", previous["request_sha256"])
        if request_ref is None:
            raise SupplementStateError("Required request is outside the fixed view.")
        request = validate_literature_retrieval_request_v2(view.read_object(request_ref))
        if request["usage_scope"] != "evidence" and status in {"evidence_pending", "evidence_reviewed", "closed"}:
            return NOT_APPLICABLE
        state = build_supplement_retrieval_state_v2(
            gap_id=previous["gap_id"], request_sha256=previous["request_sha256"],
            source_state_ref=source_state_ref, status=status,
            candidate_ids=previous["candidate_ids"] if candidate_ids is None else candidate_ids,
            evidence_candidate_ids=previous["evidence_candidate_ids"] if evidence_candidate_ids is None else evidence_candidate_ids,
            failure_class=failure_class,
        )
        return workspace.write_json(state)["sha256"]
    except (ArtifactValidationError, StateStoreError, KeyError, ValueError, OSError) as error:
        raise SupplementStateError(
            f"Supplement request={request_id} gap={previous['gap_id']} status={status} update failed."
        ) from error


def advance_for_call(workspace, call, *, status=None, candidate_ids=None,
                     evidence_candidate_ids=None, acquired_candidate_ids=None,
                     attempted_candidate_ids=None):
    from .store_v2 import StateRef

    artifacts = []
    request_ids = requests_for_call(workspace, call)
    if len(request_ids) > 1:
        raise SupplementStateError(
            "Supplement invocation has multiple request bindings; refuse cross-write."
        )
    for request_id in request_ids:
        _, previous = latest_state(workspace, request_id=request_id,
                                   reference=StateRef.parse(call["source_state_ref"]))
        candidates = set(previous["candidate_ids"])
        # A merged shortlist may include unrelated requests; update only this
        # request's identities and never borrow another request's candidates.
        selected = None if evidence_candidate_ids is None else sorted(candidates & set(evidence_candidate_ids))
        state_status, failure = status, None
        if acquired_candidate_ids is not None:
            state_status, failure = fulltext_status(
                evidence_candidate_ids=previous["evidence_candidate_ids"],
                acquired_candidate_ids=acquired_candidate_ids,
                attempted_candidate_ids=attempted_candidate_ids,
            )
        result = advance_state(workspace, request_id=request_id,
            source_state_ref=call["source_state_ref"], status=state_status,
            evidence_candidate_ids=selected, failure_class=failure)
        if result is not NOT_APPLICABLE:
            artifacts.append(result)
    return artifacts


_BINDINGS = ("gap_id", "parent_task_id", "direction_id", "target_artifact_kind",
             "target_artifact_sha256", "evidence_gap_sha256", "source_state_ref")


def prepare_cursor_updates(store, batch):
    from .store_v2 import StateUpdate
    from .research_evidence_contracts import (
        SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA, build_supplement_request_cursor,
        validate_literature_retrieval_request_v2,
    )

    updates = []
    for ref in batch.audit_refs:
        if ref.object_schema != SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA:
            continue
        state = store.read_object(ref)
        request = validate_literature_retrieval_request_v2(store.read_object(store.object_ref(state["request_sha256"])))
        previous = store.view().get("supplement_requests", request["request_id"])
        cursor = build_supplement_request_cursor(
            request_id=request["request_id"], request_sha256=state["request_sha256"],
            **{key: request[key] for key in _BINDINGS},
            current_state_ref=ref.as_dict(), last_state_id=state["state_id"],
            transition_index=0 if previous is None else previous["transition_index"] + 1,
        )
        updates.append(StateUpdate("supplement_requests", request["request_id"],
                                   store.put_object("research_artifact", cursor)))
    return tuple(updates)


def validate_transition(view, batch):
    from .store_v2 import ObjectRef, StateRef, StateStoreError
    from .research_evidence_contracts import (
        SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA, validate_supplement_request_cursor,
        validate_literature_retrieval_request_v2,
    )

    cursors = [u for u in batch.updates if u.collection == "supplement_requests"]
    states = {r.sha256: r for r in batch.audit_refs if r.object_schema == SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA}
    if not cursors and not states:
        return
    executions = [u for u in batch.updates if u.collection == "executions"]
    if len(executions) != 1 or len(cursors) != len(states):
        raise StateStoreError("Supplement state and cursor require one atomic execution commit.")
    execution = view.read_object(executions[0].value)
    call = view.read_object(ObjectRef.parse(execution["prepared_ref"]))["invocation"]
    committed = {(u.collection, u.key): u.value for u in batch.updates}
    for update in cursors:
        cursor = validate_supplement_request_cursor(view.read_object(update.value))
        ref = ObjectRef.parse(cursor["current_state_ref"])
        if states.get(ref.sha256) != ref or committed.get(("research_artifacts", ref.sha256)) != ref:
            raise StateStoreError("Supplement cursor lacks its atomic state artifact.")
        state = view.read_object(ref)
        request_ref = committed.get(("research_artifacts", cursor["request_sha256"])) or view.reference("research_artifacts", cursor["request_sha256"])
        if request_ref is None:
            raise StateStoreError("Supplement cursor lacks its bound request.")
        request = validate_literature_retrieval_request_v2(view.read_object(request_ref))
        if (update.key != request["request_id"] or cursor["request_id"] != update.key
                or any(cursor[k] != request[k] for k in _BINDINGS)
                or state["request_sha256"] != request_ref.sha256 or state["gap_id"] != request["gap_id"]
                or state["state_id"] != cursor["last_state_id"]
                or state["source_state_ref"] != call["source_state_ref"]):
            raise StateStoreError("Supplement request, state and cursor bindings differ.")
        if request["source_state_ref"] is not None:
            source = StateRef.parse(request["source_state_ref"])
            if source.run_id != view.state_ref.run_id or source.sequence > view.state_ref.sequence:
                raise StateStoreError("Supplement request source is outside the fixed view.")
        previous = view.get("supplement_requests", update.key)
        expected = 0 if previous is None else previous["transition_index"] + 1
        if cursor["transition_index"] != expected:
            raise StateStoreError("Supplement cursor cannot skip or reverse transitions.")
        if previous is not None and (previous["request_sha256"] != cursor["request_sha256"]
                or any(previous[k] != cursor[k] for k in _BINDINGS)):
            raise StateStoreError("Supplement cursor cannot change its request identity.")
