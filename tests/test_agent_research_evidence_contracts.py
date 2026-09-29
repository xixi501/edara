import pytest

from edara.agent.research_evidence_contracts import (
    build_literature_retrieval_request,
    build_supplement_retrieval_state,
    validate_literature_retrieval_request,
    validate_supplement_retrieval_state,
    build_literature_retrieval_request_v2,
    build_supplement_retrieval_state_v2,
    build_supplement_request_cursor,
    validate_supplement_request_cursor,
)
from edara.errors import ArtifactValidationError


def test_supplement_request_and_state_contracts():
    request = build_literature_retrieval_request(
        gap_id="gap-api-risk",
        parent_state_sha256="a" * 64,
        purpose="evidence_support",
        usage_scope="evidence",
        required_evidence_level="source_bound",
        allowed_providers=["arxiv", "openalex", "crossref", "semantic_scholar"],
    )
    assert validate_literature_retrieval_request(request)["usage_scope"] == "evidence"
    state = build_supplement_retrieval_state(
        gap_id="gap-api-risk",
        request_sha256="b" * 64,
        status="inconclusive_provider",
        failure_class="provider_unavailable",
    )
    assert validate_supplement_retrieval_state(state)["status"] == "inconclusive_provider"


def test_provider_failure_cannot_be_encoded_as_no_seed_without_failure_class():
    with pytest.raises(ArtifactValidationError):
        build_supplement_retrieval_state(
            gap_id="gap-api-risk",
            request_sha256="b" * 64,
            status="no_seed_found",
        )


def test_v2_supplement_identity_and_cursor_bind_state_to_request():
    source = {"schema_version": "edara.agent-state-ref/v2", "run_id": "run-1",
              "sequence": 3, "sha256": "a" * 64}
    request = build_literature_retrieval_request_v2(
        gap_id="gap-api-risk", parent_state_sha256="b" * 64,
        parent_task_id="task-1", direction_id="direction-1",
        target_artifact_kind="evidence-gap", target_artifact_sha256="c" * 64,
        evidence_gap_sha256="c" * 64, source_state_ref=source,
        purpose="evidence_support", usage_scope="evidence",
        required_evidence_level="source_bound", allowed_providers=["arxiv"],
    )
    state = build_supplement_retrieval_state_v2(
        gap_id=request["gap_id"], request_sha256="d" * 64,
        source_state_ref=source, status="candidates_found",
        candidate_ids=["candidate-1"], evidence_candidate_ids=[],
    )
    object_ref = {"schema_version": "edara.agent-object-ref/v2", "run_id": "run-1",
                  "kind": "research_artifact", "object_schema": state["schema_version"],
                  "sha256": "e" * 64, "size_bytes": 100}
    cursor = build_supplement_request_cursor(
        request_id=request["request_id"], request_sha256="d" * 64,
        gap_id=request["gap_id"], parent_task_id=request["parent_task_id"],
        direction_id=request["direction_id"], target_artifact_kind=request["target_artifact_kind"],
        target_artifact_sha256=request["target_artifact_sha256"],
        evidence_gap_sha256=request["evidence_gap_sha256"],
        source_state_ref=source, current_state_ref=object_ref,
        last_state_id=state["state_id"], transition_index=0,
    )
    assert validate_supplement_request_cursor(cursor)["current_state_ref"] == object_ref


def test_v2_request_allows_unbound_source_state_for_legacy_entry_points():
    request = build_literature_retrieval_request_v2(
        gap_id="gap-unbound", parent_state_sha256="b" * 64,
        parent_task_id="task-1", direction_id="direction-1",
        target_artifact_kind="evidence-gap", target_artifact_sha256="c" * 64,
        purpose="candidate_discovery", usage_scope="triage",
        required_evidence_level="metadata", allowed_providers=["arxiv"],
    )
    assert request["source_state_ref"] is None


def test_uppercase_provider_model_round_trips_all_review_artifacts():
    from edara.agent.research_evidence_contracts import (
        build_candidate_review_v2, build_atom_review, build_evidence_relation)
    from edara.agent.research_contracts import (CANDIDATE_REVIEW_SCHEMA, _derived,
        validate_candidate_review)
    from edara.agent.proposal_contracts import _identity
    identity = dict(adapter_id='openai-compatible-research-reviewer-v1',
        model_id='GLM-5.3-flash', provider_endpoint_id='autodl-openai')
    assert _identity(identity, 'Proposal reviewer') == identity
    common = dict(candidate_set_sha256='a'*64, reviewer_identity=identity,
        items=[dict(candidate_id='candidate-a',verdict='accepted',reason_code='relevant')],
        status='accepted',reason_code='reviewed')
    v2 = build_candidate_review_v2(**common,revision_requests=[])
    body = dict(schema_version=CANDIDATE_REVIEW_SCHEMA, **common, broad_query_ids=[])
    v1 = validate_candidate_review(dict(body,review_id=_derived('candidate-review',body)))
    atom = build_atom_review(atom_set_sha256='a'*64, reviewer_identity=identity,
        items=[dict(atom_id='atom-a',verdict='accepted',reason_code='source_bound')],status='accepted')
    relation = build_evidence_relation(target_atom_id='atom-a',statement_sha256='b'*64,
        requested_need='direct_validation',relation='supports',status='accepted',
        quote_location_accurate=True,proposition_supported=True,condition_mechanism_sufficient=True,
        cross_sentence_complete=True,reason_code='reviewed',reviewer_identity=identity,
        reviewer_receipt_sha256='c'*64)
    for artifact in (v1,v2,atom,relation):
        assert artifact['reviewer_identity'] == identity
    with pytest.raises(ArtifactValidationError):
        build_candidate_review_v2(**dict(common,reason_code='Unexpected-Uppercase'),revision_requests=[])
