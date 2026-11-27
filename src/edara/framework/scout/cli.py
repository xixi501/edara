"""CLI for Scout v1 reference discovery."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..p1a.db import Database
from ..scout.admission import AdmissionRunner
from ..scout.db import ensure_schema
from ..scout.fake import heuristic_search
from ..scout.query import plan_queries
from ..scout.runner import ScoutRunner
from ..scout.sources import DEFAULT_SEARCH_SOURCES, FakeSearchClient, build_default_multi_search_client


def _parser():
    p = argparse.ArgumentParser(description="E-DARA Scout v1 reference discovery")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--topic", required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--max-results", type=int, default=4)
    run.add_argument("--max-queries", type=int, default=4)
    run.add_argument("--query", action="append")
    run.add_argument("--sources", default=",".join(DEFAULT_SEARCH_SOURCES))
    admit = c.add_parser("admit")
    admit.add_argument("--workspace", type=Path, required=True)
    admit.add_argument("--hit-id", required=True)
    admit.add_argument("--document", type=Path)
    admit.add_argument("--mode", choices=("fake", "live"), default="fake")
    admit.add_argument("--model-config", type=Path)
    admit.add_argument("--parser-config", type=Path)
    admit.add_argument("--parser-workspace", type=Path)
    admit.add_argument("--budget-microusd", type=int, default=400_000)
    admit.add_argument("--max-sections", type=int, default=3)
    for name in ("status", "references"):
        c.add_parser(name).add_argument("--workspace", type=Path, required=True)
    return execution_cli(p, ("run", "admit"))


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "run":
            if args.mode == "fake":
                client = FakeSearchClient(heuristic_search)
            else:
                sources = [item.strip() for item in args.sources.split(",") if item.strip()]
                client = build_default_multi_search_client(sources=sources)
            runner = ScoutRunner(args.workspace, client, mode=args.mode,
                                 max_results=args.max_results, max_queries=args.max_queries)
            runner.db.research_execution_context = cli_origin(args, "edara-scout")
            runner.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                result = runner.run(args.topic, args.query)
            finally:
                runner.close()
            _print(result)
            return 0 if result["status"] in {"done", "partial"} else 1
        if args.command == "admit":
            parser_config = (args.parser_config if isinstance(args.parser_config, dict) else json.loads(args.parser_config.read_text(encoding="utf-8"))) if args.parser_config else None
            runner = AdmissionRunner(args.workspace)
            runner.db.research_execution_context = cli_origin(args, "edara-scout")
            runner.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                result = runner.run(args.hit_id, document=args.document, mode=args.mode,
                                    model_config=args.model_config, parser_config=parser_config,
                                    parser_workspace=args.parser_workspace,
                                    budget_microusd=args.budget_microusd, max_sections=args.max_sections)
            finally:
                runner.close()
            _print(result)
            return 0 if result["status"] == "admitted" else 1
        db = Database(args.workspace / "research.db")
        ensure_schema(db)
        if args.command == "status":
            _print({"queries": db.fetchone("SELECT COUNT(*) n FROM scout_queries")["n"],
                    "hits": db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"],
                    "evidence": 0, "reference_only": True})
        elif args.command == "references":
            hits = [dict(row) for row in db.fetchall("SELECT * FROM scout_hits ORDER BY rowid")]
            _print({"reference_only": True, "hits": hits})
        db.close()
        return 0
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "execution_error", "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
