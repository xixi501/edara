"""Full raw-row flow: P2/P3 -> optional bounded auto-supplement -> P3/P4b."""
from __future__ import annotations

import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..p1b.fake import FixtureJsonClient
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..p2.db import ensure_schema
from ..p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic, heuristic_p2_gaps,
                       heuristic_p2_ideas, heuristic_p2_method, heuristic_p2_method_critic)
from ..p2.runner import P2Runner, PaperSpec
from ..p2.supplement import create_request, detect, run_request
from ..scout.fake import heuristic_search
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient, SemanticScholarClient
from .runner import run_existing
from ..bench.pipeline import run_row


def _profile(path: str | Path) -> ModelProfile:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _corpus_papers(db: Database) -> list[PaperSpec]:
    return [PaperSpec(reference_id=row["reference_id"], title=row["title"], path=Path(row["source_path"]))
            for row in db.fetchall("SELECT reference_id,title,source_path FROM p2_corpus ORDER BY rowid")]


def _auto_clients(workspace: Path, mode: str, critic_config, method_config):
    db = Database(workspace / "research.db")
    ensure_schema(db)
    if mode == "fake":
        fixture = FixtureJsonClient(p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                    p2_method_critic=heuristic_p2_method_critic)
        return db, fixture, fixture
    if critic_config is None or method_config is None:
        db.close()
        raise FrameworkError("model_config_required", "live auto-supplement needs critic/method configs")
    critic = LiveModelClient(db, _profile(critic_config), budget_microusd=1_000_000, phase="p2")
    method = LiveModelClient(db, _profile(method_config), budget_microusd=1_000_000, phase="p2")
    return db, critic, method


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
             p4b_budget_microusd: int = 1_000_000, repeats: int = 3) -> dict:
    out = Path(workspace)
    if not auto_supplement:
        return run_row(row_path, out, mode=mode, parser_config=parser_config,
                       parser_workspace=parser_workspace, model_config=model_config,
                       critic_config=critic_config, p2_budget_microusd=p2_budget_microusd,
                       p3_budget_microusd=p3_budget_microusd, p4b_budget_microusd=p4b_budget_microusd)
    base = run_row(row_path, out, mode=mode, parser_config=parser_config,
                   parser_workspace=parser_workspace, model_config=model_config,
                   critic_config=critic_config, p2_budget_microusd=p2_budget_microusd,
                   p3_budget_microusd=p3_budget_microusd, p4b_budget_microusd=p4b_budget_microusd,
                   include_p4b=False)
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
    db, critic, method = _auto_clients(out, mode, critic_config, model_config)
    try:
        auto = run_request(out, request["request_id"], search_client=_search_client(mode, sources),
                           admission_mode=mode, document=document,
                           admission_model_config=admission_model_config,
                           parser_config=(json.loads(Path(parser_config).read_text(encoding="utf-8"))
                                          if parser_config else None),
                           critic_client=critic, method_client=method, threshold=0.01,
                           min_relevance=min_relevance)
    finally:
        db.close()
    if auto["status"] != "done":
        return {"status": "auto_" + auto["status"], "base": base, "request": request, "auto": auto}
    final = run_existing(out, mode=mode, model_config=model_config, critic_config=critic_config,
                         p3_budget_microusd=p3_budget_microusd,
                         p4b_budget_microusd=p4b_budget_microusd,
                         new_p3=True, repeats=repeats)
    return {"status": final["status"], "base": base, "request": request, "auto": auto, "final": final}
