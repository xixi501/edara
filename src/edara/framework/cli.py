"""Fake-only entry point for the independent framework runtime."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Sequence

PROFILES = (
    "supplement_supported", "supported", "contradicted",
    "supplement_contradicted", "no_progress", "concurrent_evidence",
    "concurrent_contradiction", "long_job",
)


class ArgumentError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ArgumentError(message)


def _nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("Expected a nonnegative integer")
    return number


def _parser() -> Parser:
    parser = Parser(description="Run and inspect fake research tasks in a shared v2 workspace.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("workspace-init", "Create a new simulation workspace, campaign and account."),
        ("campaign-add", "Add a simulation campaign without resetting existing costs."),
        ("demo", "Create a new synthetic research run."),
        ("status", "Inspect saved research and calls without running agents."),
        ("resume", "Resume a run with its original framework source version."),
        ("pause", "Stop new sends while preserving responses and running experiments."),
    ):
        child = commands.add_parser(command, help=help_text)
        child.add_argument("--workspace", type=Path, required=True)
        child.add_argument("--provider", choices=("fake",), default="fake")
        if command in {"workspace-init", "campaign-add", "demo"}:
            child.add_argument("--campaign", required=True)
        if command in {"workspace-init", "campaign-add"}:
            child.add_argument("--limit-microusd", type=_nonnegative, default=10000,
                               required=command == "campaign-add")
        if command in {"workspace-init", "demo"}:
            child.add_argument("--account", default="fake")
        if command == "demo":
            child.add_argument("--profile", choices=PROFILES, required=True)
            child.add_argument("--rate-group", default="default")
            child.add_argument("--scope-limit", type=_nonnegative)
        if command in {"status", "resume", "pause"}:
            child.add_argument("--run-id", required=True)
    return parser


def _print(payload: dict, *, error: bool = False) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True),
          file=sys.stderr if error else sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    repository = None
    try:
        args = _parser().parse_args(argv)
        from .storage.workspace import Workspace

        if args.command == "workspace-init":
            workspace = Workspace.create(args.workspace)
            workspace.create_campaign(args.campaign, args.limit_microusd)
            workspace.configure_account(args.account)
            _print({"workspace": workspace.identity, "campaign_id": args.campaign,
                    "account_id": args.account, "limit_microusd": args.limit_microusd})
            return 0
        workspace = Workspace(args.workspace)
        if args.command == "campaign-add":
            workspace.create_campaign(args.campaign, args.limit_microusd)
            _print({"workspace": workspace.identity, "campaign_id": args.campaign,
                    "limit_microusd": args.limit_microusd})
            return 0
        if args.command == "demo":
            repository = workspace.create_run(args.profile, args.campaign, args.account,
                scope_limit=args.scope_limit, rate_group=args.rate_group)
        else:
            repository = workspace.run(args.run_id)
        if args.command == "status":
            _print(repository.snapshot())
            return 0
        if args.command == "pause":
            repository.pause(True)
            _print(repository.snapshot())
            return 0
        if args.command == "resume":
            repository.verify_source_version()
            repository.pause(False)
        from .experiments.service import JobService
        from .runtime.host import run
        from .storage.async_calls import AsyncCalls

        _print(asyncio.run(run(repository, AsyncCalls(repository), JobService(repository),
                              resume=args.command == "resume")))
        return 0
    except ArgumentError as exc:
        _print({"error": {"code": "invalid_arguments", "message": str(exc)}}, error=True)
        return 2
    except Exception as exc:
        payload = {"error": {"code": getattr(exc, "code", "execution_error"),
                             "message": str(exc)}}
        if repository is not None:
            try:
                payload.update(repository.snapshot())
            except Exception as snapshot_error:
                payload["inspection_error"] = str(snapshot_error)
        _print(payload, error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
