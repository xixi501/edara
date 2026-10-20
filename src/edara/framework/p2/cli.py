"""CLI for the local five-paper P2 slice."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..p2.agents import mark_stale, rollback, write_decision_brief
from ..p2.db import ensure_schema
from ..p2.incremental import run_with_runner
from ..p2.targeted import retarget
from ..p2.impact import apply as apply_impact, detect as detect_impact
from ..p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic, heuristic_p2_gaps,
                       heuristic_p2_ideas, heuristic_p2_method, heuristic_p2_method_critic)
from ..p2.runner import P2Runner, PaperSpec
from ..p1b.fake import FixtureJsonClient
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..scout.fake import heuristic_search
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient, SemanticScholarClient
from ..p2.supplement import create_request, detect, run_request
from ..p2.quarantine import quarantine


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="P2 local multi-paper evidence and method slice")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run", help="Run the five-paper P2 slice")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--budget-microusd", type=int, default=5_000_000)
    run.add_argument("--parser-config", type=Path)
    run.add_argument("--parser-workspace", type=Path)
    run.add_argument("--max-sections", type=int, default=3)
    run.add_argument("--max-steps", type=int, default=120)
    run.add_argument("--atomize-model-config", type=Path)
    run.add_argument("--canonical-model-config", type=Path)
    run.add_argument("--cross-model-config", type=Path)
    run.add_argument("--gap-model-config", type=Path)
    run.add_argument("--idea-model-config", type=Path)
    run.add_argument("--critic-model-config", type=Path)
    run.add_argument("--method-model-config", type=Path)
    add = c.add_parser("supplement", help="Add papers and rebuild derived P2 artifacts")
    add.add_argument("--workspace", type=Path, required=True)
    add.add_argument("--manifest", type=Path, required=True)
    add.add_argument("--reason", required=True)
    add.add_argument("--mode", choices=("fake", "live"), default="fake")
    add.add_argument("--budget-microusd", type=int, default=5_000_000)
    add.add_argument("--parser-config", type=Path)
    add.add_argument("--parser-workspace", type=Path)
    add.add_argument("--max-sections", type=int, default=3)
    add.add_argument("--max-steps", type=int, default=160)
    for name in ("atomize", "canonical", "cross", "gap", "idea", "critic", "method"):
        add.add_argument(f"--{name}-model-config", type=Path)
    status = c.add_parser("status", help="Read P2 state")
    status.add_argument("--workspace", type=Path, required=True)
    export = c.add_parser("export", help="Rewrite p2_decision_brief.md")
    export.add_argument("--workspace", type=Path, required=True)
    roll = c.add_parser("rollback", help="Roll branch statuses back to a statepoint")
    roll.add_argument("--workspace", type=Path, required=True)
    roll.add_argument("--statepoint", required=True)
    stale = c.add_parser("stale", help="Mark a branch stale and create a pre-stale statepoint")
    stale.add_argument("--workspace", type=Path, required=True)
    stale.add_argument("--branch", required=True)
    stale.add_argument("--reason", default="manual stale drill")
    retarget = c.add_parser("retarget", help="Re-review affected ideas, re-decide, rebuild method/brief")
    retarget.add_argument("--workspace", type=Path, required=True)
    retarget.add_argument("--paper-id", required=True)
    retarget.add_argument("--threshold", type=float, default=0.01)
    retarget.add_argument("--mode", choices=("fake", "live"), default="fake")
    retarget.add_argument("--budget-microusd", type=int, default=5_000_000)
    retarget.add_argument("--parser-config", type=Path)
    retarget.add_argument("--parser-workspace", type=Path)
    retarget.add_argument("--max-sections", type=int, default=3)
    retarget.add_argument("--max-steps", type=int, default=160)
    for name in ("atomize", "canonical", "cross", "gap", "idea", "critic", "method"):
        retarget.add_argument(f"--{name}-model-config", type=Path)
    auto = c.add_parser("auto-supplement", help="Policy trigger -> one reference -> admission -> targeted retarget")
    auto.add_argument("--workspace", type=Path, required=True)
    auto.add_argument("--search-mode", choices=("fake", "live"), default="fake")
    auto.add_argument("--admission-mode", choices=("fake", "live"), default="fake")
    auto.add_argument("--document", type=Path)
    auto.add_argument("--admission-model-config", type=Path)
    auto.add_argument("--parser-config", type=Path)
    auto.add_argument("--critic-model-config", type=Path)
    auto.add_argument("--method-model-config", type=Path)
    auto.add_argument("--threshold", type=float, default=0.01)
    auto.add_argument("--max-results", type=int, default=2)
    auto.add_argument("--min-relevance", type=int, default=3)
    auto.add_argument("--sources", default="arxiv", help="arxiv,semantic_scholar,openalex,crossref")
    auto.add_argument("--query", help="optional explicit search query override")
    auto.add_argument("--budget-microusd", type=int, default=400_000)
    quarantine_parser = c.add_parser("quarantine", help="Mark an admitted paper out of scope (audit only)")
    quarantine_parser.add_argument("--workspace", type=Path, required=True)
    quarantine_parser.add_argument("--paper-id", required=True)
    quarantine_parser.add_argument("--reason", required=True)
    impact = c.add_parser("impact", help="Detect or mark artifacts affected by a new paper")
    impact.add_argument("--workspace", type=Path, required=True)
    impact.add_argument("--paper-id", required=True)
    impact.add_argument("--threshold", type=float, default=0.05)
    impact.add_argument("--apply", action="store_true")
    for name, text in (("papers", "List corpus papers"), ("graph", "Show canonical graph counts"),
                       ("gaps", "List P2 gaps"), ("ideas", "List P2 ideas"),
                       ("methods", "List P2 methods")):
        command = c.add_parser(name, help=text)
        command.add_argument("--workspace", type=Path, required=True)
    return p


def _print(value: dict, *, error: bool = False):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2), file=sys.stderr if error else sys.stdout)


def _load_profile(path: Path) -> ModelProfile:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _papers(path: Path) -> list[PaperSpec]:
    value = json.loads(path.read_text(encoding="utf-8"))
    docs = value.get("documents") if isinstance(value, dict) else value
    if not isinstance(docs, list) or not docs:
        raise FrameworkError("invalid_manifest", "Manifest requires a nonempty documents list")
    result = []
    for index, item in enumerate(docs, 1):
        if not isinstance(item, dict) or not item.get("path"):
            raise FrameworkError("invalid_manifest", "Each document needs a path")
        result.append(PaperSpec(reference_id=str(item.get("reference_id") or f"paper-{index}"),
                                title=str(item.get("title") or f"Paper {index}"),
                                path=Path(item["path"])))
    return result


def _live_clients(runner: P2Runner, args):
    names = ("atomize", "canonical", "cross", "gap", "idea", "critic", "method")
    paths = {name: getattr(args, f"{name}_model_config") for name in names}
    if any(path is None for path in paths.values()):
        raise FrameworkError("model_config_required", "live mode requires all seven model configs")
    return tuple(LiveModelClient(runner.db, _load_profile(paths[name]),
                                 budget_microusd=runner.budget_microusd, phase="p2") for name in names)


def _corpus_papers(workspace: Path) -> list[PaperSpec]:
    db = Database(workspace / "research.db")
    ensure_schema(db)
    rows = db.fetchall("SELECT reference_id,title,source_path FROM p2_corpus ORDER BY rowid")
    db.close()
    return [PaperSpec(reference_id=row["reference_id"], title=row["title"], path=Path(row["source_path"]))
            for row in rows]


def _configure(runner: P2Runner, args):
    if args.mode == "fake":
        runner.atomize_client = FakeModelClient(runner.db, atomizer=heuristic_fake_atomizer,
                                                linker=heuristic_fake_linker)
        fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                    p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                    p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                    p2_method_critic=heuristic_p2_method_critic)
        runner.canonical_client = fixture
        runner.cross_client = fixture
        runner.gap_client = fixture
        runner.idea_client = fixture
        runner.critic_client = fixture
        runner.method_client = fixture
    else:
        (runner.atomize_client, runner.canonical_client, runner.cross_client, runner.gap_client,
         runner.idea_client, runner.critic_client, runner.method_client) = _live_clients(runner, args)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
            parser_config = json.loads(args.parser_config.read_text(encoding="utf-8")) if args.parser_config else None
            runner = P2Runner(args.workspace, _papers(args.manifest), mode=args.mode,
                              budget_microusd=args.budget_microusd, parser_config=parser_config,
                              parser_workspace=args.parser_workspace, max_sections=args.max_sections,
                              max_steps=args.max_steps)
            try:
                if args.mode == "fake":
                    runner.atomize_client = FakeModelClient(runner.db, atomizer=heuristic_fake_atomizer,
                                                            linker=heuristic_fake_linker)
                    fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                                p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                                p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                                p2_method_critic=heuristic_p2_method_critic)
                    runner.canonical_client = fixture
                    runner.cross_client = fixture
                    runner.gap_client = fixture
                    runner.idea_client = fixture
                    runner.critic_client = fixture
                    runner.method_client = fixture
                else:
                    (runner.atomize_client, runner.canonical_client, runner.cross_client, runner.gap_client,
                     runner.idea_client, runner.critic_client, runner.method_client) = _live_clients(runner, args)
                result = runner.run()
            finally:
                runner.close()
            _print(result, error=result["status"] not in {"done"})
            return 0 if result["status"] == "done" else 1
        if args.command == "supplement":
            parser_config = json.loads(args.parser_config.read_text(encoding="utf-8")) if args.parser_config else None
            existing = _corpus_papers(args.workspace)
            known = {spec.reference_id for spec in existing}
            additions = [spec for spec in _papers(args.manifest) if spec.reference_id not in known]
            if not additions:
                raise FrameworkError("incremental_no_new_paper", "Manifest contains no new reference_id")
            runner = P2Runner(args.workspace, existing + additions, mode=args.mode,
                              budget_microusd=args.budget_microusd, parser_config=parser_config,
                              parser_workspace=args.parser_workspace, max_sections=args.max_sections,
                              max_steps=args.max_steps)
            try:
                _configure(runner, args)
                result = run_with_runner(runner, [spec.reference_id for spec in additions], args.reason)
            finally:
                runner.close()
            _print(result, error=result["status"] not in {"done"})
            return 0 if result["status"] == "done" else 1
        if args.command == "status":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            paper = db.fetchone("SELECT paper_id FROM p2_corpus ORDER BY rowid LIMIT 1")
            counts = {table: db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"]
                      for table in ("p2_corpus", "p2_mechanisms", "p2_conditions", "p2_cross_edges",
                                    "p2_gaps", "p2_ideas", "p2_branches", "p2_methods", "p2_briefs")}
            _print({"status": "ok" if paper else "empty", "counts": counts,
                    "brief": str(args.workspace / "p2_decision_brief.md") if (args.workspace / "p2_decision_brief.md").exists() else None})
            db.close()
            return 0
        if args.command == "export":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            papers = [row["paper_id"] for row in db.fetchall("SELECT paper_id FROM p2_corpus ORDER BY rowid")]
            if not papers:
                raise FrameworkError("p2_empty", "No P2 papers")
            result = write_decision_brief(db, args.workspace, papers)
            db.close()
            _print(result)
            return 0
        if args.command == "rollback":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            result = rollback(db, args.statepoint)
            db.close()
            _print(result)
            return 0
        if args.command == "stale":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            result = mark_stale(db, args.branch, args.reason)
            db.close()
            _print(result)
            return 0
        if args.command == "auto-supplement":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            trigger = detect(db)
            if trigger is None:
                db.close()
                _print({"status": "no_trigger"})
                return 0
            request = create_request(db, trigger, max_results=args.max_results,
                                     budget_microusd=args.budget_microusd, query=args.query)
            db.close()
            if args.search_mode == "fake":
                search_client = FakeSearchClient(heuristic_search)
            else:
                factories = {"arxiv": ArxivSearchClient, "semantic_scholar": SemanticScholarClient,
                             "openalex": OpenAlexClient, "crossref": CrossrefClient}
                names = [name.strip() for name in args.sources.split(",") if name.strip()]
                unknown = [name for name in names if name not in factories]
                if unknown:
                    raise FrameworkError("unknown_source", "Unknown search source: " + ", ".join(unknown))
                clients = [factories[name]() for name in names]
                search_client = clients[0] if len(clients) == 1 else MultiSearchClient(clients)
            if args.critic_model_config is None or args.method_model_config is None:
                if args.admission_mode == "live" or args.search_mode == "live":
                    raise FrameworkError("model_config_required", "live auto-supplement needs critic/method configs")
                memory = Database(args.workspace / "research.db")
                fixture = FixtureJsonClient(p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                            p2_method_critic=heuristic_p2_method_critic)
                critic_client = method_client = fixture
            else:
                memory = Database(args.workspace / "research.db")
                critic_client = LiveModelClient(memory, _load_profile(args.critic_model_config),
                                                budget_microusd=args.budget_microusd, phase="p2")
                method_client = LiveModelClient(memory, _load_profile(args.method_model_config),
                                                budget_microusd=args.budget_microusd, phase="p2")
            parser_config = json.loads(args.parser_config.read_text(encoding="utf-8")) if args.parser_config else None
            result = run_request(args.workspace, request["request_id"], search_client=search_client,
                                 admission_mode=args.admission_mode, document=args.document,
                                 admission_model_config=args.admission_model_config,
                                 parser_config=parser_config, critic_client=critic_client,
                                 method_client=method_client, threshold=args.threshold,
                                 min_relevance=args.min_relevance)
            memory.close()
            _print(result)
            return 0 if result["status"] in {"done", "no_affected_ideas"} else 1
        if args.command == "retarget":
            parser_config = json.loads(args.parser_config.read_text(encoding="utf-8")) if args.parser_config else None
            papers = _corpus_papers(args.workspace)
            runner = P2Runner(args.workspace, papers, mode=args.mode,
                              budget_microusd=args.budget_microusd, parser_config=parser_config,
                              parser_workspace=args.parser_workspace, max_sections=args.max_sections,
                              max_steps=args.max_steps)
            try:
                _configure(runner, args)
                result = retarget(args.workspace, args.paper_id, threshold=args.threshold,
                                  critic_client=runner.critic_client, method_client=runner.method_client)
            finally:
                runner.close()
            _print(result)
            return 0 if result["status"] in {"done", "no_affected_ideas"} else 1
        if args.command == "quarantine":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            result = quarantine(db, args.paper_id, args.reason)
            db.close()
            _print(result)
            return 0
        if args.command == "impact":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            result = (apply_impact(db, args.paper_id, args.threshold) if args.apply
                      else detect_impact(db, args.paper_id, args.threshold))
            db.close()
            _print(result)
            return 0
        if args.command in {"papers", "graph", "gaps", "ideas", "methods"}:
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            if args.command == "papers":
                rows = [dict(row) for row in db.fetchall("SELECT reference_id,title,paper_id,status FROM p2_corpus ORDER BY rowid")]
                result = {"papers": rows}
            elif args.command == "graph":
                result = {
                    "mechanisms": db.fetchone("SELECT COUNT(*) n FROM p2_mechanisms")["n"],
                    "conditions": db.fetchone("SELECT COUNT(*) n FROM p2_conditions")["n"],
                    "cross_edges": db.fetchone("SELECT COUNT(*) n FROM p2_cross_edges WHERE status='admitted'")["n"],
                }
            elif args.command == "gaps":
                result = {"gaps": [dict(row) for row in db.fetchall("SELECT gap_id,motif,claim,evidence_ids,status FROM p2_gaps ORDER BY rowid")]}
            elif args.command == "ideas":
                result = {"ideas": [dict(row) for row in db.fetchall(
                    "SELECT i.idea_id,i.title,i.operator,i.status,b.status branch_status,b.score FROM p2_ideas i "
                    "LEFT JOIN p2_branches b ON b.branch_id=i.branch_id ORDER BY i.rowid")]}
            else:
                result = {"methods": [dict(row) for row in db.fetchall(
                    "SELECT method_id,title,status,branch_id FROM p2_methods ORDER BY rowid")]}
            db.close()
            _print(result)
            return 0
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        _print({"error": {"code": error.code, "message": str(error)}}, error=True)
        return 2
    except Exception as error:
        _print({"error": {"code": "execution_error", "message": str(error)}}, error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
