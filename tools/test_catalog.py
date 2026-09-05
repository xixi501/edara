"""Generate or verify the deterministic repository test catalog."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.feature_registry import canonical_json_bytes  # noqa: E402
from evaluation.test_catalog import TestCatalogError, build_test_catalog, write_test_catalog  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("generate", "verify"))
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--registry", type=Path, default=Path("evaluation/manifests/feature-registry-v1.json"))
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--w7-completed", action="store_true")
    parser.add_argument("--authorize-source-updates", action="store_true")
    args = parser.parse_args(argv)
    root = args.repo.resolve(strict=True)
    registry = args.registry if args.registry.is_absolute() else root / args.registry
    catalog = args.catalog if args.catalog.is_absolute() else root / args.catalog
    previous = args.previous
    if previous is not None and not previous.is_absolute():
        previous = root / previous
    try:
        payload = build_test_catalog(
            repo_root=root,
            registry_path=registry,
            previous_catalog_path=previous,
            w7_completed=args.w7_completed,
            authorize_source_updates=args.authorize_source_updates,
        )
        if args.command == "generate":
            write_test_catalog(catalog, payload, replace=args.replace)
        elif not catalog.is_file() or catalog.read_bytes() != canonical_json_bytes(payload):
            raise TestCatalogError("test catalog differs from canonical source")
        print(json.dumps(payload["summary"], ensure_ascii=True, sort_keys=True))
        return 0
    except (OSError, TestCatalogError) as exc:
        print(f"test catalog failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
