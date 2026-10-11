"""The standalone native Agent command. Importing it performs no external work."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
from . import runtime
from .store_v2 import StateRef, StateStoreError


def _audit_progress(record):
    print(json.dumps(dict(audit_progress=record), ensure_ascii=False), file=sys.stderr, flush=True)


def parser():
    result = argparse.ArgumentParser(prog='edara-agent',description='原生 Stage 0–3 研究、恢复与审计')
    commands = result.add_subparsers(dest='command',required=True)
    def add_read_command(command, *, export=False):
        command.add_argument('--run-dir', required=True, type=Path)
        command.add_argument('--state-ref', help='完整 StateRef JSON；未指定时使用当前状态')
        if export:
            command.add_argument('--output', required=True, type=Path)
            command.add_argument('--paper-output', type=Path,
                                 help='同时生成证据绑定的最小 LaTeX 草稿包')

    probe = commands.add_parser('probe-resources', help='探测本机和 D 盘实验资源')
    probe.add_argument('--resource-root', type=Path, default=Path('D:/E-DARA-local/resources'))
    probe.add_argument('--output', type=Path, help='保存资源摘要 JSON')
    preflight = commands.add_parser('preflight', help='在启动或恢复前检查正式执行资源')
    preflight.add_argument('--resource-root', type=Path, default=Path('D:/E-DARA-local/resources'))
    preflight.add_argument('--summary', type=Path, help='使用已保存的资源摘要 JSON')
    preflight.add_argument('--config', type=Path, help='可选运行配置；用于检查冻结 campaign 是否存在')
    preflight.add_argument('--output', type=Path, help='保存预检结果 JSON')
    rebuild = commands.add_parser('rebuild-index', help='重建历史运行的检索索引')
    add_read_command(rebuild)
    rebuild.add_argument('--role', choices=['policy','proposer','scientific_reviewer'], default='policy')

    research = commands.add_parser('research', help='原始 Topic 主入口；使用唯一权威 StateStore')
    research_commands = research.add_subparsers(dest='research_command', required=True)
    from .resource_cli import add_parsers
    add_parsers(research_commands)
    from .batch import add_parsers as add_batch_parsers
    add_batch_parsers(research_commands)
    research_run = research_commands.add_parser('run', help='从原始 topic 创建新的 run')
    research_run.add_argument('--topic', required=True, type=Path)
    research_run.add_argument('--config', required=True, type=Path)
    research_run.add_argument('--reference', action='append', default=[],
                              help='未核验研究线索 URL；可重复提供')
    research_run.add_argument('--run-dir', required=True, type=Path)
    research_run.add_argument('--until', choices=['design_ready'])
    research_resume = research_commands.add_parser('resume', help='验证完整历史后恢复 run')
    research_resume.add_argument('--run-dir', required=True, type=Path)
    research_resume.add_argument('--until', choices=['design_ready'])
    research_resume.add_argument('--audit-cache-dir', type=Path,
        help='兼容旧参数；默认原目录恢复不使用审计缓存，完整检查请用 research audit')
    recovery = research_commands.add_parser('recovery', help='Explicit bounded research-call recovery authorization')
    recovery_commands = recovery.add_subparsers(dest='recovery_command', required=True)
    enable = recovery_commands.add_parser('enable')
    enable.add_argument('--run-dir', required=True, type=Path)
    enable.add_argument('--expected-state-ref', required=True)
    enable.add_argument('--reason', required=True)
    capacity = research_commands.add_parser('model-capacity', help='Explicit branch-local model capacity and development quota policy')
    capacity_commands = capacity.add_subparsers(dest='capacity_command', required=True)
    for name in ('preview', 'apply'):
        command = capacity_commands.add_parser(name)
        command.add_argument('--run-dir', required=True, type=Path)
        if name == 'preview':
            command.add_argument('--profile', required=True, type=Path)
            command.add_argument('--output', required=True, type=Path)
        else:
            command.add_argument('--preview', required=True, type=Path)
            command.add_argument('--expected-state-ref', required=True)
            command.add_argument('--reason', required=True)
            command.add_argument('--audit-cache-dir', type=Path,
                help='显式信任的本机审计缓存目录；未指定时完整审计后写入授权')
    budget_policy = research_commands.add_parser('budget-policy', help='Bind the authorized shared monetary policy without resetting charges')
    budget_policy.add_argument('--run-dir', required=True, type=Path)
    budget_policy.add_argument('--expected-state-ref', required=True)
    budget_policy.add_argument('--expected-receipt-sha256', required=True)
    budget_policy.add_argument('--reason', required=True)
    stage = research_commands.add_parser('stage', help='Release one reviewed design boundary')
    stage_commands = stage.add_subparsers(dest='stage_command', required=True)
    release = stage_commands.add_parser('release')
    release.add_argument('--run-dir', required=True, type=Path)
    release.add_argument('--execution-card-sha256', required=True)
    release.add_argument('--expected-state-ref', required=True)
    release.add_argument('--reason', required=True)
    evaluation = research_commands.add_parser('pair-evaluation', help='Frozen paused Jev comparison; no scientific Gate writes')
    evaluation.add_argument('evaluation_command', choices=['prepare', 'authorize-limits', 'execute', 'replay', 'close'])
    evaluation.add_argument('--run-dir', required=True, type=Path)
    evaluation.add_argument('--protocol', required=True, type=Path)
    evaluation.add_argument('--output', required=True, type=Path)
    evaluation.add_argument('--reason')
    evaluation.add_argument('--network-limit', type=int)
    evaluation.add_argument('--comparison-limit-microusd', type=int)
    evaluation.add_argument('--expected-state-ref')
    continuation = research_commands.add_parser('work-continuation', help='Append budget-bound work or request recovery allowance')
    continuation.add_argument('continuation_command', choices=['preview', 'apply', 'recover', 'review-preview', 'review-apply', 'trial-close-preview', 'trial-close-apply', 'review-cycle-preview', 'review-cycle-apply', 'method-document-preview', 'method-document-apply', 'review-citation-preview', 'review-citation-apply', 'review-reasoning-preview', 'review-reasoning-apply', 'review-formal-preview', 'review-formal-apply', 'review-round-close-preview', 'review-round-close-apply', 'review-preflight-close-preview', 'review-preflight-close-apply', 'review-missing-preview', 'review-missing-apply'])
    continuation.add_argument('--run-dir', required=True, type=Path)
    continuation.add_argument('--input', type=Path)
    continuation.add_argument('--output', required=True, type=Path)
    continuation.add_argument('--expected-state-ref')
    continuation.add_argument('--call-id')
    continuation.add_argument('--stream', action='store_true', help='Authorize delivery-only streaming for one exhausted header-timeout recovery')
    continuation.add_argument('--double-response-timeout', action='store_true', help='Authorize one bounded deadline doubling after a streaming total timeout')
    continuation.add_argument('--reason')
    research_pause = research_commands.add_parser('pause', help='在当前响应落盘后暂停后台研究')
    research_pause.add_argument('--run-dir', required=True, type=Path)
    research_pause.add_argument('--reason', required=True)
    checkpoint = research_commands.add_parser('checkpoint', help='稳定阶段检查点与跨版本继续')
    checkpoint_commands = checkpoint.add_subparsers(dest='checkpoint_command', required=True)
    for name in ('list', 'changes', 'preview', 'restore'):
        command = checkpoint_commands.add_parser(name)
        command.add_argument('--run-dir', required=True, type=Path)
        if name in ('changes', 'preview'):
            command.add_argument('--output', required=True, type=Path)
        if name == 'preview':
            command.add_argument('--changes', required=True, type=Path)
            command.add_argument('--checkpoint')
            command.add_argument('--context-wire-encoding', choices=['utf8-structured/v1', 'utf8-readable-first/v1'],
                help='显式 Evidence 恢复：保留源尾部失败和原 campaign 额度，绑定新的无损编码')
        if name == 'restore':
            command.add_argument('--preview', required=True, type=Path)
            command.add_argument('--output', required=True, type=Path)
    repair = research_commands.add_parser('repair', help='Audited engineering repair continuation')
    repair_commands = repair.add_subparsers(dest='repair_command', required=True)
    for name in ('preview', 'apply'):
        command = repair_commands.add_parser(name)
        command.add_argument('--run-dir', required=True, type=Path)
        command.add_argument('--output', required=True, type=Path)
        if name == 'preview':
            command.add_argument('--changes', required=True, type=Path)
            command.add_argument('--reason', required=True)
            command.add_argument('--work-policy', choices=['budget_and_progress', 'budget_and_progress_full_input'])
            command.add_argument('--context-wire-encoding', choices=['utf8-structured/v1','utf8-readable-first/v1'])
        else:
            command.add_argument('--preview', required=True, type=Path)
            command.add_argument('--expected-state-ref', required=True)
            command.add_argument('--audit-cache-dir', type=Path,
                help='显式信任的本机审计缓存目录；完整审计成功后保存可复用前缀')
    research_status = research_commands.add_parser('status', help='快速读取指定状态；不代表完整审计')
    add_read_command(research_status)
    research_status.add_argument('--watch', action='store_true')
    research_status.add_argument('--interval', type=float, default=5)
    research_status.add_argument('--format', choices=['text','json'], default='text')
    research_audit = research_commands.add_parser('audit', help='完整审计 run')
    add_read_command(research_audit)
    research_export = research_commands.add_parser('export', help='导出指定状态的 run 材料')
    add_read_command(research_export, export=True)
    for name in ('history', 'diff', 'explain'):
        command = research_commands.add_parser(name)
        add_read_command(command)
        command.add_argument('--format', choices=('json', 'text'), default='json')
        if name == 'diff':
            command.add_argument('--from-ref', required=True, help='起始 StateRef JSON')
        if name == 'explain':
            command.add_argument('--artifact', required=True, help='已提交产物 SHA-256')

    revision = research_commands.add_parser('revision', help='预览或提交局部修订')
    revision_commands = revision.add_subparsers(dest='revision_command', required=True)
    for name in ('preview', 'apply'):
        command = revision_commands.add_parser(name)
        command.add_argument('--run-dir', required=True, type=Path)
        command.add_argument('--artifact', required=True, help='目标产物 SHA-256')
        command.add_argument('--instructions', required=True)
        command.add_argument('--execution', help='存在多个生产记录时指定 invocation_id')
        command.add_argument('--preparation-review', help='准备诊断绑定的已完成 Review invocation_id；保留未完成父修订')
        command.add_argument('--format', choices=('json', 'text'), default='json')
        if name == 'apply':
            command.add_argument('--expected-state-ref', required=True, help='预览时的完整 StateRef JSON')

    recover_unknown = commands.add_parser(
        'recover-unknown-model-call',
        help='显式授权为无响应的 dispatched 模型调用创建一次同输入替代调用',
    )
    recover_unknown.add_argument('--run-dir', required=True, type=Path)
    recover_unknown.add_argument('--call-id', required=True)
    recover_unknown.add_argument('--reason', required=True)
    recover_unknown.add_argument('--expected-state-sha256', required=True)
    return result


def execute(args):
    from .run_control import run_status
    from .runtime_config import load_config
    from .runtime_export import export_payload, export_run
    action = args.command
    if args.command == 'research':
        action = getattr(args, f'{args.command}_command')
    if action == 'batch':
        from .batch import handle
        return handle(args)
    if action == 'status' and getattr(args, 'watch', False):
        from .status_watch import watch
        return watch(args.run_dir, interval=args.interval, json_output=args.format == 'json')
    if action in {'resources', 'requests', 'preparation'}:
        from .resource_cli import handle
        return handle(args)
    if action == 'pair-evaluation':
        from . import evidence_pair_evaluation as evaluation
        from edara.artifacts import atomic_write_json
        applying = args.evaluation_command in {'execute', 'authorize-limits', 'close'}
        # Use the existing in-place resume checks; research audit remains explicit.
        with runtime.open_store(args.run_dir, writable=applying, audit_on_open=False) as store:
            protocol = json.loads(args.protocol.read_bytes())
            if args.evaluation_command == 'close':
                from .evaluation_closure import close
                result = close(store, evaluation.digest(protocol), expected_state_ref=json.loads(args.expected_state_ref),
                               reason=args.reason, created_at=runtime.now())
            elif args.evaluation_command == 'authorize-limits':
                result = evaluation.apply_limits(store,network_limit=args.network_limit,
                    comparison_limit=args.comparison_limit_microusd,expected_state=json.loads(args.expected_state_ref),
                    reason=args.reason,created_at=runtime.now())
            elif args.evaluation_command == 'prepare':
                result = evaluation.preview(store.view(), protocol)
            else:
                if applying and not args.reason:
                    raise StateStoreError('Evaluation execution requires an explicit authorization reason.')
                result = evaluation.execute(store, protocol, replay_only=not applying, reason=args.reason)
            atomic_write_json(args.output, result)
            return result, 0
    if action == 'work-continuation':
        from . import work_continuation as continuation
        from edara.artifacts import atomic_write_json
        with runtime.open_store(args.run_dir, writable=args.continuation_command not in {'preview', 'review-preview', 'trial-close-preview', 'review-cycle-preview', 'method-document-preview', 'review-citation-preview', 'review-reasoning-preview', 'review-formal-preview', 'review-round-close-preview', 'review-preflight-close-preview', 'review-missing-preview'}, audit_on_open=False) as store:
            if args.continuation_command in {'review-missing-preview', 'review-missing-apply'}:
                from . import review_missing_recovery, review_reasoning_recovery
                value=json.loads(args.input.read_bytes())
                result=(review_missing_recovery.preview(store.view(),value['invocation_id'],value['phase'])
                    if args.continuation_command=='review-missing-preview' else
                    review_reasoning_recovery.apply(store,value,reason=args.reason,created_at=runtime.now()))
            elif args.continuation_command in {'review-round-close-preview', 'review-round-close-apply', 'review-preflight-close-preview', 'review-preflight-close-apply'}:
                from . import review_round_closure
                value=json.loads(args.input.read_bytes())
                result=(review_round_closure.preview(store.view(),value['invocation_id'],**({'preflight':True} if args.continuation_command=='review-preflight-close-preview' else {}))
                    if args.continuation_command in {'review-round-close-preview','review-preflight-close-preview'} else
                    review_round_closure.apply(store,value,reason=args.reason,created_at=runtime.now()))
            elif args.continuation_command in {'review-formal-preview', 'review-formal-apply'}:
                from . import review_formal_recovery
                value=json.loads(args.input.read_bytes())
                result=(review_formal_recovery.preview(store.view(),value['invocation_id'],value['phase'])
                    if args.continuation_command=='review-formal-preview' else
                    review_formal_recovery.apply(store,value,reason=args.reason,created_at=runtime.now()))
            elif args.continuation_command in {'review-reasoning-preview', 'review-reasoning-apply'}:
                from . import review_reasoning_recovery
                value=json.loads(args.input.read_bytes())
                result=(review_reasoning_recovery.preview(store.view(),value['invocation_id'],value['phase'],value['proof_call_id'])
                    if args.continuation_command=='review-reasoning-preview' else
                    review_reasoning_recovery.apply(store,value,reason=args.reason,created_at=runtime.now()))
            elif args.continuation_command in {'review-citation-preview', 'review-citation-apply'}:
                from . import review_citation_recovery
                value = json.loads(args.input.read_bytes())
                result = (review_citation_recovery.preview(store.view(), value['invocation_id'], value['phase'])
                    if args.continuation_command == 'review-citation-preview' else
                    review_citation_recovery.apply(store, value, reason=args.reason, created_at=runtime.now()))
            elif args.continuation_command in {'method-document-preview', 'method-document-apply'}:
                from . import method_document_recovery
                value = json.loads(args.input.read_bytes())
                result = (method_document_recovery.preview(store.view(), value['invocation_id'])
                    if args.continuation_command == 'method-document-preview' else
                    method_document_recovery.apply(store, value, reason=args.reason, created_at=runtime.now()))
            elif args.continuation_command in {'review-cycle-preview', 'review-cycle-apply'}:
                from . import review_cycle
                result = (review_cycle.preview(store.view()) if args.continuation_command == 'review-cycle-preview' else
                    review_cycle.apply(store, json.loads(args.input.read_bytes()), reason=args.reason, created_at=runtime.now()))
            elif args.continuation_command in {'review-preview', 'review-apply'}:
                from . import review_handoff
                value = json.loads(args.input.read_bytes())
                result = (review_handoff.preview(store.view(), value['invocation_id']) if args.continuation_command == 'review-preview' else
                    review_handoff.apply(store, value, reason=args.reason, created_at=runtime.now()))
            elif args.continuation_command in {'trial-close-preview', 'trial-close-apply'}:
                from . import review_trial_closure
                value = json.loads(args.input.read_bytes())
                result = (review_trial_closure.preview(store.view(), value['invocation_id'],
                    target=value['target'], instructions=value['instructions'], execution_id=value.get('execution_id'))
                    if args.continuation_command == 'trial-close-preview' else
                    review_trial_closure.apply(store, value, reason=args.reason, created_at=runtime.now()))
            elif args.continuation_command == 'recover':
                result = continuation.extend_recovery(store, args.call_id, expected_state_ref=json.loads(args.expected_state_ref), reason=args.reason, created_at=runtime.now(), stream=args.stream, double_response_timeout=args.double_response_timeout)
            elif args.continuation_command == 'apply':
                result = continuation.apply(store, json.loads(args.input.read_bytes()), reason=args.reason, created_at=runtime.now())
            else:
                result = continuation.preview(store.view(), json.loads(args.input.read_bytes()))
            atomic_write_json(args.output, result)
            return result, 0
    if action == 'model-capacity':
        from . import model_capacity
        from edara.artifacts import atomic_write_json
        applying = args.capacity_command == 'apply'
        with runtime.open_store(args.run_dir, writable=applying, audit_on_open=applying,
                audit_cache_dir=args.audit_cache_dir if applying else None,
                audit_progress=_audit_progress if applying else None) as store:
            if applying:
                result = model_capacity.apply(store, json.loads(args.preview.read_bytes()),
                    expected_state_ref=json.loads(args.expected_state_ref), reason=args.reason, created_at=runtime.now())
            else:
                result = model_capacity.preview(store.view(), json.loads(args.profile.read_bytes()))
                atomic_write_json(args.output, result)
            return result, 0
    if action == 'budget-policy':
        from .model_capacity import cost_only
        from .campaign_pricing import amend_usd_quota_policy
        with runtime.open_store(args.run_dir, audit_on_open=False) as store:
            if StateRef.parse(json.loads(args.expected_state_ref)) != store.head() or not cost_only(store.view()):
                raise StateStoreError('Shared budget policy requires the exact authorized capacity state.')
            config = runtime.stored_config(store)
            result = amend_usd_quota_policy(config['campaign'],
                expected_receipt_sha256=args.expected_receipt_sha256, reason=args.reason)
            return dict(amendment=result, state_ref=store.head().as_dict(), automatic_dispatch=False), 0
    if action in {'recovery', 'stage'}:
        with runtime.open_store(args.run_dir, writable=True) as store:
            expected = StateRef.parse(json.loads(args.expected_state_ref))
            if expected != store.head():
                raise StateStoreError('Run state changed before control authorization.')
            if action == 'recovery':
                from .model_recovery import enable_recovery
                result = enable_recovery(store, reason=args.reason,
                    expected_state_sha256=expected.sha256, created_at=runtime.now())
            else:
                from contextlib import nullcontext
                from .stage_boundary import release
                from .campaign_budget import CampaignLedger, policy_extends
                from .stage_checkpoints import execution_scope, ancestor_scopes
                config = runtime.stored_config(store)
                ledger_scope = (nullcontext(None) if config.get('campaign') is None else
                    CampaignLedger(config['campaign'], scope_id=execution_scope(store.view()),
                        ancestor_scopes=ancestor_scopes(store.view()),
                        response_model_exception=config.get('response_model_exception')))
                with ledger_scope as ledger:
                    if ledger is not None and not policy_extends(config['billing_policy'], ledger.receipt()['policy']):
                        raise StateStoreError('Run billing policy differs from its frozen campaign.')
                    result = release(store, execution_card_sha256=args.execution_card_sha256,
                        expected_state_ref=expected, created_at=runtime.now(), reason=args.reason,
                        budget_ledger=ledger)
            return result, 0
    if action == 'pause':
        from .cooperative_pause import request_pause
        with runtime.open_store(args.run_dir, audit_on_open=False) as store:
            return request_pause(args.run_dir, run_id=store.run_id, reason=args.reason), 0
    if action == 'repair':
        from . import engineering_repair, stage_checkpoints
        from edara.artifacts import atomic_write_json
        with stage_checkpoints.open_checkpoint_source(args.run_dir) as store:
            if args.repair_command == 'preview':
                from .research_work_policy import POLICY, FULL_POLICY
                report = engineering_repair.preview(store, json.loads(args.changes.read_bytes()),
                    runtime.package_sources(), reason=args.reason,
                    work_policy=FULL_POLICY if args.work_policy == 'budget_and_progress_full_input' else POLICY if args.work_policy else None, wire_encoding=args.context_wire_encoding)
                atomic_write_json(args.output, report)
                return report, 0
            expected = StateRef.parse(json.loads(args.expected_state_ref))
            if expected != store.head():
                raise StateStoreError('Source state changed before engineering repair.')
            return engineering_repair.apply(store, json.loads(args.preview.read_bytes()),
                args.output, created_at=runtime.now(), audit_cache_dir=args.audit_cache_dir,
                audit_progress=_audit_progress), 0
    if action == 'checkpoint':
        from . import stage_checkpoints as cp
        from edara.artifacts import atomic_write_json
        with cp.open_checkpoint_source(args.run_dir) as store:
            name = args.checkpoint_command
            if name == 'list':
                return {'checkpoints': cp.list_checkpoints(store)}, 0
            if name == 'changes':
                rows = cp.list_checkpoints(store)
                if not rows:
                    raise StateStoreError('No stable checkpoint exists.')
                report = cp.change_template(rows[-1]['sources'], runtime.package_sources())
            elif name == 'preview':
                report = cp.preview(store, json.loads(args.changes.read_bytes()), runtime.package_sources(),
                                    checkpoint_id=args.checkpoint, wire_encoding=args.context_wire_encoding)
            else:
                return cp.restore(store, json.loads(args.preview.read_bytes()), args.output,
                                  created_at=runtime.now()), 0
            atomic_write_json(args.output, report)
            return report, 0
    if args.command == 'probe-resources':
        from .environment_probe import probe_environment
        summary = probe_environment(resource_root=args.resource_root)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return summary, 0
    if args.command == 'preflight':
        from .environment_probe import probe_environment
        from .runtime_preflight import build_preflight, probe_experiment_image
        summary = (json.loads(args.summary.read_text(encoding='utf-8'))
                   if args.summary is not None else probe_environment(resource_root=args.resource_root))
        campaign_ready = None
        campaign_report = None
        experiment_probe = None
        experiment_error = None
        require_formal_executor = True
        config = {}
        if args.config is not None:
            config = json.loads(args.config.read_text(encoding='utf-8'))
            require_formal_executor = config.get('control', {}).get('target') not in {
                'evidence-prefix', 'proposal-prefix'}
            campaign_ready = config.get('campaign') is not None
            if campaign_ready:
                from .campaign_budget import read_campaign_report
                campaign_report = read_campaign_report(config['campaign'])
            if require_formal_executor:
                try:
                    experiment_probe = probe_experiment_image(config)
                except ValueError as error:
                    experiment_error = str(error)
        result = build_preflight(summary, campaign_ready=campaign_ready,
                                 require_formal_executor=require_formal_executor,
                                 model_call_recovery=config.get('model_call_recovery'),
                                 experiment_probe=experiment_probe)
        from ..pdf_process import parser_runtime_preflight
        parser_root = None
        if isinstance(config.get('parser'), dict):
            parser_root = Path(str(config['parser'].get('artifacts_path', '')))
        parser_probe = parser_runtime_preflight(parser_root)
        result['parser_worker'] = parser_probe
        if parser_probe.get('status') != 'available':
            result['status'] = 'resources_pending'
            result.setdefault('reasons', []).append('parser_worker_unavailable')
        if experiment_error is not None:
            result['status'] = 'resources_pending'
            result['reasons'].append('experiment_image_unavailable')
            result['experiment_image_error'] = experiment_error
        if args.config is not None and require_formal_executor:
            paper = config.get('paper')
            if isinstance(paper, dict):
                compiler = Path(str(paper.get('tectonic_executable', '')))
                if not compiler.is_file():
                    # PDF compilation is a terminal export capability.  It must
                    # be reported, but it must not block research/data
                    # collection that can already be completed and audited.
                    result.setdefault('warnings', []).append('paper_compiler_unavailable')
        if campaign_report is not None:
            result['campaign_report'] = campaign_report
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return result, 0 if result['status'] == 'ready' else 2
    if action in {'run','resume'}:
        if action == 'run':
            frozen = load_config(args.config, target=getattr(args, 'target', None))
            target = getattr(args, 'target', None) or frozen['control']['target']
            task = runtime.create_run(
                args.run_dir,
                topic_path=args.topic,
                config=frozen,
                target=target,
                reference_urls=args.reference,
                until=args.until,
            )
        else:
            if args.audit_cache_dir is not None:
                print('resume: in-place recovery; audit cache unused. Use research audit for full history.', file=sys.stderr)
            task = runtime.resume_run(
                args.run_dir, until=args.until,
                audit_cache_dir=args.audit_cache_dir, audit_progress=_audit_progress,
            )
        with task:
            try:
                from .cooperative_pause import interrupt_scope
                with interrupt_scope(args.run_dir, run_id=task.store.run_id) as stop_requested:
                    status = task.loop.run(clock=runtime.now,policy_model=task.policy,
                                           stop_requested=stop_requested)
            except KeyboardInterrupt:
                status = task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
            except Exception as error:
                status = task.loop.pause(
                    created_at=runtime.now(),
                    reason_code='engineering_failure',
                    diagnostic={'error_type': type(error).__name__, 'message': str(error)},
                )
                return status, 1
            ledger=getattr(task.policy.transport,'ledger',None)
            if hasattr(ledger,'report'):
                status['current_campaign_budget']=ledger.report()
            return status,0 if status['status']=='completed' else 2
    if args.command == 'recover-unknown-model-call':
        from .model_recovery import recover_unknown_dispatch
        with runtime.open_store(
            args.run_dir,
            writable=True,
        ) as store:
            replacement = recover_unknown_dispatch(
                store,
                args.call_id,
                reason=args.reason,
                expected_state_sha256=args.expected_state_sha256,
            )
            return {
                'status': 'recovered',
                'call_id': args.call_id,
                'replacement_call_id': replacement,
                'state_ref': store.head().as_dict(),
            }, 0
    if action == 'revision':
        from .research_revision import preview, apply
        writable = args.revision_command == 'apply'
        with runtime.open_store(args.run_dir, writable=writable, audit_on_open=writable) as store:
            options = dict(target=args.artifact, instructions=args.instructions, execution_id=args.execution)
            if args.preparation_review:
                from .preparation_revision import operator_preview, operator_apply
                preview, apply = operator_preview, operator_apply
                options['review_execution'] = args.preparation_review
            if writable:
                return apply(store, expected=StateRef.parse(json.loads(args.expected_state_ref)),
                             created_at=runtime.now(), **options), 0
            return preview(store.view(), **options), 0
    writable = action == 'rebuild-index'
    with runtime.open_store(args.run_dir, writable=writable,
                            audit_on_open=writable) as store:
        reference = StateRef.parse(json.loads(args.state_ref)) if getattr(args,'state_ref',None) else None
        if action in {'history', 'diff', 'explain'}:
            from .research_history import history_report, diff_report, explain_report
            if action == 'history':
                return history_report(store, reference), 0
            if action == 'diff':
                return diff_report(store, StateRef.parse(json.loads(args.from_ref)),
                                   reference or store.head()), 0
            return explain_report(store, args.artifact, reference), 0
        if action=='status':
            status=run_status(store.view(reference), fast=True)
            from .stage_checkpoints import execution_scope, continuations
            status['execution_branch_id'] = execution_scope(store.view(reference))
            status['checkpoint_continuations'] = continuations(store.view(reference))
            status['source_manifest_matches'] = store.view(reference).source_manifest == {
                'runtime_schema':'edara.agent-runtime/v1', 'package_sources':runtime.package_sources()}
            status['integrity_scope']='fixed_state_and_requested_objects; full_audit_not_run'
            binding=runtime.stored_config(store).get('campaign') if reference is None else None
            if binding is not None:
                from .campaign_budget import read_campaign_report
                status['current_campaign_budget']=read_campaign_report(binding)
            return status,0
        if action=='audit':
            result = store.verify()
            if reference is not None:
                historic = export_payload(store,reference=reference)
                result['historical_state'] = {k:historic[k] for k in ('state_ref','status','evidence','completion')}
            return result,0
        if action=='export':
            result = export_run(store,args.output,reference=reference)
            if args.paper_output is not None:
                from .paper_phase import export_accepted_paper
                result['paper'] = export_accepted_paper(
                    store,args.paper_output,reference=reference)
            return result,0
        if action != 'rebuild-index':
            raise StateStoreError('Unsupported research command.')
        from .research_memory import ResearchMemoryIndex
        from .research_memory_sources import DerivedMemorySources
        from .task_state import read_task_root
        context = runtime.create_context(runtime.stored_config(store))
        temporary = None
        try:
            import os
            import uuid
            view = store.view(reference)
            historical = reference is not None and reference != store.head()
            path = None if historical else store.root / 'indexes' / 'research.sqlite3'
            temporary = None if historical else path.with_name('rebuild-' + uuid.uuid4().hex + '.sqlite3')
            sources = DerivedMemorySources(temporary)
            try:
                sources.synchronize(view, chunk_spans=context.chunk_spans)
                index = ResearchMemoryIndex.from_sources(view, sources, role=args.role,
                    research_scope=read_task_root(view)['task_id'], encoder=context.encoder, mode=context.mode,
                    source_sha256s=set(sources.catalog()))
                result = dict(state_ref=view.state_ref.as_dict(),role=args.role,index_sha256=index.index_sha256,
                    mode=context.mode,path=None if historical else str(path),temporary=historical),0
            finally:
                sources.close()
            if temporary is not None:
                with temporary.open('r+b') as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
            return result
        finally:
            context.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def main(argv=None):
    from edara.errors import ArtifactValidationError
    args = parser().parse_args(argv)
    try:
        output,code = execute(args)
    except (StateStoreError,ArtifactValidationError,OSError,ValueError) as error:
        output,code = dict(status='failed',error_type=type(error).__name__,message=str(error)),1
    if getattr(args, 'format', 'json') == 'text':
        from .research_history import render_report
        print(render_report(output))
    else:
        print(json.dumps(output,ensure_ascii=True,sort_keys=True))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
