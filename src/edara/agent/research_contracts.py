from __future__ import annotations

import hashlib
import json
import re
from typing import Mapping
from edara.errors import ArtifactValidationError
from .kernel_contracts import _model_name
from .contracts import canonical_json_bytes

RESEARCH_SCOPE_SCHEMA = "edara.research-scope/v1"
RESEARCH_SCOPE_SCHEMA_V2 = "edara.research-scope/v2"


LITERATURE_QUERY_PLAN_SCHEMA = "edara.literature-query-plan/v1"


PAPER_CANDIDATE_SCHEMA = "edara.paper-candidate/v1"


LITERATURE_SEARCH_RECEIPT_SCHEMA = "edara.literature-search-receipt/v1"


PAPER_CANDIDATE_SET_SCHEMA = "edara.paper-candidate-set/v1"


CANDIDATE_REVIEW_SCHEMA = "edara.candidate-review/v1"


LITERATURE_SHORTLIST_SCHEMA = "edara.literature-shortlist/v1"


RESEARCH_MODEL_CALL_SCHEMA = "edara.research-model-call-receipt/v1"


RESEARCH_MODEL_CALL_SCHEMA_V2 = "edara.research-model-call-receipt/v2"


RESEARCH_MODEL_FAILED_CALL_SCHEMA = "edara.research-model-call-failure-receipt/v1"


RESEARCH_MODEL_FAILURE_CATEGORIES = frozenset(
    {
        "auth_error",
        "model_unavailable",
        "provider_5xx",
        "provider_error",
        "proxy_auth_error",
        "proxy_error",
        "rate_limited",
        "timeout",
    }
)


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


def _exact(value: object, fields: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return value


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _text(value: object, context: str, *, limit: int = 4096) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ArtifactValidationError(f"{context} is invalid.")
    if any(ord(character) < 32 and character not in "\n\t" for character in value):
        raise ArtifactValidationError(f"{context} contains control characters.")
    return value.strip()


def _texts(value: object, context: str, *, allow_empty: bool = True) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ArtifactValidationError(f"{context} is invalid.")
    result = [_text(item, context, limit=1024) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _sha(value: object, context: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _derived(prefix: str, body: Mapping[str, object]) -> str:
    return f"{prefix}-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"


def _canonical(value: Mapping[str, object], *, id_field: str, prefix: str) -> dict[str, object]:
    body = {key: item for key, item in value.items() if key != id_field}
    if value[id_field] != _derived(prefix, body):
        raise ArtifactValidationError(f"{id_field} is not content-derived.")
    return dict(value)


def validate_research_scope(value: object) -> dict[str, object]:
    fields = {
        "schema_version", "scope_id", "topic", "intent", "objects", "tasks",
        "methods", "mechanisms", "constraints", "unknowns", "include", "exclude",
    }
    if isinstance(value, Mapping) and value.get("schema_version") == RESEARCH_SCOPE_SCHEMA_V2:
        fields.add("reference_leads")
    raw = _exact(value, fields, "ResearchScope")
    schema = raw["schema_version"]
    if not isinstance(schema, str) or schema not in {RESEARCH_SCOPE_SCHEMA, RESEARCH_SCOPE_SCHEMA_V2}:
        raise ArtifactValidationError("ResearchScope schema is unsupported.")
    normalized = {
        "schema_version": RESEARCH_SCOPE_SCHEMA,
        "scope_id": _identifier(raw["scope_id"], "ResearchScope ID"),
        "topic": _text(raw["topic"], "ResearchScope topic"),
        "intent": _text(raw["intent"], "ResearchScope intent"),
        "objects": _texts(raw["objects"], "ResearchScope objects", allow_empty=False),
        "tasks": _texts(raw["tasks"], "ResearchScope tasks", allow_empty=False),
        "methods": _texts(raw["methods"], "ResearchScope methods"),
        "mechanisms": _texts(raw["mechanisms"], "ResearchScope mechanisms"),
        "constraints": _texts(raw["constraints"], "ResearchScope constraints"),
        "unknowns": _texts(raw["unknowns"], "ResearchScope unknowns"),
        "include": _texts(raw["include"], "ResearchScope inclusion", allow_empty=False),
        "exclude": _texts(raw["exclude"], "ResearchScope exclusion", allow_empty=False),
    }
    if schema == RESEARCH_SCOPE_SCHEMA_V2:
        leads = raw["reference_leads"]
        if not isinstance(leads, list) or len(leads) > 32:
            raise ArtifactValidationError("ResearchScope reference leads are invalid.")
        normalized_leads = []
        for lead in leads:
            if not isinstance(lead, Mapping) or set(lead) != {"url", "kind", "note", "status"}:
                raise ArtifactValidationError("ResearchScope reference lead fields are invalid.")
            url, kind, note, status = (lead[k] for k in ("url", "kind", "note", "status"))
            if (not isinstance(url, str) or re.fullmatch(r"https?://[^\s]{1,2048}", url) is None
                    or not isinstance(kind, str) or kind not in {"paper", "blog", "project", "dataset", "other"}
                    or not isinstance(note, str) or len(note) > 2000
                    or status != "unverified_user_lead"):
                raise ArtifactValidationError("ResearchScope reference lead is invalid.")
            normalized_leads.append({"url": url, "kind": kind, "note": note, "status": status})
        if len({item["url"] for item in normalized_leads}) != len(normalized_leads):
            raise ArtifactValidationError("ResearchScope reference leads are duplicated.")
        normalized["schema_version"] = RESEARCH_SCOPE_SCHEMA_V2
        normalized["reference_leads"] = normalized_leads
    return _canonical(normalized, id_field="scope_id", prefix="research-scope")


def build_research_scope(**fields: object) -> dict[str, object]:
    body = {"schema_version": RESEARCH_SCOPE_SCHEMA, **fields}
    return validate_research_scope({"scope_id": _derived("research-scope", body), **body})


def _query(value: object) -> dict[str, object]:
    raw = _exact(value, {"query_id", "text", "purpose", "providers"}, "Literature query")
    providers = [_identifier(item, "Literature query provider") for item in raw["providers"]] if isinstance(raw["providers"], list) else []
    if not providers or len(providers) != len(set(providers)):
        raise ArtifactValidationError("Literature query providers are invalid.")
    return {
        "query_id": _identifier(raw["query_id"], "Literature query ID"),
        "text": _text(raw["text"], "Literature query text", limit=1024),
        "purpose": _identifier(raw["purpose"], "Literature query purpose"),
        "providers": sorted(providers),
    }


def validate_literature_query_plan(value: object) -> dict[str, object]:
    fields = {"schema_version", "query_plan_id", "scope_sha256", "revision", "queries", "max_queries", "date_boundary"}
    raw = _exact(value, fields, "LiteratureQueryPlan")
    if raw["schema_version"] != LITERATURE_QUERY_PLAN_SCHEMA:
        raise ArtifactValidationError("LiteratureQueryPlan schema is unsupported.")
    if isinstance(raw["revision"], bool) or not isinstance(raw["revision"], int) or raw["revision"] < 1:
        raise ArtifactValidationError("LiteratureQueryPlan revision is invalid.")
    if isinstance(raw["max_queries"], bool) or not isinstance(raw["max_queries"], int) or not 1 <= raw["max_queries"] <= 4:
        raise ArtifactValidationError("LiteratureQueryPlan query limit is invalid.")
    if not isinstance(raw["queries"], list) or not raw["queries"] or len(raw["queries"]) > raw["max_queries"]:
        raise ArtifactValidationError("LiteratureQueryPlan queries are invalid.")
    queries = [_query(item) for item in raw["queries"]]
    if len({item["query_id"] for item in queries}) != len(queries):
        raise ArtifactValidationError("LiteratureQueryPlan query IDs are duplicated.")
    normalized = {
        "schema_version": LITERATURE_QUERY_PLAN_SCHEMA,
        "query_plan_id": _identifier(raw["query_plan_id"], "LiteratureQueryPlan ID"),
        "scope_sha256": _sha(raw["scope_sha256"], "LiteratureQueryPlan scope hash"),
        "revision": raw["revision"],
        "queries": queries,
        "max_queries": raw["max_queries"],
        "date_boundary": _text(raw["date_boundary"], "LiteratureQueryPlan date boundary"),
    }
    return _canonical(normalized, id_field="query_plan_id", prefix="query-plan")


def validate_paper_candidate(value: object) -> dict[str, object]:
    fields = {"schema_version", "candidate_id", "provider", "provider_id", "title", "authors", "year", "abstract", "query_ids", "identity_verified"}
    raw = _exact(value, fields, "PaperCandidate")
    if raw["schema_version"] != PAPER_CANDIDATE_SCHEMA:
        raise ArtifactValidationError("PaperCandidate schema is unsupported.")
    if isinstance(raw["year"], bool) or not isinstance(raw["year"], int) or not 1900 <= raw["year"] <= 2100:
        raise ArtifactValidationError("PaperCandidate year is invalid.")
    if raw["identity_verified"] is not True:
        raise ArtifactValidationError("PaperCandidate identity must come from a provider receipt.")
    normalized = {
        "schema_version": PAPER_CANDIDATE_SCHEMA,
        "candidate_id": _identifier(raw["candidate_id"], "PaperCandidate ID"),
        "provider": _identifier(raw["provider"], "PaperCandidate provider"),
        "provider_id": _text(raw["provider_id"], "PaperCandidate provider ID", limit=256),
        "title": _text(raw["title"], "PaperCandidate title"),
        "authors": _texts(raw["authors"], "PaperCandidate authors", allow_empty=False),
        "year": raw["year"],
        "abstract": _text(raw["abstract"], "PaperCandidate abstract", limit=8192),
        "query_ids": sorted(_texts(raw["query_ids"], "PaperCandidate query IDs", allow_empty=False)),
        "identity_verified": True,
    }
    identity_body = {key: normalized[key] for key in ("provider", "provider_id")}
    if normalized["candidate_id"] != _derived("paper", identity_body):
        raise ArtifactValidationError("PaperCandidate ID is not provider-derived.")
    return normalized


def validate_literature_search_receipt(value: object) -> dict[str, object]:
    fields = {"schema_version", "search_receipt_id", "query_plan_sha256", "query_id", "query_text", "providers", "provider_result_counts", "status", "failure_class", "reason_code", "candidates"}
    raw = _exact(value, fields, "LiteratureSearchReceipt")
    if raw["schema_version"] != LITERATURE_SEARCH_RECEIPT_SCHEMA:
        raise ArtifactValidationError("LiteratureSearchReceipt schema is unsupported.")
    status = raw["status"]
    if status not in {"completed", "failed", "unavailable", "zero_results"}:
        raise ArtifactValidationError("LiteratureSearchReceipt status is invalid.")
    failure = raw["failure_class"]
    if status == "completed":
        if failure is not None:
            raise ArtifactValidationError("Completed search cannot have a failure.")
    else:
        failure = _identifier(failure, "LiteratureSearchReceipt failure")
    if not isinstance(raw["candidates"], list):
        raise ArtifactValidationError("LiteratureSearchReceipt candidates are invalid.")
    candidates = [validate_paper_candidate(item) for item in raw["candidates"]]
    if status != "completed" and candidates:
        raise ArtifactValidationError("Unsuccessful search cannot publish candidates.")
    if not isinstance(raw["provider_result_counts"], list):
        raise ArtifactValidationError("LiteratureSearchReceipt provider counts are invalid.")
    counts = []
    for item in raw["provider_result_counts"]:
        row = _exact(item, {"provider", "count"}, "LiteratureSearchReceipt provider count")
        if isinstance(row["count"], bool) or not isinstance(row["count"], int) or row["count"] < 0:
            raise ArtifactValidationError("LiteratureSearchReceipt provider count is invalid.")
        counts.append({"provider": _identifier(row["provider"], "LiteratureSearchReceipt counted provider"), "count": row["count"]})
    counts.sort(key=lambda item: str(item["provider"]))
    if len({item["provider"] for item in counts}) != len(counts):
        raise ArtifactValidationError("LiteratureSearchReceipt provider counts are duplicated.")
    actual_counts = {provider: sum(candidate["provider"] == provider for candidate in candidates) for provider in {candidate["provider"] for candidate in candidates}}
    if {item["provider"]: item["count"] for item in counts if item["count"]} != actual_counts:
        raise ArtifactValidationError("LiteratureSearchReceipt provider counts differ from candidates.")
    normalized = {
        "schema_version": LITERATURE_SEARCH_RECEIPT_SCHEMA,
        "search_receipt_id": _identifier(raw["search_receipt_id"], "LiteratureSearchReceipt ID"),
        "query_plan_sha256": _sha(raw["query_plan_sha256"], "LiteratureSearchReceipt plan hash"),
        "query_id": _identifier(raw["query_id"], "LiteratureSearchReceipt query ID"),
        "query_text": _text(raw["query_text"], "LiteratureSearchReceipt query text"),
        "providers": sorted(_texts(raw["providers"], "LiteratureSearchReceipt providers", allow_empty=False)),
        "provider_result_counts": counts,
        "status": status,
        "failure_class": failure,
        "reason_code": _identifier(raw["reason_code"], "LiteratureSearchReceipt reason"),
        "candidates": sorted(candidates, key=lambda item: str(item["candidate_id"])),
    }
    return _canonical(normalized, id_field="search_receipt_id", prefix="search-receipt")


def validate_paper_candidate_set(value: object) -> dict[str, object]:
    fields = {"schema_version", "candidate_set_id", "source_receipt_sha256", "candidates"}
    raw = _exact(value, fields, "PaperCandidateSet")
    if raw["schema_version"] != PAPER_CANDIDATE_SET_SCHEMA or not isinstance(raw["source_receipt_sha256"], list):
        raise ArtifactValidationError("PaperCandidateSet schema or sources are invalid.")
    sources = sorted(_sha(item, "PaperCandidateSet source") for item in raw["source_receipt_sha256"])
    if not sources or len(sources) != len(set(sources)):
        raise ArtifactValidationError("PaperCandidateSet sources are invalid.")
    candidates = [validate_paper_candidate(item) for item in raw["candidates"]] if isinstance(raw["candidates"], list) else []
    if not candidates or len({item["candidate_id"] for item in candidates}) != len(candidates):
        raise ArtifactValidationError("PaperCandidateSet candidates are invalid.")
    normalized = {
        "schema_version": PAPER_CANDIDATE_SET_SCHEMA,
        "candidate_set_id": _identifier(raw["candidate_set_id"], "PaperCandidateSet ID"),
        "source_receipt_sha256": sources,
        "candidates": sorted(candidates, key=lambda item: str(item["candidate_id"])),
    }
    return _canonical(normalized, id_field="candidate_set_id", prefix="candidate-set")


def validate_candidate_review(value: object) -> dict[str, object]:
    fields = {"schema_version", "review_id", "candidate_set_sha256", "reviewer_identity", "items", "status", "reason_code", "broad_query_ids"}
    raw = _exact(value, fields, "CandidateReview")
    if raw["schema_version"] != CANDIDATE_REVIEW_SCHEMA or raw["status"] not in {"accepted", "revision_required"}:
        raise ArtifactValidationError("CandidateReview schema or status is invalid.")
    identity = _exact(raw["reviewer_identity"], {"adapter_id", "model_id", "provider_endpoint_id"}, "CandidateReview identity")
    items = []
    if not isinstance(raw["items"], list) or not raw["items"]:
        raise ArtifactValidationError("CandidateReview items are invalid.")
    for item in raw["items"]:
        row = _exact(item, {"candidate_id", "verdict", "reason_code"}, "CandidateReview item")
        if row["verdict"] not in {"accepted", "rejected", "support_only"}:
            raise ArtifactValidationError("CandidateReview verdict is invalid.")
        items.append({
            "candidate_id": _identifier(row["candidate_id"], "CandidateReview candidate"),
            "verdict": row["verdict"],
            "reason_code": _identifier(row["reason_code"], "CandidateReview reason"),
        })
    if len({item["candidate_id"] for item in items}) != len(items):
        raise ArtifactValidationError("CandidateReview candidates are duplicated.")
    normalized = {
        "schema_version": CANDIDATE_REVIEW_SCHEMA,
        "review_id": _identifier(raw["review_id"], "CandidateReview ID"),
        "candidate_set_sha256": _sha(raw["candidate_set_sha256"], "CandidateReview candidate-set hash"),
        "reviewer_identity": {key: (_model_name if key == "model_id" else _identifier)(identity[key], f"CandidateReview {key}") for key in sorted(identity)},
        "items": sorted(items, key=lambda item: str(item["candidate_id"])),
        "status": raw["status"],
        "reason_code": _identifier(raw["reason_code"], "CandidateReview reason"),
        "broad_query_ids": sorted(_texts(raw["broad_query_ids"], "CandidateReview broad queries")),
    }
    if (normalized["status"] == "revision_required") != bool(normalized["broad_query_ids"]):
        raise ArtifactValidationError("CandidateReview revision status lacks a broad query.")
    return _canonical(normalized, id_field="review_id", prefix="candidate-review")


def validate_literature_shortlist(value: object) -> dict[str, object]:
    fields = {"schema_version", "shortlist_id", "candidate_set_sha256", "review_sha256", "accepted", "rejected", "coverage", "unresolved_gaps", "max_items"}
    raw = _exact(value, fields, "LiteratureShortlist")
    if raw["schema_version"] != LITERATURE_SHORTLIST_SCHEMA:
        raise ArtifactValidationError("LiteratureShortlist schema is unsupported.")
    if isinstance(raw["max_items"], bool) or not isinstance(raw["max_items"], int) or not 1 <= raw["max_items"] <= 5:
        raise ArtifactValidationError("LiteratureShortlist limit is invalid.")
    accepted = [_identifier(item, "LiteratureShortlist accepted candidate") for item in raw["accepted"]] if isinstance(raw["accepted"], list) else []
    rejected = [_identifier(item, "LiteratureShortlist rejected candidate") for item in raw["rejected"]] if isinstance(raw["rejected"], list) else []
    if not accepted or len(accepted) > raw["max_items"] or set(accepted) & set(rejected):
        raise ArtifactValidationError("LiteratureShortlist selections are invalid.")
    normalized = {
        "schema_version": LITERATURE_SHORTLIST_SCHEMA,
        "shortlist_id": _identifier(raw["shortlist_id"], "LiteratureShortlist ID"),
        "candidate_set_sha256": _sha(raw["candidate_set_sha256"], "LiteratureShortlist candidate-set hash"),
        "review_sha256": _sha(raw["review_sha256"], "LiteratureShortlist review hash"),
        "accepted": sorted(accepted),
        "rejected": sorted(rejected),
        "coverage": _texts(raw["coverage"], "LiteratureShortlist coverage", allow_empty=False),
        "unresolved_gaps": _texts(raw["unresolved_gaps"], "LiteratureShortlist gaps"),
        "max_items": raw["max_items"],
    }
    return _canonical(normalized, id_field="shortlist_id", prefix="shortlist")


def validate_research_model_call(value: object) -> dict[str, object]:
    if isinstance(value, Mapping) and value.get("schema_version") == RESEARCH_MODEL_CALL_SCHEMA_V2:
        return validate_research_model_call_v2(value)
    fields = {
        "schema_version", "call_id", "role", "endpoint_id", "configured_model",
        "response_model", "request_sha256", "response_sha256", "input_tokens",
        "output_tokens", "cost_microusd", "pricing_source", "status",
    }
    raw = _exact(value, fields, "ResearchModelCallReceipt")
    if raw["schema_version"] != RESEARCH_MODEL_CALL_SCHEMA or raw["status"] != "completed":
        raise ArtifactValidationError("ResearchModelCallReceipt schema or status is invalid.")
    numbers = {}
    for field in ("input_tokens", "output_tokens", "cost_microusd"):
        item = raw[field]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ArtifactValidationError(f"ResearchModelCallReceipt {field} is invalid.")
        numbers[field] = item
    normalized = {
        "schema_version": RESEARCH_MODEL_CALL_SCHEMA,
        "call_id": _identifier(raw["call_id"], "ResearchModelCallReceipt ID"),
        "role": _identifier(raw["role"], "ResearchModelCallReceipt role"),
        "endpoint_id": _identifier(raw["endpoint_id"], "ResearchModelCallReceipt endpoint"),
        "configured_model": _text(raw["configured_model"], "ResearchModelCallReceipt configured model", limit=256),
        "response_model": _text(raw["response_model"], "ResearchModelCallReceipt response model", limit=256),
        "request_sha256": _sha(raw["request_sha256"], "ResearchModelCallReceipt request hash"),
        "response_sha256": _sha(raw["response_sha256"], "ResearchModelCallReceipt response hash"),
        **numbers,
        "pricing_source": _identifier(raw["pricing_source"], "ResearchModelCallReceipt price source"),
        "status": "completed",
    }
    return _canonical(normalized, id_field="call_id", prefix="research-model-call")


def validate_research_model_call_v2(value: object) -> dict[str, object]:
    fields = {
        "schema_version", "call_id", "role", "endpoint_id", "configured_model",
        "response_model", "request_sha256", "response_sha256", "input_tokens",
        "output_tokens", "cost_status", "cost_microusd", "pricing_source", "status",
    }
    raw = _exact(value, fields, "ResearchModelCallReceipt v2")
    if raw["schema_version"] != RESEARCH_MODEL_CALL_SCHEMA_V2 or raw["status"] != "completed":
        raise ArtifactValidationError("ResearchModelCallReceipt v2 schema or status is invalid.")
    numbers = {}
    for field in ("input_tokens", "output_tokens"):
        item = raw[field]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ArtifactValidationError(f"ResearchModelCallReceipt v2 {field} is invalid.")
        numbers[field] = item
    cost_status = raw["cost_status"]
    cost = raw["cost_microusd"]
    pricing_source = raw["pricing_source"]
    if cost_status == "priced":
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ArtifactValidationError("Priced ResearchModelCallReceipt requires a non-negative cost.")
        pricing_source = _identifier(pricing_source, "ResearchModelCallReceipt v2 price source")
    elif cost_status == "unpriced_authorized":
        if cost is not None or pricing_source is not None:
            raise ArtifactValidationError("Unpriced ResearchModelCallReceipt cannot assert a price or cost.")
    else:
        raise ArtifactValidationError("ResearchModelCallReceipt v2 cost status is invalid.")
    normalized = {
        "schema_version": RESEARCH_MODEL_CALL_SCHEMA_V2,
        "call_id": _identifier(raw["call_id"], "ResearchModelCallReceipt v2 ID"),
        "role": _identifier(raw["role"], "ResearchModelCallReceipt v2 role"),
        "endpoint_id": _identifier(raw["endpoint_id"], "ResearchModelCallReceipt v2 endpoint"),
        "configured_model": _text(raw["configured_model"], "ResearchModelCallReceipt v2 configured model", limit=256),
        "response_model": _text(raw["response_model"], "ResearchModelCallReceipt v2 response model", limit=256),
        "request_sha256": _sha(raw["request_sha256"], "ResearchModelCallReceipt v2 request hash"),
        "response_sha256": _sha(raw["response_sha256"], "ResearchModelCallReceipt v2 response hash"),
        **numbers,
        "cost_status": cost_status,
        "cost_microusd": cost,
        "pricing_source": pricing_source,
        "status": "completed",
    }
    return _canonical(normalized, id_field="call_id", prefix="research-model-call")


def build_research_model_call(**fields: object) -> dict[str, object]:
    schema = (
        RESEARCH_MODEL_CALL_SCHEMA_V2
        if "cost_status" in fields
        else RESEARCH_MODEL_CALL_SCHEMA
    )
    body = {"schema_version": schema, **fields}
    return validate_research_model_call({"call_id": _derived("research-model-call", body), **body})


def validate_failed_research_model_call(value: object) -> dict[str, object]:
    fields = {
        "call_id",
        "configured_model",
        "cost_microusd",
        "cost_status",
        "endpoint_id",
        "failure_category",
        "input_tokens",
        "output_tokens",
        "pricing_source",
        "request_sha256",
        "role",
        "schema_version",
        "status",
        "usage_status",
    }
    raw = _exact(value, fields, "Failed research model call")
    if (
        raw["schema_version"] != RESEARCH_MODEL_FAILED_CALL_SCHEMA
        or raw["status"] != "failed"
        or raw["usage_status"] != "conservative_reservation"
        or raw["failure_category"] not in RESEARCH_MODEL_FAILURE_CATEGORIES
    ):
        raise ArtifactValidationError("Failed research model call state is invalid.")
    normalized = dict(raw)
    for name in ("role", "endpoint_id", "configured_model"):
        normalized[name] = _text(
            raw[name], f"Failed research model call {name}", limit=256
        )
    for name in ("input_tokens", "output_tokens"):
        amount = raw[name]
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ArtifactValidationError(
                f"Failed research model call {name} is invalid."
            )
        normalized[name] = amount
    cost_status = raw["cost_status"]
    if cost_status == "priced":
        cost = raw["cost_microusd"]
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ArtifactValidationError("Failed priced model call cost is invalid.")
        normalized["cost_microusd"] = cost
        normalized["pricing_source"] = _identifier(
            raw["pricing_source"], "Failed research model call price source"
        )
    elif cost_status == "unpriced_authorized":
        if raw["cost_microusd"] is not None or raw["pricing_source"] is not None:
            raise ArtifactValidationError("Failed unpriced model call asserts a cost.")
    else:
        raise ArtifactValidationError(
            "Failed research model call cost status is invalid."
        )
    normalized["request_sha256"] = _sha(
        raw["request_sha256"], "Failed research model request hash"
    )
    body = {
        key: normalized[key]
        for key in sorted(normalized)
        if key != "call_id"
    }
    expected_id = "research-model-failed-" + hashlib.sha256(
        canonical_json_bytes(body)
    ).hexdigest()[:32]
    if normalized["call_id"] != expected_id:
        raise ArtifactValidationError("Failed research model call ID is invalid.")
    return normalized


def validate_metered_research_model_call(value: object) -> dict[str, object]:
    if (
        isinstance(value, Mapping)
        and value.get("schema_version") == RESEARCH_MODEL_FAILED_CALL_SCHEMA
    ):
        return validate_failed_research_model_call(value)
    return validate_research_model_call(value)


def audit_research_model_execution_usage(
    *,
    artifact_bytes_by_sha256: Mapping[str, bytes],
    skill_usage: Mapping[str, object],
    declared_token_usage: Mapping[str, object],
) -> dict[str, int]:
    """Recompute one execution's metered usage from its reachable artifacts."""

    expected_skill_fields = {
        "cost_microusd",
        "executor_calls",
        "model_calls",
        "network_requests",
    }
    if set(skill_usage) != expected_skill_fields or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in skill_usage.values()
    ):
        raise ArtifactValidationError("Research model SkillResult usage is invalid.")
    if set(declared_token_usage) != {"input_tokens", "output_tokens"} or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in declared_token_usage.values()
    ):
        raise ArtifactValidationError(
            "Declared research model execution token usage is invalid."
        )

    receipts: list[dict[str, object]] = []
    for digest, content in sorted(artifact_bytes_by_sha256.items()):
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None or not isinstance(
            content, bytes
        ):
            raise ArtifactValidationError(
                "Reachable research runtime artifact identity is invalid."
            )
        if hashlib.sha256(content).hexdigest() != digest:
            raise ArtifactValidationError(
                "Reachable research runtime artifact hash differs."
            )
        try:
            payload = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ArtifactValidationError(
                "Reachable research runtime JSON is invalid."
            ) from error
        if not isinstance(payload, Mapping) or payload.get("schema_version") not in {
            RESEARCH_MODEL_CALL_SCHEMA,
            RESEARCH_MODEL_CALL_SCHEMA_V2,
            RESEARCH_MODEL_FAILED_CALL_SCHEMA,
        }:
            continue
        receipt = validate_metered_research_model_call(payload)
        if dict(payload) != receipt or canonical_json_bytes(receipt) != content:
            raise ArtifactValidationError(
                "Reachable research model receipt is not canonical."
            )
        receipts.append(receipt)

    model_calls = int(skill_usage["model_calls"])
    if len(receipts) != model_calls:
        raise ArtifactValidationError(
            "Reachable research model receipt count differs from its SkillResult."
        )
    known_cost = sum(
        int(receipt["cost_microusd"])
        for receipt in receipts
        if receipt["cost_microusd"] is not None
    )
    if known_cost != int(skill_usage["cost_microusd"]):
        raise ArtifactValidationError(
            "Reachable research model receipt cost differs from its SkillResult."
        )
    actual_tokens = {
        "input_tokens": sum(int(receipt["input_tokens"]) for receipt in receipts),
        "output_tokens": sum(int(receipt["output_tokens"]) for receipt in receipts),
    }
    if actual_tokens != dict(declared_token_usage):
        raise ArtifactValidationError(
            "Research model execution token usage differs from reachable receipts."
        )
    return {
        "cost_microusd": known_cost,
        **actual_tokens,
        "model_calls": model_calls,
        "network_requests": int(skill_usage["network_requests"]),
    }


RESEARCH_ARTIFACT_VALIDATORS = {
    RESEARCH_SCOPE_SCHEMA: validate_research_scope,
    RESEARCH_SCOPE_SCHEMA_V2: validate_research_scope,
    LITERATURE_QUERY_PLAN_SCHEMA: validate_literature_query_plan,
    PAPER_CANDIDATE_SCHEMA: validate_paper_candidate,
    LITERATURE_SEARCH_RECEIPT_SCHEMA: validate_literature_search_receipt,
    PAPER_CANDIDATE_SET_SCHEMA: validate_paper_candidate_set,
    CANDIDATE_REVIEW_SCHEMA: validate_candidate_review,
    LITERATURE_SHORTLIST_SCHEMA: validate_literature_shortlist,
    RESEARCH_MODEL_CALL_SCHEMA: validate_research_model_call,
    RESEARCH_MODEL_CALL_SCHEMA_V2: validate_research_model_call_v2,
    RESEARCH_MODEL_FAILED_CALL_SCHEMA: validate_failed_research_model_call,
}
