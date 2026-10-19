from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.feature_registry import (  # noqa: E402
    FeatureRegistryError,
    build_validation_report,
    load_feature_registry,
    write_validation_report,
)


DEFAULT_REGISTRY = Path("evaluation/manifests/feature-registry-v1.json")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate the E-DARA feature registry")
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser("validate")
    validate.add_argument("--repo", type=Path, required=True)
    validate.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)

    report = subparsers.add_parser("report")
    report.add_argument("--repo", type=Path, required=True)
    report.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    report.add_argument("--feature-id", required=True)
    report.add_argument("--source-commit", required=True)
    report.add_argument("--output", type=Path, required=True)
    return parser


def _registry_path(repo: Path, value: Path) -> Path:
    return value if value.is_absolute() else repo / value


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    repo = args.repo.resolve()
    try:
        validation = {}
        registry = load_feature_registry(
            _registry_path(repo, args.registry), repo_root=repo, validation=validation
        )
        if args.command == "report":
            report = build_validation_report(
                registry,
                feature_id=args.feature_id,
                source_commit=args.source_commit,
                validation=validation,
            )
            write_validation_report(args.output, report)
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        else:
            print(
                json.dumps(
                    {
                        "feature_count": len(registry["features"]),
                        "registry_id": registry["registry_id"],
                        "schema_version": registry["schema_version"],
                        "valid": True,
                        "validation_scope": validation,
                    },
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
        return 0
    except (FeatureRegistryError, OSError) as exc:
        print(f"feature registry validation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
