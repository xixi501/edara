"""Explicit row batch; optional evidence acquisition returns control to Policy."""
from __future__ import annotations

import json
from pathlib import Path

from ..policy.entrypoints import execute_function

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..p2.db import ensure_schema
from ..p2.supplement import create_request, detect, run_request
from ..scout.fake import heuristic_search
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient, SemanticScholarClient
from ..bench.pipeline import run_row


def _search_client(mode: str, sources: str):
    if mode == "fake":
        return FakeSearchClient(heuristic_search)
    factories = {"arxiv": ArxivSearchClient, "semantic_scholar": SemanticScholarClient,
                 "openalex": OpenAlexClient, "crossref": CrossrefClient}
    names = [name.strip() for name in sources.split(",") if name.strip()]
    unknown = [name for name in names if name not in factories]
    if unknown:
        raise FrameworkError("unknown_source", "Unknown search source: " + ", ".join(unknown))
    clients = [factories[name]() for name in names]
    return clients[0] if len(clients) == 1 else MultiSearchClient(clients)


def run_full(row_path: str | Path, workspace: str | Path, *, mode: str = "fake",
             parser_config: str | Path | None = None, parser_workspace: str | Path | None = None,
             model_config: str | Path | None = None, critic_config: str | Path | None = None,
             admission_model_config: str | Path | None = None,
             auto_supplement: bool = False, sources: str = "openalex", document: str | Path | None = None,
             auto_query: str | None = None, min_relevance: int = 3, max_results: int = 2,
             p2_budget_microusd: int = 5_000_000, p3_budget_microusd: int = 1_000_000,
             p4b_budget_microusd: int = 1_000_000, repeats: int = 3,
             review_model_configs=(), review_arbiter_model_config=None, topic_contract=None,
             execution_context=None) -> dict:
    arguments = dict(locals())
    return execute_function(workspace, kind="flow_full", budget_microusd=p2_budget_microusd + p3_budget_microusd + (400_000 if auto_supplement else p4b_budget_microusd),
                            arguments=arguments, run=lambda values: _run_full(**values))


def _run_full(row_path: str | Path, workspace: str | Path, *, mode: str = "fake",
             parser_config: str | Path | None = None, parser_workspace: str | Path | None = None,
             model_config: str | Path | None = None, critic_config: str | Path | None = None,
             admission_model_config: str | Path | None = None,
             auto_supplement: bool = False, sources: str = "openalex", document: str | Path | None = None,
             auto_query: str | None = None, min_relevance: int = 3, max_results: int = 2,
             p2_budget_microusd: int = 5_000_000, p3_budget_microusd: int = 1_000_000,
             p4b_budget_microusd: int = 1_000_000, repeats: int = 3,
             review_model_configs=(), review_arbiter_model_config=None, topic_contract=None,
             execution_context=None) -> dict:
    out = Path(workspace)
    if not auto_supplement:
        return run_row(row_path, out, mode=mode, parser_config=parser_config,
                       parser_workspace=parser_workspace, model_config=model_config,
                       critic_config=critic_config, p2_budget_microusd=p2_budget_microusd,
                       p3_budget_microusd=p3_budget_microusd, p4b_budget_microusd=p4b_budget_microusd,
                       review_model_configs=review_model_configs, review_arbiter_model_config=review_arbiter_model_config,
                       topic_contract=topic_contract, execution_context=execution_context)
    base = run_row(row_path, out, mode=mode, parser_config=parser_config,
                   parser_workspace=parser_workspace, model_config=model_config,
                   critic_config=critic_config, p2_budget_microusd=p2_budget_microusd,
                   p3_budget_microusd=p3_budget_microusd, p4b_budget_microusd=p4b_budget_microusd,
                   include_p4b=False, review_model_configs=review_model_configs,
                   review_arbiter_model_config=review_arbiter_model_config,
                   topic_contract=topic_contract, execution_context=execution_context)
    if base["status"] != "p3_done":
        return base
    db = Database(out / "research.db")
    ensure_schema(db)
    trigger = detect(db)
    if trigger is None:
        db.close()
        return {"status": "no_trigger", "base": base}
    request = create_request(db, trigger, max_results=max_results, budget_microusd=400_000, query=auto_query)
    db.close()
    auto = run_request(out, request["request_id"], search_client=_search_client(mode, sources),
                       admission_mode=mode, document=document,
                       admission_model_config=admission_model_config,
                       parser_config=((dict(parser_config) if isinstance(parser_config, dict) else json.loads(Path(parser_config).read_text(encoding="utf-8")))
                                      if parser_config else None),
                       critic_client=None, method_client=None, min_relevance=min_relevance,
                       review_mode=mode, execution_context=execution_context)
    if auto["status"] != "done":
        return {"status": "auto_" + auto["status"], "base": base, "request": request, "auto": auto}
    return {"status": "awaiting_policy", "base": base, "request": request, "auto": auto,
            "scientific_follow_up": "policy_decision_required",
            "reason": "Evidence was admitted; any revision, review, selection or comparison requires an explicit Policy decision."}
