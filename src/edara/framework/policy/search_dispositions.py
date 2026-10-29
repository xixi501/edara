"""Factual query groups and explicit Policy dispositions; no relevance inference."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from ..domain.contracts import Contract
from ..execution.store import digest

PROTOCOL = "search-dispositions/groups-v1"


class GroupDisposition(Contract):
    search_job_ids: tuple[str, ...] = Field(min_length=1)
    outcome: Literal["sources_selected", "no_useful_sources", "no_hits", "deferred"]
    reason: str = Field(min_length=3)
    source_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.search_job_ids)) != len(self.search_job_ids) or len(set(self.source_ids)) != len(self.source_ids):
            raise ValueError("Group query and source references must be distinct")
        if self.outcome == "sources_selected" and not self.source_ids:
            raise ValueError("Selected sources must be explicitly identified")
        if self.outcome in {"no_hits", "deferred"} and self.source_ids:
            raise ValueError("A zero-hit or deferred group cannot claim selected sources")
        return self


def members(value):
    return list(value["search_job_ids"]) if "search_job_ids" in value else [value["search_job_id"]]


def check(value, searches):
    """Verify facts only. A reason remains the Policy's recorded judgment."""
    from .run_requirements import SearchDisposition
    typ = GroupDisposition if "search_job_ids" in value else SearchDisposition
    value = typ.model_validate(value).model_dump(mode="json")
    selected = [searches.get(identity) for identity in members(value)]
    if not all(selected):
        raise ValueError("disposition_reference_invalid")
    returned = {identity for search in selected for identity in search["hit_ids"]}
    if not set(value["source_ids"]) <= returned:
        raise ValueError("disposition_source_not_returned")
    if value["outcome"] != "deferred" and (value["outcome"] == "no_hits") != (not returned):
        raise ValueError("disposition_outcome_mismatch")
    return value, {(s["query_key"], s["original_search_job_id"]) for s in selected}


def report_errors(dispositions, inputs):
    """Early same-contract feedback, before dispatch; publication still verifies R2."""
    searches = {s["job_id"]: s for s in inputs}
    covered, errors = set(), []
    for i, value in enumerate(dispositions):
        try:
            _, keys = check(value, searches)
            covered.update(keys)
        except (ValueError, KeyError, TypeError) as error:
            errors.append({"index": i, "code": "search_disposition_invalid", "reason": str(error)})
    missing = [s["job_id"] for s in inputs if (s["query_key"], s["original_search_job_id"]) not in covered]
    if missing:
        errors.append({"code": "search_disposition_required", "missing_search_job_ids": missing})
    return errors


def directory(searches, accepted=(), *, sources=()):
    """Group by actual batch and returned-source status, not keywords or usefulness."""
    batches = {}
    for s in searches:
        statuses = sorted([{k: p.get(k) for k in ("source", "status", "error_code")}
                           for p in s.get("source_results", [])], key=lambda p: str(p["source"]))
        key = digest([s.get("policy_step_id"), s.get("partial", False), bool(s["hit_ids"]), statuses])
        batches.setdefault(key, {"queries": [], "source_statuses": statuses})["queries"].append(s)
    groups = []
    for batch in batches.values():
        queries = sorted(batch["queries"], key=lambda s: s["job_id"])
        bindings = [{k: s[k] for k in ("job_id", "query_key", "original_search_job_id", "response_hash")} for s in queries]
        hits = list(dict.fromkeys(h for s in queries for h in s["hit_ids"]))
        samples = []
        seen = set()
        for s in queries:
            # Source IDs and WorkItems can have different cardinalities. Names
            # are metadata samples, never guessed positional ID associations.
            for work in s.get("works", []):
                item = {k: work.get(k) for k in ("title", "source", "url", "year")}
                identity = digest(item)
                if identity not in seen:
                    seen.add(identity)
                    if len(samples) < 6:
                        samples.append(item)
        groups.append({"group_id": "search-group-" + digest(bindings),
            "policy_step_id": queries[0].get("policy_step_id"), "search_job_ids": [s["job_id"] for s in queries],
            "query_count": len(queries), "returned_source_count": len(hits), "partial": any(s["partial"] for s in queries),
            "source_statuses": batch["source_statuses"], "metadata_samples": samples,
            "metadata_sample_count": len(samples), "omitted_metadata_items": max(0, len(seen) - len(samples)),
            "reading_scope": "Samples display metadata only. Use reading_summary and exact source records for recorded extraction; absence of a record does not prove a source was never read. Neither extraction nor citation establishes relevance or full-paper reading.",
            "binding_hash": digest(bindings)})
        from .source_reading import group_facts
        groups[-1].update(group_facts(hits, sources))
    covered = set()
    by_id = {s["job_id"]: s for s in searches}
    for value in accepted:
        try:
            _, keys = check(value, by_id)
            covered.update(keys)
        except (ValueError, KeyError, TypeError):
            continue
    needed = {(s["query_key"], s["original_search_job_id"]) for s in searches}
    from .source_reading import PROJECTION
    return {"disposition_contract": PROTOCOL, "reading_projection": PROJECTION,
        "query_groups": sorted(groups, key=lambda g: g["group_id"]),
        "disposition_inputs": [{k: s[k] for k in ("job_id", "query_key", "original_search_job_id", "hit_ids", "response_hash")}
                               for s in searches],
        "disposition_coverage": {"required_queries": len(needed), "covered_queries": len(covered),
            "remaining_queries": len(needed - covered),
            "uncovered_search_job_ids": [s["job_id"] for s in searches if (s["query_key"], s["original_search_job_id"]) not in covered]},
        "disposition_guidance": "Cover every remaining query explicitly, individually or by frozen group. A group is not a scientific finding. "
            "Use deferred for results retained for later handling and explain that choice. It does not mean unread, unadmitted or irrelevant. "
            "Keep recorded extraction, admitted evidence, exact author inputs and explicit target citations distinct; do not invent reasons for non-citation. "
            "Selected sources must come from the named queries. Inspect source/query directories for details. "
            "No group or proposed reason completes the requirement until the actual Policy report is verified."}
