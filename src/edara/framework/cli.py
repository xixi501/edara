"""Fake-only entry point for the independent framework runtime."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from .version import source_version


PROFILES = (
    "supplement_supported", "supported", "contradicted",
    "supplement_contradicted", "no_progress",
)


class ArgumentError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ArgumentError(message)


def _parser() -> Parser:
    parser = Parser(description="Run and inspect the stage 1 fake research loop.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("demo", "Create a new synthetic research run."),
        ("status", "Inspect saved research and calls without running agents."),
        ("resume", "Resume a run with its original framework source version."),
    ):
        child = commands.add_parser(command, help=help_text)
        child.add_argument("--run-dir", type=Path, required=True)
        child.add_argument("--provider", choices=("fake",), default="fake")
        if command == "demo":
            child.add_argument("--profile", choices=PROFILES, required=True)
    return parser


def _snapshot(store, calls) -> dict:
    return {"delivery": store.delivery().model_dump(mode="json"),
            "calls": calls.rows()}


def _print(payload: dict, *, error: bool = False) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True),
          file=sys.stderr if error else sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    store = None
    calls = None
    try:
        args = _parser().parse_args(argv)
        from .domain.contracts import FrameworkError
        from .domain.kernel import Kernel
        from .runtime.graph import run
        from .storage.calls import CallJournal
        from .storage.repository import ResearchStore

        if args.command == "demo":
            store = ResearchStore.create(args.run_dir, args.profile,
                                         source_version=source_version())
        else:
            store = ResearchStore(args.run_dir)
        calls = CallJournal(store)
        if args.command == "resume":
            if store.delivery().source_version != source_version():
                raise FrameworkError("source_version_mismatch",
                                     "Saved run belongs to different framework source bytes.")
        if args.command != "status":
            run(store, calls, Kernel(), resume=args.command == "resume")
        _print(_snapshot(store, calls))
        return 0
    except ArgumentError as exc:
        _print({"error": {"code": "invalid_arguments", "message": str(exc)}}, error=True)
        return 2
    except Exception as exc:
        payload = {"error": {"code": getattr(exc, "code", "execution_error"),
                             "message": str(exc)}}
        if store is not None and calls is not None:
            try:
                payload.update(_snapshot(store, calls))
            except Exception as snapshot_error:
                payload["inspection_error"] = str(snapshot_error)
        _print(payload, error=True)
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
