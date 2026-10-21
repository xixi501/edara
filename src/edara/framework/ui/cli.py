"""CLI for the read-only local flow console."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="E-DARA read-only flow console")
    p.add_argument("--workspace", type=Path, action="append", required=True,
                   help="P2/P3 workspace research.db directory; repeat for multiple runs")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    for name in ("policy-model-config", "audit-model-config", "p3-editor-model-config",
                 "p3-reviewer-model-config", "p4b-generator-model-config", "p4b-judge-model-config",
                 "p2-model-config", "p2-critic-model-config", "p2-parser-config", "parser-config",
                 "topic-model-config", "coverage-model-config"):
        p.add_argument("--" + name, type=Path)
    p.add_argument("--supplement-source", default="openalex")
    p.add_argument("--supplement-admission-mode", choices=("fake", "live"), default="fake")
    p.add_argument("--supplement-admission-model-config", type=Path)
    p.add_argument("--min-papers", type=int, default=3)
    p.add_argument("--max-papers", type=int, default=12)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        import uvicorn
    except Exception:
        print('UI dependencies missing. Install with: uv pip install -e ".[ui]"', file=sys.stderr)
        return 2
    from .server import create_app
    defaults = {key.replace("-", "_"): str(value) for key, value in vars(args).items()
                if key.endswith("_config") and value is not None}
    if defaults:
        defaults.update({"supplement_source": args.supplement_source,
                         "supplement_admission_mode": args.supplement_admission_mode,
                         "min_papers": args.min_papers, "max_papers": args.max_papers})
    app = create_app(args.workspace, policy_defaults=defaults)
    print(f"E-DARA UI: http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
