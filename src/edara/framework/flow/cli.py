"""CLI for the existing-workspace P3 -> P4b flow."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..p3.guard import require_allow_new_version
from ..policy.state import plan as policy_plan
from .runner import run_existing
from .full import run_full


def _parser():
    p = argparse.ArgumentParser(description="E-DARA flow: existing P2 -> P3 -> P4b")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="fake")
    run.add_argument("--model-config", type=Path)
    run.add_argument("--critic-config", type=Path)
    run.add_argument("--p3-budget-microusd", type=int, default=1_000_000)
    run.add_argument("--p4b-budget-microusd", type=int, default=1_000_000)
    run.add_argument("--new-p3", action="store_true")
    run.add_argument("--allow-new-version", action="store_true")
    run.add_argument("--repeats", type=int, default=3)
    full = c.add_parser("full")
    full.add_argument("--row", type=Path, required=True)
    full.add_argument("--workspace", type=Path, required=True)
    full.add_argument("--mode", choices=("fake", "live"), default="fake")
    full.add_argument("--parser-config", type=Path)
    full.add_argument("--parser-workspace", type=Path)
    full.add_argument("--model-config", type=Path)
    full.add_argument("--critic-config", type=Path)
    full.add_argument("--admission-model-config", type=Path)
    full.add_argument("--auto-supplement", action="store_true")
    full.add_argument("--sources", default="openalex")
    full.add_argument("--document", type=Path)
    full.add_argument("--auto-query")
    full.add_argument("--min-relevance", type=int, default=3)
    full.add_argument("--max-results", type=int, default=2)
    full.add_argument("--p2-budget-microusd", type=int, default=5_000_000)
    full.add_argument("--p3-budget-microusd", type=int, default=1_000_000)
    full.add_argument("--p4b-budget-microusd", type=int, default=1_000_000)
    full.add_argument("--repeats", type=int, default=3)
    full.add_argument("--topic-contract", type=Path)
    for command in (run, full):
        command.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append", default=[])
        command.add_argument("--review-arbiter-model-config", type=Path)
    plan = c.add_parser("plan")
    plan.add_argument("--workspace", type=Path, required=True)
    return execution_cli(p, ("run", "full"))


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "plan":
            print(json.dumps(policy_plan(args.workspace), ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        if args.command == "full":
            result = run_full(args.row, args.workspace, mode=args.mode,
                              parser_config=args.parser_config, parser_workspace=args.parser_workspace,
                              model_config=args.model_config, critic_config=args.critic_config,
                              admission_model_config=args.admission_model_config,
                              auto_supplement=args.auto_supplement, sources=args.sources,
                              document=args.document, auto_query=args.auto_query,
                              min_relevance=args.min_relevance,
                              max_results=args.max_results,
                              p2_budget_microusd=args.p2_budget_microusd,
                              p3_budget_microusd=args.p3_budget_microusd,
                              p4b_budget_microusd=args.p4b_budget_microusd,
                              repeats=args.repeats, review_model_configs=args.review_model_configs,
                              review_arbiter_model_config=args.review_arbiter_model_config,
                              topic_contract=args.topic_contract,
                              execution_context=cli_origin(args, "edara-flow", include_arguments=True))
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            return 0 if result["status"] == "done" else 1
        if args.command == "run":
            if args.new_p3:
                require_allow_new_version(args.allow_new_version)
            result = run_existing(args.workspace, mode=args.mode, model_config=args.model_config,
                                  critic_config=args.critic_config,
                                  p3_budget_microusd=args.p3_budget_microusd,
                                  p4b_budget_microusd=args.p4b_budget_microusd,
                                  new_p3=args.new_p3, repeats=args.repeats,
                                  review_model_configs=args.review_model_configs,
                                  review_arbiter_model_config=args.review_arbiter_model_config,
                                  execution_context=cli_origin(args, "edara-flow", include_arguments=True))
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            return 0 if result["status"] == "done" else 1
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "execution_error", "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 1
