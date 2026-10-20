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
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        import uvicorn
    except Exception:
        print('UI dependencies missing. Install with: uv pip install -e ".[ui]"', file=sys.stderr)
        return 2
    from .server import create_app
    app = create_app(args.workspace)
    print(f"E-DARA UI: http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
