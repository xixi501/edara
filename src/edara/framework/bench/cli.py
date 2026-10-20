"""CLI for AI Idea Bench public-row intake."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..bench.case import (list_cases, load_public_case, materialize, p2_manifest_for_row,
                          papers_for_row)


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
    return p


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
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
        raise FrameworkError("invalid_command", "Unknown command")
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
