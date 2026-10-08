"""Material-only completion rules; no delivery writer or run-completion authority.

Extracted from the W11/W12 evaluators. Canonical Evidence selection and the
completion transaction remain the responsibilities of the future native caller.
"""
from __future__ import annotations

from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .proposal_contracts import _identity, validate_proposal_evidence_view
from .research_contracts import validate_research_model_call
from .research_evidence_contracts import (
    build_evidence_prefix_verdict, validate_evidence_coverage,
    validate_evidence_graph, validate_evidence_relation, validate_evidence_statement,
    validate_research_artifact_collection,
)
from .research_evidence_skills import (
    EVIDENCE_COVERAGE_CAPABILITY,
    EVIDENCE_RELATION_CAPABILITY,
)
from .store_v2 import StateRef
import hashlib


def evaluate_evidence_state(view, *, graph_ref, coverage_ref, evaluator_identity):
    """Check a native fixed state's complete graph coverage without writing delivery."""
    from .evidence_state import read_evidence
    from .model_budget_state import read_model_authorization
    from .plan_state import read_plan
    from .store_v2 import ObjectRef, StateStoreError
    from .task_state import read_task_root

    graph_ref, coverage_ref = ObjectRef.parse(graph_ref), ObjectRef.parse(coverage_ref)
    graph = validate_evidence_graph(view.read_object(graph_ref))
    coverage = validate_evidence_coverage(view.read_object(coverage_ref))
    root = read_task_root(view)
    reviewer = read_model_authorization(view, root)["roles"]["scientific_reviewer"]["identity"]
    validate_completion_roles(task_root=root, evaluator_identity=evaluator_identity,
                              scientific_reviewer_identity=reviewer)
    nodes = {n["node_id"]: n for n in read_plan(view)["nodes"]}
    attempts = [view.read_object(ref) for _, ref in view.references("action_attempts")]
    for ref in (graph_ref, coverage_ref):
        owners = [
            attempt
            for attempt in attempts
            if ref.as_dict() in attempt["output_artifacts"]
            and (
                nodes[attempt["plan_node_id"]]["state"] == "verified"
                or (
                    ref == coverage_ref
                    and attempt["action_type"] == EVIDENCE_COVERAGE_CAPABILITY
                    and attempt["result"]["state"] == "rejected"
                    and attempt["result"]["reason_code"]
                    == "evidence_coverage_gap_requires_plan_revision"
                    and nodes[attempt["plan_node_id"]]["state"] == "invalidated"
                )
            )
            and (
                attempt["result"]["state"] == "completed"
                or (
                    ref == coverage_ref
                    and attempt["action_type"] == EVIDENCE_COVERAGE_CAPABILITY
                    and attempt["result"]["state"] == "rejected"
                    and attempt["result"]["reason_code"]
                    == "evidence_coverage_gap_requires_plan_revision"
                )
            )
        ]
        if not owners:
            raise StateStoreError("Evidence completion material has no active completed source attempt.")
    all_evidence = read_evidence(view, include_invalidated=True)
    evidence = [item for item in all_evidence if item["status"] == "active"]
    required = set(graph["accepted_relation_sha256"])
    available = {e["artifact"]["sha256"] for e in evidence}
    invalidated = {
        item["artifact"]["sha256"]
        for item in all_evidence if item["status"] == "invalidated"
    }
    historical_only = bool(required - available) and required - available <= invalidated
    relation_refs = {
        ref.sha256: ref
        for _, ref in view.references("research_artifacts")
    }
    relations = [
        validate_evidence_relation(view.read_object(relation_refs[sha]))
        for sha in graph["accepted_relation_sha256"]
        if sha in relation_refs
    ]
    if len(relations) != len(graph["accepted_relation_sha256"]):
        raise StateStoreError("EvidenceGraph relations are not current research artifacts.")
    independent = bool(relations) and all(
        relation["reviewer_identity"] == reviewer
        for relation in relations
    )
    evidence_base = (
        coverage["graph_sha256"] == graph_ref.sha256
        and bool(relations)
        and independent
    )
    accepted = (evidence_base and bool(required) and required <= available
                and not coverage["open_gap_sha256"]
                and all(item["complete"] for item in coverage["items"]))
    open_questions = bool(
        evidence_base
        and (
            coverage["open_gap_sha256"]
            or any(not item["complete"] for item in coverage["items"])
            or historical_only
        )
    )
    status = (
        "accepted"
        if accepted
        else "accepted_with_open_questions"
        if open_questions
        else "rejected"
    )
    return build_evidence_prefix_verdict(graph_sha256=graph_ref.sha256, coverage_sha256=coverage_ref.sha256,
        reviewer_independent=independent, status=status,
        reason_code=(
            "evidence_prefix_verified"
            if accepted
            else "evidence_prefix_verified_with_open_questions"
            if status == "accepted_with_open_questions"
            else "evidence_prefix_requirements_failed"
        ))


def _hash(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def unrecorded_accepted_relations(*, relation_collection, active_artifact_sha256, read_json):
    """Extract the existing relation-selection rule, without writing Evidence.

    Native Evidence versioning and source-attempt binding are a T3 contract.
    """
    collection = validate_research_artifact_collection(relation_collection)
    if collection["collection_kind"] != "evidence_relations":
        raise ArtifactValidationError("Evidence requires an evidence-relation collection.")
    selected = []
    for sha in collection["items"]:
        relation = validate_evidence_relation(read_json(sha))
        if _hash(relation) != sha:
            raise ArtifactValidationError("Evidence relation content differs from its hash.")
        if relation["status"] == "accepted" and sha not in active_artifact_sha256:
            selected.append(sha)
    if not selected and not active_artifact_sha256:
        raise ArtifactValidationError("Accepted relations did not produce Evidence candidates.")
    return selected


def validate_completion_roles(*, task_root, evaluator_identity, scientific_reviewer_identity):
    evaluator = _identity(evaluator_identity, "Completion evaluator")
    reviewer = _identity(scientific_reviewer_identity, "Scientific reviewer")
    if task_root["reviewer_identity"] != evaluator:
        raise ArtifactValidationError("Completion evaluator identity drifted from TaskRoot.")
    for other in (evaluator, task_root["policy_identity"]):
        if (other["model_id"], other["provider_endpoint_id"]) == (
            reviewer["model_id"], reviewer["provider_endpoint_id"]
        ):
            raise ArtifactValidationError("Scientific reviewer is not independent.")


def evaluate_evidence_materials(*, graph, coverage, evidence, attempts, read_json,
                                task_root, evaluator_identity, scientific_reviewer_identity):
    """Check explicit materials, retaining rejection and identity semantics.

    `evidence` is the caller-selected current set, not a memory search result.
    This function does not establish its canonical status or persist a verdict.
    """
    validate_completion_roles(task_root=task_root, evaluator_identity=evaluator_identity,
                              scientific_reviewer_identity=scientific_reviewer_identity)
    graph = validate_evidence_graph(graph)
    coverage = validate_evidence_coverage(coverage)
    relations = []
    for sha in graph["accepted_relation_sha256"]:
        value = validate_evidence_relation(read_json(sha))
        if _hash(value) != sha:
            raise ArtifactValidationError("Evidence relation content differs from its hash.")
        relations.append(value)
    attempts_by_hash = {_hash(item): item for item in attempts}
    verified = [item for item in evidence if (
        item["integrity_status"] == "verified"
        and item["scientific_validity"] == "established"
        and item["artifact"]["sha256"] in graph["accepted_relation_sha256"]
        and item["source_attempt"] is not None
        and item["source_attempt"]["sha256"] in attempts_by_hash
        and attempts_by_hash[item["source_attempt"]["sha256"]]["action_type"] == EVIDENCE_RELATION_CAPABILITY
    )]
    required = set(graph["accepted_relation_sha256"])
    available = {item["artifact"]["sha256"] for item in verified if item["status"] == "active"}
    invalidated = {item["artifact"]["sha256"] for item in verified if item["status"] == "invalidated"}
    valid = bool(evidence) and len(verified) == len(evidence) and all(
        item["status"] == "active" for item in evidence
    ) and required <= available
    historical_only = bool(required - available) and required - available <= invalidated
    independent = all(item["reviewer_identity"] == scientific_reviewer_identity for item in relations)
    evidence_base = (
        coverage["graph_sha256"] == _hash(graph)
        and independent
        and bool(relations)
    )
    accepted = (
        evidence_base
        and valid
        and not coverage["open_gap_sha256"]
        and all(item["complete"] for item in coverage["items"])
    )
    open_questions = bool(
        evidence_base
        and (
            coverage["open_gap_sha256"]
            or any(not item["complete"] for item in coverage["items"])
            or historical_only
        )
    )
    return build_evidence_prefix_verdict(
        graph_sha256=_hash(graph), coverage_sha256=_hash(coverage),
        reviewer_independent=independent,
        status=(
            "accepted"
            if accepted
            else "accepted_with_open_questions"
            if open_questions
            else "rejected"
        ),
        reason_code=(
            "evidence_prefix_verified"
            if accepted
            else "evidence_prefix_verified_with_open_questions"
            if open_questions
            else "evidence_prefix_requirements_failed"
        ))


def current_proposal_sources(*, evidence_view, active_evidence, read_json):
    """Compare an explicit current Evidence set with the Proposal source view."""
    view = validate_proposal_evidence_view(evidence_view)
    by_id = {item["evidence_id"]: item for item in view["evidence"]}
    sources = []
    for evidence in active_evidence:
        entry = by_id.pop(evidence["evidence_id"], None)
        if (entry is None or _hash(evidence) != entry["evidence_sha256"]
                or evidence["artifact"]["sha256"] != entry["artifact_sha256"]):
            raise ArtifactValidationError("Proposal view differs from current active Evidence.")
        relation = validate_evidence_relation(read_json(evidence["artifact"]["sha256"]))
        statement = validate_evidence_statement(read_json(relation["statement_sha256"]))
        if _hash(relation) != evidence["artifact"]["sha256"] or _hash(statement) != relation["statement_sha256"]:
            raise ArtifactValidationError("Proposal source bytes differ from their binding.")
        sources.append({"evidence": evidence, "relation": relation, "statement": statement})
    if by_id or not sources:
        raise ArtifactValidationError("Proposal view is not the current active set.")
    return sources


def validate_review_causality(*, plan: Mapping[str, object], executions: Sequence[Mapping],
                              attempts: Sequence[Mapping], review: Mapping, review_sha256: str,
                              receipt: Mapping, capability: str, output_name: str, state_view=None) -> None:
    """Require one completed execution and its sibling native ActionAttempt."""
    from .model_transport import reviewer_response_matches
    receipt = validate_research_model_call(receipt)
    receipt_sha = str(review["reviewer_receipt_sha256"])
    identity = review["reviewer_identity"]
    if (_hash(review) != review_sha256 or _hash(receipt) != receipt_sha
            or receipt["role"] != "research_reviewer"
            or receipt["endpoint_id"] != identity["provider_endpoint_id"]
            or receipt["configured_model"] != identity["model_id"]
            or not reviewer_response_matches(state_view, identity, receipt["response_model"])):
        raise ArtifactValidationError("Proposal reviewer receipt identity differs.")
    active_ids = {item["node_id"] for item in plan["nodes"] if item["state"] not in {"invalidated", "superseded"}}
    matches = [item for item in executions
               if item["skill_invocation"]["capability_id"] == capability
               and item["skill_invocation"]["plan_node_id"] in active_ids
               and item["skill_result"]["status"] == "completed"
               and item["skill_result"]["outputs"].get(output_name) == review_sha256
               and {review_sha256, receipt_sha} <= set(item["skill_result"]["output_artifact_sha256"])]
    if len(matches) != 1:
        raise ArtifactValidationError("Proposal review execution lineage is ambiguous.")
    invocation = matches[0]["skill_invocation"]
    state = StateRef.parse(invocation["source_state_ref"])
    siblings = [item for item in attempts
                if item["plan_node_id"] == invocation["plan_node_id"]
                and item["action_type"] == capability
                and StateRef.parse(item["source_state_ref"]) == state
                and item["result"]["state"] == "completed"
                and {review_sha256, receipt_sha} <= {ref["sha256"] for ref in item["output_artifacts"]}]
    if len(siblings) != 1:
        raise ArtifactValidationError("Proposal review and receipt lack one sibling ActionAttempt.")
