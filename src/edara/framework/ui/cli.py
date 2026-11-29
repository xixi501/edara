"""Launch the local research workbench over explicit data roots and workspaces."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..scout.sources import DEFAULT_SEARCH_SOURCES


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="E-DARA local research workbench")
    p.add_argument("--workspace", type=Path, action="append",
                   help="Existing research.db workspace directory; repeat to mount multiple topics")
    p.add_argument("--data-root", type=Path,
                   help="Explicit local root for workbench topics and versioned model/execution profiles")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    for name in ("policy-model-config", "audit-model-config", "p3-editor-model-config",
                 "p3-reviewer-model-config", "p4b-generator-model-config", "p4b-judge-model-config",
                 "p2-model-config", "p2-critic-model-config", "p2-parser-config", "parser-config",
                 "topic-model-config", "coverage-model-config"):
        p.add_argument("--" + name, type=Path)
    p.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append",
                   help="Frozen reviewer profile; light Idea/Method use the first slot, Proposal requires three slots")
    p.add_argument("--review-arbiter-model-config", type=Path)
    p.add_argument("--supplement-source", default=",".join(DEFAULT_SEARCH_SOURCES))
    p.add_argument("--supplement-admission-mode", choices=("fake", "live"), default="fake")
    p.add_argument("--supplement-admission-model-config", type=Path)
    p.add_argument("--min-papers", type=int, default=3)
    p.add_argument("--max-papers", type=int, default=12)
    p.add_argument("--readonly", "--read-only", dest="readonly", action="store_true",
                   help="Mount all workspaces strictly read-only")
    p.add_argument("--beta-auth", action="store_true",
                   default=os.environ.get("EDARA_BETA_AUTH", "").strip() in {"1", "true", "TRUE", "yes"},
                   help="Enable multi-user invite-code authentication, encrypted BYOK vault, and per-user isolation")
    p.add_argument("--invite-code", dest="invite_codes", action="append",
                   help="Seed closed-beta invite code (repeatable; optional :max_uses suffix, e.g. LAB2026:20)")
    p.add_argument("--max-global-runs", type=int, default=None,
                   help="Maximum simultaneous active research runs across all users (default 8 in beta mode)")
    p.add_argument("--max-user-runs", type=int, default=None,
                   help="Maximum simultaneous active research runs per user (default 2 in beta mode)")
    p.add_argument("--max-upload-mb", type=int, default=None,
                   help="Maximum PDF size in MB per uploaded seed paper (default 30)")
    return p


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.workspace and args.data_root is None:
        args.data_root = Path(os.environ.get("EDARA_DATA_ROOT") or (Path.cwd() / "workspaces"))
        args.data_root.mkdir(parents=True, exist_ok=True)
    try:
        import uvicorn
    except Exception:
        print('UI dependencies missing. Install with: uv pip install -e ".[ui]"', file=sys.stderr)
        return 2
    from .server import create_app
    defaults = {key.replace("-", "_"): str(value) for key, value in vars(args).items()
                if key.endswith("_config") and value is not None}
    if args.review_model_configs:
        defaults["review_model_configs"] = [str(path) for path in args.review_model_configs]
    if defaults:
        defaults.update({"supplement_source": args.supplement_source,
                         "supplement_admission_mode": args.supplement_admission_mode,
                         "min_papers": args.min_papers, "max_papers": args.max_papers})
    app_kwargs = {
        "policy_defaults": defaults,
        "data_root": args.data_root,
        "warmup_workspaces": True,
        "beta_auth": bool(args.beta_auth),
        "invite_codes": args.invite_codes,
        "max_global_runs": args.max_global_runs,
        "max_user_runs": args.max_user_runs,
        "max_upload_mb": args.max_upload_mb,
    }
    if args.readonly:
        app_kwargs["read_only"] = True
    app = create_app(args.workspace or [], **app_kwargs)
    print(f"E-DARA UI: http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
