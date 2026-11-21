"""CLI for the mission Policy planner and bounded executor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from .control import set_status
from .loop import PolicyLoop
from .state import plan
from .runtime import build as build_runtime
from .guidance import VERSIONS as GUIDANCE_VERSIONS


def _parser():
    p = argparse.ArgumentParser(description="E-DARA mission policy planner/executor")
    c = p.add_subparsers(dest="command", required=True)
    deliver = c.add_parser('deliver', help='Export saved progress without running models or changing research')
    deliver.add_argument('--workspace', type=Path, required=True)
    deliver.add_argument('--output', type=Path, required=True)
    deliver.add_argument('--run', help='Exact Policy run ID; otherwise the selected active round')
    ds_exp = c.add_parser('downstream-export', help='Export qualified/latest research design as decoupled downstream experiment JSON')
    ds_exp.add_argument('--workspace', type=Path, required=True)
    ds_exp.add_argument('--output', type=Path, required=True)
    ds_exp.add_argument('--target-version', default=None)
    ds_fb = c.add_parser('downstream-feedback', help='Ingest downstream experiment result feedback as an audited R1/R2 reopen trigger')
    ds_fb.add_argument('--workspace', type=Path, required=True)
    ds_fb.add_argument('--feedback-file', type=Path, required=True)
    ds_fb.add_argument('--idempotency-key', required=True)
    ds_fb.add_argument('--actor', default='downstream-experiment')
    for name in ('research-round-preview', 'research-round-start'):
        command = c.add_parser(name)
        command.add_argument('--workspace', type=Path, required=True)
        if name.endswith('preview'):
            command.add_argument('--request-file', type=Path, required=True)
        else:
            command.add_argument('--preview-file', type=Path, required=True)
            command.add_argument('--idempotency-key', required=True)
    for name in ('preparation-policy-preview', 'preparation-policy-adopt'):
        command = c.add_parser(name)
        command.add_argument('--workspace', type=Path, required=True)
        command.add_argument('--execution-id', required=True)
        command.add_argument('--request-id', required=True)
        if name.endswith('adopt'):
            command.add_argument('--expected-preview-id', required=True)
            command.add_argument('--expected-control-revision', type=int, required=True)
            command.add_argument('--idempotency-key', required=True)
            command.add_argument('--reason', required=True)
    for name in ("technical-recovery-preview", "technical-recover", "model-recovery-preview", "model-recover"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
        command.add_argument("--execution-id", required=True)
        if name.startswith('technical-'):
            command.add_argument('--evidence-search-policy', choices=['idea-first-evidence/v3'])
        if name in {"technical-recover", "model-recover"}:
            command.add_argument("--expected-preview-id", required=True)
            command.add_argument("--expected-control-revision", type=int, required=True)
            command.add_argument("--idempotency-key", required=True)
            command.add_argument("--reason", required=True)
    preview = c.add_parser("plan-authorization-preview")
    preview.add_argument("--workspace", type=Path, required=True)
    preview.add_argument("--mandate-version", required=True)
    preview.add_argument("--proposal-version", required=True)
    preparation = c.add_parser("preparation-authorization-preview")
    preparation.add_argument("--workspace", type=Path, required=True)
    preparation.add_argument("--mandate-version", required=True)
    preparation.add_argument("--plan-version", required=True)
    for name in ("plan", "state"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
    bootstrap = c.add_parser("bootstrap")
    bootstrap.add_argument("--root", type=Path, required=True)
    bootstrap.add_argument("--topic", required=True)
    bootstrap.add_argument("--file", type=Path, action="append", default=[])
    bootstrap.add_argument("--constraint", action="append", default=[])
    bootstrap.add_argument("--out-of-scope", action="append", default=[])
    bootstrap.add_argument("--scope-rq-ids", action="append", default=[])
    bootstrap.add_argument("--scope-guidance-version", default=None)
    bootstrap.add_argument("--startup-contract-version", default=None)
    bootstrap.add_argument("--planner-model-config", type=Path)
    bootstrap.add_argument("--audit-model-config", type=Path)
    bootstrap.add_argument("--mode", choices=("fake", "live"), default="live")
    bootstrap.add_argument("--budget-microusd", type=int, required=True,
                           help="Explicit startup allocation; a new workspace is not a new external budget authorization")
    bootstrap.add_argument("--idempotency-key")
    bootstrap.add_argument("--execution-id", help="Only resume this bootstrap's existing execution")
    bootstrap.add_argument("--resume", action="store_true")
    bootstrap.add_argument("--require-supplementary-search", action="store_true", default=None,
                           help="Require successful supplementary search and audited disposition before this run is complete")
    bootstrap.add_argument("--min-papers", type=int, default=3)
    bootstrap.add_argument("--max-papers", type=int, default=12)
    bootstrap.add_argument("--idea-portfolio-config", type=Path)
    bootstrap.add_argument('--control-cost-policy', type=Path)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="live")
    run.add_argument("--execute", action="store_true")
    run.add_argument("--allow-new-version", action="store_true")
    run.add_argument("--budget-microusd", type=int, default=50_000)
    run.add_argument("--policy-model-config", type=Path)
    run.add_argument("--policy-guidance-version", choices=GUIDANCE_VERSIONS)
    run.add_argument("--audit-model-config", type=Path)
    run.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append", default=[])
    run.add_argument("--review-arbiter-model-config", type=Path)
    run.add_argument("--alignment-model-config", type=Path, action="append", default=[])
    run.add_argument("--alignment-arbiter-model-config", type=Path)
    run.add_argument("--p3-editor-model-config", type=Path)
    run.add_argument("--p3-reviewer-model-config", type=Path)
    run.add_argument("--p4b-generator-model-config", type=Path)
    run.add_argument("--p4b-judge-model-config", type=Path)
    run.add_argument("--topic-model-config", type=Path)
    run.add_argument("--coverage-model-config", type=Path)
    for role in ("experiment-plan", "result-assessment", "study-synthesis", "implementation",
                 "implementation-verifier", "reference-analyst"):
        run.add_argument("--" + role + "-model-config", type=Path)
    run.add_argument("--experiment-config", type=Path)
    run.add_argument("--min-papers", type=int, default=3)
    run.add_argument("--max-papers", type=int, default=12)
    run.add_argument("--p2-model-config", type=Path)
    run.add_argument("--p2-critic-model-config", type=Path)
    run.add_argument("--portfolio-review-model-config", type=Path)
    run.add_argument("--idea-portfolio-config", type=Path)
    run.add_argument("--p2-parser-config", type=Path)
    run.add_argument("--supplement-source", default="openalex")
    run.add_argument("--supplement-admission-mode", choices=("fake", "live"), default="fake")
    run.add_argument("--supplement-admission-model-config", type=Path)
    run.add_argument("--parser-config", type=Path)
    run.add_argument("--supplement-document", type=Path)
    run.add_argument("--resume")
    run.add_argument('--control-cost-policy', type=Path)
    run.add_argument('--validation-checkpoints', type=Path)
    run.add_argument("--round-id", help="Explicit active research round returned by research-round-start")
    run.add_argument("--continuation-from", help="Record a new engineering execution after an inactive failed Policy execution; does not reset topic funds")
    run.add_argument("--recover-audit-step", help="Continue this exact unexecuted audit failure from its original receipts, with --continuation-from")
    run.add_argument("--skip-optional", action="store_true")
    runs = c.add_parser("runs")
    runs.add_argument("--workspace", type=Path, required=True)
    show = c.add_parser("show")
    show.add_argument("--workspace", type=Path, required=True)
    show.add_argument("--run", required=True)
    preview = c.add_parser("audit-recovery-preview")
    preview.add_argument("--workspace", type=Path, required=True)
    preview.add_argument("--step", required=True)
    for name in ("output-recovery-preview", "output-recover"):
        output = c.add_parser(name)
        output.add_argument("--workspace", type=Path, required=True)
        output.add_argument("--operation", required=True)
        if name == "output-recover":
            output.add_argument("--expected-request-hash", required=True)
            output.add_argument("--raw-id", required=True)
            output.add_argument("--idempotency-key", required=True)
    for name in ("review-policy-preview", "review-policy-apply"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
        if name == "review-policy-preview":
            command.add_argument("--policy-version", default="research-stage/light-v1")
            command.add_argument("--author-review-routing", choices=["author-review/v1"])
            from ..research.rubrics import PROTOCOLS
            command.add_argument("--rubric-policy", choices=PROTOCOLS)
        else:
            command.add_argument("--preview-file", type=Path, required=True)
            command.add_argument("--idempotency-key", required=True)
    command = c.add_parser("review-recover")
    command.add_argument("--workspace", type=Path, required=True)
    command.add_argument("--bundle", required=True)
    command.add_argument("--expected-binding-fingerprint", required=True)
    command.add_argument("--idempotency-key", required=True)
    for name, status in (("pause", "paused"), ("cancel", "cancelled"), ("stop", "stopped")):
        control = c.add_parser(name)
        control.add_argument("--workspace", type=Path, required=True)
        control.add_argument("--run", required=True)
    budget = c.add_parser("budget")
    budget.add_argument("--workspace", type=Path, required=True)
    budget.add_argument("--run", required=True)
    budget.add_argument("--amount-microusd", type=int, required=True)
    budget.add_argument("--actor", default="user")
    budget.add_argument("--reason", required=True)
    return p


def _output_recovery(args):
    import sqlite3
    from .audit_recovery import apply_output_recovery, preview_output_recovery
    from ..execution.operations import OperationService
    from ..execution.service import RuntimeService, TERMINAL
    from ..execution.context import execution_scope
    from ..execution.store import canonical, now
    from .audit_recovery import legacy_output_contract
    def preview(conn):
        return preview_output_recovery(conn, args.operation, legacy_contract=legacy_output_contract(conn, args.operation))
    path = (args.workspace / "research.db").resolve()
    if not path.is_file():
        raise FrameworkError("workspace_missing", "Output recovery requires an existing research.db")
    if args.command == "output-recovery-preview":
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            return preview(conn)
    db = Database(path)
    try:
        runtime = RuntimeService(db.conn)
        operation = OperationService(db.conn).get(args.operation)
        if not operation or operation["request_hash"] != args.expected_request_hash:
            raise FrameworkError("stale_snapshot", "Original operation request hash does not match")
        if not operation.get("raw") or operation["raw"]["raw_id"] != args.raw_id:
            raise FrameworkError("unsupported_evidence", "Recovery must use this operation's original raw")
        from . import research_rounds
        origin_round = research_rounds.execution_round(db.conn,operation['execution_id'])
        recovery_config = {'mode':'recovery', **({'round_id':origin_round} if origin_round is not None else {})}
        research_rounds.require_active_execution(db.conn,{'config':recovery_config})
        contract = legacy_output_contract(db.conn, args.operation)
        recovery = preview(db.conn)
        if recovery["status"] != "ready":
            return recovery
        report_conditions = recovery.get("recovery_kind") == "conclusion_obligations"
        command = {"kind": "operation_reconciliation", "operation_id": args.operation,
                   "expected_request_hash": args.expected_request_hash,
                   "evidence": {"kind": "saved_raw", "raw_id": args.raw_id},
                   "processing": "conclusion_obligations" if report_conditions else "structured_output",
                   "reason": "Explicit local output recovery"}
        runtime.initialize()
        execution = runtime.submit(command, idempotency_key=args.idempotency_key, source="cli", actor="user",
                                   budget_microusd=0, config=recovery_config)
        if execution["status"] in TERMINAL:
            return execution
        with execution_scope(db, kind="operation_reconciliation", execution_id=execution["execution_id"]):
            consumer = "job-reconcile-" + execution["execution_id"]
            with db.conn:
                db.execute("INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                           (consumer, "execution", "operation_reconciliation", "execution_recovery", "running", canonical(command), now()))
                runtime.bind_job(consumer, execution["execution_id"])
            result = apply_output_recovery(db.conn, args.operation, job_id=consumer, legacy_contract=contract)
            with db.conn:
                db.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?", (canonical(result), now(), consumer))
            runtime.finish(execution["execution_id"], result=result)
        return runtime.get_execution(execution["execution_id"])
    finally:
        db.close()


def _review_policy_command(args):
    import sqlite3
    from ..research.service import ResearchService
    path = (args.workspace / "research.db").resolve()
    if not path.is_file():
        raise FrameworkError("workspace_missing", "Policy changes require an existing research workspace")
    if args.command == "review-policy-preview":
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            return ResearchService(conn).review_policy_preview(args.policy_version,
                author_review_routing=args.author_review_routing, rubric_policy=args.rubric_policy)
    from ..execution.service import RuntimeService, TERMINAL
    from ..execution.context import execution_scope
    preview = json.loads(args.preview_file.read_text(encoding="utf-8"))
    db = Database(path)
    try:
        service, runtime = ResearchService(db.conn), RuntimeService(db.conn)
        runtime.initialize()
        command = {"kind": "research_policy_change", "preview": preview}
        from .research_rounds import active_id
        round_id = preview.get('rubric_round_id', active_id(db.conn))
        execution = runtime.submit(command, idempotency_key=args.idempotency_key, source="cli", actor="user",
                                   budget_microusd=0, config={"mode": "local", **({'round_id': round_id} if round_id else {})})
        if execution["status"] in TERMINAL:
            return execution
        try:
            with execution_scope(db, kind="research_policy_change", execution_id=execution["execution_id"]):
                result = service.apply_review_policy(preview, idempotency_key=args.idempotency_key,
                    execution_context={"source": "cli", "actor": "user", "execution_id": execution["execution_id"],
                                       **({'round_id': round_id} if round_id else {})})
                runtime.finish(execution["execution_id"], result=result)
        except Exception as error:
            runtime.finish(execution["execution_id"], "failed", error=error)
            raise
        return runtime.get_execution(execution["execution_id"])
    finally:
        db.close()


def _review_recover(args):
    from ..research.service import ResearchService
    from ..research.reviews import recover_bundle
    from ..execution.service import RuntimeService, TERMINAL
    from ..execution.context import execution_scope
    path = (args.workspace / "research.db").resolve()
    if not path.is_file():
        raise FrameworkError("workspace_missing", "Review recovery requires an existing research workspace")
    db = Database(path)
    try:
        service, runtime = ResearchService(db.conn), RuntimeService(db.conn)
        service.recovery_target(args.bundle, args.expected_binding_fingerprint)
        runtime.initialize()
        command = {"kind": "research_review_recovery", "bundle_id": args.bundle,
                   "expected_binding_fingerprint": args.expected_binding_fingerprint}
        execution = runtime.submit(command, idempotency_key=args.idempotency_key, source="cli", actor="user",
                                   budget_microusd=0, config={"mode": "recovery"})
        if execution["status"] in TERMINAL:
            return execution
        with execution_scope(db, kind="research_review_recovery", execution_id=execution["execution_id"]):
            try:
                result = recover_bundle(db, args.bundle)
                runtime.finish(execution["execution_id"], result=result)
            except Exception as error:
                runtime.finish(execution["execution_id"], "waiting", error=error)
                raise
        return runtime.get_execution(execution["execution_id"])
    finally:
        db.close()


def _research_round_command(args):
    import sqlite3
    from .research_rounds import preview, start
    path = (args.workspace / 'research.db').resolve()
    if not path.is_file():
        raise FrameworkError('workspace_missing', 'A round requires the existing Topic database')
    if args.command == 'research-round-preview':
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            return preview(conn, json.loads(args.request_file.read_text(encoding='utf-8')))
    from ..execution.service import RuntimeService, TERMINAL
    from ..execution.context import execution_scope
    proposed = json.loads(args.preview_file.read_text(encoding='utf-8'))
    db = Database(path)
    try:
        runtime = RuntimeService(db.conn)
        runtime.initialize()
        execution = runtime.submit({'kind':'research_round_start','preview_id':proposed['preview_id']},
            idempotency_key=args.idempotency_key, source='cli', actor='user', budget_microusd=0, config={'mode':'local'})
        if execution['status'] in TERMINAL:
            return execution.get('result') or execution
        with execution_scope(db, kind='research_round_start', execution_id=execution['execution_id']):
            result = start(db.conn, proposed, idempotency_key=args.idempotency_key,
                execution_context={'source':'cli','actor':'user','execution_id':execution['execution_id']})
            runtime.finish(execution['execution_id'], result=result)
        return result
    finally:
        db.close()


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == 'deliver':
            from .delivery import export
            result = export(args.workspace, args.output, policy_run_id=args.run)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command in {'research-round-preview', 'research-round-start'}:
            result = _research_round_command(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get('applicable', False) else 1
        if args.command in {'preparation-policy-preview', 'preparation-policy-adopt'}:
            import sqlite3
            from ..experiments.responsibility import adoption_preview, adopt
            path = (args.workspace / 'research.db').resolve()
            with sqlite3.connect(path.as_uri() + ('?mode=ro' if args.command.endswith('preview') else '?mode=rw'), uri=True) as conn:
                conn.row_factory = sqlite3.Row
                if args.command.endswith('preview'):
                    conn.execute('PRAGMA query_only=ON')
                    result = adoption_preview(conn,args.execution_id,args.request_id)
                else:
                    result = adopt(conn,args.execution_id,args.request_id,expected_preview_id=args.expected_preview_id,
                        expected_control_revision=args.expected_control_revision,idempotency_key=args.idempotency_key,reason=args.reason)
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 0
        if args.command in {"technical-recovery-preview", "technical-recover", "model-recovery-preview", "model-recover"}:
            import sqlite3
            if args.command.startswith('model-'):
                from ..execution.model_recovery import preview, apply
            else:
                from .technical_recovery import preview, apply
            path = (args.workspace / "research.db").resolve()
            options = {'policy': args.evidence_search_policy} if args.command.startswith('technical-') else {}
            # No constructor/schema initialization: this command requires an
            # existing execution and changes only its verified control records.
            with sqlite3.connect(path.as_uri() + ("?mode=ro" if args.command.endswith("preview") else "?mode=rw"), uri=True) as conn:
                conn.row_factory = sqlite3.Row
                if args.command.endswith("preview"):
                    conn.execute("PRAGMA query_only=ON")
                    result = preview(conn, args.execution_id, **options)
                else:
                    result = apply(conn, args.execution_id, expected_preview_id=args.expected_preview_id,
                        expected_control_revision=args.expected_control_revision, idempotency_key=args.idempotency_key,
                        reason=args.reason, actor="user", **options)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("applicable") else 1
        if args.command in {"plan-authorization-preview", "preparation-authorization-preview"}:
            import sqlite3
            from .science import PolicyScienceService
            path = (args.workspace / "research.db").resolve()
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                if args.command == "preparation-authorization-preview":
                    result = PolicyScienceService(conn).preparation_authorization_preview(
                        expected_mandate_version=args.mandate_version, expected_plan_version=args.plan_version)
                else:
                    result = PolicyScienceService(conn).plan_authorization_preview(
                        expected_mandate_version=args.mandate_version, expected_proposal_version=args.proposal_version)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "review-recover":
            result = _review_recover(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "completed" else 1
        if args.command in {"review-policy-preview", "review-policy-apply"}:
            result = _review_policy_command(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("applicable", result.get("status") == "completed") else 1
        if args.command in {"output-recovery-preview", "output-recover"}:
            result = _output_recovery(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] in {"ready", "completed"} else 1
        if args.command == "audit-recovery-preview":
            import sqlite3
            from .audit_recovery import preview_recovery
            path = (args.workspace / "research.db").resolve()
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                result = preview_recovery(conn, args.step)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "bootstrap":
            from .bootstrap import bootstrap
            from .runtime import load_profile
            result = bootstrap(args.root, args.topic, files=list(args.file) or None,
                               user_constraints=tuple(args.constraint), out_of_scope=tuple(args.out_of_scope),
                               scope_rq_ids=tuple(args.scope_rq_ids) or None,
                               planner_profile=load_profile(args.planner_model_config) if args.planner_model_config else None,
                               audit_profile=load_profile(args.audit_model_config) if args.audit_model_config else None,
                               budget_microusd=args.budget_microusd,
                               min_papers=args.min_papers, max_papers=args.max_papers,
                               mode=args.mode, idempotency_key=args.idempotency_key,
                               execution_id=args.execution_id, resume=args.resume,
                               require_supplementary_search=args.require_supplementary_search,
                               scope_guidance_version=args.scope_guidance_version,
                               startup_contract_version=args.startup_contract_version,
                               control_cost_policy=(json.loads(args.control_cost_policy.read_text()) if args.control_cost_policy else None),
                               idea_portfolio=(json.loads(args.idea_portfolio_config.read_text(encoding="utf-8"))
                                               if args.idea_portfolio_config else None))
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0 if result["status"] == "bootstrapped" else 1
        if args.command in {"plan", "state"}:
            print(json.dumps(plan(args.workspace), ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        if args.command in {"pause", "cancel", "stop"}:
            print(json.dumps(set_status(args.workspace, args.run,
                                        {"pause": "paused", "cancel": "cancelled", "stop": "stopped"}[args.command]),
                             ensure_ascii=False, indent=2))
            return 0
        if args.command == "budget":
            from .budget import grant
            print(json.dumps(grant(args.workspace, args.run, args.amount_microusd,
                                   actor=args.actor, reason=args.reason), ensure_ascii=False, indent=2))
            return 0
        if args.command == "runs":
            db = Database(args.workspace / "research.db")
            rows = [dict(row) for row in db.fetchall("SELECT policy_run_id,status,mode,started_at,ended_at "
                                                     "FROM policy_runs ORDER BY rowid DESC LIMIT 20")]
            db.close()
            print(json.dumps({"runs": rows}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "show":
            db = Database(args.workspace / "research.db")
            run = db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (args.run,))
            steps = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? "
                                                      "ORDER BY step", (args.run,))]
            db.close()
            print(json.dumps({"run": dict(run) if run else None, "steps": steps}, ensure_ascii=False,
                             indent=2, default=str))
            return 0
        if args.command == "run":
            if args.recover_audit_step and not args.continuation_from:
                raise FrameworkError("audit_recovery_origin_invalid", "Audit recovery needs its explicit failed predecessor")
            config = {key: ([str(item) for item in value] if isinstance(value, list) else
                            str(value) if isinstance(value, Path) else value)
                      for key, value in vars(args).items() if key not in {"command", "workspace"}}
            if args.idea_portfolio_config:
                config["idea_portfolio"] = json.loads(
                    args.idea_portfolio_config.read_text(encoding="utf-8")
                )
            for name in ('control_cost_policy', 'validation_checkpoints'):
                path = getattr(args, name)
                if path:
                    config[name] = json.loads(path.read_text())
            execution_id = None
            if args.round_id and not args.resume:
                import sqlite3
                from .research_rounds import get, active_id, effective_policy
                with sqlite3.connect((args.workspace / 'research.db').resolve().as_uri()+'?mode=ro', uri=True) as conn:
                    conn.row_factory = sqlite3.Row
                    conn.execute('PRAGMA query_only=ON')
                    round_record = get(conn, args.round_id)
                    if not round_record or active_id(conn) != args.round_id:
                        raise FrameworkError('research_round_invalid', 'Select an existing active round')
                    policy = effective_policy(conn, args.round_id)
                config.update(round_id=args.round_id, evidence_search_policy=policy,
                    authorization_scope='research_plan', research_tree={'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'},
                    retained_billing_liabilities=round_record.get('retained_billing_liabilities'))
            if args.continuation_from:
                if args.resume:
                    raise FrameworkError("continuation_conflict", "Choose original-run resume or a new engineering continuation")
                from ..execution.service import RuntimeService
                memory = Database(args.workspace / "research.db")
                try:
                    previous = RuntimeService(memory.conn).get_execution(args.continuation_from)
                    if (not previous or previous["command"].get("kind") != "policy" or previous["status"] != "failed"
                            or previous["desired_control"] != "run" or (previous.get("worker") or {}).get("lease_valid")):
                        raise FrameworkError("continuation_conflict", "Predecessor must be an inactive engineering failure with no user pause/stop")
                    for child in memory.fetchall("SELECT execution_id,config_json FROM execution_state"):
                        if json.loads(child["config_json"]).get("engineering_predecessor_execution_id") == previous["execution_id"]:
                            raise FrameworkError("continuation_exists", "Use the existing continuation identity: " + child["execution_id"])
                    config["engineering_predecessor_execution_id"] = previous["execution_id"]
                    if previous["config"].get("source_selection_policy") is not None:
                        config["source_selection_policy"] = previous["config"]["source_selection_policy"]
                    if args.recover_audit_step:
                        from .audit_recovery import preview_recovery
                        recovered = preview_recovery(memory.conn, args.recover_audit_step)
                        if recovered["source_execution_id"] != previous["execution_id"] or recovered["mode"] != args.mode:
                            raise FrameworkError("audit_recovery_origin_invalid", "The audit step belongs to a different execution or mode")
                        if recovered["existing_continuation"]:
                            raise FrameworkError("audit_recovery_consumed", "Use the saved continuation instead of creating another")
                finally:
                    memory.close()
            if args.resume:
                from ..execution.service import RuntimeService
                memory = Database(args.workspace / "research.db")
                try:
                    row = memory.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (args.resume,))
                    if row is None or not row["execution_id"]:
                        raise FrameworkError("legacy_execution_unbound", "Resume needs an R2 execution root")
                    service = RuntimeService(memory.conn)
                    previous = service.get_execution(row["execution_id"])
                    config = previous["config"]
                    execution_id = row["execution_id"]
                    if previous["status"] in {"paused", "waiting"}:
                        import uuid
                        service.control(execution_id, "resume", expected_control_revision=previous["control_revision"],
                                        idempotency_key="policy-resume-" + uuid.uuid4().hex,
                                        reason="Explicit CLI resume")
                finally:
                    memory.close()
            runtime = build_runtime(args.workspace, config)
            try:
                result = PolicyLoop(args.workspace, runtime.policy, runtime.dispatcher, mode=args.mode,
                                    budget_microusd=args.budget_microusd,
                                    allow_new_version=args.allow_new_version, execute=args.execute,
                                    audit_model=runtime.audit, run_id=args.resume, config=runtime.config,
                                    execution_id=execution_id).run()
            finally:
                runtime.close()
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0 if result["status"] in {"done", "dry_run", "checkpoint", "design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "inconclusive"} else 1
        if args.command == "downstream-export":
            from ..experiments.downstream_handoff import export_handoff
            res = export_handoff(args.workspace, args.output, target_version_id=args.target_version)
            print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return 0
        if args.command == "downstream-feedback":
            from ..experiments.downstream_handoff import ingest_feedback_cli
            res = ingest_feedback_cli(args.workspace, args.feedback_file, idempotency_key=args.idempotency_key, actor=args.actor)
            print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return 0
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "policy_error", "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 1
