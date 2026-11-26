"""CLI for the P1a single-paper evidence-map slice."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..domain.live import ModelProfile
from .agents import write_evidence_map
from .client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from .db import Database, has_table
from .runner import SliceRunner


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="P1a single-paper Evidence Map slice")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Ingest one paper and produce an Evidence Map")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--paper", type=Path, required=True)
    run.add_argument("--title")
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--model-config", type=Path)
    run.add_argument("--parser-config", type=Path)
    run.add_argument("--parser-workspace", type=Path)
    run.add_argument("--budget-microusd", type=int, default=400_000)
    run.add_argument("--max-sections", type=int, default=3)

    status = commands.add_parser("status", help="Read the current slice state")
    status.add_argument("--workspace", type=Path, required=True)

    export = commands.add_parser("export", help="Rewrite evidence_map.md from committed state")
    export.add_argument("--workspace", type=Path, required=True)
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


def _client(db: Database, args, budget_microusd: int):
    if args.mode == "fake":
        return FakeModelClient(db, atomizer=heuristic_fake_atomizer, linker=heuristic_fake_linker)
    if args.model_config is None:
        raise FrameworkError("model_config_required", "live mode requires --model-config")
    profile = _load_profile(args.model_config)
    return LiveModelClient(db, profile, budget_microusd=budget_microusd)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "run":
            parser_config = (args.parser_config if isinstance(args.parser_config, dict) else json.loads(args.parser_config.read_text(encoding="utf-8"))) if args.parser_config else None
            runner = SliceRunner(args.workspace, paper_path=args.paper, title=args.title, client=None,
                                 parser_config=parser_config, parser_workspace=args.parser_workspace,
                                 max_sections=args.max_sections, mode=args.mode,
                                 budget_microusd=args.budget_microusd)
            runner.db.research_execution_context = cli_origin(args, "edara-p1a")
            runner.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                runner.client = _client(runner.db, args, runner.budget_microusd)
                result = runner.run()
            finally:
                runner.close()
            _print(result, error=result["status"] not in {"done"})
            return 0 if result["status"] == "done" else 1
        if args.command == "status":
            db = Database(args.workspace / "research.db")
            paper = db.fetchone("SELECT paper_id FROM papers ORDER BY created_at DESC LIMIT 1")
            if paper is None:
                _print({"status": "empty", "workspace": str(args.workspace)})
                return 0
            paper_id = paper["paper_id"]
            counts = {
                table: db.fetchone(f"SELECT COUNT(*) n FROM {table} WHERE paper_id=?", (paper_id,))["n"]
                for table in ("sections", "evidence", "relations", "jobs")
            }
            counts["reviews"] = (
                db.fetchone("SELECT COUNT(*) n FROM reviews WHERE paper_id=?", (paper_id,))["n"]
                if has_table(db.conn, "reviews")
                else db.fetchone("SELECT COUNT(*) n FROM events WHERE paper_id=? AND kind='review_recorded'", (paper_id,))["n"]
            )
            counts["calls"] = (
                db.fetchone("SELECT COUNT(*) n FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.paper_id=?", (paper_id,))["n"]
                if has_table(db.conn, "calls")
                else (
                    db.fetchone("SELECT COUNT(*) n FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id WHERE j.paper_id=?", (paper_id,))["n"]
                    if has_table(db.conn, "execution_operations")
                    else db.fetchone("SELECT COUNT(*) n FROM events WHERE paper_id=? AND kind='fake_call'", (paper_id,))["n"]
                )
            )
            counts["decisions"] = (
                db.fetchone("SELECT COUNT(*) n FROM decisions WHERE paper_id=?", (paper_id,))["n"]
                if has_table(db.conn, "decisions")
                else db.fetchone("SELECT COUNT(*) n FROM events WHERE paper_id=? AND kind='policy_decision'", (paper_id,))["n"]
            )
            _print({"status": "ok", "paper_id": paper_id, "counts": counts,
                    "map": str(args.workspace / "evidence_map.md") if (args.workspace / "evidence_map.md").exists() else None})
            db.close()
            return 0
        if args.command == "export":
            db = Database(args.workspace / "research.db")
            paper = db.fetchone("SELECT paper_id FROM papers ORDER BY created_at DESC LIMIT 1")
            if paper is None:
                raise FrameworkError("paper_missing", "No ingested paper")
            result = write_evidence_map(db, args.workspace, paper["paper_id"])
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
