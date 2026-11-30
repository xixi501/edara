"""Stage 0-2 Unified Evidence protocol (unified-evidence/v1).

Replaces the 4-layer topic_core/search_obligations internal audit loops with a
deterministic two-phase search + concurrent admission + entailment pipeline:
1. Broad multi-source breadth search (4-6 papers) + boundary filtering + RCS
   hybrid rerank + concurrent AdmissionRunner + deterministic evidence_bundle_sha256.
2. Targeted novelty search (1-2 nearest competitors) for candidate ideas.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..domain.contracts import FrameworkError
from ..p1a.entailment import EntailmentVerifier
from ..scout.admission import AdmissionRunner, is_open_pdf_candidate
from ..scout.boundary import filter_sources, for_workspace, identity_hashes
from ..scout.query import plan_queries
from ..scout.rerank import filter_by_lexical_floor, hybrid_rerank
from ..scout.sources import build_default_multi_search_client

PROTOCOL = "unified-evidence/v1"

_FATAL_ADMISSION_CODES = frozenset({
    "invalid_mode",
    "model_config_required",
    "parser_config_required",
    "parser_required",
    "parser_invalid",
    "parser_environment_invalid",
    "parser_resources_invalid",
    "parser_timeout_invalid",
    "parser_cache_invalid",
    "credential_missing",
    "credential_reference_required",
    "model_not_ready",
    "invalid_provider",
    "admission_runner_invalid",
    "budget_required",
    "budget_exceeded",
    "budget_blocked",
    "budget_scope_missing",
    "capacity_override",
    "capacity_budget_required",
    "capacity_admission_required",
    "workspace_mode_mismatch",
    "source_processing_scope_invalid",
    "source_binding_mismatch",
    "source_blob_conflict",
    "upload_hash_mismatch",
    "source_boundary_invalid",
    "source_boundary_conflict",
    "outcome_unknown",
    "operation_work_pending",
    "parallel_worker_failed",
    "parallel_task_duplicate",
    "execution_context_missing",
})

_FATAL_ADMISSION_PREFIXES = (
    "runtime_",
    "execution_",
    "operation_",
    "effect_",
    "legacy_unknown_",
    "legacy_operation_",
    "retry_",
    "not_sent",
    "attempt_",
    "raw_identity_",
    "budget_",
    "invalid_capacity_",
    "unsupported_capacity_",
    "output_capability_",
    "output_contract_",
    "unsupported_model_",
    "model_capacity",
    "parser_",
    "parallel_task_",
)

_ISOLATABLE_PARALLEL_TIMEOUT_TYPES = frozenset({
    "ReadTimeout",
    "ConnectTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "TimeoutException",
    "TimeoutError",
})

_ISOLATABLE_PARALLEL_IO_TYPES = frozenset({
    "HTTPError",
    "HTTPStatusError",
    "RequestError",
    "TransportError",
    "NetworkError",
    "ProtocolError",
    "ReadError",
    "ConnectError",
    "RemoteProtocolError",
    "WriteError",
    "CloseError",
    "OSError",
    "ConnectionError",
    "ConnectionResetError",
    "BrokenPipeError",
})


def _is_fatal_admission_error(exc: BaseException) -> bool:
    """Return True when an error reflects systemic config/auth/readiness/budget/control failure."""
    if not isinstance(exc, Exception):
        return True
    import httpx
    from ..execution.service import RuntimeControlError
    from ..p1a.client import BudgetExceeded
    from .entrypoints import CONTROL_CODES

    if isinstance(exc, (RuntimeControlError, BudgetExceeded)):
        return True
    if isinstance(exc, FrameworkError):
        code = str(exc.code or "")
        return code in _FATAL_ADMISSION_CODES or code in CONTROL_CODES or code.startswith(_FATAL_ADMISSION_PREFIXES)
    return not isinstance(exc, (httpx.HTTPError, TimeoutError, OSError))


def _unwrap_conn(conn_or_db: Any) -> sqlite3.Connection | None:
    if conn_or_db is None:
        return None
    return conn_or_db.conn if hasattr(conn_or_db, "conn") else conn_or_db


def _has_table(conn: sqlite3.Connection | None, table: str) -> bool:
    if conn is None:
        return False
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        is not None
    )


def _sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _work_to_dict(work: Any) -> dict[str, Any]:
    if hasattr(work, "model_dump"):
        data = dict(work.model_dump(mode="json"))
    elif isinstance(work, Mapping):
        data = dict(work)
    else:
        raise FrameworkError("search_result_invalid", f"Unsupported search work type: {type(work).__name__}")
    url = str(data.get("url") or "")
    source = str(data.get("source") or "")
    data.setdefault("is_open_pdf_candidate", is_open_pdf_candidate(url, source))
    return data


def _dedupe_key(work: Mapping[str, Any]) -> str:
    hashes = identity_hashes(work)
    doi_or_arxiv = [
        h for h in hashes
    ]
    ext = str(work.get("external_id") or "").strip()
    source = str(work.get("source") or "").strip()
    title_norm = re.sub(r"[^a-z0-9]+", " ", str(work.get("title") or "").casefold()).strip()
    if work.get("doi"):
        return f"doi:{str(work['doi']).strip().casefold()}"
    url = str(work.get("url") or "").strip().casefold()
    arxiv_match = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5})", url)
    if arxiv_match:
        return f"arxiv:{arxiv_match.group(1)}"
    if title_norm:
        return f"title:{title_norm}"
    if ext:
        return f"{source}:{ext}"
    return doi_or_arxiv[0] if doi_or_arxiv else _sha256_json(dict(work))


def _dedupe_aliases(work: Mapping[str, Any]) -> list[str]:
    """Return all canonical identity aliases for a search work (DOI, arXiv ID, normalized title)."""
    aliases: list[str] = []
    raw_doi = str(work.get("doi") or "").strip().casefold()
    if raw_doi:
        norm_doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi).strip()
        if norm_doi:
            aliases.append(f"doi:{norm_doi}")

    arxiv_candidates = [
        str(work.get("url") or ""),
        str(work.get("open_pdf_url") or ""),
        str(work.get("pdf_url") or ""),
    ]
    ext = str(work.get("external_id") or "").strip()
    if ext:
        arxiv_candidates.append(ext)
    for cand in arxiv_candidates:
        m = re.search(r"(?:arxiv\.org/(?:abs|pdf)/|^|arxiv:)([0-9]{4}\.[0-9]{4,5})(?:v\d+)?(?:\.pdf)?(?:$|[/?#\s])", cand.strip().casefold())
        if m:
            key = f"arxiv:{m.group(1)}"
            if key not in aliases:
                aliases.append(key)

    title_norm = re.sub(r"[^a-z0-9]+", " ", str(work.get("title") or "").casefold()).strip()
    if len(title_norm) >= 16:
        aliases.append(f"title:{title_norm}")
    return aliases


def _dedupe_works(works: Sequence[Any]) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    alias_to_primary: dict[str, str] = {}
    order: list[str] = []
    for raw in works:
        item = _work_to_dict(raw)
        key = _dedupe_key(item)
        aliases = _dedupe_aliases(item)
        existing_primary = None
        if key in by_key:
            existing_primary = key
        else:
            for alias in aliases:
                if alias in alias_to_primary:
                    existing_primary = alias_to_primary[alias]
                    break
        if existing_primary is None:
            item.setdefault("dedupe_key", key)
            item.setdefault("hit_id", "sh-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20])
            by_key[key] = item
            order.append(key)
            alias_to_primary[key] = key
            for alias in aliases:
                alias_to_primary.setdefault(alias, key)
        else:
            existing = by_key[existing_primary]
            for field in ("abstract", "authors", "year", "publication_date", "citation_count", "cited_by_count", "open_pdf_url", "pdf_url", "document", "doi"):
                if not existing.get(field) and item.get(field):
                    existing[field] = item[field]
            if not existing.get("is_open_pdf_candidate") and item.get("is_open_pdf_candidate"):
                existing["is_open_pdf_candidate"] = True
                if item.get("url"):
                    existing["url"] = item["url"]
            alias_to_primary[key] = existing_primary
            for alias in aliases:
                alias_to_primary.setdefault(alias, existing_primary)
    return [by_key[k] for k in order]


def _extract_topic_info(topic_contract: Mapping[str, Any] | str) -> tuple[str, str, list[str]]:
    if isinstance(topic_contract, str):
        topic = topic_contract.strip()
        if not topic:
            raise FrameworkError("topic_contract_invalid", "Topic string cannot be empty.")
        return topic, hashlib.sha256(topic.encode("utf-8")).hexdigest()[:16], []
    data = dict(topic_contract.model_dump(mode="json") if hasattr(topic_contract, "model_dump") else topic_contract)
    payload = data.get("payload") if isinstance(data.get("payload"), Mapping) else data
    topic = str(
        data.get("topic")
        or payload.get("topic")
        or data.get("title")
        or payload.get("title")
        or ""
    ).strip()
    if not topic:
        raise FrameworkError("topic_contract_invalid", "topic_contract must contain a non-empty topic.")
    version = str(
        data.get("version_id")
        or data.get("topic_contract_version")
        or data.get("contract_version")
        or payload.get("version_id")
        or "v1"
    )
    raw_queries = data.get("queries") or payload.get("queries") or []
    queries = [str(q).strip() for q in raw_queries if isinstance(q, str) and q.strip()]
    return topic, version, queries


def _extract_contract_questions(topic_contract: Mapping[str, Any] | str) -> list[str]:
    if isinstance(topic_contract, str):
        return []
    data = dict(topic_contract.model_dump(mode="json") if hasattr(topic_contract, "model_dump") else topic_contract)
    payload = data.get("payload") if isinstance(data.get("payload"), Mapping) else data
    raw = payload.get("questions") or payload.get("research_questions") or data.get("questions") or []
    out: list[str] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, Mapping):
                txt = str(item.get("question") or item.get("text") or "").strip()
                if txt:
                    out.append(txt)
    return out


async def _admit_with_backfill(
    sql_conn: sqlite3.Connection | None,
    ranked: Sequence[dict[str, Any]],
    *,
    topic_label: str,
    query_list: Sequence[str],
    initial_limit: int,
    target_min: int,
    admission_runner: Any,
    workspace: str | Path | None,
    mode: str,
    model_config: Any,
    parser_config: dict | None,
    budget_microusd: int,
    max_sections: int,
    triage_query: str,
    concurrent_admissions: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
    selected = list(ranked[:initial_limit])
    query_id = _register_scout_records(sql_conn, topic_label, query_list, selected)
    admitted_papers, admission_errors = await _admit_papers_async(
        sql_conn,
        selected,
        admission_runner=admission_runner,
        workspace=workspace,
        mode=mode,
        model_config=model_config,
        parser_config=parser_config,
        budget_microusd=budget_microusd,
        max_sections=max_sections,
        triage_query=triage_query,
        concurrent_admissions=concurrent_admissions,
    )
    def _dedup_admitted(items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        seen_pids: set[str] = set()
        out: list[dict[str, Any]] = []
        for item in items:
            pid = item.get("paper_id")
            if isinstance(pid, str) and pid:
                if pid in seen_pids:
                    continue
                seen_pids.add(pid)
            out.append(item)
        return out

    admitted_papers = _dedup_admitted(admitted_papers)
    if len(admitted_papers) >= target_min or len(ranked) <= initial_limit:
        return selected, admitted_papers, admission_errors, query_id

    # Bounded backfill from remaining ranked pool, prioritizing open-PDF candidates so
    # paywalled/403 publisher hits do not starve the evidence pool below target_min.
    remainder = list(ranked[initial_limit:])
    remainder.sort(key=lambda w: (0 if w.get("is_open_pdf_candidate") else 1))
    max_backfill = max(initial_limit * 2, target_min * 2)
    pool = remainder[:max_backfill]
    offset = 0
    while len(admitted_papers) < target_min and offset < len(pool):
        needed = max(1, target_min - len(admitted_papers))
        batch = pool[offset : offset + needed]
        offset += len(batch)
        _register_scout_records(sql_conn, topic_label, query_list, batch)
        more_admitted, more_errors = await _admit_papers_async(
            sql_conn,
            batch,
            admission_runner=admission_runner,
            workspace=workspace,
            mode=mode,
            model_config=model_config,
            parser_config=parser_config,
            budget_microusd=budget_microusd,
            max_sections=max_sections,
            triage_query=triage_query,
            concurrent_admissions=concurrent_admissions,
        )
        selected.extend(batch)
        admitted_papers = _dedup_admitted([*admitted_papers, *more_admitted])
        admission_errors.extend(more_errors)
    return selected, admitted_papers, admission_errors, query_id


def _extract_idea_info(candidate_idea: Mapping[str, Any] | str) -> tuple[str, str, list[str]]:
    if isinstance(candidate_idea, str):
        text = candidate_idea.strip()
        if not text:
            raise FrameworkError("candidate_idea_invalid", "candidate_idea cannot be empty.")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], text, [text]
    data = dict(candidate_idea.model_dump(mode="json") if hasattr(candidate_idea, "model_dump") else candidate_idea)
    idea_id = str(data.get("version_id") or data.get("idea_id") or data.get("artifact_id") or "candidate-idea")
    parts = [
        str(data.get(field) or "").strip()
        for field in ("search_query", "title", "mechanism", "hypothesis", "prediction", "claim")
        if str(data.get(field) or "").strip()
    ]
    query_text = " ".join(parts).strip()
    if not query_text:
        raise FrameworkError("candidate_idea_invalid", "candidate_idea must describe a title, mechanism, or hypothesis.")
    raw_queries = data.get("queries") or data.get("search_queries") or []
    queries = [str(q).strip() for q in raw_queries if isinstance(q, str) and q.strip()]
    return idea_id, query_text, queries


def _register_scout_records(
    conn: sqlite3.Connection | None,
    topic: str,
    queries: Sequence[str],
    works: Sequence[dict[str, Any]],
) -> str | None:
    if conn is None or not _has_table(conn, "scout_hits") or not _has_table(conn, "scout_queries"):
        return None
    from ..p1a.ingest import processing_scope, scoped_source_key

    scope = processing_scope(conn, writing=False)
    stamp = datetime.now(timezone.utc).isoformat()
    primary_query = queries[0] if queries else topic
    query_seed = f"{scope}:{topic}:{primary_query}" if scope else f"{topic}:{primary_query}"
    query_id = "sq-" + hashlib.sha256(query_seed.encode("utf-8")).hexdigest()[:20]
    started_tx = not conn.in_transaction
    conn.execute(
        "INSERT OR IGNORE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (query_id, topic, primary_query, PROTOCOL, "done", len(works), None, stamp),
    )
    for work in works:
        raw_key = str(work.get("dedupe_key") or work["hit_id"])
        if scope:
            try:
                existing_binding = json.loads(raw_key)
            except (ValueError, TypeError):
                existing_binding = None
            if isinstance(existing_binding, dict) and existing_binding.get("processing_scope") == scope:
                stored_key = raw_key
            else:
                stored_key = scoped_source_key(raw_key, scope)
            hit_id = "sh-" + hashlib.sha256(stored_key.encode("utf-8")).hexdigest()[:20]
            work["dedupe_key"] = stored_key
            work["hit_id"] = hit_id
        else:
            stored_key = raw_key
            hit_id = work["hit_id"]
        conn.execute(
            "INSERT OR IGNORE INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,"
            "abstract,status,relevance,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                hit_id,
                query_id,
                str(work.get("source") or "unified_evidence"),
                str(work.get("external_id") or hit_id),
                str(work.get("title") or ""),
                str(work.get("authors") or ""),
                str(work.get("year") or ""),
                str(work.get("url") or ""),
                str(work.get("abstract") or ""),
                "reference",
                int(round(float(work.get("_rerank_score", 0.0)) * 100)),
                stored_key,
                stamp,
            ),
        )
    if started_tx:
        conn.commit()
    return query_id


def compute_evidence_bundle_sha256(
    topic_contract_version: str,
    admitted_papers: Sequence[Mapping[str, Any]],
    admitted_evidence: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Compute a deterministic content-addressed SHA-256 over the Stage 0-2 evidence bundle."""
    papers_norm = sorted(
        [
            {
                "paper_id": str(
                    p.get("paper_id") or p.get("admitted_paper_id") or p.get("hit_id") or p.get("external_id") or ""
                ),
                "content_hash": str(
                    p.get("raw_sha256")
                    or p.get("document_sha256")
                    or p.get("content_hash")
                    or (p.get("source_state") or {}).get("document_sha256")
                    or _sha256_json({"title": p.get("title", ""), "url": p.get("url", "")})
                ),
            }
            for p in admitted_papers
        ],
        key=lambda item: (item["paper_id"], item["content_hash"]),
    )
    evidence_norm = sorted(
        [
            {
                "evidence_id": str(e.get("evidence_id") or ""),
                "content_hash": str(
                    e.get("content_hash")
                    or e.get("quote_sha256")
                    or _sha256_json({"claim": e.get("claim", ""), "quote": e.get("quote", "")})
                ),
            }
            for e in admitted_evidence
        ],
        key=lambda item: (item["evidence_id"], item["content_hash"]),
    )
    return _sha256_json(
        {
            "protocol": PROTOCOL,
            "topic_contract_version": str(topic_contract_version or ""),
            "papers": papers_norm,
            "evidence": evidence_norm,
        }
    )


async def _run_queries_async(
    search_client: Any,
    queries: Sequence[str],
    *,
    max_results_per_query: int,
) -> tuple[list[Any], list[dict[str, Any]]]:
    all_works: list[Any] = []
    errors: list[dict[str, Any]] = []

    async def run_one(query: str, client_instance: Any):
        if hasattr(client_instance, "asearch"):
            sig = inspect.signature(client_instance.asearch)
            if "max_results" in sig.parameters or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                res = await client_instance.asearch(query, max_results=max_results_per_query)
            else:
                res = await client_instance.asearch(query)
        else:
            sig = inspect.signature(client_instance.search)
            if "max_results" in sig.parameters or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                res = client_instance.search(query, max_results=max_results_per_query)
            else:
                res = client_instance.search(query)
        return query, res, list(getattr(client_instance, "errors", []) or [])

    tasks = []
    for idx, q in enumerate(queries):
        client_for_q = (
            search_client.clone()
            if idx > 0 and hasattr(search_client, "clone")
            else search_client
        )
        tasks.append(run_one(q, client_for_q))

    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    for query, outcome in zip(queries, outcomes):
        if isinstance(outcome, BaseException):
            if _is_fatal_admission_error(outcome):
                raise outcome
            errors.append({"query": query, "error_code": getattr(outcome, "code", "search_failed"), "error": str(outcome)})
            continue
        _, works, client_errors = outcome
        all_works.extend(works or [])
        for err in client_errors:
            errors.append({"query": query, **err} if isinstance(err, dict) else {"query": query, "error": str(err)})
    return all_works, errors


def _call_admission_sync(
    runner: Any,
    work: dict[str, Any],
    *,
    mode: str,
    model_config: Any,
    parser_config: dict | None,
    budget_microusd: int,
    max_sections: int,
    triage_query: str,
) -> dict[str, Any]:
    fn = getattr(runner, "run", None)
    if fn is None:
        raise FrameworkError("admission_runner_invalid", "admission_runner must provide run() or arun().")
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
    first_name = params[0].name if params else "hit_id"
    first_arg = work["hit_id"] if first_name == "hit_id" else work
    kwargs: dict[str, Any] = {}
    optional = {
        "document": work.get("document"),
        "mode": mode,
        "model_config": model_config,
        "parser_config": parser_config,
        "budget_microusd": budget_microusd,
        "max_sections": max_sections,
        "triage_query": triage_query,
    }
    param_names = {p.name for p in params}
    for k, v in optional.items():
        if v is not None and (accepts_kw or k in param_names):
            kwargs[k] = v
        elif k in {"mode", "max_sections", "budget_microusd"} and (accepts_kw or k in param_names):
            kwargs[k] = v
    res = fn(first_arg, **kwargs)
    return dict(res) if isinstance(res, Mapping) else {"status": "admitted", "result": res}


async def _call_admission_async(
    runner: Any,
    work: dict[str, Any],
    *,
    mode: str,
    model_config: Any,
    parser_config: dict | None,
    budget_microusd: int,
    max_sections: int,
    triage_query: str,
) -> dict[str, Any]:
    afn = getattr(runner, "arun", None)
    if afn is None:
        return _call_admission_sync(
            runner,
            work,
            mode=mode,
            model_config=model_config,
            parser_config=parser_config,
            budget_microusd=budget_microusd,
            max_sections=max_sections,
            triage_query=triage_query,
        )
    sig = inspect.signature(afn)
    params = list(sig.parameters.values())
    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
    first_name = params[0].name if params else "hit_id"
    first_arg = work["hit_id"] if first_name == "hit_id" else work
    kwargs: dict[str, Any] = {}
    optional = {
        "document": work.get("document"),
        "mode": mode,
        "model_config": model_config,
        "parser_config": parser_config,
        "budget_microusd": budget_microusd,
        "max_sections": max_sections,
        "triage_query": triage_query,
    }
    param_names = {p.name for p in params}
    for k, v in optional.items():
        if v is not None and (accepts_kw or k in param_names):
            kwargs[k] = v
        elif k in {"mode", "max_sections", "budget_microusd"} and (accepts_kw or k in param_names):
            kwargs[k] = v
    res = await afn(first_arg, **kwargs)
    return dict(res) if isinstance(res, Mapping) else {"status": "admitted", "result": res}


async def _admit_papers_async(
    conn: sqlite3.Connection | None,
    selected: Sequence[dict[str, Any]],
    *,
    admission_runner: Any,
    workspace: str | Path | None,
    mode: str,
    model_config: Any,
    parser_config: dict | None,
    budget_microusd: int,
    max_sections: int,
    triage_query: str,
    concurrent_admissions: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if admission_runner is None and workspace is None:
        if mode == "live":
            raise FrameworkError("admission_runner_invalid", "Live admission requires an admission_runner or workspace.")
        return [], []
    if not selected:
        return [], []
    own_runner = None
    runner = admission_runner
    if runner is None and workspace is not None:
        own_runner = AdmissionRunner(workspace)
        runner = own_runner

    if runner is None:
        if mode == "live":
            raise FrameworkError("admission_runner_invalid", "Live admission requires an admission_runner or workspace.")
        return [], []

    try:
        # 1) Custom async admission runner -> pure asyncio.gather concurrency
        if hasattr(runner, "arun"):
            outcomes = await asyncio.gather(
                *(
                    _call_admission_async(
                        runner,
                        work,
                        mode=mode,
                        model_config=model_config,
                        parser_config=parser_config,
                        budget_microusd=budget_microusd,
                        max_sections=max_sections,
                        triage_query=triage_query,
                    )
                    for work in selected
                ),
                return_exceptions=True,
            )
            return _collect_admission_outcomes(selected, outcomes)

        # 2) Real AdmissionRunner with file-backed DB + active execution snapshot -> non-blocking bounded workers
        if isinstance(runner, AdmissionRunner) and conn is not None and len(selected) >= 1:
            from ..execution.context import database_path, execution_snapshot
            from ..execution.parallel import ParallelTask, arun_bounded

            db_path = database_path(conn)
            snapshot = execution_snapshot(conn)
            if db_path and snapshot is not None:
                ws = runner.workspace

                def make_task(work_item: dict[str, Any]) -> ParallelTask:
                    def _worker(_worker_db):
                        local_runner = AdmissionRunner(ws)
                        try:
                            return local_runner.run(
                                work_item["hit_id"],
                                document=work_item.get("document"),
                                mode=mode,
                                model_config=model_config,
                                parser_config=parser_config,
                                budget_microusd=budget_microusd,
                                max_sections=max_sections,
                                triage_query=triage_query,
                            )
                        finally:
                            local_runner.close()

                    return ParallelTask(work_item["hit_id"], _worker)

                bundle = await arun_bounded(
                    conn,
                    [make_task(w) for w in selected],
                    max_workers=max(1, min(int(concurrent_admissions), len(selected))),
                )
                outcomes = []
                for work in selected:
                    entry = bundle["results"][work["hit_id"]]
                    if entry["status"] == "done":
                        outcomes.append(entry["result"])
                    else:
                        err_code = entry.get("code", "admission_failed")
                        err_msg = entry.get("error", "")
                        err_type = str(entry.get("error_type") or "")
                        if err_code == "parallel_worker_failed":
                            if err_type in _ISOLATABLE_PARALLEL_TIMEOUT_TYPES:
                                outcomes.append(TimeoutError(err_msg))
                            elif err_type in _ISOLATABLE_PARALLEL_IO_TYPES:
                                outcomes.append(OSError(err_msg))
                            else:
                                outcomes.append(FrameworkError(err_code, err_msg))
                        else:
                            outcomes.append(FrameworkError(err_code, err_msg))
                return _collect_admission_outcomes(selected, outcomes)

        # 3) Fallback sequential execution (safe for in-memory sqlite or single-threaded mocks)
        outcomes_seq = []
        for work in selected:
            try:
                outcomes_seq.append(
                    _call_admission_sync(
                        runner,
                        work,
                        mode=mode,
                        model_config=model_config,
                        parser_config=parser_config,
                        budget_microusd=budget_microusd,
                        max_sections=max_sections,
                        triage_query=triage_query,
                    )
                )
            except Exception as exc:
                outcomes_seq.append(exc)
        return _collect_admission_outcomes(selected, outcomes_seq)
    finally:
        if own_runner is not None:
            own_runner.close()


def _collect_admission_outcomes(
    selected: Sequence[dict[str, Any]],
    outcomes: Sequence[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    admitted: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for work, outcome in zip(selected, outcomes):
        if isinstance(outcome, BaseException):
            if _is_fatal_admission_error(outcome):
                raise outcome
            errors.append(
                {
                    "hit_id": work["hit_id"],
                    "title": work.get("title", ""),
                    "error_code": getattr(outcome, "code", "admission_failed"),
                    "error": str(outcome),
                }
            )
            continue
        status = outcome.get("status", "admitted")
        if status == "admitted":
            merged = {**work, **outcome}
            admitted.append(merged)
        else:
            errors.append(
                {
                    "hit_id": work["hit_id"],
                    "title": work.get("title", ""),
                    "error_code": status,
                    "error": str(outcome.get("error") or status),
                }
            )
    return admitted, errors


def _collect_evidence_items(
    conn: sqlite3.Connection | None,
    admitted_papers: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for paper in admitted_papers:
        for ev in paper.get("evidence_items") or ():
            if isinstance(ev, Mapping) and ev.get("evidence_id") and ev["evidence_id"] not in seen:
                seen.add(ev["evidence_id"])
                items.append(dict(ev))

    if conn is not None and _has_table(conn, "evidence"):
        paper_ids = [
            str(p["paper_id"])
            for p in admitted_papers
            if p.get("paper_id")
        ]
        if paper_ids:
            marks = ",".join("?" for _ in paper_ids)
            has_papers = _has_table(conn, "papers")
            has_sections = _has_table(conn, "sections")
            if has_papers and has_sections:
                sql = (
                    "SELECT e.evidence_id, e.paper_id, e.section_id, e.kind, e.claim, e.payload, e.quote, "
                    "e.status, e.review_status, p.title AS paper_title, p.raw_sha256 AS raw_sha256, "
                    "s.title AS section_title, s.text AS section_text "
                    "FROM evidence e "
                    "LEFT JOIN papers p ON p.paper_id = e.paper_id "
                    "LEFT JOIN sections s ON s.section_id = e.section_id "
                    f"WHERE e.paper_id IN ({marks}) AND e.status='admitted' ORDER BY e.rowid"
                )
            else:
                sql = (
                    "SELECT evidence_id, paper_id, section_id, kind, claim, payload, quote, status, review_status "
                    f"FROM evidence WHERE paper_id IN ({marks}) AND status='admitted' ORDER BY rowid"
                )
            cursor = conn.execute(sql, tuple(paper_ids))
            names = [col[0] for col in cursor.description]
            for raw_row in cursor.fetchall():
                ev_dict = dict(zip(names, raw_row))
                ev_id = ev_dict["evidence_id"]
                if ev_id not in seen:
                    seen.add(ev_id)
                    items.append(ev_dict)
    return items


def _run_sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # If invoked inside an active event loop, execute in a dedicated worker thread.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _count_calls_table(conn: sqlite3.Connection | None) -> int:
    if conn is None:
        return 0
    if _has_table(conn, "execution_operations"):
        rec = conn.execute("SELECT COUNT(*) FROM execution_operations").fetchone()
        return int(rec[0] or 0) if rec else 0
    if _has_table(conn, "calls"):
        rec = conn.execute("SELECT COUNT(*) FROM calls").fetchone()
        return int(rec[0] or 0) if rec else 0
    return 0


_ABSTRACT_RELEVANCE_SYSTEM = (
    "You are a domain-agnostic scientific literature triage screener. "
    "Given a research topic, core research questions, and a numbered list of candidate papers "
    "(title, year, abstract snippet), rate each paper's direct topical relevance to the research problem "
    "on an integer scale from 0 to 5:\n"
    "  0 = completely unrelated domain or acronym collision\n"
    "  1 = distant field with no methodological or benchmark overlap\n"
    "  2 = tangential background only\n"
    "  3 = directly relevant baseline, evaluation setting, or neighboring mechanism\n"
    "  4 = highly relevant core prior work or direct competitor\n"
    "  5 = exact core problem/mechanism match.\n"
    "Return strictly one JSON object: {\"scores\": [{\"idx\": <int>, \"score\": <0..5>, \"reason\": \"<short phrase>\"}]} "
    "covering every candidate idx."
)


async def arun_batch_abstract_relevance_screen(
    topic: str,
    questions: Sequence[str],
    candidates: Sequence[dict[str, Any]],
    *,
    relevance_client: Any,
    job_id: str = "job-abstract-relevance",
    min_score: int = 3,
    min_keep: int = 1,
    max_screen: int = 14,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Single batched fast_extract abstract relevance screen before PDF download/parsing."""
    pool = [dict(item) for item in candidates]
    if not pool or relevance_client is None:
        return pool, [], 0
    screen_slice = pool[:max(1, int(max_screen))]
    tail_slice = pool[len(screen_slice):]

    compact = [
        {
            "idx": idx,
            "title": str(item.get("title") or "")[:240],
            "year": item.get("year"),
            "abstract": str(item.get("abstract") or "")[:500],
        }
        for idx, item in enumerate(screen_slice)
    ]
    user_payload = json.dumps(
        {
            "topic": str(topic or "")[:600],
            "research_questions": [str(q)[:280] for q in list(questions or ())[:3]],
            "candidates": compact,
        },
        ensure_ascii=False,
    )
    if hasattr(relevance_client, "acomplete_json"):
        raw = await relevance_client.acomplete_json(
            _ABSTRACT_RELEVANCE_SYSTEM,
            user_payload,
            job_id=job_id,
            kind="scout_abstract_relevance",
        )
    else:
        raw = await asyncio.to_thread(
            relevance_client.complete_json,
            _ABSTRACT_RELEVANCE_SYSTEM,
            user_payload,
            job_id=job_id,
            kind="scout_abstract_relevance",
        )
    rows = raw.get("scores") if isinstance(raw, Mapping) else (raw if isinstance(raw, list) else [])
    score_map: dict[int, tuple[int, str]] = {}
    if isinstance(rows, list):
        for entry in rows:
            if not isinstance(entry, Mapping):
                continue
            try:
                idx = int(entry.get("idx"))
                sc = max(0, min(5, int(round(float(entry.get("score"))))))
            except (TypeError, ValueError):
                continue
            score_map[idx] = (sc, str(entry.get("reason") or "")[:180])

    if not score_map:
        return pool, [], 1

    strong: list[dict[str, Any]] = []
    marginal: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for idx, item in enumerate(screen_slice):
        sc, reason = score_map.get(idx, (min_score, "unscored_passthrough"))
        enriched = {
            **item,
            "_llm_relevance_score": sc,
            "_llm_relevance_reason": reason,
        }
        if sc >= int(min_score):
            strong.append(enriched)
        elif sc == int(min_score) - 1 and sc >= 2:
            marginal.append(enriched)
        else:
            excluded.append({
                "hit_id": item.get("hit_id") or item.get("external_id") or item.get("title"),
                "title": item.get("title"),
                "score": sc,
                "reason": reason or "llm_abstract_off_topic",
            })

    strong.sort(
        key=lambda x: (-int(x.get("_llm_relevance_score", 0)), -float(x.get("_rerank_score", 0.0)))
    )
    marginal.sort(
        key=lambda x: (-int(x.get("_llm_relevance_score", 0)), -float(x.get("_rerank_score", 0.0)))
    )
    kept = list(strong)
    if len(kept) < int(min_keep) and marginal:
        needed = int(min_keep) - len(kept)
        kept.extend(marginal[:needed])
        for dropped in marginal[needed:]:
            excluded.append({
                "hit_id": dropped.get("hit_id") or dropped.get("external_id") or dropped.get("title"),
                "title": dropped.get("title"),
                "score": int(dropped.get("_llm_relevance_score", 0)),
                "reason": dropped.get("_llm_relevance_reason") or "llm_abstract_marginal",
            })
    else:
        for dropped in marginal:
            excluded.append({
                "hit_id": dropped.get("hit_id") or dropped.get("external_id") or dropped.get("title"),
                "title": dropped.get("title"),
                "score": int(dropped.get("_llm_relevance_score", 0)),
                "reason": dropped.get("_llm_relevance_reason") or "llm_abstract_marginal",
            })
    # Keep unscreened tail only if kept pool is still smaller than min_keep and lexical overlap is positive.
    if len(kept) < int(min_keep) and tail_slice:
        kept.extend(tail_slice[: max(0, int(min_keep) - len(kept))])
    return kept, excluded, 1


def _discover_uploaded_seed_works(
    workspace: str | Path | None,
    active_boundary: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Discover user-uploaded seed PDFs from topic.json / workspace/inputs so Stage 2 always admits them first."""
    if not workspace:
        return []
    ws_path = Path(workspace)
    if not ws_path.is_dir():
        return []
    candidates: list[tuple[Path, str, str | None]] = []
    seen_paths: set[Path] = set()

    topic_json = ws_path / "topic.json"
    if topic_json.is_file():
        try:
            meta = json.loads(topic_json.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        for doc in (meta.get("documents") or ()) if isinstance(meta, dict) else ():
            if not isinstance(doc, Mapping):
                continue
            raw_path = str(doc.get("path") or "").strip()
            if not raw_path:
                continue
            p = Path(raw_path)
            if not p.is_absolute():
                p = ws_path / p
            if not p.is_file():
                fallback = ws_path / "inputs" / p.name
                if fallback.is_file():
                    p = fallback
                else:
                    continue
            resolved = p.resolve()
            if resolved in seen_paths or resolved.suffix.lower() != ".pdf":
                continue
            seen_paths.add(resolved)
            title = str(doc.get("title") or resolved.stem).strip() or resolved.stem
            sha = str(doc.get("sha256") or "").strip() or None
            candidates.append((resolved, title, sha))

    inputs_dir = ws_path / "inputs"
    if inputs_dir.is_dir():
        for pdf_path in sorted(inputs_dir.iterdir()):
            if not pdf_path.is_file() or pdf_path.suffix.lower() != ".pdf":
                continue
            resolved = pdf_path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            candidates.append((resolved, resolved.stem, None))

    works: list[dict[str, Any]] = []
    seen_shas: set[str] = set()
    for pdf_path, title, declared_sha in candidates:
        try:
            doc_sha = declared_sha or hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        except OSError:
            continue
        if doc_sha in seen_shas:
            continue
        seen_shas.add(doc_sha)
        work = {
            "hit_id": "sh-" + hashlib.sha256(f"uploads:{doc_sha}".encode("utf-8")).hexdigest()[:20],
            "source": "uploads",
            "external_id": doc_sha,
            "title": title,
            "authors": "",
            "year": "",
            "url": "",
            "abstract": "",
            "dedupe_key": f"uploads:{doc_sha}",
            "document": str(pdf_path),
            "is_open_pdf_candidate": True,
            "_rerank_score": 10.0,
            "_uploaded_seed": True,
        }
        if active_boundary is not None:
            kept, _ = filter_sources([work], active_boundary)
            if not kept:
                continue
        works.append(work)
    return works


async def arun_breadth_search(
    conn: Any,
    topic_contract: Mapping[str, Any] | str,
    *,
    min_papers: int = 4,
    max_papers: int = 6,
    search_client: Any = None,
    admission_runner: Any = None,
    entailment_verifier: EntailmentVerifier | None = None,
    verifier_client: Any = None,
    relevance_client: Any = None,
    relevance_job_id: str | None = None,
    relevance_screen: bool | None = None,
    min_relevance_score: int = 3,
    enable_lexical_floor: bool = True,
    extractor_family: str = "",
    boundary: dict | None = None,
    embed_fn: Callable[[Any], Any] | None = None,
    queries: Sequence[str] | None = None,
    max_results_per_query: int = 10,
    mode: str = "fake",
    model_config: Any = None,
    parser_config: dict | None = None,
    budget_microusd: int = 400_000,
    max_sections: int = 3,
    job_id: str | None = None,
    workspace: str | Path | None = None,
    concurrent_admissions: int = 4,
) -> dict[str, Any]:
    """Phase 1 of unified-evidence/v1: multi-source breadth search, boundary filter, RCS rerank, relevance screen, Top 4-6 admission."""
    if min_papers < 1 or max_papers < min_papers:
        raise FrameworkError("unified_evidence_bounds_invalid", "Require 1 <= min_papers <= max_papers.")

    sql_conn = _unwrap_conn(conn)
    topic, contract_version, contract_queries = _extract_topic_info(topic_contract)
    contract_questions = _extract_contract_questions(topic_contract)
    default_queries = plan_queries(topic, max_queries=3)
    if not queries and not contract_queries and contract_questions:
        q_extra = plan_queries(contract_questions[0], max_queries=1)
        default_queries = list(dict.fromkeys([*default_queries[:2], *q_extra, *default_queries[2:]]))[:3]
    query_list = list(dict.fromkeys(queries or contract_queries or default_queries))
    client = search_client or build_default_multi_search_client()

    raw_works, search_errors = await _run_queries_async(
        client,
        query_list,
        max_results_per_query=max_results_per_query,
    )
    deduped = _dedupe_works(raw_works)

    ws = workspace or getattr(admission_runner, "workspace", None)
    active_boundary = boundary if boundary is not None else (for_workspace(ws, sql_conn) if ws else None)
    if active_boundary is not None:
        kept, boundary_exclusions = filter_sources(deduped, active_boundary)
    else:
        kept, boundary_exclusions = deduped, []

    rerank_query = " ".join([topic, *contract_questions[:2]]).strip() if contract_questions else topic
    ranked = hybrid_rerank(rerank_query, kept, embed_fn=embed_fn)

    relevance_exclusions: list[dict[str, Any]] = []
    relevance_calls = 0
    screened_ranked = ranked
    if enable_lexical_floor and ranked:
        lex_kept, lex_excluded = filter_by_lexical_floor(
            ranked,
            rerank_query,
            min_overlap=1,
            min_keep=min_papers,
        )
        # Keep deterministic fallback if an entire synthetic pool has zero shared tokens.
        if lex_kept:
            screened_ranked = lex_kept
            relevance_exclusions.extend(lex_excluded)

    use_llm_screen = relevance_client is not None and (
        relevance_screen is True or (relevance_screen is None and mode == "live")
    )
    if use_llm_screen and screened_ranked:
        try:
            llm_kept, llm_excluded, relevance_calls = await arun_batch_abstract_relevance_screen(
                topic,
                contract_questions,
                screened_ranked,
                relevance_client=relevance_client,
                job_id=relevance_job_id or f"job-relevance-{contract_version or 'breadth'}",
                min_score=min_relevance_score,
                min_keep=min_papers,
                max_screen=max(14, max_papers * 2 + 2),
            )
            if llm_kept:
                screened_ranked = llm_kept
                relevance_exclusions.extend(llm_excluded)
        except Exception as err:
            search_errors.append({
                "source": "relevance_screen",
                "error": str(err),
                "code": getattr(err, "code", "relevance_screen_failed"),
            })

    uploaded_works = _discover_uploaded_seed_works(ws, active_boundary)
    admission_pool = [*uploaded_works, *screened_ranked] if uploaded_works else screened_ranked
    effective_initial_limit = (
        max(max_papers, len(uploaded_works) + min(2, max_papers))
        if uploaded_works
        else max_papers
    )

    triage_before = int(getattr(admission_runner, "triage_calls", 0)) if isinstance(getattr(admission_runner, "triage_calls", None), int) else 0
    extractor_before = int(getattr(admission_runner, "extractor_calls", 0)) if isinstance(getattr(admission_runner, "extractor_calls", None), int) else 0
    calls_before_admit = _count_calls_table(sql_conn)

    selected, admitted_papers, admission_errors, _ = await _admit_with_backfill(
        sql_conn,
        admission_pool,
        topic_label=topic,
        query_list=query_list,
        initial_limit=effective_initial_limit,
        target_min=min_papers,
        admission_runner=admission_runner,
        workspace=ws,
        mode=mode,
        model_config=model_config,
        parser_config=parser_config,
        budget_microusd=budget_microusd,
        max_sections=max_sections,
        triage_query=rerank_query,
        concurrent_admissions=concurrent_admissions,
    )

    calls_after_admit = _count_calls_table(sql_conn)
    if admission_runner is not None and (
        isinstance(getattr(admission_runner, "triage_calls", None), int)
        or isinstance(getattr(admission_runner, "extractor_calls", None), int)
    ):
        triage_calls = max(0, int(getattr(admission_runner, "triage_calls", 0)) - triage_before)
        extractor_calls = max(0, int(getattr(admission_runner, "extractor_calls", 0)) - extractor_before)
    else:
        admit_db_delta = max(0, calls_after_admit - calls_before_admit)
        triage_calls = sum(int(p.get("triage_calls", 0) or 0) for p in admitted_papers)
        extractor_calls = sum(int(p.get("extractor_calls", 0) or 0) for p in admitted_papers)
        if triage_calls + extractor_calls == 0 and admit_db_delta > 0:
            extractor_calls = admit_db_delta

    evidence_items = _collect_evidence_items(sql_conn, admitted_papers)
    entailment_result = None
    verifier_calls = 0
    if verifier_client is not None and evidence_items:
        ver_before = int(getattr(verifier_client, "calls", 0)) if isinstance(getattr(verifier_client, "calls", None), int) else 0
        calls_before_verify = _count_calls_table(sql_conn)
        verifier = entailment_verifier or EntailmentVerifier()
        entailment_result = await verifier.averify_batch(
            sql_conn,
            evidence_items,
            verifier_client=verifier_client,
            extractor_family=extractor_family,
            job_id=job_id,
        )
        if isinstance(getattr(verifier_client, "calls", None), int):
            verifier_calls = max(0, int(verifier_client.calls) - ver_before)
        else:
            ver_db_delta = max(0, _count_calls_table(sql_conn) - calls_before_verify)
            verifier_calls = ver_db_delta if ver_db_delta > 0 else 1
        # Exclude rejected items from admitted evidence bundle.
        rejected_ids = {
            c["evidence_id"]
            for c in entailment_result.get("checks", [])
            if c.get("review_status") == "rejected"
        }
        if rejected_ids:
            evidence_items = [item for item in evidence_items if item.get("evidence_id") not in rejected_ids]

    bundle_papers = admitted_papers if admitted_papers else selected
    bundle_sha256 = compute_evidence_bundle_sha256(contract_version, bundle_papers, evidence_items)
    admitted_paper_ids = [
        str(p.get("paper_id") or p.get("hit_id") or p.get("external_id") or "")
        for p in admitted_papers
    ]
    admitted_evidence_ids = [str(e.get("evidence_id") or "") for e in evidence_items if e.get("evidence_id")]

    return {
        "protocol": PROTOCOL,
        "phase": "breadth",
        "topic": topic,
        "topic_contract_version": contract_version,
        "queries": query_list,
        "min_papers": min_papers,
        "max_papers": max_papers,
        "min_papers_satisfied": len(selected) >= min_papers,
        "total_candidates": len(deduped),
        "selected_papers": selected,
        "admitted_papers": admitted_papers,
        "admitted_paper_ids": admitted_paper_ids,
        "admitted_evidence_ids": admitted_evidence_ids,
        "evidence_items": evidence_items,
        "evidence_bundle_sha256": bundle_sha256,
        "boundary_exclusions": boundary_exclusions,
        "relevance_exclusions": relevance_exclusions,
        "search_errors": search_errors,
        "admission_errors": admission_errors,
        "entailment": entailment_result,
        "llm_calls": triage_calls + extractor_calls + verifier_calls + relevance_calls,
        "llm_calls_breakdown": {
            "triage": triage_calls + relevance_calls,
            "extractor": extractor_calls,
            "verifier": verifier_calls,
            **({"relevance_screen": relevance_calls} if relevance_calls > 0 else {}),
        },
        "audit_loops": 0,
    }


def run_breadth_search(
    conn: Any,
    topic_contract: Mapping[str, Any] | str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Synchronous entrypoint for unified-evidence/v1 breadth search."""
    return _run_sync(arun_breadth_search(conn, topic_contract, **kwargs))


async def arun_targeted_novelty_search(
    conn: Any,
    candidate_idea: Mapping[str, Any] | str,
    *,
    max_papers: int = 2,
    search_client: Any = None,
    admission_runner: Any = None,
    entailment_verifier: EntailmentVerifier | None = None,
    verifier_client: Any = None,
    relevance_client: Any = None,
    relevance_screen: bool | None = None,
    relevance_job_id: str | None = None,
    min_relevance_score: int = 3,
    extractor_family: str = "",
    boundary: dict | None = None,
    embed_fn: Callable[[Any], Any] | None = None,
    queries: Sequence[str] | None = None,
    max_results_per_query: int = 8,
    mode: str = "fake",
    model_config: Any = None,
    parser_config: dict | None = None,
    budget_microusd: int = 200_000,
    max_sections: int = 3,
    job_id: str | None = None,
    workspace: str | Path | None = None,
    concurrent_admissions: int = 2,
    lineage_id: str | None = None,
    version_id: str | None = None,
    artifact_id: str | None = None,
    branch_id: str | None = None,
) -> dict[str, Any]:
    """Phase 2 of unified-evidence/v1: targeted search & admission of 1-2 nearest competitors."""
    if max_papers < 1:
        raise FrameworkError("unified_evidence_bounds_invalid", "max_papers must be >= 1.")

    sql_conn = _unwrap_conn(conn)
    idea_id, idea_query, idea_queries = _extract_idea_info(candidate_idea)
    idea_map = candidate_idea if isinstance(candidate_idea, Mapping) else {}
    concise_seed = (
        str(idea_map.get("search_query") or idea_map.get("title") or "").strip()
        if isinstance(idea_map, Mapping)
        else ""
    )
    query_seed = concise_seed or idea_query
    effective_version_id = version_id or (str(idea_map.get("version_id") or "") or None)
    effective_artifact_id = artifact_id or (str(idea_map.get("artifact_id") or "") or None)
    effective_branch_id = branch_id or (str(idea_map.get("branch_id") or "") or None)
    effective_lineage_id = (
        lineage_id
        or (str(idea_map.get("lineage_id") or "") or None)
        or effective_artifact_id
        or effective_version_id
        or (idea_id if idea_id and idea_id != "candidate-idea" else None)
    )
    query_list = list(dict.fromkeys(queries or idea_queries or plan_queries(query_seed, max_queries=2)))
    client = search_client or build_default_multi_search_client()

    raw_works, search_errors = await _run_queries_async(
        client,
        query_list,
        max_results_per_query=max_results_per_query,
    )
    deduped = _dedupe_works(raw_works)

    ws = workspace or getattr(admission_runner, "workspace", None)
    active_boundary = boundary if boundary is not None else (for_workspace(ws, sql_conn) if ws else None)
    if active_boundary is not None:
        kept, boundary_exclusions = filter_sources(deduped, active_boundary)
    else:
        kept, boundary_exclusions = deduped, []

    # Prioritize boundary-compliant papers not already admitted in Stage 2 so targeted
    # novelty search seeks genuinely new competitors (especially when max_papers=1).
    if sql_conn is not None and kept and _has_table(sql_conn, "papers"):
        existing_titles = {
            re.sub(r"[^a-z0-9]+", " ", str(row[0] or "").lower()).strip()
            for row in sql_conn.execute("SELECT title FROM papers").fetchall()
            if row and row[0]
        }
        if existing_titles:
            unseen = [
                w for w in kept
                if re.sub(r"[^a-z0-9]+", " ", str(w.get("title") or "").lower()).strip() not in existing_titles
            ]
            if unseen:
                kept = unseen

    ranked = hybrid_rerank(query_seed, kept, embed_fn=embed_fn)
    relevance_exclusions: list[dict[str, Any]] = []
    relevance_calls = 0
    screened_ranked = ranked
    if ranked:
        lex_kept, lex_excluded = filter_by_lexical_floor(ranked, query_seed, min_overlap=1, min_keep=max_papers)
        if lex_kept:
            screened_ranked = lex_kept
            relevance_exclusions.extend(lex_excluded)

    use_llm_screen = relevance_client is not None and (
        relevance_screen is True or (relevance_screen is None and mode == "live")
    )
    if use_llm_screen and screened_ranked:
        try:
            mech = str(idea_map.get("mechanism") or "").strip() if isinstance(idea_map, Mapping) else ""
            screen_questions = [mech[:300]] if mech else []
            llm_kept, llm_excluded, relevance_calls = await arun_batch_abstract_relevance_screen(
                query_seed,
                screen_questions,
                screened_ranked,
                relevance_client=relevance_client,
                job_id=relevance_job_id or f"job-novelty-rel-{idea_id}",
                min_score=min_relevance_score,
                min_keep=1,
                max_screen=max(8, max_papers * 4),
            )
            if llm_kept:
                screened_ranked = llm_kept
                relevance_exclusions.extend(llm_excluded)
        except Exception as err:
            search_errors.append({
                "source": "relevance_screen",
                "error": str(err),
                "code": getattr(err, "code", "relevance_screen_failed"),
            })

    triage_before = int(getattr(admission_runner, "triage_calls", 0)) if isinstance(getattr(admission_runner, "triage_calls", None), int) else 0
    extractor_before = int(getattr(admission_runner, "extractor_calls", 0)) if isinstance(getattr(admission_runner, "extractor_calls", None), int) else 0
    calls_before_admit = _count_calls_table(sql_conn)

    selected, admitted_papers, admission_errors, query_id = await _admit_with_backfill(
        sql_conn,
        screened_ranked,
        topic_label=idea_query,
        query_list=query_list,
        initial_limit=max_papers,
        target_min=1,
        admission_runner=admission_runner,
        workspace=ws,
        mode=mode,
        model_config=model_config,
        parser_config=parser_config,
        budget_microusd=budget_microusd,
        max_sections=max_sections,
        triage_query=idea_query,
        concurrent_admissions=concurrent_admissions,
    )

    calls_after_admit = _count_calls_table(sql_conn)
    if admission_runner is not None and (
        isinstance(getattr(admission_runner, "triage_calls", None), int)
        or isinstance(getattr(admission_runner, "extractor_calls", None), int)
    ):
        triage_calls = max(0, int(getattr(admission_runner, "triage_calls", 0)) - triage_before)
        extractor_calls = max(0, int(getattr(admission_runner, "extractor_calls", 0)) - extractor_before)
    else:
        admit_db_delta = max(0, calls_after_admit - calls_before_admit)
        triage_calls = sum(int(p.get("triage_calls", 0) or 0) for p in admitted_papers)
        extractor_calls = sum(int(p.get("extractor_calls", 0) or 0) for p in admitted_papers)
        if triage_calls + extractor_calls == 0 and admit_db_delta > 0:
            extractor_calls = admit_db_delta

    evidence_items = _collect_evidence_items(sql_conn, admitted_papers)
    entailment_result = None
    verifier_calls = 0
    if verifier_client is not None and evidence_items:
        ver_before = int(getattr(verifier_client, "calls", 0)) if isinstance(getattr(verifier_client, "calls", None), int) else 0
        calls_before_verify = _count_calls_table(sql_conn)
        verifier = entailment_verifier or EntailmentVerifier()
        entailment_result = await verifier.averify_batch(
            sql_conn,
            evidence_items,
            verifier_client=verifier_client,
            extractor_family=extractor_family,
            job_id=job_id,
        )
        if isinstance(getattr(verifier_client, "calls", None), int):
            verifier_calls = max(0, int(verifier_client.calls) - ver_before)
        else:
            ver_db_delta = max(0, _count_calls_table(sql_conn) - calls_before_verify)
            verifier_calls = ver_db_delta if ver_db_delta > 0 else 1
        rejected_ids = {
            c["evidence_id"]
            for c in entailment_result.get("checks", [])
            if c.get("review_status") == "rejected"
        }
        if rejected_ids:
            evidence_items = [item for item in evidence_items if item.get("evidence_id") not in rejected_ids]

    admitted_paper_ids = [
        str(p.get("paper_id") or p.get("hit_id") or p.get("external_id") or "")
        for p in admitted_papers
    ]
    admitted_evidence_ids = [str(e.get("evidence_id") or "") for e in evidence_items if e.get("evidence_id")]

    if sql_conn is not None and _has_table(sql_conn, "papers") and _has_table(sql_conn, "evidence"):
        from ..research.design_oversight import supplementary_admitted_paper_ids as _db_supplementary_paper_ids
        db_supp = _db_supplementary_paper_ids(sql_conn)
        non_empty_pids = [pid for pid in admitted_paper_ids if pid]
        in_db_pids: set[str] = set()
        if non_empty_pids:
            marks = ",".join("?" for _ in non_empty_pids)
            in_db_pids = {
                str(r[0])
                for r in sql_conn.execute(f"SELECT paper_id FROM papers WHERE paper_id IN ({marks})", tuple(non_empty_pids))
            }
        db_matched = {pid for pid in non_empty_pids if pid in in_db_pids and pid in db_supp}
        mock_pids = [pid for pid in non_empty_pids if pid not in in_db_pids]
        mock_matched: set[str] = set()
        if mock_pids:
            if entailment_result is not None:
                accepted_ev_ids = {
                    c["evidence_id"]
                    for c in entailment_result.get("checks", [])
                    if c.get("review_status") in {"accepted", "accepted_with_limits"}
                }
                for paper in admitted_papers:
                    pid = str(paper.get("paper_id") or paper.get("hit_id") or paper.get("external_id") or "")
                    if pid not in mock_pids:
                        continue
                    p_ev_ids = set(paper.get("evidence_ids") or ()) | {
                        str(ev.get("evidence_id") or "")
                        for ev in (paper.get("evidence_items") or ())
                        if isinstance(ev, Mapping)
                    }
                    if p_ev_ids & accepted_ev_ids:
                        mock_matched.add(pid)
            else:
                mock_matched.update(mock_pids)
        supp_paper_ids = sorted(db_matched | mock_matched)
    elif entailment_result is not None:
        accepted_ev_ids = {
            c["evidence_id"]
            for c in entailment_result.get("checks", [])
            if c.get("review_status") in {"accepted", "accepted_with_limits"}
        }
        ev_paper_ids = {
            str(e.get("paper_id") or "")
            for e in evidence_items
            if e.get("evidence_id") in accepted_ev_ids and e.get("paper_id")
        }
        if not ev_paper_ids and accepted_ev_ids:
            for paper in admitted_papers:
                pid = str(paper.get("paper_id") or paper.get("hit_id") or paper.get("external_id") or "")
                p_ev_ids = set(paper.get("evidence_ids") or ()) | {
                    str(ev.get("evidence_id") or "")
                    for ev in (paper.get("evidence_items") or ())
                    if isinstance(ev, Mapping)
                }
                if pid and (p_ev_ids & accepted_ev_ids):
                    ev_paper_ids.add(pid)
        supp_paper_ids = sorted(pid for pid in admitted_paper_ids if pid and pid in ev_paper_ids)
    else:
        supp_paper_ids = sorted(pid for pid in admitted_paper_ids if pid)

    if sql_conn is not None and effective_lineage_id:
        from ..research import design_oversight
        design_oversight.record_novelty_search(
            sql_conn,
            lineage_id=effective_lineage_id,
            job_id=job_id,
            branch_id=effective_branch_id,
            artifact_id=effective_artifact_id,
            version_id=effective_version_id,
            candidate_idea_id=idea_id,
            query_id=query_id,
            queries=query_list,
            admitted_paper_ids=admitted_paper_ids,
            supplementary_admitted_paper_ids=supp_paper_ids,
        )

    return {
        "protocol": PROTOCOL,
        "phase": "targeted_novelty",
        "candidate_idea_id": idea_id,
        "lineage_id": effective_lineage_id,
        "query": idea_query,
        "queries": query_list,
        "max_papers": max_papers,
        "selected_papers": selected,
        "admitted_papers": admitted_papers,
        "admitted_paper_ids": admitted_paper_ids,
        "supplementary_admitted_paper_ids": supp_paper_ids,
        "admitted_evidence_ids": admitted_evidence_ids,
        "evidence_items": evidence_items,
        "boundary_exclusions": boundary_exclusions,
        "relevance_exclusions": relevance_exclusions,
        "search_errors": search_errors,
        "admission_errors": admission_errors,
        "entailment": entailment_result,
        "llm_calls": triage_calls + extractor_calls + verifier_calls + relevance_calls,
        "llm_calls_breakdown": {
            "triage": triage_calls + relevance_calls,
            "extractor": extractor_calls,
            "verifier": verifier_calls,
            **({"relevance_screen": relevance_calls} if relevance_calls > 0 else {}),
        },
        "audit_loops": 0,
    }


def run_targeted_novelty_search(
    conn: Any,
    candidate_idea: Mapping[str, Any] | str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Synchronous entrypoint for unified-evidence/v1 targeted novelty search."""
    return _run_sync(arun_targeted_novelty_search(conn, candidate_idea, **kwargs))
