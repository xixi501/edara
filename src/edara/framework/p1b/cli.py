"""CLI for the P1b Decision Brief slice."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..domain.live import ModelProfile
from ..p1a.client import LiveModelClient
from ..p1a.db import Database
from ..p1b.agents import rollback, write_decision_brief
from ..p1b.db import ensure_schema
from ..p1b.fake import (FixtureJsonClient, heuristic_critic, heuristic_edge_critic, heuristic_gap,
                        heuristic_ideas, heuristic_work)
from ..p1b.runner import P1bRunner
from ..p1b.search import ArxivSearchClient, FakeSearchClient


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="P1b Decision Brief and two idea branches")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run P1b on an existing P1a workspace")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--budget-microusd", type=int, default=600_000)
    run.add_argument("--search", choices=("fake", "arxiv"), default="fake")
    run.add_argument("--gap-model-config", type=Path)
    run.add_argument("--idea-model-config", type=Path)
    run.add_argument("--critic-model-config", type=Path)
    run.add_argument("--max-steps", type=int, default=20)
    status = commands.add_parser("status", help="Read P1b state")
    status.add_argument("--workspace", type=Path, required=True)
    export = commands.add_parser("export", help="Rewrite decision_brief.md from committed state")
    export.add_argument("--workspace", type=Path, required=True)
    roll = commands.add_parser("rollback", help="Roll branch statuses back to a statepoint")
    roll.add_argument("--workspace", type=Path, required=True)
    roll.add_argument("--statepoint", required=True)
    return execution_cli(parser, ("run",))


def _print(value: dict, *, error: bool = False):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2), file=sys.stderr if error else sys.stdout)


def _load_profile(path: Path) -> ModelProfile:
    value = dict(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _live_clients(runner: P1bRunner, args):
    if args.gap_model_config is None or args.idea_model_config is None or args.critic_model_config is None:
        raise FrameworkError("model_config_required", "live mode requires gap/idea/critic model configs")
    gap = LiveModelClient(runner.db, _load_profile(args.gap_model_config),
                          budget_microusd=runner.budget_microusd, phase="p1b")
    idea = LiveModelClient(runner.db, _load_profile(args.idea_model_config),
                           budget_microusd=runner.budget_microusd, phase="p1b")
    critic = LiveModelClient(runner.db, _load_profile(args.critic_model_config),
                             budget_microusd=runner.budget_microusd, phase="p1b")
    search = ArxivSearchClient() if args.search == "arxiv" else FakeSearchClient(heuristic_work)
    return gap, idea, critic, search


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "run":
            runner = P1bRunner(args.workspace, mode=args.mode, budget_microusd=args.budget_microusd,
                               max_steps=args.max_steps)
            runner.db.research_execution_context = cli_origin(args, "edara-p1b")
            runner.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                if args.mode == "fake":
                    fixture = FixtureJsonClient(find_gaps=heuristic_gap, ideate=heuristic_ideas,
                                                critic=heuristic_critic, edge_critic=heuristic_edge_critic)
                    runner.gap_client = fixture
                    runner.idea_client = fixture
                    runner.critic_client = fixture
                    runner.search_client = FakeSearchClient(heuristic_work)
                else:
                    runner.gap_client, runner.idea_client, runner.critic_client, runner.search_client = _live_clients(runner, args)
                result = runner.run()
            finally:
                runner.close()
            _print(result, error=result["status"] not in {"done"})
            return 0 if result["status"] == "done" else 1
        if args.command == "status":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            paper = db.fetchone("SELECT paper_id FROM papers ORDER BY created_at DESC LIMIT 1")
            if paper is None:
                _print({"status": "empty", "workspace": str(args.workspace)})
                db.close()
                return 0
            counts = {table: db.fetchone(f"SELECT COUNT(*) n FROM {table}")["n"]
                      for table in ("p1b_gaps", "p1b_nearest_work", "p1b_ideas", "p1b_branches",
                                    "p1b_comparisons", "p1b_briefs")}
            _print({"status": "ok", "paper_id": paper["paper_id"], "counts": counts,
                    "brief": str(args.workspace / "decision_brief.md") if (args.workspace / "decision_brief.md").exists() else None})
            db.close()
            return 0
        if args.command == "export":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            paper = db.fetchone("SELECT paper_id FROM papers ORDER BY created_at DESC LIMIT 1")
            if paper is None:
                raise FrameworkError("paper_missing", "No P1a paper")
            result = write_decision_brief(db, args.workspace, paper["paper_id"])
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
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        _print({"error": {"code": error.code, "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, error=True)
        return 2
    except Exception as error:
        _print({"error": {"code": "execution_error", "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
