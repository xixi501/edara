"""CLI for AI Idea Bench public-row intake."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..bench.case import (list_cases, load_public_case, materialize, p2_manifest_for_row,
                          papers_for_row)
from ..bench.pipeline import run_row


def _parser():
    p = argparse.ArgumentParser(description="AI Idea Bench public development rows")
    c = p.add_subparsers(dest="command", required=True)
    inspect = c.add_parser("inspect")
    inspect.add_argument("--case", type=Path, required=True)
    listing = c.add_parser("list")
    listing.add_argument("--root", type=Path, required=True)
    mat = c.add_parser("materialize")
    mat.add_argument("--case", type=Path, required=True)
    mat.add_argument("--pdf-root", type=Path, required=True)
    mat.add_argument("--output", type=Path, required=True)
    papers = c.add_parser("papers")
    papers.add_argument("--row", type=Path, required=True)
    manifest = c.add_parser("p2-manifest")
    manifest.add_argument("--row", type=Path, required=True)
    manifest.add_argument("--output", type=Path, required=True)
    pipeline = c.add_parser("run-row")
    pipeline.add_argument("--row", type=Path, required=True)
    pipeline.add_argument("--workspace", type=Path, required=True)
    pipeline.add_argument("--mode", choices=("fake", "live"), default="fake")
    pipeline.add_argument("--parser-config", type=Path)
    pipeline.add_argument("--parser-workspace", type=Path)
    pipeline.add_argument("--model-config", type=Path)
    pipeline.add_argument("--critic-config", type=Path)
    pipeline.add_argument("--p2-budget-microusd", type=int, default=5_000_000)
    pipeline.add_argument("--p3-budget-microusd", type=int, default=1_000_000)
    pipeline.add_argument("--p4b-budget-microusd", type=int, default=1_000_000)
    pipeline.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append", default=[])
    pipeline.add_argument("--review-arbiter-model-config", type=Path)
    pipeline.add_argument("--topic-contract", type=Path)
    return execution_cli(p, ("run-row",))


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "inspect":
            case = load_public_case(args.case)
            _print({"case_id": case["case_id"], "topic": case["topic"], "split": case["split"],
                    "references": len(case["references"]), "setting": case["setting"]})
            return 0
        if args.command == "list":
            _print({"cases": list_cases(args.root)})
            return 0
        if args.command == "materialize":
            _print(materialize(args.case, pdf_root=args.pdf_root, output_dir=args.output))
            return 0
        if args.command == "papers":
            _print({"papers": [{"reference_id": item.reference_id, "title": item.title,
                                "path": str(item.path)} for item in papers_for_row(args.row)]})
            return 0
        if args.command == "p2-manifest":
            value = p2_manifest_for_row(args.row)
            args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _print({"manifest": str(args.output), "documents": len(value["documents"])})
            return 0
        if args.command == "run-row":
            result = run_row(args.row, args.workspace, mode=args.mode,
                             parser_config=args.parser_config, parser_workspace=args.parser_workspace,
                             model_config=args.model_config, critic_config=args.critic_config,
                             p2_budget_microusd=args.p2_budget_microusd,
                             p3_budget_microusd=args.p3_budget_microusd,
                             p4b_budget_microusd=args.p4b_budget_microusd,
                             review_model_configs=args.review_model_configs,
                             review_arbiter_model_config=args.review_arbiter_model_config,
                             topic_contract=args.topic_contract,
                             execution_context=cli_origin(args, "edara-bench", include_arguments=True))
            _print(result)
            return 0 if result.get("status") == "done" else 1
        raise FrameworkError("invalid_command", "Unknown command")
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
