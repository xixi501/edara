"""Explicit research execution and read-only delivery inspection."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from typing import Sequence

from .profiles.proposal import PROPOSAL_PROFILES
from .profiles.study import STUDY_PROFILES
from .profiles.reporting import REPORT_PROFILES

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
    parser = Parser(description="Run reviewed research and traceable reports in an explicit v6 workspace.")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("workspace-init", "Create a new simulation workspace, campaign and account."),
        ("campaign-add", "Add a simulation campaign without resetting existing costs."),
        ("demo", "Create a new synthetic research run."),
        ("status", "Inspect saved research and calls without running agents."),
        ("resume", "Resume a run with its original framework source version."),
        ("pause", "Stop new sends while preserving responses and running experiments."),
        ("inspect", "Read run-scoped evidence, candidates, comparisons, reviews and dependencies."),
        ("diagnose", "Summarize saved material coverage, proposal versions and evaluation without new calls."),
        ("resource-prepare", "Explicitly prepare and freeze a local Docker CPU image."),
        ("resource-check", "Check and bind an existing frozen experiment environment."),
        ("export", "Compile and atomically export the authorized research report closure."),
        ("evaluate", "Evaluate one frozen live Proposal with the two authorized judge families."),
    ):
        child = commands.add_parser(command, help=help_text)
        child.add_argument("--workspace", type=Path, required=True)
        child.add_argument("--provider", choices=("fake", "live"), default="fake")
        if command in {"workspace-init", "campaign-add", "demo"}:
            child.add_argument("--campaign", required=True)
        if command in {"workspace-init", "campaign-add"}:
            child.add_argument("--limit-microusd", type=_nonnegative, default=10000,
                               required=command == "campaign-add")
        if command in {"workspace-init", "demo"}:
            child.add_argument("--account", default="fake")
        if command == "demo":
            child.add_argument("--profile", choices=(*PROFILES, *REPORT_PROFILES), required=True)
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
        if command in {"status", "resume", "pause", "inspect", "diagnose", "export", "evaluate"}:
            child.add_argument("--run-id", required=True)
        if command == "evaluate":
            child.add_argument("--manifest-id", required=True)
            child.add_argument("--private-reference", type=Path, required=True)
        if command == "export":
            child.add_argument("--output", type=Path, required=True)
            child.add_argument("--compiler-environment", type=Path, required=True)
            child.add_argument("--target-id", action="append")
            child.add_argument("--historical", action="store_true")
            child.add_argument("--compile-attempt", type=_nonnegative, default=0)
        if command == "inspect":
            child.add_argument("--kind", choices=("source", "document", "span", "artifact", "review", "context", "gap", "search", "focus", "proposal", "candidate", "comparison", "selection", "revision", "dependency", "invalidation", "study", "resource", "commitment", "study_job", "repair", "spec", "analysis_spec", "implementation", "result", "analysis", "verification", "result_review", "report", "report_review", "report_snapshot", "delivery", "export_operation", "compilation"), required=True)
            child.add_argument("--id")
    for name in ("maintenance-preview", "maintenance-apply"):
        maintenance = commands.add_parser(name, help="Explicit paused same-run execution maintenance; never sends.")
        maintenance.add_argument("--workspace", type=Path, required=True)
        maintenance.add_argument("--run-id", required=True)
        maintenance.add_argument("--input", type=Path, required=True)
    verify = commands.add_parser("verify-delivery", help="Verify a sealed delivery without running agents.")
    verify.add_argument("--directory", type=Path, required=True)
    compiler = commands.add_parser("compiler-check", help="Check the pinned local PDF compiler resources.")
    compiler.add_argument("--environment", type=Path, required=True)
    limits = commands.add_parser("account-limits",
        help="Read account limits and held send slots; release exactly one confirmed leaked slot.")
    limits.add_argument("--workspace", type=Path, required=True)
    limits.add_argument("--show", action="store_true", help="Read-only report of limits, held slots and differences.")
    limits.add_argument("--release-leaked", action="store_true",
        help="Release one outcome_unknown slot that still holds its account slot, with an immutable reason.")
    limits.add_argument("--account", help="Account that owns the released operation.")
    limits.add_argument("--operation-id", dest="operation_id", help="Exact operation whose leaked slot is released.")
    limits.add_argument("--reason", help="Operator reason recorded with the release.")
    for name in ("live-preview", "live-run"):
        live = commands.add_parser(name, help="Prepare or start one explicitly configured live Proposal.")
        live.add_argument("--config", type=Path, required=True)
        live.add_argument("--parser-config", type=Path, required=True)
        live.add_argument("--papers-manifest", type=Path,
            help="Explicit user PDF manifest; paths are read only by the operator import boundary.")
        if name == "live-run":
            live.add_argument("--workspace", type=Path, required=True)
            live.add_argument("--campaign", required=True)
            live.add_argument("--predecessor-run-id",
                help="Explicit stopped or eligible paused failed-Policy predecessor; preserves immutable research history.")
            live.add_argument("--handoff-paused-predecessor", action="store_true",
                help="Explicitly hand off one quiescent paused predecessor while retaining its unresolved operations and fees.")
        else:
            live.add_argument("--workspace", type=Path)
            live.add_argument("--run-id")
            live.add_argument("--capacity-operation-id", action="append",
                help="Zero-send capacity preview of complete saved generation requests under the proposed configuration.")
    return parser


def _print(payload: dict, *, error: bool = False) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True),
          file=sys.stderr if error else sys.stdout)


def _visible_snapshot(repository, payload=None):
    payload = repository.snapshot() if payload is None else payload
    if repository.workspace.identity["mode"] == "live":
        # Default status never reveals unfiltered search bodies, opaque reasoning
        # or private evaluation inputs to a generation-side consumer.
        payload["calls"] = [{key: value for key, value in call.items()
                             if key not in {"request", "response", "raw_response"}}
                            for call in payload.get("calls", ())]
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    repository = None
    try:
        args = _parser().parse_args(argv)
        from .storage.workspace import Workspace

        if args.command in {"maintenance-preview", "maintenance-apply"}:
            from .storage.execution_maintenance import preview, apply
            repository = Workspace(args.workspace).run(args.run_id)
            _print((preview if args.command == "maintenance-preview" else apply)(repository, json.loads(args.input.read_bytes())))
            return 0

        if args.command == "verify-delivery":
            from .reporting.export import verify_bundle
            _print({"status": "verified", "files": [item.model_dump(mode="json") for item in verify_bundle(args.directory)]})
            return 0
        if args.command == "compiler-check":
            from .reporting.compiler import check_compiler_environment
            _print(check_compiler_environment(json.loads(args.environment.read_bytes())))
            return 0
        if args.command == "account-limits":
            from .storage.resources import account_limits_report, release_leaked_slot
            if args.show and args.release_leaked:
                raise ArgumentError("--show and --release-leaked cannot be combined")
            workspace = Workspace(args.workspace)
            if args.release_leaked:
                if not (args.account and args.operation_id and args.reason):
                    raise ArgumentError("Releasing a leaked slot requires --account, --operation-id and --reason")
                _print(release_leaked_slot(workspace, account_id=args.account,
                                           operation_id=args.operation_id, reason=args.reason))
                return 0
            if args.account or args.operation_id or args.reason:
                raise ArgumentError("--account, --operation-id and --reason require --release-leaked")
            _print(account_limits_report(workspace))
            return 0
        if args.command in {"live-preview", "live-run"}:
            if (args.command == "live-run" and args.handoff_paused_predecessor
                    and not args.predecessor_run_id):
                raise ArgumentError("--handoff-paused-predecessor requires --predecessor-run-id")
            from .domain.live import LiveRunConfig
            from .storage.live_repository import validate_live_configuration, create_live_run
            configuration = LiveRunConfig.model_validate(json.loads(args.config.read_bytes()))
            parser_configuration = json.loads(args.parser_config.read_bytes())
            ready = validate_live_configuration(configuration, parser_configuration)
            provided = configuration.material_protocol.initial_materials == "user_provided"
            if args.papers_manifest is not None and not provided:
                raise ArgumentError("A papers manifest requires material_protocol.initial_materials=user_provided; no run was created")
            if provided or args.papers_manifest is not None:
                from .storage.user_materials import preview_papers
                materials = preview_papers(args.papers_manifest, configuration)
                ready["user_materials"] = materials
                if materials["status"] != "ready":
                    ready["status"] = "not_ready"
                    ready["missing"] = [*ready.get("missing", []), *materials.get("missing", [])]
            from .profiles.live import execution_preview
            ready.update(execution_preview(configuration, ready["status"] == "ready"))
            if args.command == "live-preview":
                supplied = (args.workspace is not None, args.run_id is not None, bool(args.capacity_operation_id))
                if any(supplied) and not all(supplied):
                    raise ArgumentError("Capacity preview requires workspace, run-id and capacity-operation-id together")
                if all(supplied):
                    from .storage.capacity import preview_saved_requests
                    ready["saved_request_capacity"] = preview_saved_requests(
                        Workspace(args.workspace), args.run_id, configuration, args.capacity_operation_id)
                    if any(row["status"] != "ready" for row in ready["saved_request_capacity"]):
                        ready["status"] = ready["technical_status"] = ready["launch_status"] = "not_ready"
            if args.command == "live-preview" or ready["status"] != "ready":
                _print(ready)
                return 0 if ready["status"] == "ready" else 3
            import os
            if any(not os.environ.get(model.credential_env) for model in configuration.models.values()):
                raise ArgumentError("An explicitly referenced model credential is unavailable; no request was sent")
            workspace = Workspace(args.workspace) if args.workspace.exists() else Workspace.create(args.workspace, mode="live")
            predecessor_options = {}
            if args.predecessor_run_id is not None:
                predecessor_options["predecessor_run_id"] = args.predecessor_run_id
            if args.handoff_paused_predecessor:
                predecessor_options["handoff_paused_predecessor"] = True
            repository = create_live_run(workspace, args.campaign, configuration, parser_configuration,
                                         **predecessor_options)
            if provided:
                from .storage.user_materials import prepare_user_materials
                materials = prepare_user_materials(repository, args.papers_manifest)
                if materials["status"] != "ready":
                    _print({"run_id": repository.run_id, "user_materials": materials,
                            "status": "not_ready", "model_started": False})
                    return 3
            from .runtime.host import run
            from .storage.async_calls import AsyncCalls
            _print(_visible_snapshot(repository, asyncio.run(run(repository, AsyncCalls(repository)))))
            return 0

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
            if workspace.identity["mode"] != "simulation" or args.provider != "fake":
                raise ArgumentError("Synthetic demos require simulation accounting; use live-run for a configured real Proposal")
            local = args.profile == "literature_local"
            if local != bool(args.local_pdf and args.parser_config) or not local and (args.local_pdf or args.parser_config or args.question):
                raise ArgumentError("literature_local requires --local-pdf and --parser-config; other profiles do not accept local inputs")
            if args.environment:
                if not args.profile.startswith("study_") and args.profile not in {"report_negative", "report_exploratory"}:
                    raise ArgumentError("Only profiles executing a study accept experimental resources")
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
            _print(_visible_snapshot(repository))
            return 0
        if args.command == "diagnose":
            from .evaluation.diagnostics import diagnose
            _print(diagnose(repository))
            return 0
        if args.command == "evaluate":
            if args.provider != "live":
                raise ArgumentError("External evaluation requires explicit --provider live")
            from .runtime.evaluation import evaluate_task
            from .runtime.ownership import own_run
            from .storage.async_calls import AsyncCalls
            from .domain.contracts import FrameworkError
            from .domain.workspace import AdmissionWait
            import aiosqlite
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
            with own_run(repository.root):
                tasks = repository.prepare_evaluation(args.manifest_id, json.loads(args.private_reference.read_bytes()))
                async def evaluate():
                    calls = AsyncCalls(repository)
                    outcomes = []
                    async with aiosqlite.connect(repository.root / "checkpoints.sqlite") as connection:
                        saver = AsyncSqliteSaver(connection)
                        for task in tasks:
                            try:
                                outcomes.append(await evaluate_task(task, repository, calls, saver))
                            except AdmissionWait as error:
                                outcomes.append({"task_id": task.task_id, "status": "waiting", "reason": str(error)})
                            except FrameworkError as error:
                                repository.report_failure(task.task_id, error.code, str(error))
                                outcomes.append({"task_id": task.task_id, "status": "incomplete", "code": error.code, "reason": str(error)})
                    return outcomes
                outcomes = asyncio.run(evaluate())
                from .evaluation.diagnostics import evaluation_summary
                _print(dict(repository.evaluation_status(), outcomes=outcomes,
                            summary=evaluation_summary(repository)))
            return 0 if repository.evaluation_status()["completed"] == 6 else 3
        if args.command == "export":
            from .storage.report_delivery import export_delivery
            _print(export_delivery(repository, args.output, json.loads(args.compiler_environment.read_bytes()),
                target_ids=args.target_id, historical=args.historical, compile_attempt=args.compile_attempt))
            return 0
        if args.command == "inspect":
            if not hasattr(repository, "inspect"):
                raise ArgumentError("Scientific inspection requires a literature or proposal run")
            _print({"run_id": repository.run_id, "kind": args.kind, "records": repository.inspect(args.kind, args.id)})
            return 0
        if args.command == "pause":
            repository.pause(True)
            _print(_visible_snapshot(repository))
            return 0
        if args.command == "resume":
            if repository.workspace.identity["mode"] == "live" and args.provider != "live":
                raise ArgumentError("Resuming a live run requires explicit --provider live")
            repository.verify_source_version()
            configuration = repository.live_config()
            if configuration is not None and configuration.material_protocol.initial_materials == "user_provided":
                from .storage.user_materials import prepare_user_materials
                materials = prepare_user_materials(repository)
                if materials["status"] != "ready":
                    _print({"run_id": repository.run_id, "user_materials": materials,
                            "status": "not_ready", "model_started": False})
                    return 3
            repository.pause(False)
        from .experiments.service import JobService
        from .runtime.host import run
        from .storage.async_calls import AsyncCalls
        if getattr(repository, "study", False):
            from .experiments.study_service import StudyJobService
            jobs = StudyJobService(repository)
        else: jobs = JobService(repository)
        try:
            _print(_visible_snapshot(repository, asyncio.run(run(repository, AsyncCalls(repository), jobs,
                                  resume=args.command == "resume"))))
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
                payload.update(_visible_snapshot(repository))
            except Exception as snapshot_error:
                payload["inspection_error"] = str(snapshot_error)
        _print(payload, error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
