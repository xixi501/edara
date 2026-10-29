"""CLI for P4a automatic rubric-evolution experiment."""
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
from ..p1b.fake import FixtureJsonClient
from ..p3.db import ensure_schema
from ..p3.rubrics import RubricRegistry
from ..p4a.db import ensure_schema as ensure_p4a
from ..p4a.experiment import P4aExperiment
from ..p4a.fake import heuristic_judge


def _parser():
    p = argparse.ArgumentParser(description="P4a rubric evolution experiment")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--budget-microusd", type=int, default=1_000_000)
    run.add_argument("--judge-model-config", type=Path)
    run.add_argument("--candidate", choices=("v2", "v3"), default="v2")
    for name, text in (("status", "Read P4a counts"), ("recompute", "Re-evaluate cached judgments"), ("report", "Print P4a report"),
                       ("rubrics", "Show default and sandbox rubric versions")):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
        if name == "recompute":
            command.add_argument("--candidate", choices=("v2", "v3"), default="v2")
    return execution_cli(p, ("run",))


def _print(value, *, error=False):
    if isinstance(value, str):
        print(value, file=sys.stderr if error else sys.stdout)
    else:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2),
              file=sys.stderr if error else sys.stdout)


def _profile(path: Path) -> ModelProfile:
    value = dict(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "run":
            experiment = P4aExperiment(args.workspace, judge_client=None,
                                       budget_microusd=args.budget_microusd,
                                       candidate=args.candidate)
            experiment.db.research_execution_context = cli_origin(args, "edara-p4a")
            experiment.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                if args.mode == "fake":
                    experiment.judge_client = FixtureJsonClient(p4a_judge=heuristic_judge)
                else:
                    if args.judge_model_config is None:
                        raise FrameworkError("model_config_required", "live P4a needs --judge-model-config")
                    experiment.judge_client = LiveModelClient(
                        experiment.db, _profile(args.judge_model_config),
                        budget_microusd=experiment.budget_microusd, phase="p4a")
                result = experiment.run()
                result["cost_microusd"] = experiment.cost()
            finally:
                experiment.close()
            _print(result, error=result["status"] not in {"v2_activated_in_sandbox", "candidate_kept_draft"})
            return 0
        if args.command == "recompute":
            experiment = P4aExperiment(args.workspace, judge_client=None,
                                       budget_microusd=1_000_000, candidate=args.candidate)
            experiment.db.research_execution_context = cli_origin(args, "edara-p4a")
            experiment.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                result = experiment.recompute()
            finally:
                experiment.close()
            _print(result)
            return 0
        if args.command == "status":
            db = Database(args.workspace / "research.db")
            ensure_p4a(db)
            _print({"variants": db.fetchone("SELECT COUNT(*) n FROM p4a_variants")["n"],
                    "judgments": db.fetchone("SELECT COUNT(*) n FROM p4a_judgments")["n"],
                    "reports": db.fetchone("SELECT COUNT(*) n FROM p4a_reports")["n"]})
            db.close()
            return 0
        if args.command == "report":
            path = args.workspace / "p4a_rubric_report.json"
            if not path.exists():
                raise FrameworkError("report_missing", "P4a report does not exist")
            _print(json.loads(path.read_text(encoding="utf-8")))
            return 0
        if args.command == "rubrics":
            db = Database(args.workspace / "research.db")
            ensure_p4a(db)
            registry = RubricRegistry(db)
            _print({"default": registry.active("default")["version"],
                    "sandbox": registry.active("sandbox")["version"]})
            db.close()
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
