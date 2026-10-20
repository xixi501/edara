"""CLI for the existing-workspace P3 -> P4b flow."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from .runner import run_existing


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
    run.add_argument("--repeats", type=int, default=3)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            result = run_existing(args.workspace, mode=args.mode, model_config=args.model_config,
                                  critic_config=args.critic_config,
                                  p3_budget_microusd=args.p3_budget_microusd,
                                  p4b_budget_microusd=args.p4b_budget_microusd,
                                  new_p3=args.new_p3, repeats=args.repeats)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            return 0 if result["status"] == "done" else 1
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "execution_error", "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 1
