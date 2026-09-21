import pytest

from edara.agent.research_evidence_contracts import (
    build_literature_retrieval_request,
    build_supplement_retrieval_state,
    validate_literature_retrieval_request,
    validate_supplement_retrieval_state,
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
