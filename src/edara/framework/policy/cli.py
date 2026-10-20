"""CLI for the read-only mission policy planner."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .state import plan


def _parser():
    p = argparse.ArgumentParser(description="E-DARA mission policy planner")
    c = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "state"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = plan(args.workspace)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"error": {"code": "policy_error", "message": str(error)}}), file=sys.stderr)
        return 1
