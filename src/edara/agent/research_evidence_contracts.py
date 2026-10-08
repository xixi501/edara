from __future__ import annotations

import hashlib
import re
import urllib.parse
from pathlib import PurePosixPath
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .kernel_contracts import _model_name
from .contracts import canonical_json_bytes

LITERATURE_QUERY_PLAN_V2_SCHEMA = "edara.literature-query-plan/v2"


PAPER_CANDIDATE_V2_SCHEMA = "edara.paper-candidate/v2"


LITERATURE_SEARCH_RECEIPT_V2_SCHEMA = "edara.literature-search-receipt/v2"


LITERATURE_RETRIEVAL_REQUEST_SCHEMA = "edara.literature-retrieval-request/v1"


LITERATURE_RETRIEVAL_REQUEST_V2_SCHEMA = "edara.literature-retrieval-request/v2"


SUPPLEMENT_RETRIEVAL_STATE_SCHEMA = "edara.supplement-retrieval-state/v1"


SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA = "edara.supplement-retrieval-state/v2"


SUPPLEMENT_REQUEST_CURSOR_SCHEMA = "edara.supplement-request-cursor/v1"


PAPER_CANDIDATE_SET_V2_SCHEMA = "edara.paper-candidate-set/v2"


CANDIDATE_REVIEW_V2_SCHEMA = "edara.candidate-review/v2"


LITERATURE_SHORTLIST_V2_SCHEMA = "edara.literature-shortlist/v2"


FULLTEXT_ACQUISITION_PLAN_SCHEMA = "edara.fulltext-acquisition-plan/v1"


FULLTEXT_RECEIPT_SCHEMA = "edara.fulltext-receipt/v1"
FULLTEXT_RECEIPT_V2_SCHEMA = "edara.fulltext-receipt/v2"


PARSED_PAPER_SCHEMA = "edara.parsed-paper/v1"


SOURCE_CHUNK_INDEX_SCHEMA = "edara.source-chunk-index/v1"


PASSAGE_SELECTION_SCHEMA = "edara.passage-selection/v1"


ATOM_EXTRACTION_PLAN_SCHEMA = "edara.atom-extraction-plan/v1"


TECHNICAL_ATOM_SET_SCHEMA = "edara.technical-atom-set/v1"


ATOM_REVIEW_SCHEMA = "edara.atom-review/v1"


ATOM_FOCUS_PORTFOLIO_SCHEMA = "edara.atom-focus-portfolio/v1"


RESEARCH_ARTIFACT_COLLECTION_SCHEMA = "edara.research-artifact-collection/v1"
RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA = "edara.research-artifact-collection/v2"


EVIDENCE_QUERY_PLAN_SCHEMA = "edara.evidence-query-plan/v1"


EVIDENCE_STATEMENT_SCHEMA = "edara.evidence-statement/v1"


EVIDENCE_RELATION_SCHEMA = "edara.evidence-relation/v2"


EVIDENCE_GRAPH_SCHEMA = "edara.evidence-graph/v1"


EVIDENCE_COVERAGE_SCHEMA = "edara.evidence-coverage/v1"


EVIDENCE_GAP_SCHEMA = "edara.evidence-gap/v1"


EVIDENCE_PREFIX_VERDICT_SCHEMA = "edara.evidence-prefix-verdict/v1"


RESEARCH_MODEL_FAILURE_SCHEMA = "edara.research-model-failure/v1"


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)


_ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7})(?:v[1-9]\d*)?\Z")


_OPENALEX = re.compile(r"W\d+\Z", re.IGNORECASE)


_PROVIDERS = frozenset(
    {"arxiv", "openalex", "crossref", "semantic_scholar", "local"}
)

_SUPPLEMENT_PURPOSES = frozenset(
    {"query_refinement", "candidate_discovery", "evidence_support", "citation_expansion"}
)
_USAGE_SCOPES = frozenset({"triage", "evidence", "identity", "proxy"})
_RETRIEVAL_STATES = frozenset(
    {
        "open",
        "retrieval_pending",
        "candidates_found",
        "screened",
        "evidence_pending",
        "evidence_reviewed",
        "closed",
        "inconclusive_provider",
        "no_seed_found",
        "no_relevant_candidate",
        "partial_fulltext_unavailable",
        "plan_error",
        "design_accepted_with_gap",
    }
)


def _exact(value: object, fields: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return value


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _sha(value: object, context: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _optional_sha(value: object, context: str) -> str | None:
    return None if value is None else _sha(value, context)


def validate_literature_retrieval_request(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "allowed_providers",
            "gap_id",
            "max_attempts",
            "max_citation_hops",
            "parent_state_sha256",
            "purpose",
            "query_revision",
            "request_id",
            "required_evidence_level",
            "schema_version",
            "usage_scope",
        },
        "LiteratureRetrievalRequest",
    )
    if raw["schema_version"] != LITERATURE_RETRIEVAL_REQUEST_SCHEMA:
        raise ArtifactValidationError("LiteratureRetrievalRequest schema is unsupported.")
    providers = sorted(_identifier(item, "Retrieval provider") for item in raw["allowed_providers"])
    if not providers or len(providers) != len(set(providers)) or not set(providers) <= _PROVIDERS - {"local"}:
        raise ArtifactValidationError("LiteratureRetrievalRequest providers are invalid.")
    purpose = _identifier(raw["purpose"], "Retrieval purpose")
    if purpose not in _SUPPLEMENT_PURPOSES:
        raise ArtifactValidationError("LiteratureRetrievalRequest purpose is invalid.")
    usage_scope = _identifier(raw["usage_scope"], "Retrieval usage scope")
    if usage_scope not in _USAGE_SCOPES:
        raise ArtifactValidationError("LiteratureRetrievalRequest usage scope is invalid.")
    required = _identifier(raw["required_evidence_level"], "Retrieval evidence level")
    if required not in {"metadata", "source_bound"}:
        raise ArtifactValidationError("LiteratureRetrievalRequest evidence level is invalid.")
    parent = _optional_sha(raw["parent_state_sha256"], "Retrieval parent state")
    revision = raw["query_revision"]
    attempts = raw["max_attempts"]
    hops = raw["max_citation_hops"]
    if any(isinstance(item, bool) or not isinstance(item, int) for item in (revision, attempts, hops)) or revision < 1 or not 1 <= attempts <= 8 or not 0 <= hops <= 2:
        raise ArtifactValidationError("LiteratureRetrievalRequest bounds are invalid.")
    normalized = {
        "schema_version": LITERATURE_RETRIEVAL_REQUEST_SCHEMA,
        "request_id": _identifier(raw["request_id"], "Retrieval request ID"),
        "gap_id": _identifier(raw["gap_id"], "Retrieval gap ID"),
        "parent_state_sha256": parent,
        "purpose": purpose,
        "usage_scope": usage_scope,
        "required_evidence_level": required,
        "allowed_providers": providers,
        "query_revision": revision,
        "max_attempts": attempts,
        "max_citation_hops": hops,
    }
    return _content_derived(normalized, id_field="request_id", prefix="retrieval-request")


def build_literature_retrieval_request(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": LITERATURE_RETRIEVAL_REQUEST_SCHEMA,
        "gap_id": fields["gap_id"],
        "parent_state_sha256": fields.get("parent_state_sha256"),
        "purpose": fields["purpose"],
        "usage_scope": fields["usage_scope"],
        "required_evidence_level": fields["required_evidence_level"],
        "allowed_providers": sorted(fields["allowed_providers"]),
        "query_revision": fields.get("query_revision", 1),
        "max_attempts": fields.get("max_attempts", 2),
        "max_citation_hops": fields.get("max_citation_hops", 1),
    }
    return validate_literature_retrieval_request(
        {"request_id": _derived("retrieval-request", body), **body}
    )


def _state_ref(value: object, context: str) -> dict[str, object]:
    from .store_v2 import StateRef

    try:
        return StateRef.parse(value).as_dict()
    except Exception as error:
        raise ArtifactValidationError(f"{context} is invalid.") from error


def _optional_state_ref(value: object, context: str) -> dict[str, object] | None:
    return None if value is None else _state_ref(value, context)


def _object_ref(value: object, context: str) -> dict[str, object]:
    from .store_v2 import ObjectRef

    try:
        return ObjectRef.parse(value).as_dict()
    except Exception as error:
        raise ArtifactValidationError(f"{context} is invalid.") from error


def validate_literature_retrieval_request_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "allowed_providers",
            "direction_id",
            "evidence_gap_sha256",
            "gap_id",
            "max_attempts",
            "max_citation_hops",
            "parent_state_sha256",
            "parent_task_id",
            "purpose",
            "query_revision",
            "request_id",
            "required_evidence_level",
            "schema_version",
            "source_state_ref",
            "target_artifact_kind",
            "target_artifact_sha256",
            "usage_scope",
        },
        "LiteratureRetrievalRequestV2",
    )
    if raw["schema_version"] != LITERATURE_RETRIEVAL_REQUEST_V2_SCHEMA:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 schema is unsupported.")
    providers = sorted(_identifier(item, "Retrieval provider") for item in raw["allowed_providers"])
    if not providers or len(providers) != len(set(providers)) or not set(providers) <= _PROVIDERS - {"local"}:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 providers are invalid.")
    purpose = _identifier(raw["purpose"], "Retrieval purpose")
    if purpose not in _SUPPLEMENT_PURPOSES:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 purpose is invalid.")
    usage_scope = _identifier(raw["usage_scope"], "Retrieval usage scope")
    if usage_scope not in _USAGE_SCOPES:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 usage scope is invalid.")
    required = _identifier(raw["required_evidence_level"], "Retrieval evidence level")
    if required not in {"metadata", "source_bound"}:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 evidence level is invalid.")
    revision, attempts, hops = raw["query_revision"], raw["max_attempts"], raw["max_citation_hops"]
    if any(isinstance(item, bool) or not isinstance(item, int) for item in (revision, attempts, hops)) or revision < 1 or not 1 <= attempts <= 8 or not 0 <= hops <= 2:
        raise ArtifactValidationError("LiteratureRetrievalRequestV2 bounds are invalid.")
    normalized = {
        "schema_version": LITERATURE_RETRIEVAL_REQUEST_V2_SCHEMA,
        "request_id": _identifier(raw["request_id"], "Retrieval request ID"),
        "gap_id": _identifier(raw["gap_id"], "Retrieval gap ID"),
        "parent_state_sha256": _optional_sha(raw["parent_state_sha256"], "Retrieval parent state"),
        "purpose": purpose,
        "usage_scope": usage_scope,
        "required_evidence_level": required,
        "allowed_providers": providers,
        "query_revision": revision,
        "max_attempts": attempts,
        "max_citation_hops": hops,
        "parent_task_id": _identifier(raw["parent_task_id"], "Retrieval parent task"),
        "direction_id": _identifier(raw["direction_id"], "Retrieval direction"),
        "target_artifact_kind": _identifier(raw["target_artifact_kind"], "Retrieval target kind"),
        "target_artifact_sha256": _sha(raw["target_artifact_sha256"], "Retrieval target artifact"),
        "evidence_gap_sha256": _optional_sha(raw["evidence_gap_sha256"], "Retrieval evidence gap"),
        "source_state_ref": _optional_state_ref(raw["source_state_ref"], "Retrieval source state"),
    }
    return _content_derived(normalized, id_field="request_id", prefix="retrieval-request")


def build_literature_retrieval_request_v2(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": LITERATURE_RETRIEVAL_REQUEST_V2_SCHEMA,
        "gap_id": fields["gap_id"],
        "parent_state_sha256": fields.get("parent_state_sha256"),
        "purpose": fields["purpose"],
        "usage_scope": fields["usage_scope"],
        "required_evidence_level": fields["required_evidence_level"],
        "allowed_providers": sorted(fields["allowed_providers"]),
        "query_revision": fields.get("query_revision", 1),
        "max_attempts": fields.get("max_attempts", 2),
        "max_citation_hops": fields.get("max_citation_hops", 1),
        "parent_task_id": fields["parent_task_id"],
        "direction_id": fields["direction_id"],
        "target_artifact_kind": fields["target_artifact_kind"],
        "target_artifact_sha256": fields["target_artifact_sha256"],
        "evidence_gap_sha256": fields.get("evidence_gap_sha256"),
        "source_state_ref": fields.get("source_state_ref"),
    }
    return validate_literature_retrieval_request_v2(
        {"request_id": _derived("retrieval-request", body), **body}
    )


def validate_supplement_retrieval_state(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_ids",
            "evidence_candidate_ids",
            "failure_class",
            "gap_id",
            "request_sha256",
            "schema_version",
            "state_id",
            "status",
        },
        "SupplementRetrievalState",
    )
    if raw["schema_version"] != SUPPLEMENT_RETRIEVAL_STATE_SCHEMA:
        raise ArtifactValidationError("SupplementRetrievalState schema is unsupported.")
    status = _identifier(raw["status"], "Supplement state")
    if status not in _RETRIEVAL_STATES:
        raise ArtifactValidationError("Supplement state is invalid.")
    candidates = sorted(_identifier(item, "Supplement candidate") for item in raw["candidate_ids"])
    evidence_candidates = sorted(_identifier(item, "Supplement evidence candidate") for item in raw["evidence_candidate_ids"])
    if len(candidates) != len(set(candidates)) or len(evidence_candidates) != len(set(evidence_candidates)) or not set(evidence_candidates) <= set(candidates):
        raise ArtifactValidationError("Supplement candidate IDs are invalid.")
    failure = raw["failure_class"]
    if failure is not None:
        failure = _identifier(failure, "Supplement failure")
    if status in {"inconclusive_provider", "no_seed_found", "no_relevant_candidate", "partial_fulltext_unavailable", "plan_error"} and failure is None:
        raise ArtifactValidationError("Supplement terminal failure requires a failure class.")
    normalized = {
        "schema_version": SUPPLEMENT_RETRIEVAL_STATE_SCHEMA,
        "state_id": _identifier(raw["state_id"], "Supplement state ID"),
        "gap_id": _identifier(raw["gap_id"], "Supplement gap ID"),
        "request_sha256": _sha(raw["request_sha256"], "Supplement request"),
        "status": status,
        "candidate_ids": candidates,
        "evidence_candidate_ids": evidence_candidates,
        "failure_class": failure,
    }
    return _content_derived(normalized, id_field="state_id", prefix="supplement-state")


def build_supplement_retrieval_state(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": SUPPLEMENT_RETRIEVAL_STATE_SCHEMA,
        "gap_id": fields["gap_id"],
        "request_sha256": fields["request_sha256"],
        "status": fields["status"],
        "candidate_ids": sorted(fields.get("candidate_ids", [])),
        "evidence_candidate_ids": sorted(fields.get("evidence_candidate_ids", [])),
        "failure_class": fields.get("failure_class"),
    }
    return validate_supplement_retrieval_state(
        {"state_id": _derived("supplement-state", body), **body}
    )


def validate_supplement_retrieval_state_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_ids",
            "evidence_candidate_ids",
            "failure_class",
            "gap_id",
            "request_sha256",
            "schema_version",
            "source_state_ref",
            "state_id",
            "status",
        },
        "SupplementRetrievalStateV2",
    )
    if raw["schema_version"] != SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA:
        raise ArtifactValidationError("SupplementRetrievalStateV2 schema is unsupported.")
    status = _identifier(raw["status"], "Supplement state")
    if status not in _RETRIEVAL_STATES:
        raise ArtifactValidationError("Supplement state is invalid.")
    candidates = sorted(_identifier(item, "Supplement candidate") for item in raw["candidate_ids"])
    evidence_candidates = sorted(_identifier(item, "Supplement evidence candidate") for item in raw["evidence_candidate_ids"])
    if len(candidates) != len(set(candidates)) or len(evidence_candidates) != len(set(evidence_candidates)) or not set(evidence_candidates) <= set(candidates):
        raise ArtifactValidationError("Supplement candidate IDs are invalid.")
    failure = raw["failure_class"]
    if failure is not None:
        failure = _identifier(failure, "Supplement failure")
    if status in {"inconclusive_provider", "no_seed_found", "no_relevant_candidate", "partial_fulltext_unavailable", "plan_error"} and failure is None:
        raise ArtifactValidationError("Supplement terminal failure requires a failure class.")
    normalized = {
        "schema_version": SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA,
        "state_id": _identifier(raw["state_id"], "Supplement state ID"),
        "gap_id": _identifier(raw["gap_id"], "Supplement gap ID"),
        "request_sha256": _sha(raw["request_sha256"], "Supplement request"),
        "status": status,
        "candidate_ids": candidates,
        "evidence_candidate_ids": evidence_candidates,
        "failure_class": failure,
        "source_state_ref": _state_ref(raw["source_state_ref"], "Supplement source state"),
    }
    return _content_derived(normalized, id_field="state_id", prefix="supplement-state")


def build_supplement_retrieval_state_v2(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA,
        "gap_id": fields["gap_id"],
        "request_sha256": fields["request_sha256"],
        "status": fields["status"],
        "candidate_ids": sorted(fields.get("candidate_ids", [])),
        "evidence_candidate_ids": sorted(fields.get("evidence_candidate_ids", [])),
        "failure_class": fields.get("failure_class"),
        "source_state_ref": fields["source_state_ref"],
    }
    return validate_supplement_retrieval_state_v2(
        {"state_id": _derived("supplement-state", body), **body}
    )


def validate_supplement_request_cursor(value: object) -> dict[str, object]:
    from .store_v2 import ObjectRef

    raw = _exact(
        value,
        {
            "current_state_ref",
            "direction_id",
            "evidence_gap_sha256",
            "gap_id",
            "cursor_id",
            "last_state_id",
            "parent_task_id",
            "request_id",
            "request_sha256",
            "schema_version",
            "source_state_ref",
            "target_artifact_kind",
            "target_artifact_sha256",
            "transition_index",
        },
        "SupplementRequestCursor",
    )
    if raw["schema_version"] != SUPPLEMENT_REQUEST_CURSOR_SCHEMA:
        raise ArtifactValidationError("SupplementRequestCursor schema is unsupported.")
    index = raw["transition_index"]
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ArtifactValidationError("Supplement cursor transition index is invalid.")
    normalized = {
        "schema_version": SUPPLEMENT_REQUEST_CURSOR_SCHEMA,
        "cursor_id": _identifier(raw["cursor_id"], "Supplement cursor ID"),
        "request_id": _identifier(raw["request_id"], "Supplement cursor request"),
        "request_sha256": _sha(raw["request_sha256"], "Supplement cursor request hash"),
        "gap_id": _identifier(raw["gap_id"], "Supplement cursor gap"),
        "parent_task_id": _identifier(raw["parent_task_id"], "Supplement cursor parent task"),
        "direction_id": _identifier(raw["direction_id"], "Supplement cursor direction"),
        "target_artifact_kind": _identifier(raw["target_artifact_kind"], "Supplement cursor target kind"),
        "target_artifact_sha256": _sha(raw["target_artifact_sha256"], "Supplement cursor target"),
        "evidence_gap_sha256": _optional_sha(raw["evidence_gap_sha256"], "Supplement cursor evidence gap"),
        "source_state_ref": _optional_state_ref(raw["source_state_ref"], "Supplement cursor source state"),
        "current_state_ref": _object_ref(raw["current_state_ref"], "Supplement cursor current state"),
        "last_state_id": _identifier(raw["last_state_id"], "Supplement cursor state"),
        "transition_index": index,
    }
    return _content_derived(normalized, id_field="cursor_id", prefix="supplement-cursor")


def build_supplement_request_cursor(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": SUPPLEMENT_REQUEST_CURSOR_SCHEMA,
        "cursor_id": "",
        "request_id": fields["request_id"],
        "request_sha256": fields["request_sha256"],
        "gap_id": fields["gap_id"],
        "parent_task_id": fields["parent_task_id"],
        "direction_id": fields["direction_id"],
        "target_artifact_kind": fields["target_artifact_kind"],
        "target_artifact_sha256": fields["target_artifact_sha256"],
        "evidence_gap_sha256": fields.get("evidence_gap_sha256"),
        "source_state_ref": fields.get("source_state_ref"),
        "current_state_ref": fields["current_state_ref"],
        "last_state_id": fields["last_state_id"],
        "transition_index": fields["transition_index"],
    }
    return validate_supplement_request_cursor(
        {**body, "cursor_id": _derived("supplement-cursor", {k: v for k, v in body.items() if k != "cursor_id"})}
    )


def _text(value: object, context: str, *, limit: int = 8192) -> str:
    if (
        not isinstance(value, str)
        or value != value.strip()
        or not value
        or len(value) > limit
    ):
        raise ArtifactValidationError(f"{context} is invalid.")
    if any(ord(character) < 32 and character not in "\n\t" for character in value):
        raise ArtifactValidationError(f"{context} contains control characters.")
    return value


def _optional_text(value: object, context: str, *, limit: int = 2048) -> str | None:
    return None if value is None else _text(value, context, limit=limit)


def _texts(
    value: object,
    context: str,
    *,
    allow_empty: bool = True,
    normalize: bool = False,
) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ArtifactValidationError(f"{context} is invalid.")
    result = [_text(item, context, limit=2048) for item in value]
    if normalize:
        result = sorted(result)
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _derived(prefix: str, body: Mapping[str, object]) -> str:
    return f"{prefix}-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"


def _content_derived(
    value: Mapping[str, object], *, id_field: str, prefix: str
) -> dict[str, object]:
    body = {key: item for key, item in value.items() if key != id_field}
    if value[id_field] != _derived(prefix, body):
        raise ArtifactValidationError(f"{id_field} is not content-derived.")
    return dict(value)


def _query(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "coverage_targets",
            "parent_query_id",
            "providers",
            "purpose",
            "query_id",
            "text",
        },
        "LiteratureQueryPlan query",
    )
    providers = (
        sorted(
            _identifier(item, "Literature query provider") for item in raw["providers"]
        )
        if isinstance(raw["providers"], list)
        else []
    )
    if (
        not providers
        or len(providers) != len(set(providers))
        or not set(providers) <= _PROVIDERS - {"local"}
    ):
        raise ArtifactValidationError("Literature query providers are invalid.")
    parent = raw["parent_query_id"]
    if parent is not None:
        parent = _identifier(parent, "Literature query parent")
    body = {
        "text": _text(raw["text"], "Literature query text", limit=1024),
        "purpose": _identifier(raw["purpose"], "Literature query purpose"),
        "providers": providers,
        "coverage_targets": _texts(
            raw["coverage_targets"],
            "Literature query coverage",
            allow_empty=False,
            normalize=True,
        ),
        "parent_query_id": parent,
    }
    query_id = _identifier(raw["query_id"], "Literature query ID")
    if query_id != _derived("query", body):
        raise ArtifactValidationError("Literature query ID is not content-derived.")
    return {"query_id": query_id, **body}


def build_literature_query(**fields: object) -> dict[str, object]:
    body = {
        "text": fields["text"],
        "purpose": fields["purpose"],
        "providers": sorted(fields["providers"]),
        "coverage_targets": sorted(fields["coverage_targets"]),
        "parent_query_id": fields.get("parent_query_id"),
    }
    return _query({"query_id": _derived("query", body), **body})


def validate_literature_query_plan_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "date_boundary",
            "evidence_gap_sha256",
            "exclusion",
            "inclusion",
            "max_queries",
            "parent_plan_sha256",
            "queries",
            "query_plan_id",
            "revision",
            "revision_source_sha256",
            "schema_version",
            "scope_sha256",
        },
        "LiteratureQueryPlan v2",
    )
    if raw["schema_version"] != LITERATURE_QUERY_PLAN_V2_SCHEMA:
        raise ArtifactValidationError("LiteratureQueryPlan v2 schema is unsupported.")
    revision = raw["revision"]
    maximum = raw["max_queries"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ArtifactValidationError("LiteratureQueryPlan v2 revision is invalid.")
    if (
        isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or not 1 <= maximum <= 8
    ):
        raise ArtifactValidationError("LiteratureQueryPlan v2 query limit is invalid.")
    if (
        not isinstance(raw["queries"], list)
        or not raw["queries"]
        or len(raw["queries"]) > maximum
    ):
        raise ArtifactValidationError("LiteratureQueryPlan v2 queries are invalid.")
    queries = [_query(item) for item in raw["queries"]]
    normalized_text = [
        " ".join(str(item["text"]).casefold().split()) for item in queries
    ]
    if len({item["query_id"] for item in queries}) != len(queries) or len(
        set(normalized_text)
    ) != len(queries):
        raise ArtifactValidationError("LiteratureQueryPlan v2 repeats a query.")
    normalized = {
        "schema_version": LITERATURE_QUERY_PLAN_V2_SCHEMA,
        "query_plan_id": _identifier(raw["query_plan_id"], "LiteratureQueryPlan v2 ID"),
        "scope_sha256": _sha(raw["scope_sha256"], "LiteratureQueryPlan v2 scope"),
        "revision": revision,
        "parent_plan_sha256": _optional_sha(
            raw["parent_plan_sha256"], "LiteratureQueryPlan v2 parent"
        ),
        "evidence_gap_sha256": _optional_sha(
            raw["evidence_gap_sha256"], "LiteratureQueryPlan v2 gap"
        ),
        "revision_source_sha256": _optional_sha(
            raw["revision_source_sha256"],
            "LiteratureQueryPlan v2 revision source",
        ),
        "queries": queries,
        "max_queries": maximum,
        "date_boundary": _text(
            raw["date_boundary"], "LiteratureQueryPlan v2 date boundary"
        ),
        "inclusion": _texts(
            raw["inclusion"], "LiteratureQueryPlan v2 inclusion", allow_empty=False
        ),
        "exclusion": _texts(
            raw["exclusion"], "LiteratureQueryPlan v2 exclusion", allow_empty=False
        ),
    }
    if (revision == 1) != (normalized["parent_plan_sha256"] is None):
        raise ArtifactValidationError(
            "LiteratureQueryPlan v2 revision and parent differ."
        )
    if revision == 1 and (
        normalized["evidence_gap_sha256"] is not None
        or normalized["revision_source_sha256"] is not None
    ):
        raise ArtifactValidationError(
            "Initial LiteratureQueryPlan cannot bind a revision source."
        )
    if revision > 1 and (
        (normalized["evidence_gap_sha256"] is None)
        == (normalized["revision_source_sha256"] is None)
    ):
        raise ArtifactValidationError(
            "A LiteratureQueryPlan revision must bind exactly one revision source."
        )
    return _content_derived(
        normalized, id_field="query_plan_id", prefix="query-plan-v2"
    )


def build_literature_query_plan_v2(**fields: object) -> dict[str, object]:
    body = {"schema_version": LITERATURE_QUERY_PLAN_V2_SCHEMA, **fields}
    return validate_literature_query_plan_v2(
        {"query_plan_id": _derived("query-plan-v2", body), **body}
    )


def _normal_doi(value: object) -> str | None:
    if value is None:
        return None
    text = _text(value, "PaperCandidate DOI", limit=512).casefold()
    if text.startswith("https://doi.org/"):
        text = text[len("https://doi.org/") :]
    if _DOI.fullmatch(text) is None:
        raise ArtifactValidationError("PaperCandidate DOI is invalid.")
    return text


def _normal_arxiv(value: object) -> str | None:
    if value is None:
        return None
    text = _text(value, "PaperCandidate arXiv ID", limit=128)
    if _ARXIV.fullmatch(text) is None:
        raise ArtifactValidationError("PaperCandidate arXiv ID is invalid.")
    return text


def _normal_openalex(value: object) -> str | None:
    if value is None:
        return None
    text = _text(value, "PaperCandidate OpenAlex ID", limit=128).upper()
    if _OPENALEX.fullmatch(text) is None:
        raise ArtifactValidationError("PaperCandidate OpenAlex ID is invalid.")
    return text


def _origin(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"ordinal", "provider", "provider_id", "query_ids"},
        "PaperCandidate retrieval origin",
    )
    ordinal = raw["ordinal"]
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
        raise ArtifactValidationError("PaperCandidate retrieval ordinal is invalid.")
    provider = _identifier(raw["provider"], "PaperCandidate origin provider")
    if provider not in _PROVIDERS - {"local"}:
        raise ArtifactValidationError("PaperCandidate retrieval provider is invalid.")
    return {
        "provider": provider,
        "provider_id": _text(
            raw["provider_id"], "PaperCandidate provider ID", limit=512
        ),
        "query_ids": (
            sorted(
                _identifier(item, "PaperCandidate query ID")
                for item in raw["query_ids"]
            )
            if isinstance(raw["query_ids"], list)
            else []
        ),
        "ordinal": ordinal,
    }


def _access_location(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"license", "location_type", "locator", "provider", "version"},
        "PaperCandidate access location",
    )
    provider = _identifier(raw["provider"], "PaperCandidate access provider")
    location_type = raw["location_type"]
    if provider not in _PROVIDERS or location_type not in {
        "arxiv_pdf",
        "openalex_oa_pdf",
        "local_pdf",
    }:
        raise ArtifactValidationError("PaperCandidate access route is invalid.")
    locator = _text(raw["locator"], "PaperCandidate access locator", limit=2048)
    if location_type in {"arxiv_pdf", "openalex_oa_pdf"}:
        parsed = urllib.parse.urlsplit(locator)
        if (
            parsed.scheme.casefold() != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ArtifactValidationError(
                "PaperCandidate provider PDF locator is unsafe."
            )
    else:
        path = PurePosixPath(locator)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in locator
            or not locator.startswith("local-pdf/")
        ):
            raise ArtifactValidationError("PaperCandidate local PDF locator is unsafe.")
    return {
        "provider": provider,
        "location_type": str(location_type),
        "locator": locator,
        "version": _optional_text(
            raw["version"], "PaperCandidate access version", limit=256
        ),
        "license": _optional_text(
            raw["license"], "PaperCandidate access license", limit=512
        ),
    }


def _candidate_identity(
    doi: str | None, arxiv_id: str | None, openalex_id: str | None
) -> dict[str, str]:
    if doi:
        return {"kind": "doi", "value": doi}
    if arxiv_id:
        return {"kind": "arxiv", "value": arxiv_id.casefold()}
    if openalex_id:
        return {"kind": "openalex", "value": openalex_id.casefold()}
    raise ArtifactValidationError("PaperCandidate lacks a stable provider identity.")


def validate_paper_candidate_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "abstract",
            "access_locations",
            "arxiv_id",
            "authors",
            "candidate_id",
            "doi",
            "identity_verified",
            "merge_basis",
            "openalex_id",
            "retrieval_origins",
            "schema_version",
            "title",
            "year",
        },
        "PaperCandidate v2",
    )
    if (
        raw["schema_version"] != PAPER_CANDIDATE_V2_SCHEMA
        or raw["identity_verified"] is not True
    ):
        raise ArtifactValidationError(
            "PaperCandidate v2 schema or identity is invalid."
        )
    year = raw["year"]
    if isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 2100:
        raise ArtifactValidationError("PaperCandidate v2 year is invalid.")
    doi = _normal_doi(raw["doi"])
    arxiv_id = _normal_arxiv(raw["arxiv_id"])
    openalex_id = _normal_openalex(raw["openalex_id"])
    origins = (
        [_origin(item) for item in raw["retrieval_origins"]]
        if isinstance(raw["retrieval_origins"], list)
        else []
    )
    if not origins or sorted(item["ordinal"] for item in origins) != list(
        range(1, len(origins) + 1)
    ):
        raise ArtifactValidationError(
            "PaperCandidate retrieval origins are not ordered."
        )
    origin_keys = [(item["provider"], item["provider_id"]) for item in origins]
    if len(origin_keys) != len(set(origin_keys)):
        raise ArtifactValidationError(
            "PaperCandidate retrieval origins are duplicated."
        )
    locations = (
        [_access_location(item) for item in raw["access_locations"]]
        if isinstance(raw["access_locations"], list)
        else []
    )
    location_keys = [
        (item["provider"], item["location_type"], item["locator"]) for item in locations
    ]
    if len(location_keys) != len(set(location_keys)):
        raise ArtifactValidationError("PaperCandidate access locations are duplicated.")
    abstract = raw["abstract"]
    if not isinstance(abstract, str) or len(abstract) > 8192 or any(
        ord(character) < 32 and character not in "\n\t" for character in abstract
    ) or (not abstract.strip() and raw["merge_basis"] != "metadata_only"):
        raise ArtifactValidationError("PaperCandidate v2 abstract is invalid.")
    normalized = {
        "schema_version": PAPER_CANDIDATE_V2_SCHEMA,
        "candidate_id": _identifier(raw["candidate_id"], "PaperCandidate v2 ID"),
        "doi": doi,
        "arxiv_id": arxiv_id,
        "openalex_id": openalex_id,
        "title": _text(raw["title"], "PaperCandidate v2 title"),
        "authors": _texts(
            raw["authors"], "PaperCandidate v2 authors", allow_empty=False
        ),
        "year": year,
        "abstract": abstract.strip(),
        "retrieval_origins": origins,
        "access_locations": locations,
        "identity_verified": True,
        "merge_basis": _identifier(raw["merge_basis"], "PaperCandidate v2 merge basis"),
    }
    expected = _derived("paper-v2", _candidate_identity(doi, arxiv_id, openalex_id))
    if normalized["candidate_id"] != expected:
        raise ArtifactValidationError("PaperCandidate v2 ID is not provider-derived.")
    return normalized


def build_paper_candidate_v2(**fields: object) -> dict[str, object]:
    doi = _normal_doi(fields.get("doi"))
    arxiv_id = _normal_arxiv(fields.get("arxiv_id"))
    openalex_id = _normal_openalex(fields.get("openalex_id"))
    return validate_paper_candidate_v2(
        {
            "schema_version": PAPER_CANDIDATE_V2_SCHEMA,
            "candidate_id": _derived(
                "paper-v2", _candidate_identity(doi, arxiv_id, openalex_id)
            ),
            **fields,
            "doi": doi,
            "arxiv_id": arxiv_id,
            "openalex_id": openalex_id,
        }
    )


def _provider_attempt(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "failure_class",
            "provider",
            "reason_code",
            "request_sha256",
            "result_count",
            "status",
        },
        "LiteratureSearchReceipt provider attempt",
    )
    provider = _identifier(raw["provider"], "LiteratureSearchReceipt provider")
    if provider not in _PROVIDERS - {"local"} or raw["status"] not in {
        "completed",
        "zero_results",
        "failed",
        "unavailable",
    }:
        raise ArtifactValidationError(
            "LiteratureSearchReceipt provider attempt is invalid."
        )
    count = raw["result_count"]
    if (
        isinstance(count, bool)
        or not isinstance(count, int)
        or count < 0
        or (raw["status"] == "completed") != (count > 0)
    ):
        raise ArtifactValidationError(
            "LiteratureSearchReceipt provider result count is invalid."
        )
    failure = raw["failure_class"]
    if raw["status"] in {"completed", "zero_results"}:
        if failure is not None:
            raise ArtifactValidationError(
                "Successful provider attempt cannot have a failure."
            )
    else:
        failure = _identifier(failure, "LiteratureSearchReceipt provider failure")
    return {
        "provider": provider,
        "status": raw["status"],
        "result_count": count,
        "failure_class": failure,
        "reason_code": _identifier(
            raw["reason_code"], "LiteratureSearchReceipt provider reason"
        ),
        "request_sha256": _sha(
            raw["request_sha256"], "LiteratureSearchReceipt provider request"
        ),
    }


def _search_status(attempts: Sequence[Mapping[str, object]]) -> str:
    statuses = {str(item["status"]) for item in attempts}
    if "completed" in statuses:
        return "partial" if statuses & {"failed", "unavailable"} else "completed"
    if statuses == {"zero_results"}:
        return "zero_results"
    # A mixed receipt is still inconclusive when at least one provider was
    # unavailable and the remaining providers returned no candidates.  The
    # successful zero-result legs are useful evidence about availability, but
    # they cannot establish a scientific no-match while another enabled
    # provider was not evaluated.  Preserve this as a terminal, reviewable
    # limitation so Policy may continue with an explicit open question.
    if ("unavailable" in statuses and "zero_results" in statuses
            and statuses <= {"unavailable", "zero_results", "failed"}):
        return "inconclusive_provider"
    if statuses <= {"unavailable"}:
        # An all-provider outage is an evidence availability result, not a
        # scientific zero-result. Keep it durable so Policy and downstream
        # proposal stages can preserve the open question without rewriting the
        # provider receipts.
        reasons = {str(item.get("reason_code")) for item in attempts}
        if reasons and reasons <= {
            "authentication_required", "provider_forbidden", "provider_quarantined"
        }:
            return "inconclusive_provider"
        return "unavailable"
    return "failed"


def validate_literature_search_receipt_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidates",
            "provider_attempts",
            "query_id",
            "query_plan_sha256",
            "query_text",
            "schema_version",
            "search_receipt_id",
            "status",
            "validation_injected",
        },
        "LiteratureSearchReceipt v2",
    )
    if raw["schema_version"] != LITERATURE_SEARCH_RECEIPT_V2_SCHEMA or not isinstance(
        raw["validation_injected"], bool
    ):
        raise ArtifactValidationError("LiteratureSearchReceipt v2 schema is invalid.")
    attempts = (
        [_provider_attempt(item) for item in raw["provider_attempts"]]
        if isinstance(raw["provider_attempts"], list)
        else []
    )
    if not attempts or len({item["provider"] for item in attempts}) != len(attempts):
        raise ArtifactValidationError(
            "LiteratureSearchReceipt v2 provider attempts are invalid."
        )
    attempts.sort(key=lambda item: str(item["provider"]))
    candidates = (
        [validate_paper_candidate_v2(item) for item in raw["candidates"]]
        if isinstance(raw["candidates"], list)
        else []
    )
    actual = {provider: 0 for provider in (str(item["provider"]) for item in attempts)}
    for candidate in candidates:
        for origin in candidate["retrieval_origins"]:
            if origin["provider"] in actual:
                actual[str(origin["provider"])] += 1
    declared = {str(item["provider"]): int(item["result_count"]) for item in attempts}
    if actual != declared:
        raise ArtifactValidationError(
            "LiteratureSearchReceipt v2 provider counts differ from candidates."
        )
    normalized = {
        "schema_version": LITERATURE_SEARCH_RECEIPT_V2_SCHEMA,
        "search_receipt_id": _identifier(
            raw["search_receipt_id"], "LiteratureSearchReceipt v2 ID"
        ),
        "query_plan_sha256": _sha(
            raw["query_plan_sha256"], "LiteratureSearchReceipt v2 plan"
        ),
        "query_id": _identifier(raw["query_id"], "LiteratureSearchReceipt v2 query"),
        "query_text": _text(
            raw["query_text"], "LiteratureSearchReceipt v2 query text", limit=1024
        ),
        "provider_attempts": attempts,
        "status": str(raw["status"]),
        "validation_injected": raw["validation_injected"],
        "candidates": sorted(candidates, key=lambda item: str(item["candidate_id"])),
    }
    if normalized["status"] != _search_status(attempts):
        raise ArtifactValidationError(
            "LiteratureSearchReceipt v2 masks provider status."
        )
    return _content_derived(
        normalized, id_field="search_receipt_id", prefix="search-receipt-v2"
    )


def build_literature_search_receipt_v2(**fields: object) -> dict[str, object]:
    attempts = sorted(
        fields["provider_attempts"], key=lambda item: str(item["provider"])
    )
    body = {
        "schema_version": LITERATURE_SEARCH_RECEIPT_V2_SCHEMA,
        **fields,
        "provider_attempts": attempts,
        "status": _search_status(attempts),
        "candidates": sorted(
            fields["candidates"], key=lambda item: str(item["candidate_id"])
        ),
    }
    return validate_literature_search_receipt_v2(
        {"search_receipt_id": _derived("search-receipt-v2", body), **body}
    )


def validate_paper_candidate_set_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"candidate_set_id", "candidates", "schema_version", "source_receipt_sha256"},
        "PaperCandidateSet v2",
    )
    if raw["schema_version"] != PAPER_CANDIDATE_SET_V2_SCHEMA:
        raise ArtifactValidationError("PaperCandidateSet v2 schema is unsupported.")
    receipts = (
        sorted(
            _sha(item, "PaperCandidateSet v2 receipt")
            for item in raw["source_receipt_sha256"]
        )
        if isinstance(raw["source_receipt_sha256"], list)
        else []
    )
    candidates = (
        [validate_paper_candidate_v2(item) for item in raw["candidates"]]
        if isinstance(raw["candidates"], list)
        else []
    )
    if (
        not receipts
        or not candidates
        or len(receipts) != len(set(receipts))
        or len({item["candidate_id"] for item in candidates}) != len(candidates)
    ):
        raise ArtifactValidationError("PaperCandidateSet v2 content is invalid.")
    normalized = {
        "schema_version": PAPER_CANDIDATE_SET_V2_SCHEMA,
        "candidate_set_id": _identifier(
            raw["candidate_set_id"], "PaperCandidateSet v2 ID"
        ),
        "source_receipt_sha256": receipts,
        "candidates": sorted(candidates, key=lambda item: str(item["candidate_id"])),
    }
    return _content_derived(
        normalized, id_field="candidate_set_id", prefix="candidate-set-v2"
    )


def build_paper_candidate_set_v2(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": PAPER_CANDIDATE_SET_V2_SCHEMA,
        **fields,
        "source_receipt_sha256": sorted(fields["source_receipt_sha256"]),
        "candidates": sorted(
            fields["candidates"], key=lambda item: str(item["candidate_id"])
        ),
    }
    return validate_paper_candidate_set_v2(
        {"candidate_set_id": _derived("candidate-set-v2", body), **body}
    )


def validate_candidate_review_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_set_sha256",
            "items",
            "reason_code",
            "review_id",
            "reviewer_identity",
            "revision_requests",
            "schema_version",
            "status",
        },
        "CandidateReview v2",
    )
    if raw["schema_version"] != CANDIDATE_REVIEW_V2_SCHEMA or raw["status"] not in {
        "accepted",
        "revision_required",
    }:
        raise ArtifactValidationError("CandidateReview v2 schema or status is invalid.")
    identity = _exact(
        raw["reviewer_identity"],
        {"adapter_id", "model_id", "provider_endpoint_id"},
        "CandidateReview v2 identity",
    )
    items = []
    for value_item in raw["items"] if isinstance(raw["items"], list) else []:
        item = _exact(
            value_item,
            {"candidate_id", "reason_code", "verdict"},
            "CandidateReview v2 item",
        )
        if item["verdict"] not in {"accepted", "rejected", "support_only"}:
            raise ArtifactValidationError("CandidateReview v2 verdict is invalid.")
        items.append(
            {
                "candidate_id": _identifier(
                    item["candidate_id"], "CandidateReview v2 candidate"
                ),
                "verdict": item["verdict"],
                "reason_code": _identifier(
                    item["reason_code"], "CandidateReview v2 reason"
                ),
            }
        )
    requests = []
    for request_value in (
        raw["revision_requests"] if isinstance(raw["revision_requests"], list) else []
    ):
        request = _exact(
            request_value,
            {"coverage_target", "query_id", "reason_code"},
            "CandidateReview v2 revision request",
        )
        requests.append(
            {
                "query_id": _identifier(
                    request["query_id"], "CandidateReview v2 query"
                ),
                "coverage_target": _text(
                    request["coverage_target"], "CandidateReview v2 coverage"
                ),
                "reason_code": _identifier(
                    request["reason_code"], "CandidateReview v2 revision reason"
                ),
            }
        )
    if not items or len({item["candidate_id"] for item in items}) != len(items):
        raise ArtifactValidationError("CandidateReview v2 items are invalid.")
    if (raw["status"] == "revision_required") != bool(requests):
        raise ArtifactValidationError(
            "CandidateReview v2 revision status differs from requests."
        )
    normalized = {
        "schema_version": CANDIDATE_REVIEW_V2_SCHEMA,
        "review_id": _identifier(raw["review_id"], "CandidateReview v2 ID"),
        "candidate_set_sha256": _sha(
            raw["candidate_set_sha256"], "CandidateReview v2 candidate set"
        ),
        "reviewer_identity": {
            key: (_model_name if key == "model_id" else _identifier)(identity[key], f"CandidateReview v2 {key}")
            for key in sorted(identity)
        },
        "items": sorted(items, key=lambda item: str(item["candidate_id"])),
        "status": raw["status"],
        "reason_code": _identifier(raw["reason_code"], "CandidateReview v2 reason"),
        "revision_requests": sorted(
            requests,
            key=lambda item: (str(item["query_id"]), str(item["coverage_target"])),
        ),
    }
    return _content_derived(
        normalized, id_field="review_id", prefix="candidate-review-v2"
    )


def build_candidate_review_v2(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": CANDIDATE_REVIEW_V2_SCHEMA,
        **fields,
        "reviewer_identity": dict(sorted(fields["reviewer_identity"].items())),
        "items": sorted(fields["items"], key=lambda item: str(item["candidate_id"])),
        "revision_requests": sorted(
            fields["revision_requests"],
            key=lambda item: (str(item["query_id"]), str(item["coverage_target"])),
        ),
    }
    return validate_candidate_review_v2(
        {"review_id": _derived("candidate-review-v2", body), **body}
    )


def validate_literature_shortlist_v2(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "accepted",
            "candidate_set_sha256",
            "coverage",
            "max_items",
            "parent_shortlist_sha256",
            "query_plan_sha256",
            "rejected",
            "review_sha256",
            "revision",
            "schema_version",
            "shortlist_id",
            "unresolved_gaps",
        },
        "LiteratureShortlist v2",
    )
    if raw["schema_version"] != LITERATURE_SHORTLIST_V2_SCHEMA:
        raise ArtifactValidationError("LiteratureShortlist v2 schema is unsupported.")
    revision, maximum = raw["revision"], raw["max_items"]
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 1
        or isinstance(maximum, bool)
        or not isinstance(maximum, int)
        or not 1 <= maximum <= 30
    ):
        raise ArtifactValidationError("LiteratureShortlist v2 bounds are invalid.")
    accepted = (
        sorted(
            _identifier(item, "LiteratureShortlist v2 accepted")
            for item in raw["accepted"]
        )
        if isinstance(raw["accepted"], list)
        else []
    )
    rejected = (
        sorted(
            _identifier(item, "LiteratureShortlist v2 rejected")
            for item in raw["rejected"]
        )
        if isinstance(raw["rejected"], list)
        else []
    )
    if not accepted or len(accepted) > maximum or set(accepted) & set(rejected):
        raise ArtifactValidationError("LiteratureShortlist v2 selections are invalid.")
    normalized = {
        "schema_version": LITERATURE_SHORTLIST_V2_SCHEMA,
        "shortlist_id": _identifier(raw["shortlist_id"], "LiteratureShortlist v2 ID"),
        "revision": revision,
        "parent_shortlist_sha256": _optional_sha(
            raw["parent_shortlist_sha256"], "LiteratureShortlist v2 parent"
        ),
        "query_plan_sha256": _sha(
            raw["query_plan_sha256"], "LiteratureShortlist v2 plan"
        ),
        "candidate_set_sha256": _sha(
            raw["candidate_set_sha256"], "LiteratureShortlist v2 candidate set"
        ),
        "review_sha256": _sha(raw["review_sha256"], "LiteratureShortlist v2 review"),
        "accepted": accepted,
        "rejected": rejected,
        "coverage": _texts(
            raw["coverage"], "LiteratureShortlist v2 coverage", allow_empty=False
        ),
        "unresolved_gaps": _texts(
            raw["unresolved_gaps"], "LiteratureShortlist v2 gaps"
        ),
        "max_items": maximum,
    }
    if (revision == 1) != (normalized["parent_shortlist_sha256"] is None):
        raise ArtifactValidationError(
            "LiteratureShortlist v2 revision and parent differ."
        )
    return _content_derived(normalized, id_field="shortlist_id", prefix="shortlist-v2")


def build_literature_shortlist_v2(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": LITERATURE_SHORTLIST_V2_SCHEMA,
        **fields,
        "accepted": sorted(fields["accepted"]),
        "rejected": sorted(fields["rejected"]),
    }
    return validate_literature_shortlist_v2(
        {"shortlist_id": _derived("shortlist-v2", body), **body}
    )


def _integer(
    value: object, context: str, *, minimum: int = 0, maximum: int | None = None
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or (maximum is not None and value > maximum)
    ):
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _route(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"license", "location_type", "locator", "provider", "version"},
        "Full-text route",
    )
    provider = _identifier(raw["provider"], "Full-text route provider")
    location_type = raw["location_type"]
    if provider not in _PROVIDERS or location_type not in {
        "arxiv_pdf",
        "openalex_oa_pdf",
        "local_pdf",
    }:
        raise ArtifactValidationError("Full-text route identity is invalid.")
    locator = _text(raw["locator"], "Full-text route locator", limit=2048)
    if location_type in {"arxiv_pdf", "openalex_oa_pdf"}:
        parsed = urllib.parse.urlsplit(locator)
        if (
            parsed.scheme.casefold() != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ArtifactValidationError("Full-text provider route is unsafe.")
    else:
        path = PurePosixPath(locator)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in locator
            or not locator.startswith("local-pdf/")
        ):
            raise ArtifactValidationError("Full-text local route is unsafe.")
    return {
        "provider": provider,
        "location_type": str(location_type),
        "locator": locator,
        "version": _optional_text(raw["version"], "Full-text route version", limit=256),
        "license": _optional_text(raw["license"], "Full-text route license", limit=512),
    }


def validate_fulltext_acquisition_plan(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_id",
            "max_bytes",
            "plan_id",
            "routes",
            "schema_version",
            "shortlist_sha256",
        },
        "FullTextAcquisitionPlan",
    )
    if raw["schema_version"] != FULLTEXT_ACQUISITION_PLAN_SCHEMA:
        raise ArtifactValidationError("FullTextAcquisitionPlan schema is unsupported.")
    routes = (
        [_route(item) for item in raw["routes"]]
        if isinstance(raw["routes"], list)
        else []
    )
    if len(
        {(item["provider"], item["location_type"], item["locator"]) for item in routes}
    ) != len(routes):
        raise ArtifactValidationError("FullTextAcquisitionPlan routes are invalid.")
    normalized = {
        "schema_version": FULLTEXT_ACQUISITION_PLAN_SCHEMA,
        "plan_id": _identifier(raw["plan_id"], "FullTextAcquisitionPlan ID"),
        "shortlist_sha256": _sha(
            raw["shortlist_sha256"], "FullTextAcquisitionPlan shortlist"
        ),
        "candidate_id": _identifier(
            raw["candidate_id"], "FullTextAcquisitionPlan candidate"
        ),
        "routes": routes,
        "max_bytes": _integer(
            raw["max_bytes"],
            "FullTextAcquisitionPlan byte limit",
            minimum=1,
            maximum=128 * 1024 * 1024,
        ),
    }
    return _content_derived(normalized, id_field="plan_id", prefix="fulltext-plan")


def build_fulltext_acquisition_plan(**fields: object) -> dict[str, object]:
    body = {"schema_version": FULLTEXT_ACQUISITION_PLAN_SCHEMA, **fields}
    return validate_fulltext_acquisition_plan(
        {"plan_id": _derived("fulltext-plan", body), **body}
    )


def _acquisition_attempt(value: object, *, version2: bool = False) -> dict[str, object]:
    raw = _exact(
        value,
        {"failure_class", "reason_code", "route", "status"}
        | ({"diagnostic"} if version2 else set()),
        "FullTextReceipt attempt",
    )
    if raw["status"] not in {
        "acquired",
        "failed",
        "unavailable",
        "identity_unresolved",
    }:
        raise ArtifactValidationError("FullTextReceipt attempt status is invalid.")
    failure = raw["failure_class"]
    if raw["status"] == "acquired":
        if failure is not None:
            raise ArtifactValidationError("Acquired full text cannot have a failure.")
    else:
        failure = _identifier(failure, "FullTextReceipt failure")
    normalized = {
        "route": _route(raw["route"]),
        "status": raw["status"],
        "failure_class": failure,
        "reason_code": _identifier(raw["reason_code"], "FullTextReceipt reason"),
    }
    if version2:
        diagnostic = raw["diagnostic"]
        if raw["status"] == "acquired":
            if diagnostic is not None:
                raise ArtifactValidationError("Acquired full text cannot have a failure diagnostic.")
        else:
            details = _exact(diagnostic, {"http_status", "phase", "retry_after"},
                             "FullTextReceipt diagnostic")
            status = details["http_status"]
            if status is not None:
                status = _integer(status, "FullTextReceipt HTTP status", minimum=100, maximum=599)
            details = {"phase": _identifier(details["phase"], "FullTextReceipt failure phase"),
                       "http_status": status,
                       "retry_after": _optional_text(details["retry_after"],
                                                       "FullTextReceipt Retry-After", limit=128)}
            diagnostic = details
        normalized["diagnostic"] = diagnostic
    return normalized


def validate_fulltext_receipt(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "attempts",
            "candidate_id",
            "license",
            "media_type",
            "pdf_sha256",
            "plan_sha256",
            "receipt_id",
            "schema_version",
            "selected_route_index",
            "size_bytes",
            "status",
        },
        "FullTextReceipt",
    )
    if raw["schema_version"] not in {FULLTEXT_RECEIPT_SCHEMA, FULLTEXT_RECEIPT_V2_SCHEMA} or raw["status"] not in {
        "acquired",
        "failed",
        "unavailable",
        "identity_unresolved",
    }:
        raise ArtifactValidationError("FullTextReceipt schema or status is invalid.")
    attempts = (
        [
            _acquisition_attempt(
                item,
                version2=raw["schema_version"] == FULLTEXT_RECEIPT_V2_SCHEMA,
            )
            for item in raw["attempts"]
        ]
        if isinstance(raw["attempts"], list)
        else []
    )
    if not attempts and raw["status"] not in {"identity_unresolved", "unavailable"}:
        raise ArtifactValidationError("FullTextReceipt attempts are empty.")
    selected = raw["selected_route_index"]
    pdf_sha = raw["pdf_sha256"]
    size = raw["size_bytes"]
    if raw["status"] == "acquired":
        selected = _integer(
            selected, "FullTextReceipt selected route", maximum=len(attempts) - 1
        )
        if (
            attempts[selected]["status"] != "acquired"
            or sum(item["status"] == "acquired" for item in attempts) != 1
        ):
            raise ArtifactValidationError(
                "FullTextReceipt selected route was not uniquely acquired."
            )
        pdf_sha = _sha(pdf_sha, "FullTextReceipt PDF")
        size = _integer(size, "FullTextReceipt byte size", minimum=5)
        if raw["media_type"] != "application/pdf":
            raise ArtifactValidationError("FullTextReceipt media type is invalid.")
    else:
        if (
            selected is not None
            or pdf_sha is not None
            or size != 0
            or raw["media_type"] is not None
            or raw["license"] is not None
        ):
            raise ArtifactValidationError("Unacquired FullTextReceipt publishes a PDF.")
    normalized = {
        "schema_version": raw["schema_version"],
        "receipt_id": _identifier(raw["receipt_id"], "FullTextReceipt ID"),
        "plan_sha256": _sha(raw["plan_sha256"], "FullTextReceipt plan"),
        "candidate_id": _identifier(raw["candidate_id"], "FullTextReceipt candidate"),
        "status": raw["status"],
        "attempts": attempts,
        "selected_route_index": selected,
        "pdf_sha256": pdf_sha,
        "size_bytes": size,
        "media_type": _optional_text(
            raw["media_type"], "FullTextReceipt media type", limit=128
        ),
        "license": _optional_text(raw["license"], "FullTextReceipt license", limit=512),
    }
    prefix = (
        "fulltext-receipt-v2"
        if raw["schema_version"] == FULLTEXT_RECEIPT_V2_SCHEMA
        else "fulltext-receipt"
    )
    return _content_derived(normalized, id_field="receipt_id", prefix=prefix)


def build_fulltext_receipt(**fields: object) -> dict[str, object]:
    body = {"schema_version": FULLTEXT_RECEIPT_SCHEMA, **fields}
    return validate_fulltext_receipt(
        {"receipt_id": _derived("fulltext-receipt", body), **body}
    )


def build_fulltext_receipt_v2(**fields: object) -> dict[str, object]:
    body = {"schema_version": FULLTEXT_RECEIPT_V2_SCHEMA, **fields}
    return validate_fulltext_receipt(
        {"receipt_id": _derived("fulltext-receipt-v2", body), **body}
    )


def validate_parsed_paper(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_id",
            "chunk_index_sha256",
            "document_text_sha256",
            "error_code",
            "page_count",
            "parsed_paper_id",
            "parser",
            "parser_version",
            "pdf_sha256",
            "schema_version",
            "section_count",
            "status",
        },
        "ParsedPaper",
    )
    if raw["schema_version"] != PARSED_PAPER_SCHEMA or raw["status"] not in {
        "parsed",
        "failed",
        "unavailable",
    }:
        raise ArtifactValidationError("ParsedPaper schema or status is invalid.")
    if raw["status"] == "parsed":
        if raw["error_code"] is not None:
            raise ArtifactValidationError("ParsedPaper success has an error.")
        document_sha = _sha(raw["document_text_sha256"], "ParsedPaper document text")
        chunk_sha = _sha(raw["chunk_index_sha256"], "ParsedPaper chunk index")
        sections = _integer(
            raw["section_count"], "ParsedPaper section count", minimum=1
        )
    else:
        if (
            raw["document_text_sha256"] is not None
            or raw["chunk_index_sha256"] is not None
            or raw["section_count"] != 0
        ):
            raise ArtifactValidationError(
                "Failed ParsedPaper publishes parsed content."
            )
        document_sha, chunk_sha, sections = None, None, 0
    pages = raw["page_count"]
    if pages is not None:
        pages = _integer(pages, "ParsedPaper page count", minimum=1)
    normalized = {
        "schema_version": PARSED_PAPER_SCHEMA,
        "parsed_paper_id": _identifier(raw["parsed_paper_id"], "ParsedPaper ID"),
        "candidate_id": _identifier(raw["candidate_id"], "ParsedPaper candidate"),
        "pdf_sha256": _sha(raw["pdf_sha256"], "ParsedPaper PDF"),
        "parser": _identifier(raw["parser"], "ParsedPaper parser"),
        "parser_version": _text(
            raw["parser_version"], "ParsedPaper parser version", limit=128
        ),
        "status": raw["status"],
        "document_text_sha256": document_sha,
        "chunk_index_sha256": chunk_sha,
        "page_count": pages,
        "section_count": sections,
        "error_code": (
            None
            if raw["error_code"] is None
            else _identifier(raw["error_code"], "ParsedPaper error")
        ),
    }
    return _content_derived(
        normalized, id_field="parsed_paper_id", prefix="parsed-paper"
    )


def build_parsed_paper(**fields: object) -> dict[str, object]:
    body = {"schema_version": PARSED_PAPER_SCHEMA, **fields}
    return validate_parsed_paper(
        {"parsed_paper_id": _derived("parsed-paper", body), **body}
    )


def _source_chunk(value: object, *, document_sha256: str) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "char_end",
            "char_start",
            "chunk_id",
            "page",
            "section",
            "text",
            "text_sha256",
        },
        "SourceChunk",
    )
    start = _integer(raw["char_start"], "SourceChunk start")
    end = _integer(raw["char_end"], "SourceChunk end", minimum=start + 1)
    text = _text(raw["text"], "SourceChunk text", limit=100_000)
    digest = _sha(raw["text_sha256"], "SourceChunk text hash")
    if (
        end - start != len(text)
        or hashlib.sha256(text.encode("utf-8")).hexdigest() != digest
    ):
        raise ArtifactValidationError("SourceChunk range or hash differs from text.")
    page = raw["page"]
    if page is not None:
        page = _integer(page, "SourceChunk page", minimum=1)
    identity = {
        "document_text_sha256": document_sha256,
        "char_start": start,
        "char_end": end,
        "text_sha256": digest,
    }
    if raw["chunk_id"] != _derived("source-chunk", identity):
        raise ArtifactValidationError("SourceChunk ID is not source-derived.")
    return {
        "chunk_id": raw["chunk_id"],
        "section": _text(raw["section"], "SourceChunk section", limit=512),
        "page": page,
        "char_start": start,
        "char_end": end,
        "text": text,
        "text_sha256": digest,
    }


def build_source_chunk(
    *,
    document_text_sha256: str,
    section: str,
    page: int | None,
    char_start: int,
    text: str,
) -> dict[str, object]:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    identity = {
        "document_text_sha256": document_text_sha256,
        "char_start": char_start,
        "char_end": char_start + len(text),
        "text_sha256": digest,
    }
    return _source_chunk(
        {
            "chunk_id": _derived("source-chunk", identity),
            "section": section,
            "page": page,
            "char_start": char_start,
            "char_end": char_start + len(text),
            "text": text,
            "text_sha256": digest,
        },
        document_sha256=document_text_sha256,
    )


def validate_source_chunk_index(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_id",
            "chunk_index_id",
            "chunks",
            "document_text_sha256",
            "pdf_sha256",
            "schema_version",
        },
        "SourceChunkIndex",
    )
    if raw["schema_version"] != SOURCE_CHUNK_INDEX_SCHEMA:
        raise ArtifactValidationError("SourceChunkIndex schema is unsupported.")
    document_sha = _sha(raw["document_text_sha256"], "SourceChunkIndex document")
    chunks = (
        [_source_chunk(item, document_sha256=document_sha) for item in raw["chunks"]]
        if isinstance(raw["chunks"], list)
        else []
    )
    if not chunks or len({item["chunk_id"] for item in chunks}) != len(chunks):
        raise ArtifactValidationError("SourceChunkIndex chunks are invalid.")
    ordered = sorted(chunks, key=lambda item: int(item["char_start"]))
    if ordered != chunks or any(
        int(left["char_end"]) > int(right["char_start"])
        for left, right in zip(chunks, chunks[1:])
    ):
        raise ArtifactValidationError(
            "SourceChunkIndex chunks overlap or are unordered."
        )
    normalized = {
        "schema_version": SOURCE_CHUNK_INDEX_SCHEMA,
        "chunk_index_id": _identifier(raw["chunk_index_id"], "SourceChunkIndex ID"),
        "candidate_id": _identifier(raw["candidate_id"], "SourceChunkIndex candidate"),
        "pdf_sha256": _sha(raw["pdf_sha256"], "SourceChunkIndex PDF"),
        "document_text_sha256": document_sha,
        "chunks": chunks,
    }
    return _content_derived(normalized, id_field="chunk_index_id", prefix="chunk-index")


def build_source_chunk_index(**fields: object) -> dict[str, object]:
    body = {"schema_version": SOURCE_CHUNK_INDEX_SCHEMA, **fields}
    return validate_source_chunk_index(
        {"chunk_index_id": _derived("chunk-index", body), **body}
    )


def validate_passage_selection(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "chunk_index_sha256",
            "evidence_gap_sha256",
            "query",
            "schema_version",
            "selected_chunk_ids",
            "selection_id",
        },
        "PassageSelection",
    )
    if raw["schema_version"] != PASSAGE_SELECTION_SCHEMA:
        raise ArtifactValidationError("PassageSelection schema is unsupported.")
    selected = (
        sorted(
            _identifier(item, "PassageSelection chunk")
            for item in raw["selected_chunk_ids"]
        )
        if isinstance(raw["selected_chunk_ids"], list)
        else []
    )
    if not selected or len(selected) != len(set(selected)):
        raise ArtifactValidationError("PassageSelection chunks are invalid.")
    normalized = {
        "schema_version": PASSAGE_SELECTION_SCHEMA,
        "selection_id": _identifier(raw["selection_id"], "PassageSelection ID"),
        "chunk_index_sha256": _sha(
            raw["chunk_index_sha256"], "PassageSelection chunk index"
        ),
        "evidence_gap_sha256": _optional_sha(
            raw["evidence_gap_sha256"], "PassageSelection gap"
        ),
        "query": _text(raw["query"], "PassageSelection query"),
        "selected_chunk_ids": selected,
    }
    return _content_derived(
        normalized, id_field="selection_id", prefix="passage-selection"
    )


def build_passage_selection(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": PASSAGE_SELECTION_SCHEMA,
        **fields,
        "selected_chunk_ids": sorted(fields["selected_chunk_ids"]),
    }
    return validate_passage_selection(
        {"selection_id": _derived("passage-selection", body), **body}
    )


_ATOM_ROLES = frozenset(
    {
        "boundary_constraint",
        "core_mechanism",
        "evaluation_protocol",
        "supporting_component",
        "training_strategy",
    }
)


def atom_assignment_key(item):
    """One source/selected-passage/role task, independent of its prose or quota."""
    return (str(item['candidate_id']), str(item['parsed_paper_sha256']),
            str(item['passage_selection_sha256']), tuple(sorted(item['roles'])))


def atom_assignment_id(item):
    return hashlib.sha256(canonical_json_bytes(list(atom_assignment_key(item)))).hexdigest()


def validate_atom_extraction_plan(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "assignments",
            "evidence_gap_sha256",
            "plan_id",
            "remaining_budget",
            "schema_version",
            "scope_sha256",
            "shortlist_sha256",
        } | ({"reading_selections_sha256"} if isinstance(value, Mapping) and value.get("schema_version") in {"edara.atom-extraction-plan/v2", "edara.atom-extraction-plan/v3", "edara.atom-extraction-plan/v4"} else set()),
        "AtomExtractionPlan",
    )
    schema = raw["schema_version"]
    if schema not in {ATOM_EXTRACTION_PLAN_SCHEMA, "edara.atom-extraction-plan/v2", "edara.atom-extraction-plan/v3", "edara.atom-extraction-plan/v4"}:
        raise ArtifactValidationError("AtomExtractionPlan schema is unsupported.")
    current = schema != ATOM_EXTRACTION_PLAN_SCHEMA
    assignments = []
    for item_value in (
        raw["assignments"] if isinstance(raw["assignments"], list) else []
    ):
        item = _exact(
            item_value,
            {
                "candidate_id",
                "max_atoms",
                "parsed_paper_sha256",
                "passage_selection_sha256",
                "roles",
            } | ({"reason"} if current else set()),
            "AtomExtractionPlan assignment",
        )
        roles = (
            sorted(
                _identifier(role, "AtomExtractionPlan role") for role in item["roles"]
            )
            if isinstance(item["roles"], list)
            else []
        )
        if (not roles and item["max_atoms"] != 0) or not set(roles) <= _ATOM_ROLES:
            raise ArtifactValidationError("AtomExtractionPlan roles are invalid.")
        assignments.append(
            {
                "candidate_id": _identifier(
                    item["candidate_id"], "AtomExtractionPlan candidate"
                ),
                "parsed_paper_sha256": _sha(
                    item["parsed_paper_sha256"], "AtomExtractionPlan parsed paper"
                ),
                "passage_selection_sha256": _sha(
                    item["passage_selection_sha256"],
                    "AtomExtractionPlan passage selection",
                ),
                "roles": roles,
                **({"reason": _text(item["reason"], "Atom extraction allocation reason")} if current else {}),
                "max_atoms": _integer(
                    item["max_atoms"],
                    "AtomExtractionPlan atom limit",
                    minimum=0 if current else 1,
                    maximum=8 if current else 32,
                ),
            }
        )
    assignment_key = atom_assignment_key if schema in {'edara.atom-extraction-plan/v3', 'edara.atom-extraction-plan/v4'} else lambda item: str(item['candidate_id'])
    if not assignments or len({assignment_key(item) for item in assignments}) != len(assignments):
        raise ArtifactValidationError("AtomExtractionPlan assignments are invalid.")
    budget = _exact(
        raw["remaining_budget"],
        {"cost_microusd", "model_calls", "tokens"},
        "AtomExtractionPlan budget",
    )
    reading_selections = {}
    if current:
        refs = raw["reading_selections_sha256"]
        if not isinstance(refs, list) or not refs:
            raise ArtifactValidationError("AtomExtractionPlan reading selections are required.")
        refs = [_sha(ref, "Reading selection") for ref in refs]
        if len(refs) != len(set(refs)) or raw["shortlist_sha256"] not in refs:
            raise ArtifactValidationError("AtomExtractionPlan reading selections differ from its primary source.")
        reading_selections["reading_selections_sha256"] = sorted(refs)
    normalized = {
        "schema_version": schema,
        **reading_selections,
        "plan_id": _identifier(raw["plan_id"], "AtomExtractionPlan ID"),
        "scope_sha256": _sha(raw["scope_sha256"], "AtomExtractionPlan scope"),
        "shortlist_sha256": _sha(
            raw["shortlist_sha256"], "AtomExtractionPlan shortlist"
        ),
        "evidence_gap_sha256": _optional_sha(
            raw["evidence_gap_sha256"], "AtomExtractionPlan gap"
        ),
        "remaining_budget": {
            key: (None if schema == "edara.atom-extraction-plan/v4" and key != "cost_microusd" and budget[key] is None
                  else _integer(budget[key], f"AtomExtractionPlan {key}"))
            for key in sorted(budget)
        },
        "assignments": sorted(assignments, key=assignment_key),
    }
    return _content_derived(normalized, id_field="plan_id", prefix="atom-plan")


def build_atom_extraction_plan(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": ATOM_EXTRACTION_PLAN_SCHEMA,
        **fields,
        "remaining_budget": dict(sorted(fields["remaining_budget"].items())),
        "assignments": sorted(
            [
                {**dict(item), "roles": sorted(item["roles"])}
                for item in fields["assignments"]
            ],
            key=atom_assignment_key if fields.get('schema_version') in {'edara.atom-extraction-plan/v3', 'edara.atom-extraction-plan/v4'} else lambda item: str(item["candidate_id"]),
        ),
    }
    return validate_atom_extraction_plan(
        {"plan_id": _derived("atom-plan", body), **body}
    )


def _atom_record(value: object) -> dict[str, object]:
    from edara.stage1_atoms import validate_and_enrich_atom

    raw = _exact(
        value,
        {
            "atom_id",
            "candidate_id",
            "chunk_id",
            "parsed_paper_sha256",
            "technical_atom",
        },
        "TechnicalAtomSet atom",
    )
    technical, reason = validate_and_enrich_atom(
        raw["technical_atom"] if isinstance(raw["technical_atom"], Mapping) else {}
    )
    if (
        reason is not None
        or technical is None
        or dict(raw["technical_atom"]) != technical
    ):
        raise ArtifactValidationError(
            f"TechnicalAtomSet atom is invalid: {reason or 'not_canonical'}."
        )
    identity = {
        "candidate_id": raw["candidate_id"],
        "parsed_paper_sha256": raw["parsed_paper_sha256"],
        "chunk_id": raw["chunk_id"],
        "stable_atom_key": technical["stable_atom_key"],
    }
    if raw["atom_id"] != _derived("technical-atom", identity):
        raise ArtifactValidationError("TechnicalAtomSet atom ID is not source-derived.")
    return {
        "atom_id": _identifier(raw["atom_id"], "TechnicalAtomSet atom ID"),
        "candidate_id": _identifier(raw["candidate_id"], "TechnicalAtomSet candidate"),
        "parsed_paper_sha256": _sha(
            raw["parsed_paper_sha256"], "TechnicalAtomSet parsed paper"
        ),
        "chunk_id": _identifier(raw["chunk_id"], "TechnicalAtomSet chunk"),
        "technical_atom": technical,
    }


def build_atom_record(
    *,
    candidate_id: str,
    parsed_paper_sha256: str,
    chunk_id: str,
    technical_atom: Mapping[str, object],
) -> dict[str, object]:
    from edara.stage1_atoms import validate_and_enrich_atom

    normalized, reason = validate_and_enrich_atom(technical_atom)
    if reason is not None or normalized is None:
        raise ArtifactValidationError(f"TechnicalAtom is invalid: {reason}.")
    identity = {
        "candidate_id": candidate_id,
        "parsed_paper_sha256": parsed_paper_sha256,
        "chunk_id": chunk_id,
        "stable_atom_key": normalized["stable_atom_key"],
    }
    return _atom_record(
        {
            "atom_id": _derived("technical-atom", identity),
            "candidate_id": candidate_id,
            "parsed_paper_sha256": parsed_paper_sha256,
            "chunk_id": chunk_id,
            "technical_atom": normalized,
        }
    )


def validate_technical_atom_set(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"atom_set_id", "atoms", "extraction_plan_sha256", "schema_version"}
        | ({'assignment_atoms'} if isinstance(value, Mapping) and value.get('schema_version') == 'edara.technical-atom-set/v3' else set()),
        "TechnicalAtomSet",
    )
    schema = raw["schema_version"]
    if schema not in {TECHNICAL_ATOM_SET_SCHEMA, "edara.technical-atom-set/v2", "edara.technical-atom-set/v3"}:
        raise ArtifactValidationError("TechnicalAtomSet schema is unsupported.")
    atoms = (
        [_atom_record(item) for item in raw["atoms"]]
        if isinstance(raw["atoms"], list)
        else []
    )
    if (not atoms and schema == TECHNICAL_ATOM_SET_SCHEMA) or len({item["atom_id"] for item in atoms}) != len(atoms) or not isinstance(raw["atoms"], list):
        raise ArtifactValidationError("TechnicalAtomSet atoms are invalid.")
    normalized = {
        "schema_version": schema,
        "atom_set_id": _identifier(raw["atom_set_id"], "TechnicalAtomSet ID"),
        "extraction_plan_sha256": _sha(
            raw["extraction_plan_sha256"], "TechnicalAtomSet plan"
        ),
        "atoms": sorted(atoms, key=lambda item: str(item["atom_id"])),
    }
    if schema.endswith('/v3'):
        assignments = raw['assignment_atoms']
        if not isinstance(assignments, dict) or not assignments:
            raise ArtifactValidationError('TechnicalAtomSet requires assignment attribution.')
        all_ids = []
        for key, ids in assignments.items():
            _sha(key, 'Atom assignment')
            if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
                raise ArtifactValidationError('Atom assignment references must be lists of atom IDs.')
            all_ids.extend(ids)
        if len(all_ids) != len(set(all_ids)) or set(all_ids) != {a['atom_id'] for a in atoms}:
            raise ArtifactValidationError('Each extracted atom must belong to exactly one assignment.')
        normalized['assignment_atoms'] = {key:sorted(ids) for key,ids in sorted(assignments.items())}
    return _content_derived(normalized, id_field="atom_set_id", prefix="atom-set")


def build_technical_atom_set(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": TECHNICAL_ATOM_SET_SCHEMA,
        **fields,
        "atoms": sorted(fields["atoms"], key=lambda item: str(item["atom_id"])),
        **({'assignment_atoms':{key:sorted(ids) for key,ids in sorted(fields['assignment_atoms'].items())}}
           if 'assignment_atoms' in fields else {}),
    }
    return validate_technical_atom_set(
        {"atom_set_id": _derived("atom-set", body), **body}
    )


def validate_atom_assignment_bindings(atom_set, plan, read_json):
    if atom_set['schema_version'] != 'edara.technical-atom-set/v3':
        return
    assignments = {atom_assignment_id(a):a for a in plan['assignments']}
    if set(assignments) != set(atom_set['assignment_atoms']):
        raise ArtifactValidationError('Atom attribution differs from its extraction plan.')
    atoms = {a['atom_id']:a for a in atom_set['atoms']}
    for key, ids in atom_set['assignment_atoms'].items():
        assignment = assignments[key]
        selection = validate_passage_selection(read_json(assignment['passage_selection_sha256']))
        if len(ids) > assignment['max_atoms'] or any(
                atoms[i]['candidate_id'] != assignment['candidate_id'] or
                atoms[i]['parsed_paper_sha256'] != assignment['parsed_paper_sha256'] or
                atoms[i]['chunk_id'] not in selection['selected_chunk_ids'] or
                atoms[i]['technical_atom']['atom_role'] not in assignment['roles'] for i in ids):
            raise ArtifactValidationError('Atom task source or extraction limit differs from the plan.')


def validate_atom_review_item(value: object) -> dict[str, object]:
    item = _exact(value, {'atom_id', 'reason_code', 'verdict'}, 'AtomReview item')
    if not isinstance(item['verdict'], str) or item['verdict'] not in {'accepted', 'rejected'}:
        raise ArtifactValidationError('AtomReview verdict is invalid.')
    return dict(atom_id=_identifier(item['atom_id'], 'AtomReview atom'), verdict=item['verdict'],
                reason_code=_identifier(item['reason_code'], 'AtomReview reason'))


def validate_atom_review(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "atom_set_sha256",
            "items",
            "review_id",
            "reviewer_identity",
            "schema_version",
            "status",
        },
        "AtomReview",
    )
    if raw["schema_version"] != ATOM_REVIEW_SCHEMA or raw["status"] not in {
        "accepted",
        "revision_required",
    }:
        raise ArtifactValidationError("AtomReview schema or status is invalid.")
    identity = _exact(
        raw["reviewer_identity"],
        {"adapter_id", "model_id", "provider_endpoint_id"},
        "AtomReview identity",
    )
    items = []
    for item_value in raw["items"] if isinstance(raw["items"], list) else []:
        items.append(validate_atom_review_item(item_value))
    if not items or len({item["atom_id"] for item in items}) != len(items):
        raise ArtifactValidationError("AtomReview items are invalid.")
    normalized = {
        "schema_version": ATOM_REVIEW_SCHEMA,
        "review_id": _identifier(raw["review_id"], "AtomReview ID"),
        "atom_set_sha256": _sha(raw["atom_set_sha256"], "AtomReview atom set"),
        "reviewer_identity": {
            key: (_model_name if key == "model_id" else _identifier)(identity[key], f"AtomReview {key}")
            for key in sorted(identity)
        },
        "items": sorted(items, key=lambda item: str(item["atom_id"])),
        "status": raw["status"],
    }
    if (raw["status"] == "accepted") != any(
        item["verdict"] == "accepted" for item in items
    ):
        raise ArtifactValidationError(
            "AtomReview status does not reflect accepted atoms."
        )
    return _content_derived(normalized, id_field="review_id", prefix="atom-review")


def build_atom_review(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": ATOM_REVIEW_SCHEMA,
        **fields,
        "reviewer_identity": dict(sorted(fields["reviewer_identity"].items())),
        "items": sorted(fields["items"], key=lambda item: str(item["atom_id"])),
    }
    return validate_atom_review({"review_id": _derived("atom-review", body), **body})


def validate_atom_focus_portfolio(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "atom_set_sha256",
            "context",
            "core",
            "portfolio_id",
            "review_sha256",
            "schema_version",
            "supporting",
        },
        "AtomFocusPortfolio",
    )
    if raw["schema_version"] != ATOM_FOCUS_PORTFOLIO_SCHEMA:
        raise ArtifactValidationError("AtomFocusPortfolio schema is unsupported.")
    groups = {
        name: (
            sorted(
                _identifier(item, f"AtomFocusPortfolio {name}") for item in raw[name]
            )
            if isinstance(raw[name], list)
            else []
        )
        for name in ("core", "supporting", "context")
    }
    flat = [item for values in groups.values() for item in values]
    if not groups["core"] or len(flat) != len(set(flat)):
        raise ArtifactValidationError("AtomFocusPortfolio groups are invalid.")
    normalized = {
        "schema_version": ATOM_FOCUS_PORTFOLIO_SCHEMA,
        "portfolio_id": _identifier(raw["portfolio_id"], "AtomFocusPortfolio ID"),
        "atom_set_sha256": _sha(raw["atom_set_sha256"], "AtomFocusPortfolio atom set"),
        "review_sha256": _sha(raw["review_sha256"], "AtomFocusPortfolio review"),
        **groups,
    }
    return _content_derived(normalized, id_field="portfolio_id", prefix="atom-focus")


def build_atom_focus_portfolio(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": ATOM_FOCUS_PORTFOLIO_SCHEMA,
        **fields,
        "core": sorted(fields["core"]),
        "supporting": sorted(fields["supporting"]),
        "context": sorted(fields["context"]),
    }
    return validate_atom_focus_portfolio(
        {"portfolio_id": _derived("atom-focus", body), **body}
    )


def validate_research_artifact_collection(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "collection_id",
            "collection_kind",
            "items",
            "schema_version",
            "source_sha256",
        },
        "ResearchArtifactCollection",
    )
    schema = raw["schema_version"]
    if schema not in {RESEARCH_ARTIFACT_COLLECTION_SCHEMA, RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA} or raw[
        "collection_kind"
    ] not in {
        "atom_reviews",
        "evidence_relations",
        "evidence_statements",
        "fulltext_receipts",
        "parsed_papers",
        "passage_selections",
    }:
        raise ArtifactValidationError(
            "ResearchArtifactCollection schema or kind is invalid."
        )
    if (not isinstance(raw["items"], list)
            or (schema == RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA
                and raw["collection_kind"] not in {"evidence_statements", "evidence_relations"})):
        raise ArtifactValidationError("ResearchArtifactCollection items or v2 kind are invalid.")
    items = sorted(_sha(item, "ResearchArtifactCollection item") for item in raw["items"])
    if (not items and schema == RESEARCH_ARTIFACT_COLLECTION_SCHEMA) or len(items) != len(set(items)):
        raise ArtifactValidationError("ResearchArtifactCollection items are invalid.")
    normalized = {
        "schema_version": schema,
        "collection_id": _identifier(
            raw["collection_id"], "ResearchArtifactCollection ID"
        ),
        "collection_kind": raw["collection_kind"],
        "source_sha256": _sha(
            raw["source_sha256"], "ResearchArtifactCollection source"
        ),
        "items": items,
    }
    return _content_derived(
        normalized, id_field="collection_id", prefix="research-collection"
    )


def build_research_artifact_collection(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": RESEARCH_ARTIFACT_COLLECTION_SCHEMA,
        **fields,
        "items": sorted(fields["items"]),
    }
    return validate_research_artifact_collection(
        {"collection_id": _derived("research-collection", body), **body}
    )


_EVIDENCE_NEEDS = frozenset(
    {
        "boundary_condition",
        "conflict_failure",
        "direct_validation",
        "extension_transfer",
    }
)


def validate_evidence_need_bindings(*, needs, focus, atoms):
    """Validate one complete or deterministic atom-shard need response."""
    if not isinstance(needs, list) or not isinstance(focus, Mapping) or not isinstance(atoms, list):
        raise ArtifactValidationError('Evidence needs binding inputs are invalid.')
    known = {str(item['atom_id']) for item in atoms if isinstance(item, Mapping) and isinstance(item.get('atom_id'), str)}
    groups = {key: {str(item) for item in focus.get(key, [])} for key in ('core', 'supporting', 'context')}
    if any(group - known for group in groups.values()):
        raise ArtifactValidationError('Evidence focus references an unknown atom.')
    seen = set()
    by_atom = {}
    for item in needs:
        if not isinstance(item, Mapping) or set(item) != {'atom_id', 'need', 'priority', 'search_hint'}:
            raise ArtifactValidationError('Evidence need fields are invalid.')
        atom_id, need = str(item['atom_id']), str(item['need'])
        if atom_id not in known or need not in _EVIDENCE_NEEDS:
            raise ArtifactValidationError('Evidence need references an unknown atom or need type.')
        key = (atom_id, need)
        if key in seen:
            raise ArtifactValidationError('Evidence needs contain a duplicate atom/need pair.')
        seen.add(key)
        by_atom.setdefault(atom_id, set()).add(need)
    for atom_id in groups['core']:
        current = by_atom.get(atom_id, set())
        if 'direct_validation' not in current or not ({'boundary_condition', 'conflict_failure'} & current):
            raise ArtifactValidationError(f'Evidence core atom lacks required coverage: {atom_id}.')
    return needs


_EVIDENCE_RELATIONS = frozenset({"bounds", "contradicts", "extends", "supports"})

_EVIDENCE_RELATION_TO_NEED = {
    "bounds": "boundary_condition",
    "contradicts": "conflict_failure",
    "extends": "extension_transfer",
    "supports": "direct_validation",
}

_EVIDENCE_NEED_TO_RELATION = {
    need: relation for relation, need in _EVIDENCE_RELATION_TO_NEED.items()
}

_EVIDENCE_RELATION_CHECKS = (
    "quote_location_accurate",
    "proposition_supported",
    "condition_mechanism_sufficient",
    "cross_sentence_complete",
)


def validate_evidence_query_plan(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "focus_portfolio_sha256",
            "needs",
            "plan_id",
            "schema_version",
        },
        "EvidenceQueryPlan",
    )
    if raw["schema_version"] != EVIDENCE_QUERY_PLAN_SCHEMA:
        raise ArtifactValidationError("EvidenceQueryPlan schema is unsupported.")
    needs: list[dict[str, object]] = []
    for item_value in raw["needs"] if isinstance(raw["needs"], list) else []:
        item = _exact(
            item_value,
            {"atom_id", "need", "priority", "search_hint"},
            "EvidenceQueryPlan need",
        )
        if item["need"] not in _EVIDENCE_NEEDS or item["priority"] not in {
            "high",
            "medium",
            "low",
        }:
            raise ArtifactValidationError("EvidenceQueryPlan need is invalid.")
        needs.append(
            {
                "atom_id": _identifier(item["atom_id"], "EvidenceQueryPlan atom"),
                "need": str(item["need"]),
                "priority": str(item["priority"]),
                "search_hint": _text(
                    item["search_hint"], "EvidenceQueryPlan search hint", limit=1024
                ),
            }
        )
    keys = [(item["atom_id"], item["need"]) for item in needs]
    if not needs or len(keys) != len(set(keys)):
        raise ArtifactValidationError("EvidenceQueryPlan needs are invalid.")
    normalized = {
        "schema_version": EVIDENCE_QUERY_PLAN_SCHEMA,
        "plan_id": _identifier(raw["plan_id"], "EvidenceQueryPlan ID"),
        "focus_portfolio_sha256": _sha(
            raw["focus_portfolio_sha256"], "EvidenceQueryPlan focus portfolio"
        ),
        "needs": sorted(
            needs, key=lambda item: (str(item["atom_id"]), str(item["need"]))
        ),
    }
    return _content_derived(
        normalized, id_field="plan_id", prefix="evidence-query-plan"
    )


def build_evidence_query_plan(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_QUERY_PLAN_SCHEMA,
        **fields,
        "needs": sorted(
            fields["needs"], key=lambda item: (str(item["atom_id"]), str(item["need"]))
        ),
    }
    return validate_evidence_query_plan(
        {"plan_id": _derived("evidence-query-plan", body), **body}
    )


def validate_evidence_statement_content(statement: object, qualifiers: object) -> dict[str, object]:
    """Validate model-authored fields separately from program-bound provenance."""
    return {
        "statement": _text(statement, "EvidenceStatement statement", limit=1200),
        "qualifiers": _texts(qualifiers, "EvidenceStatement qualifiers", normalize=True),
    }


def validate_evidence_statement(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "candidate_id",
            "char_end",
            "char_start",
            "chunk_id",
            "document_text_sha256",
            "exact_quote",
            "parsed_paper_sha256",
            "qualifiers",
            "quote_sha256",
            "schema_version",
            "statement",
            "statement_id",
        },
        "EvidenceStatement",
    )
    if raw["schema_version"] != EVIDENCE_STATEMENT_SCHEMA:
        raise ArtifactValidationError("EvidenceStatement schema is unsupported.")
    start = _integer(raw["char_start"], "EvidenceStatement start")
    end = _integer(raw["char_end"], "EvidenceStatement end", minimum=start + 1)
    quote = _text(raw["exact_quote"], "EvidenceStatement quote", limit=100_000)
    quote_sha = _sha(raw["quote_sha256"], "EvidenceStatement quote hash")
    if (
        end - start != len(quote)
        or hashlib.sha256(quote.encode("utf-8")).hexdigest() != quote_sha
    ):
        raise ArtifactValidationError("EvidenceStatement quote offsets or hash differ.")
    normalized = {
        "schema_version": EVIDENCE_STATEMENT_SCHEMA,
        "statement_id": _identifier(raw["statement_id"], "EvidenceStatement ID"),
        "candidate_id": _identifier(raw["candidate_id"], "EvidenceStatement candidate"),
        "parsed_paper_sha256": _sha(
            raw["parsed_paper_sha256"], "EvidenceStatement parsed paper"
        ),
        "chunk_id": _identifier(raw["chunk_id"], "EvidenceStatement chunk"),
        "document_text_sha256": _sha(
            raw["document_text_sha256"], "EvidenceStatement document"
        ),
        **validate_evidence_statement_content(raw["statement"], raw["qualifiers"]),
        "exact_quote": quote,
        "quote_sha256": quote_sha,
        "char_start": start,
        "char_end": end,
    }
    return _content_derived(
        normalized, id_field="statement_id", prefix="evidence-statement"
    )


def build_evidence_statement(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_STATEMENT_SCHEMA,
        **fields,
        "qualifiers": sorted(fields.get("qualifiers", [])),
    }
    return validate_evidence_statement(
        {"statement_id": _derived("evidence-statement", body), **body}
    )


def validate_relation_assessment(value: object) -> dict[str, object]:
    raw = _exact(value, {
        'target_atom_id', 'statement_sha256', 'requested_need', 'relation', 'status',
        *_EVIDENCE_RELATION_CHECKS, 'reason_code',
    }, 'EvidenceRelation assessment')
    checks = {name: raw[name] for name in _EVIDENCE_RELATION_CHECKS}
    if any(type(item) is not bool for item in checks.values()):
        raise ArtifactValidationError('EvidenceRelation checks are invalid.')
    relation, status = raw['relation'], raw['status']
    requested_need = raw['requested_need']
    if requested_need not in _EVIDENCE_NEEDS:
        raise ArtifactValidationError('EvidenceRelation requested need is invalid.')
    if status == 'accepted':
        if (
            not isinstance(relation, str)
            or relation not in _EVIDENCE_RELATIONS
            or _EVIDENCE_RELATION_TO_NEED[relation] != requested_need
            or not all(checks.values())
        ):
            raise ArtifactValidationError('Accepted EvidenceRelation did not pass all checks.')
    elif status == 'insufficient':
        if relation != 'insufficient' or all(checks.values()):
            raise ArtifactValidationError('Insufficient EvidenceRelation is invalid.')
    else:
        raise ArtifactValidationError('EvidenceRelation status is invalid.')
    return dict(
        target_atom_id=_identifier(raw['target_atom_id'], 'EvidenceRelation atom'),
        statement_sha256=_sha(raw['statement_sha256'], 'EvidenceRelation statement'),
        requested_need=_identifier(requested_need, 'EvidenceRelation requested need'),
        relation=relation,
        status=status,
        **checks,
        reason_code=_identifier(raw['reason_code'], 'EvidenceRelation reason'),
    )


def validate_evidence_relation(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "reason_code",
            "relation",
            "relation_id",
            "reviewer_identity",
            "reviewer_receipt_sha256",
            "schema_version",
            "statement_sha256",
            "status",
            "target_atom_id",
            "requested_need",
            *_EVIDENCE_RELATION_CHECKS,
        },
        "EvidenceRelation",
    )
    if raw["schema_version"] != EVIDENCE_RELATION_SCHEMA:
        raise ArtifactValidationError("EvidenceRelation schema is unsupported.")
    assessment = validate_relation_assessment({
        key: raw[key]
        for key in (
            'target_atom_id',
            'statement_sha256',
            'requested_need',
            'relation',
            'status',
            *_EVIDENCE_RELATION_CHECKS,
            'reason_code',
        )
    })
    identity = _exact(
        raw["reviewer_identity"],
        {"adapter_id", "model_id", "provider_endpoint_id"},
        "EvidenceRelation reviewer",
    )
    normalized = {
        "schema_version": EVIDENCE_RELATION_SCHEMA,
        "relation_id": _identifier(raw["relation_id"], "EvidenceRelation ID"),
        **assessment,
        "reviewer_identity": {
            key: (_model_name if key == "model_id" else _identifier)(identity[key], f"EvidenceRelation {key}")
            for key in sorted(identity)
        },
        "reviewer_receipt_sha256": _sha(
            raw["reviewer_receipt_sha256"], "EvidenceRelation reviewer receipt"
        ),
    }
    return _content_derived(
        normalized, id_field="relation_id", prefix="evidence-relation"
    )


def build_evidence_relation(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_RELATION_SCHEMA,
        **fields,
        "reviewer_identity": dict(sorted(fields["reviewer_identity"].items())),
    }
    return validate_evidence_relation(
        {"relation_id": _derived("evidence-relation", body), **body}
    )


def validate_evidence_graph(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "accepted_relation_sha256",
            "focus_portfolio_sha256",
            "graph_id",
            "insufficient_relation_sha256",
            "schema_version",
            "statement_sha256",
        },
        "EvidenceGraph",
    )
    if raw["schema_version"] != EVIDENCE_GRAPH_SCHEMA:
        raise ArtifactValidationError("EvidenceGraph schema is unsupported.")
    accepted = (
        sorted(
            _sha(item, "EvidenceGraph accepted relation")
            for item in raw["accepted_relation_sha256"]
        )
        if isinstance(raw["accepted_relation_sha256"], list)
        else []
    )
    insufficient = (
        sorted(
            _sha(item, "EvidenceGraph insufficient relation")
            for item in raw["insufficient_relation_sha256"]
        )
        if isinstance(raw["insufficient_relation_sha256"], list)
        else []
    )
    statements = (
        sorted(
            _sha(item, "EvidenceGraph statement") for item in raw["statement_sha256"]
        )
        if isinstance(raw["statement_sha256"], list)
        else []
    )
    if (
        not (accepted or insufficient)
        or not statements
        or len(accepted) != len(set(accepted))
        or len(statements) != len(set(statements))
        or set(accepted) & set(insufficient)
    ):
        raise ArtifactValidationError("EvidenceGraph members are invalid.")
    normalized = {
        "schema_version": EVIDENCE_GRAPH_SCHEMA,
        "graph_id": _identifier(raw["graph_id"], "EvidenceGraph ID"),
        "focus_portfolio_sha256": _sha(
            raw["focus_portfolio_sha256"], "EvidenceGraph focus portfolio"
        ),
        "statement_sha256": statements,
        "accepted_relation_sha256": accepted,
        "insufficient_relation_sha256": insufficient,
    }
    return _content_derived(normalized, id_field="graph_id", prefix="evidence-graph")


def build_evidence_graph(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_GRAPH_SCHEMA,
        **fields,
        "statement_sha256": sorted(fields["statement_sha256"]),
        "accepted_relation_sha256": sorted(fields["accepted_relation_sha256"]),
        "insufficient_relation_sha256": sorted(
            fields.get("insufficient_relation_sha256", [])
        ),
    }
    return validate_evidence_graph(
        {"graph_id": _derived("evidence-graph", body), **body}
    )


def validate_evidence_gap(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "atom_id",
            "description",
            "exhausted_query_ids",
            "gap_id",
            "graph_sha256",
            "required_relation",
            "schema_version",
            "status",
        },
        "EvidenceGap",
    )
    if (
        raw["schema_version"] != EVIDENCE_GAP_SCHEMA
        or raw["required_relation"] not in _EVIDENCE_NEEDS
        or raw["status"] not in {"open", "resolved"}
    ):
        raise ArtifactValidationError("EvidenceGap schema or state is invalid.")
    normalized = {
        "schema_version": EVIDENCE_GAP_SCHEMA,
        "gap_id": _identifier(raw["gap_id"], "EvidenceGap ID"),
        "atom_id": _identifier(raw["atom_id"], "EvidenceGap atom"),
        "required_relation": str(raw["required_relation"]),
        "description": _text(raw["description"], "EvidenceGap description"),
        "graph_sha256": _sha(raw["graph_sha256"], "EvidenceGap graph"),
        "exhausted_query_ids": (
            sorted(
                _identifier(item, "EvidenceGap query")
                for item in raw["exhausted_query_ids"]
            )
            if isinstance(raw["exhausted_query_ids"], list)
            else []
        ),
        "status": str(raw["status"]),
    }
    return _content_derived(normalized, id_field="gap_id", prefix="evidence-gap")


def build_evidence_gap(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_GAP_SCHEMA,
        **fields,
        "exhausted_query_ids": sorted(fields.get("exhausted_query_ids", [])),
    }
    return validate_evidence_gap({"gap_id": _derived("evidence-gap", body), **body})


def validate_evidence_coverage(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {"coverage_id", "graph_sha256", "items", "open_gap_sha256", "schema_version"},
        "EvidenceCoverage",
    )
    if raw["schema_version"] != EVIDENCE_COVERAGE_SCHEMA:
        raise ArtifactValidationError("EvidenceCoverage schema is unsupported.")
    items: list[dict[str, object]] = []
    for item_value in raw["items"] if isinstance(raw["items"], list) else []:
        item = _exact(
            item_value,
            {"atom_id", "accepted_relations", "complete", "required_relations"},
            "EvidenceCoverage item",
        )
        accepted = (
            sorted(
                _identifier(entry, "EvidenceCoverage accepted")
                for entry in item["accepted_relations"]
            )
            if isinstance(item["accepted_relations"], list)
            else []
        )
        required = (
            sorted(
                _identifier(entry, "EvidenceCoverage required")
                for entry in item["required_relations"]
            )
            if isinstance(item["required_relations"], list)
            else []
        )
        if (
            not required
            or not set(accepted) <= _EVIDENCE_RELATIONS
            or not set(required) <= _EVIDENCE_NEEDS
            or item["complete"]
            is not set(required).issubset(
                {
                    (
                        "direct_validation"
                        if name == "supports"
                        else (
                            "conflict_failure"
                            if name == "contradicts"
                            else (
                                "extension_transfer"
                                if name == "extends"
                                else "boundary_condition"
                            )
                        )
                    )
                    for name in accepted
                }
            )
        ):
            raise ArtifactValidationError("EvidenceCoverage item is inconsistent.")
        items.append(
            {
                "atom_id": _identifier(item["atom_id"], "EvidenceCoverage atom"),
                "required_relations": required,
                "accepted_relations": accepted,
                "complete": item["complete"],
            }
        )
    if not items or len({item["atom_id"] for item in items}) != len(items):
        raise ArtifactValidationError("EvidenceCoverage items are invalid.")
    gaps = (
        sorted(_sha(item, "EvidenceCoverage gap") for item in raw["open_gap_sha256"])
        if isinstance(raw["open_gap_sha256"], list)
        else []
    )
    normalized = {
        "schema_version": EVIDENCE_COVERAGE_SCHEMA,
        "coverage_id": _identifier(raw["coverage_id"], "EvidenceCoverage ID"),
        "graph_sha256": _sha(raw["graph_sha256"], "EvidenceCoverage graph"),
        "items": sorted(items, key=lambda item: str(item["atom_id"])),
        "open_gap_sha256": gaps,
    }
    return _content_derived(
        normalized, id_field="coverage_id", prefix="evidence-coverage"
    )


def build_evidence_coverage(**fields: object) -> dict[str, object]:
    body = {
        "schema_version": EVIDENCE_COVERAGE_SCHEMA,
        **fields,
        "items": sorted(fields["items"], key=lambda item: str(item["atom_id"])),
        "open_gap_sha256": sorted(fields.get("open_gap_sha256", [])),
    }
    return validate_evidence_coverage(
        {"coverage_id": _derived("evidence-coverage", body), **body}
    )


def validate_evidence_prefix_verdict(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "coverage_sha256",
            "graph_sha256",
            "reason_code",
            "reviewer_independent",
            "schema_version",
            "status",
            "verdict_id",
        },
        "EvidencePrefixVerdict",
    )
    if (
        raw["schema_version"] != EVIDENCE_PREFIX_VERDICT_SCHEMA
        or raw["status"] not in {
            "accepted",
            "accepted_with_open_questions",
            "rejected",
            "paused",
        }
        or not isinstance(raw["reviewer_independent"], bool)
    ):
        raise ArtifactValidationError("EvidencePrefixVerdict is invalid.")
    if (
        raw["status"] in {"accepted", "accepted_with_open_questions"}
        and raw["reviewer_independent"] is not True
    ):
        raise ArtifactValidationError(
            "Accepted evidence prefix lacks reviewer independence."
        )
    normalized = {
        "schema_version": EVIDENCE_PREFIX_VERDICT_SCHEMA,
        "verdict_id": _identifier(raw["verdict_id"], "EvidencePrefixVerdict ID"),
        "graph_sha256": _sha(raw["graph_sha256"], "EvidencePrefixVerdict graph"),
        "coverage_sha256": _sha(
            raw["coverage_sha256"], "EvidencePrefixVerdict coverage"
        ),
        "reviewer_independent": raw["reviewer_independent"],
        "status": str(raw["status"]),
        "reason_code": _identifier(raw["reason_code"], "EvidencePrefixVerdict reason"),
    }
    return _content_derived(
        normalized, id_field="verdict_id", prefix="evidence-prefix-verdict"
    )


def build_evidence_prefix_verdict(**fields: object) -> dict[str, object]:
    body = {"schema_version": EVIDENCE_PREFIX_VERDICT_SCHEMA, **fields}
    return validate_evidence_prefix_verdict(
        {"verdict_id": _derived("evidence-prefix-verdict", body), **body}
    )


def validate_research_model_failure(value: object) -> dict[str, object]:
    raw = _exact(
        value,
        {
            "capability_id",
            "failure_class",
            "failure_id",
            "invocation_sha256",
            "message_sha256",
            "model_call_sha256",
            "reason_code",
            "retryable",
            "schema_version",
        },
        "ResearchModelFailure",
    )
    if (
        raw["schema_version"] != RESEARCH_MODEL_FAILURE_SCHEMA
        or raw["failure_class"] != "model_output_invalid"
        or not isinstance(raw["retryable"], bool)
    ):
        raise ArtifactValidationError("ResearchModelFailure is invalid.")
    normalized = {
        "schema_version": RESEARCH_MODEL_FAILURE_SCHEMA,
        "failure_id": _identifier(raw["failure_id"], "ResearchModelFailure ID"),
        "capability_id": _identifier(
            raw["capability_id"], "ResearchModelFailure capability"
        ),
        "invocation_sha256": _sha(
            raw["invocation_sha256"], "ResearchModelFailure invocation"
        ),
        "failure_class": "model_output_invalid",
        "reason_code": _identifier(
            raw["reason_code"], "ResearchModelFailure reason"
        ),
        "message_sha256": _sha(
            raw["message_sha256"], "ResearchModelFailure message"
        ),
        "model_call_sha256": _sha(
            raw["model_call_sha256"], "ResearchModelFailure model call"
        ),
        "retryable": raw["retryable"],
    }
    return _content_derived(
        normalized, id_field="failure_id", prefix="research-model-failure"
    )


from .reading_selection import SCHEMA as READING_SELECTION_SCHEMA, validate_reading_selection

STAGE0_V2_VALIDATORS = {
    READING_SELECTION_SCHEMA: validate_reading_selection,
    LITERATURE_QUERY_PLAN_V2_SCHEMA: validate_literature_query_plan_v2,
    PAPER_CANDIDATE_V2_SCHEMA: validate_paper_candidate_v2,
    LITERATURE_SEARCH_RECEIPT_V2_SCHEMA: validate_literature_search_receipt_v2,
    PAPER_CANDIDATE_SET_V2_SCHEMA: validate_paper_candidate_set_v2,
    CANDIDATE_REVIEW_V2_SCHEMA: validate_candidate_review_v2,
    LITERATURE_SHORTLIST_V2_SCHEMA: validate_literature_shortlist_v2,
    LITERATURE_RETRIEVAL_REQUEST_SCHEMA: validate_literature_retrieval_request,
    SUPPLEMENT_RETRIEVAL_STATE_SCHEMA: validate_supplement_retrieval_state,
    LITERATURE_RETRIEVAL_REQUEST_V2_SCHEMA: validate_literature_retrieval_request_v2,
    SUPPLEMENT_RETRIEVAL_STATE_V2_SCHEMA: validate_supplement_retrieval_state_v2,
    SUPPLEMENT_REQUEST_CURSOR_SCHEMA: validate_supplement_request_cursor,
}


STAGE1_VALIDATORS = {
    "edara.atom-extraction-plan/v2": validate_atom_extraction_plan,
    "edara.atom-extraction-plan/v3": validate_atom_extraction_plan,
    "edara.atom-extraction-plan/v4": validate_atom_extraction_plan,
    "edara.technical-atom-set/v2": validate_technical_atom_set,
    "edara.technical-atom-set/v3": validate_technical_atom_set,
    FULLTEXT_ACQUISITION_PLAN_SCHEMA: validate_fulltext_acquisition_plan,
    FULLTEXT_RECEIPT_SCHEMA: validate_fulltext_receipt,
    FULLTEXT_RECEIPT_V2_SCHEMA: validate_fulltext_receipt,
    PARSED_PAPER_SCHEMA: validate_parsed_paper,
    SOURCE_CHUNK_INDEX_SCHEMA: validate_source_chunk_index,
    PASSAGE_SELECTION_SCHEMA: validate_passage_selection,
    ATOM_EXTRACTION_PLAN_SCHEMA: validate_atom_extraction_plan,
    TECHNICAL_ATOM_SET_SCHEMA: validate_technical_atom_set,
    ATOM_REVIEW_SCHEMA: validate_atom_review,
    ATOM_FOCUS_PORTFOLIO_SCHEMA: validate_atom_focus_portfolio,
    RESEARCH_ARTIFACT_COLLECTION_SCHEMA: validate_research_artifact_collection,
    RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA: validate_research_artifact_collection,
}


STAGE2_VALIDATORS = {
    EVIDENCE_QUERY_PLAN_SCHEMA: validate_evidence_query_plan,
    EVIDENCE_STATEMENT_SCHEMA: validate_evidence_statement,
    EVIDENCE_RELATION_SCHEMA: validate_evidence_relation,
    EVIDENCE_GRAPH_SCHEMA: validate_evidence_graph,
    EVIDENCE_COVERAGE_SCHEMA: validate_evidence_coverage,
    EVIDENCE_GAP_SCHEMA: validate_evidence_gap,
    EVIDENCE_PREFIX_VERDICT_SCHEMA: validate_evidence_prefix_verdict,
}

def build_research_model_failure(**fields: object) -> dict[str, object]:
    body = {"schema_version": RESEARCH_MODEL_FAILURE_SCHEMA, **fields}
    return validate_research_model_failure(
        {"failure_id": _derived("research-model-failure", body), **body}
    )
