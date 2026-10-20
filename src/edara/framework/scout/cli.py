"""CLI for Scout v1 reference discovery."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..scout.db import ensure_schema
from ..scout.fake import heuristic_search
from ..scout.runner import ScoutRunner, plan_queries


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
    for name in ("status", "references"):
        c.add_parser(name).add_argument("--workspace", type=Path, required=True)
    return p


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            client = FakeSearchClient(heuristic_search) if args.mode == "fake" else ArxivSearchClient()
            runner = ScoutRunner(args.workspace, client, mode=args.mode,
                                 max_results=args.max_results, max_queries=args.max_queries)
            try:
                result = runner.run(args.topic, args.query)
            finally:
                runner.close()
            _print(result)
            return 0 if result["status"] in {"done", "partial"} else 1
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
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "execution_error", "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
