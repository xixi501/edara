"""Short, deterministic query planning and evidence-target helpers for Scout.

Long titles are poor arXiv queries: the public API splits them into OR terms and
returns unrelated papers. Keep a full phrase for provenance, then use bounded
short variants for recall.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from urllib.parse import unquote

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row
from .models import WorkItem

STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
                  "has", "have", "not", "but", "can", "our", "their", "which", "into", "its",
                  "using", "based", "via", "paper", "study", "results", "method", "approach",
                  "framework", "system", "systems", "task", "tasks", "claims", "evidence"})

_META_STOP = STOP | frozenset({
    "a", "an", "in", "on", "of", "to", "by", "at", "as", "is", "be", "or", "s",
    "review", "survey", "methods", "overview", "comprehensive", "towards", "toward",
    "beyond", "workshop", "understanding", "rethinking", "keep", "down", "up", "how",
    "what", "why", "when", "does", "do", "new", "novel", "one", "concrete", "propose",
    "next", "step", "next-step", "research", "question", "questions", "problem", "topic",
    "synthesizes", "synthesize", "synthesizing", "neighborhood", "around", "about",
    "test", "testing", "design", "experiment", "experiments", "experimental", "plan",
    "evaluate", "evaluation", "investigate", "explore", "focus", "focusing", "given",
    "following", "single", "deliver", "falsifiable", "build", "create", "develop",
})


def _technical_terms(text: str) -> list[str]:
    normalized = re.sub(r"'\s+s\b", "", text)
    normalized = re.sub(r"'s\b", "", normalized)
    raw = re.findall(r"[A-Za-z0-9][A-Za-z0-9@.+/-]*", normalized)
    out: list[str] = []
    seen: set[str] = set()
    for word in raw:
        cleaned = word.strip(".,;:!?()[]{}\"'")
        low = cleaned.casefold()
        if len(low) <= 1 or low in _META_STOP or low in seen:
            continue
        if "-" in low and all(part in _META_STOP or len(part) <= 1 for part in low.split("-") if part):
            continue
        seen.add(low)
        out.append(cleaned)
    return out

NEEDS = ("support", "counterexample", "boundary", "extension")
DEFAULT_LIMITS = {
    "max_rounds": 3,
    "max_no_progress_rounds": 2,
    "max_queries": 24,
    "max_reads": 12,
    "max_candidates": 4,
    "max_results_per_query": 20,
    "max_sections": 4,
    "max_atoms_per_section": 4,
    "max_statements_per_section": 4,
}


def limits(config=None):
    value = {**DEFAULT_LIMITS, **(config or {})}
    if set(value) - set(DEFAULT_LIMITS) or any(type(v) is not int or v < 1 for v in value.values()):
        raise FrameworkError("atom_evidence_bounds_invalid", "Evidence limits must be named positive integers")
    return value


def atom_binding(conn, atom_id):
    from ..research.service import ResearchService

    atom = ResearchService(conn)._evidence(atom_id)
    if atom["kind"] != "atom":
        raise FrameworkError("atom_evidence_target_invalid", "Target must be an admitted atom")
    payload = atom["payload"]
    return {
        "atom_id": atom_id,
        "atom_sha256": atom["content_hash"],
        "proposition": atom["claim"],
        "mechanism": payload.get("mechanism", payload.get("mechanisms", "")),
        "conditions": payload.get("conditions", []),
        "measurement": payload.get("measurement", payload.get("measurements", payload.get("metrics", []))),
    }


def make_target(binding, requested_need, search_scope, bounds):
    if requested_need not in NEEDS or not isinstance(search_scope, str) or not search_scope.strip():
        raise FrameworkError("atom_evidence_target_invalid", "An explicit need and search scope are required")
    # Scope prose, query wording and changing operation hashes cannot reset a need.
    identity = "aen-" + digest([binding["atom_id"], requested_need])[:32]
    return {
        **binding,
        "need_id": identity,
        "requested_need": requested_need,
        "search_scope": search_scope,
        "limits": limits(bounds),
    }


def validate_target(conn, evidence_target):
    target = dict(evidence_target)
    expected = make_target(
        atom_binding(conn, target.get("atom_id")),
        target.get("requested_need"),
        target.get("search_scope"),
        target.get("limits"),
    )
    if target != expected:
        raise FrameworkError("atom_evidence_target_stale", "Target content and hash must match the exact admitted atom")
    if has_table(conn, "policy_evidence_needs"):
        saved = row(conn, "SELECT target_json FROM policy_evidence_needs WHERE need_id=?", (target["need_id"],))
        if saved and json.loads(saved["target_json"]) != target:
            raise FrameworkError("atom_evidence_need_conflict", "A saved need keeps its original target, scope and limits")
    return target


def source_keys(hit):
    """DOI and arXiv versions identify a source family; hashes join admitted copies."""
    values = [str(hit.get(k) or "") for k in ("doi", "external_id", "url")]
    for value in values:
        value = unquote(value).lower().strip()
        doi = re.search(r"10\.\d{4,9}/[^\s?#]+", value)
        if doi:
            return ["doi:" + doi.group(0).rstrip("./")]
        arxiv = re.search(r"(?:arxiv[:/]|abs/|pdf/)(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", value)
        if arxiv:
            return ["arxiv:" + arxiv.group(1)]
    return [str(hit.get("source", "source")) + ":" + str(hit.get("external_id") or hit.get("url") or hit.get("hit_id"))]


def _json(value, default=None):
    return json.loads(value) if value else default


_MULTI_SEARCH_PROVIDERS = frozenset({
    "edara.framework.scout.sources.MultiSearchClient",
    "edara.framework.scout.sources.AsyncMultiSearchClient",
})


def _live_source(source):
    if not isinstance(source, dict):
        return False
    provider = source.get("provider")
    if provider in _MULTI_SEARCH_PROVIDERS:
        return bool(source.get("sources")) and all(_live_source(item) for item in source["sources"])
    return provider in {
        "edara.framework.scout.sources.ArxivSearchClient",
        "edara.framework.p1b.search.ArxivSearchClient",
        "edara.framework.scout.sources.OpenAlexClient",
        "edara.framework.scout.sources.CrossrefClient",
        "edara.framework.scout.sources.SemanticScholarClient",
    }


def _receipt_verified(receipts, source=None):
    return any(
        r.get("status_code") == 200
        and r.get("parse_status") in {"valid_atom", "valid_metadata"}
        and isinstance(r.get("response_sha256"), str)
        and len(r["response_sha256"]) == 64
        and all(ch in "0123456789abcdef" for ch in r["response_sha256"])
        and type(r.get("response_bytes")) is int
        and r["response_bytes"] > 0
        and r.get("source") not in {None, "fake", "fixture"}
        and (source is None or r["source"] == source)
        for r in receipts
    )


def _source_name(descriptor):
    if descriptor.get("provider") in {
        "edara.framework.scout.sources.ArxivSearchClient",
        "edara.framework.p1b.search.ArxivSearchClient",
    }:
        return "arxiv"
    return descriptor.get("source")


def _source_results(result, inputs, works, mode, status):
    """A partial result is useful only to the extent of its verified successful sources."""
    configured = (inputs.get("source") or {}).get("sources")
    parts = result.get("source_results")
    if not configured or not isinstance(parts, list) or len(parts) != len(configured):
        raise ValueError("search_source_results_missing")
    collected, succeeded, failed, receipts = [], 0, 0, []
    for descriptor, part in zip(configured, parts):
        if not isinstance(part, dict) or part.get("provider") != descriptor.get("provider") or part.get("source") != _source_name(descriptor):
            raise ValueError("search_source_identity_invalid")
        returned = [WorkItem.model_validate(item).model_dump(mode="json") for item in part.get("works", [])]
        receipts.extend(part.get("transport_receipts", []))
        if part.get("status") == "done":
            if (
                "works" not in part
                or part.get("error_code")
                or (
                    mode == "live"
                    and (
                        not _live_source(descriptor)
                        or not _receipt_verified(part.get("transport_receipts", []), part["source"])
                        or any(w["source"] != part["source"] for w in returned)
                    )
                )
            ):
                raise ValueError("search_source_response_unverified")
            collected.extend(returned)
            succeeded += 1
        elif part.get("status") in {"failed", "unavailable"} and not returned and part.get("error_code"):
            failed += 1
        else:
            raise ValueError("search_source_status_invalid")
    if (
        not succeeded
        or works != collected
        or canonical(receipts) != canonical(result.get("transport_receipts", []))
        or bool(failed) != bool(result.get("errors"))
        or (status == "partial") != bool(failed)
    ):
        raise ValueError("search_successful_sources_not_bound")


def verify_query_receipt(query, jobs, mode):
    """Follow same-workspace cached responses without treating a failed attempt as done."""
    from ..p1a.ingest import scoped_source_key
    from .runner import _dedupe_key, relevance, source_identity

    current, seen = query, set()
    requested = _json(query.get("payload"), {})
    while current and current["job_id"] not in seen:
        seen.add(current["job_id"])
        payload, result = _json(current.get("payload"), {}), _json(current.get("result"), {})
        inputs = payload.get("search_input") or {}
        if (
            current.get("kind") != "scout_query"
            or current.get("phase") != "scout"
            or current.get("status") not in {"done", "partial"}
            or current.get("error")
            or inputs.get("mode") != mode
            or not isinstance(result.get("works"), list)
            or payload.get("query_key") != hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            or inputs != requested.get("search_input")
            or payload.get("query_key") != requested.get("query_key")
        ):
            raise ValueError("query_response_unverified")
        works = [WorkItem.model_validate(item).model_dump(mode="json") for item in result["works"]]

        def hit_identity(value):
            return "sh-" + hashlib.sha256(scoped_source_key(value, inputs.get("processing_scope")).encode()).hexdigest()[:20]

        if inputs.get("evidence_target"):
            target = inputs["evidence_target"]
            if result.get("evidence_target") != target:
                raise ValueError("query_atom_target_invalid")
            remaining = Counter(canonical(w) for w in works)
            for work in [*result.get("deferred_works", []), *result.get("duplicate_works", [])]:
                key = canonical(WorkItem.model_validate(work).model_dump(mode="json"))
                if not remaining[key]:
                    raise ValueError("query_atom_partition_invalid")
                remaining[key] -= 1
            selected = [json.loads(k) for k, count in remaining.items() for _ in range(count)]
            identities = [source_identity(WorkItem.model_validate(w)) for w in selected]
            ids = [hit_identity(identity) for identity in identities]
            if (
                len(set(ids)) != len(ids)
                or result.get("selected_count") != len(ids)
                or len(ids) > min(inputs["max_results"], target["limits"]["max_candidates"], target["limits"]["max_results_per_query"])
            ):
                raise ValueError("query_atom_partition_invalid")
            # Selection is ranked by the same source identity and target relevance as Scout.
            relevance_object = " ".join(str(target[k]) for k in ("proposition", "mechanism", "conditions", "measurement", "requested_need"))
            selected.sort(key=lambda w: (-relevance(relevance_object, w["title"], w["abstract"]), source_identity(WorkItem.model_validate(w))))
            ids = [hit_identity(source_identity(WorkItem.model_validate(w))) for w in selected]
        else:
            ids = [hit_identity(_dedupe_key(w["source"], w["external_id"], w["title"])) for w in works]
        if result.get("hit_ids") != ids:
            raise ValueError("query_hit_binding_invalid")
        multiple = (inputs.get("source") or {}).get("provider") in _MULTI_SEARCH_PROVIDERS
        if multiple:
            _source_results(result, inputs, works, mode, current["status"])
        elif current["status"] != "done" or result.get("errors"):
            raise ValueError("query_response_unverified")
        if mode == "live":
            receipts = result.get("transport_receipts", [])
            if (
                inputs.get("transport_protocol") != "search-http-receipt/v1"
                or not _live_source(inputs.get("source"))
                or not _receipt_verified(receipts, None if multiple else _source_name(inputs["source"]))
                or any(w["source"] in {"fake", "fixture"} for w in works)
            ):
                raise ValueError("live_search_receipt_missing")
        reused = result.get("reused_from")
        if reused:
            original = jobs.get(reused)
            if not original or _json(original.get("result"), {}).get("works") != result["works"]:
                raise ValueError("search_reuse_unbound")
            current = original
            continue
        return {
            "job_id": query["job_id"],
            "original_search_job_id": current["job_id"],
            "query_key": requested["query_key"],
            "query": inputs["query"],
            "source": inputs["source"],
            "mode": mode,
            "hit_ids": ids,
            "works": works,
            "response_hash": digest(result),
            "transport_receipts": result.get("transport_receipts", []),
            "fixture": mode == "fake",
            "partial": current["status"] == "partial",
            "source_results": result.get("source_results", []),
            "errors": result.get("errors", []),
        }
    raise ValueError("search_reuse_cycle")


def terms(text: str) -> list[str]:
    words = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9@.+-]*", text)
             if word.casefold() not in STOP]
    return list(dict.fromkeys(word.casefold() for word in words))


def short_query(text: str, n: int = 5) -> str:
    return " ".join(terms(text)[:n])


def plan_queries(text: str, max_queries: int = 4) -> list[str]:
    text = re.sub(r"^the topic of this paper is\s+", "", text.strip(), flags=re.I).strip(" .")
    text = " ".join(text.split())
    if not text:
        return []
    short = short_query(text)
    if not short:
        return [text]
    words = text.split()
    is_verbose_or_subtitled = (":" in text) or (len(words) > 7)
    if not is_verbose_or_subtitled:
        variants = [text, f"{text} survey", f"{text} benchmark", f"{text} method"]
        return list(dict.fromkeys(value for value in variants if value))[:max_queries]

    variants: list[str] = []
    core_terms = _technical_terms(text)
    if ":" in text:
        before_colon, after_colon = text.split(":", 1)
        sub_terms = _technical_terms(after_colon.strip())
        if len(sub_terms) >= 3:
            variants.append(" ".join(sub_terms[:6]))
            if len(sub_terms) >= 4:
                variants.append(" ".join(sub_terms[:4]))
        elif sub_terms:
            pre_terms = _technical_terms(before_colon.strip())
            combined = list(dict.fromkeys([*pre_terms[-4:], *sub_terms]))
            if combined:
                variants.append(" ".join(combined[:6]))
    if core_terms:
        variants.append(" ".join(core_terms[:6]))
        if len(core_terms) > 6:
            variants.append(" ".join(core_terms[-6:]))
        if len(core_terms) >= 4:
            variants.append(f"{' '.join(core_terms[:4])} benchmark")
    variants.append(short)
    return list(dict.fromkeys(value.strip() for value in variants if value and value.strip()))[:max_queries]
