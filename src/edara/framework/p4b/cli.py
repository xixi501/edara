"""CLI for P4b baseline value validation."""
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
from ..p4b.db import ensure_schema
from ..p4b.experiment import P4bExperiment
from ..p4b.fake import heuristic_generate, heuristic_judge
from ..p4b.multitopic import MultiTopicRunner, load_topics


def _parser():
    p = argparse.ArgumentParser(description="P4b baseline value validation")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--budget-microusd", type=int, default=1_000_000)
    run.add_argument("--generator-model-config", type=Path)
    run.add_argument("--judge-model-config", type=Path)
    run.add_argument("--repeats", type=int, default=3)
    mt = c.add_parser("multitopic")
    mt.add_argument("--topics", type=Path, required=True)
    mt.add_argument("--mode", choices=("fake", "live"), default="fake")
    mt.add_argument("--budget-microusd", type=int, default=1_000_000)
    mt.add_argument("--repeats", type=int, default=3)
    mt.add_argument("--generator-model-config", type=Path)
    mt.add_argument("--judge-model-config", type=Path)
    mt.add_argument("--output-dir", type=Path)
    for name in ("status", "recompute", "report"):
        c.add_parser(name).add_argument("--workspace", type=Path, required=True)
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
            experiment = P4bExperiment(args.workspace, generator_client=None, judge_client=None,
                                       budget_microusd=args.budget_microusd, repeats=args.repeats)
            experiment.db.research_execution_context = cli_origin(args, "edara-p4b")
            experiment.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                if args.mode == "fake":
                    experiment.generator_client = FixtureJsonClient(p4b_generate=heuristic_generate)
                    experiment.judge_client = FixtureJsonClient(p4b_judge=heuristic_judge)
                else:
                    if args.generator_model_config is None or args.judge_model_config is None:
                        raise FrameworkError("model_config_required",
                                             "live P4b needs generator and judge configs")
                    experiment.generator_client = LiveModelClient(
                        experiment.db, _profile(args.generator_model_config),
                        budget_microusd=experiment.budget_microusd, phase="p4b")
                    experiment.judge_client = LiveModelClient(
                        experiment.db, _profile(args.judge_model_config),
                        budget_microusd=experiment.budget_microusd, phase="p4b")
                result = experiment.run()
            finally:
                experiment.close()
            _print(result)
            return 0
        if args.command == "multitopic":
            topics = load_topics(args.topics)
            profiles = {}
            if args.mode == "live":
                if args.generator_model_config is None or args.judge_model_config is None:
                    raise FrameworkError("model_config_required", "live multitopic needs both configs")
                profiles = {"generator": _profile(args.generator_model_config),
                            "judge": _profile(args.judge_model_config)}
            def factory(workspace):
                if args.mode == "fake":
                    return (FixtureJsonClient(p4b_generate=heuristic_generate),
                            FixtureJsonClient(p4b_judge=heuristic_judge))
                db = Database(Path(workspace) / "research.db")
                return (LiveModelClient(db, profiles["generator"], budget_microusd=args.budget_microusd,
                                        phase="p4b"),
                        LiveModelClient(db, profiles["judge"], budget_microusd=args.budget_microusd,
                                        phase="p4b"))
            runner = MultiTopicRunner(topics, client_factory=factory, repeats=args.repeats,
                                      budget_microusd=args.budget_microusd,
                                      output_dir=args.output_dir)
            result = runner.run()
            _print(result)
            return 0
        if args.command == "recompute":
            experiment = P4bExperiment(args.workspace, generator_client=None, judge_client=None,
                                       budget_microusd=1_000_000, repeats=3)
            experiment.db.research_execution_context = cli_origin(args, "edara-p4b")
            experiment.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                result = experiment.recompute()
            finally:
                experiment.close()
            _print(result)
            return 0
        if args.command == "status":
            db = Database(args.workspace / "research.db")
            ensure_schema(db)
            _print({"proposals": db.fetchone("SELECT COUNT(*) n FROM p4b_proposals")["n"],
                    "judgments": db.fetchone("SELECT COUNT(*) n FROM p4b_judgments")["n"],
                    "reports": db.fetchone("SELECT COUNT(*) n FROM p4b_reports")["n"]})
            db.close()
            return 0
        if args.command == "report":
            path = args.workspace / "p4b_baseline_report.json"
            if not path.exists():
                raise FrameworkError("report_missing", "P4b report does not exist")
            _print(json.loads(path.read_text(encoding="utf-8")))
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
