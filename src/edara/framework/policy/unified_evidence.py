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
from ..scout.rerank import hybrid_rerank
from ..scout.sources import build_default_multi_search_client

PROTOCOL = "unified-evidence/v1"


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


def _dedupe_works(works: Sequence[Any]) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for raw in works:
        item = _work_to_dict(raw)
        key = _dedupe_key(item)
        if key not in by_key:
            item.setdefault("dedupe_key", key)
            item.setdefault("hit_id", "sh-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20])
            by_key[key] = item
            order.append(key)
        else:
            existing = by_key[key]
            for field in ("abstract", "authors", "year", "publication_date", "citation_count", "cited_by_count", "open_pdf_url", "pdf_url", "document"):
                if not existing.get(field) and item.get(field):
                    existing[field] = item[field]
            if not existing.get("is_open_pdf_candidate") and item.get("is_open_pdf_candidate"):
                existing["is_open_pdf_candidate"] = True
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
) -> None:
    if conn is None or not _has_table(conn, "scout_hits") or not _has_table(conn, "scout_queries"):
        return
    stamp = datetime.now(timezone.utc).isoformat()
    primary_query = queries[0] if queries else topic
    query_id = "sq-" + hashlib.sha256(f"{topic}:{primary_query}".encode("utf-8")).hexdigest()[:20]
    started_tx = not conn.in_transaction
    conn.execute(
        "INSERT OR IGNORE INTO scout_queries(query_id,topic,query,source,status,result_count,error,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (query_id, topic, primary_query, PROTOCOL, "done", len(works), None, stamp),
    )
    for work in works:
        conn.execute(
            "INSERT OR IGNORE INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,"
            "abstract,status,relevance,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                work["hit_id"],
                query_id,
                str(work.get("source") or "unified_evidence"),
                str(work.get("external_id") or work["hit_id"]),
                str(work.get("title") or ""),
                str(work.get("authors") or ""),
                str(work.get("year") or ""),
                str(work.get("url") or ""),
                str(work.get("abstract") or ""),
                "reference",
                int(round(float(work.get("_rerank_score", 0.0)) * 100)),
                str(work.get("dedupe_key") or work["hit_id"]),
                stamp,
            ),
        )
    if started_tx:
        conn.commit()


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
            if not isinstance(outcome, Exception):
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
    if not selected:
        return [], []
    own_runner = None
    runner = admission_runner
    if runner is None and workspace is not None:
        own_runner = AdmissionRunner(workspace)
        runner = own_runner

    if runner is None:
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

        # 2) Real AdmissionRunner with file-backed DB + active execution snapshot -> bounded thread workers
        if isinstance(runner, AdmissionRunner) and conn is not None and len(selected) > 1:
            from ..execution.context import database_path, execution_snapshot
            from ..execution.parallel import ParallelTask, run_bounded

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

                bundle = run_bounded(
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
                        outcomes.append(FrameworkError(entry.get("code", "admission_failed"), entry.get("error", "")))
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
            if not isinstance(outcome, Exception):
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
    if conn is None or not _has_table(conn, "calls"):
        return 0
    rec = conn.execute("SELECT COUNT(*) FROM calls").fetchone()
    return int(rec[0] or 0) if rec else 0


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
    """Phase 1 of unified-evidence/v1: multi-source breadth search, boundary filter, RCS rerank, Top 4-6 admission."""
    if min_papers < 1 or max_papers < min_papers:
        raise FrameworkError("unified_evidence_bounds_invalid", "Require 1 <= min_papers <= max_papers.")

    sql_conn = _unwrap_conn(conn)
    topic, contract_version, contract_queries = _extract_topic_info(topic_contract)
    query_list = list(dict.fromkeys(queries or contract_queries or plan_queries(topic, max_queries=3)))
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

    ranked = hybrid_rerank(topic, kept, embed_fn=embed_fn)
    selected = ranked[:max_papers]
    _register_scout_records(sql_conn, topic, query_list, selected)

    triage_before = int(getattr(admission_runner, "triage_calls", 0)) if isinstance(getattr(admission_runner, "triage_calls", None), int) else 0
    extractor_before = int(getattr(admission_runner, "extractor_calls", 0)) if isinstance(getattr(admission_runner, "extractor_calls", None), int) else 0
    calls_before_admit = _count_calls_table(sql_conn)

    admitted_papers, admission_errors = await _admit_papers_async(
        sql_conn,
        selected,
        admission_runner=admission_runner,
        workspace=ws,
        mode=mode,
        model_config=model_config,
        parser_config=parser_config,
        budget_microusd=budget_microusd,
        max_sections=max_sections,
        triage_query=topic,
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
        "search_errors": search_errors,
        "admission_errors": admission_errors,
        "entailment": entailment_result,
        "llm_calls": triage_calls + extractor_calls + verifier_calls,
        "llm_calls_breakdown": {
            "triage": triage_calls,
            "extractor": extractor_calls,
            "verifier": verifier_calls,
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
) -> dict[str, Any]:
    """Phase 2 of unified-evidence/v1: targeted search & admission of 1-2 nearest competitors."""
    if max_papers < 1:
        raise FrameworkError("unified_evidence_bounds_invalid", "max_papers must be >= 1.")

    sql_conn = _unwrap_conn(conn)
    idea_id, idea_query, idea_queries = _extract_idea_info(candidate_idea)
    query_list = list(dict.fromkeys(queries or idea_queries or plan_queries(idea_query, max_queries=2)))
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

    ranked = hybrid_rerank(idea_query, kept, embed_fn=embed_fn)
    selected = ranked[:max_papers]
    _register_scout_records(sql_conn, idea_query, query_list, selected)

    admitted_papers, admission_errors = await _admit_papers_async(
        sql_conn,
        selected,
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

    evidence_items = _collect_evidence_items(sql_conn, admitted_papers)
    entailment_result = None
    if verifier_client is not None and evidence_items:
        verifier = entailment_verifier or EntailmentVerifier()
        entailment_result = await verifier.averify_batch(
            sql_conn,
            evidence_items,
            verifier_client=verifier_client,
            extractor_family=extractor_family,
            job_id=job_id,
        )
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

    return {
        "protocol": PROTOCOL,
        "phase": "targeted_novelty",
        "candidate_idea_id": idea_id,
        "query": idea_query,
        "queries": query_list,
        "max_papers": max_papers,
        "selected_papers": selected,
        "admitted_papers": admitted_papers,
        "admitted_paper_ids": admitted_paper_ids,
        "admitted_evidence_ids": admitted_evidence_ids,
        "evidence_items": evidence_items,
        "boundary_exclusions": boundary_exclusions,
        "search_errors": search_errors,
        "admission_errors": admission_errors,
        "entailment": entailment_result,
        "audit_loops": 0,
    }


def run_targeted_novelty_search(
    conn: Any,
    candidate_idea: Mapping[str, Any] | str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Synchronous entrypoint for unified-evidence/v1 targeted novelty search."""
    return _run_sync(arun_targeted_novelty_search(conn, candidate_idea, **kwargs))
