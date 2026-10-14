"""Fake-only entry point for the independent framework runtime."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Sequence

from .profiles.proposal import PROPOSAL_PROFILES
from .profiles.study import STUDY_PROFILES

PROFILES = (
    "supplement_supported", "supported", "contradicted",
    "supplement_contradicted", "no_progress", "concurrent_evidence",
    "concurrent_contradiction", "long_job",
    "literature_supported", "literature_contradicted", "literature_empty",
    "literature_fetch_failure", "literature_insufficient", "literature_jev",
    "literature_summary", "literature_local",
) + tuple(PROPOSAL_PROFILES) + tuple(STUDY_PROFILES)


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
    parser = Parser(description="Run reviewed studies with fake scientific models and explicit local experimental resources in a v5 workspace.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("workspace-init", "Create a new simulation workspace, campaign and account."),
        ("campaign-add", "Add a simulation campaign without resetting existing costs."),
        ("demo", "Create a new synthetic research run."),
        ("status", "Inspect saved research and calls without running agents."),
        ("resume", "Resume a run with its original framework source version."),
        ("pause", "Stop new sends while preserving responses and running experiments."),
        ("inspect", "Read run-scoped evidence, candidates, comparisons, reviews and dependencies."),
        ("resource-prepare", "Explicitly prepare and freeze a local Docker CPU image."),
        ("resource-check", "Check and bind an existing frozen experiment environment."),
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
            child.add_argument("--local-pdf", type=Path)
            child.add_argument("--parser-config", type=Path)
            child.add_argument("--title", default="Explicit local PDF")
            child.add_argument("--question")
            child.add_argument("--environment", type=Path)
            child.add_argument("--subject-endpoint")
        if command in {"resource-prepare", "resource-check"}:
            child.add_argument("--environment", type=Path, required=True)
        if command == "resource-prepare":
            child.add_argument("--endpoint", required=True)
            child.add_argument("--image", required=True)
            child.add_argument("--pull", action="store_true")
        if command in {"status", "resume", "pause", "inspect"}:
            child.add_argument("--run-id", required=True)
        if command == "inspect":
            child.add_argument("--kind", choices=("source", "document", "span", "artifact", "review", "context", "gap", "search", "focus", "proposal", "candidate", "comparison", "selection", "revision", "dependency", "invalidation", "study", "resource", "commitment", "study_job", "repair", "spec", "analysis_spec", "implementation", "result", "analysis", "verification", "result_review"), required=True)
            child.add_argument("--id")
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
        if args.command in {"resource-prepare", "resource-check"}:
            if args.command == "resource-prepare":
                from .resources.docker_environment import prepare_environment
                receipt = prepare_environment(args.endpoint, args.image, args.environment, pull=args.pull)
            else:
                receipt = json.loads(args.environment.read_bytes())
            workspace.configure_experiment_environment(receipt)
            _print(receipt)
            return 0
        if args.command == "campaign-add":
            workspace.create_campaign(args.campaign, args.limit_microusd)
            _print({"workspace": workspace.identity, "campaign_id": args.campaign,
                    "limit_microusd": args.limit_microusd})
            return 0
        if args.command == "demo":
            local = args.profile == "literature_local"
            if local != bool(args.local_pdf and args.parser_config) or not local and (args.local_pdf or args.parser_config or args.question):
                raise ArgumentError("literature_local requires --local-pdf and --parser-config; other profiles do not accept local inputs")
            if args.environment:
                if not args.profile.startswith("study_"): raise ArgumentError("Only study profiles accept experimental resources")
                workspace.configure_experiment_environment(json.loads(args.environment.read_bytes()))
            repository = workspace.create_run(args.profile, args.campaign, args.account,
                scope_limit=args.scope_limit, rate_group=args.rate_group)
            if args.subject_endpoint:
                if args.profile != "study_api": raise ArgumentError("Only study_api accepts the exact local Subject endpoint")
                repository.configure_subject_endpoint(args.subject_endpoint)
            elif args.profile == "study_api":
                raise ArgumentError("study_api requires an explicit --subject-endpoint")
            if local:
                from .providers.literature import LocalImportTransport
                imported = LocalImportTransport.from_local_pdf(args.local_pdf, args.title)
                raw = next(iter(imported.documents.values()))
                repository.configure_local_input(raw, args.title,
                    json.loads(args.parser_config.read_text(encoding="utf-8-sig")), args.question)
        else:
            repository = workspace.run(args.run_id)
        if args.command == "status":
            _print(repository.snapshot())
            return 0
        if args.command == "inspect":
            if not hasattr(repository, "inspect"):
                raise ArgumentError("Scientific inspection requires a literature or proposal run")
            _print({"run_id": repository.run_id, "kind": args.kind, "records": repository.inspect(args.kind, args.id)})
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
        if getattr(repository, "study", False):
            from .experiments.study_service import StudyJobService
            jobs = StudyJobService(repository)
        else: jobs = JobService(repository)
        try:
            _print(asyncio.run(run(repository, AsyncCalls(repository), jobs,
                                  resume=args.command == "resume")))
        finally:
            backend = getattr(jobs, "backend", None)
            if backend is not None and hasattr(backend, "close"): backend.close()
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
