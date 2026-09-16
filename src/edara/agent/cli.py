"""The standalone native Agent command. Importing it performs no external work."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from . import runtime
from .store_v2 import StateRef, StateStoreError


def parser():
    result = argparse.ArgumentParser(prog='edara-agent',description='原生 Stage 0–3 研究、恢复与审计')
    commands = result.add_subparsers(dest='command',required=True)
    def add_run_command(command):
        command.add_argument('--target', required=True, choices=['evidence-prefix','proposal-prefix','exploratory-experiment'])
        command.add_argument('--topic', required=True, type=Path)
        command.add_argument('--config', required=True, type=Path)
        command.add_argument('--reference', action='append', default=[],
                             help='用户提供的论文、博客、项目或数据集 URL；只作为待核验线索保存')
        inputs = command.add_mutually_exclusive_group()
        inputs.add_argument('--basis', type=Path, help='探索实验的来源绑定材料 JSON')
        inputs.add_argument('--experiment-input', type=Path, help='来源完整的已评审实验设计输入包')
        command.add_argument('--run-dir', required=True, type=Path)

    def add_resume_command(command):
        command.add_argument('--run-dir', required=True, type=Path)
        command.add_argument(
            '--allow-source-update',
            action='store_true',
            help='工程修复后显式授权同一 run 使用更新源码并从失败点重试',
        )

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
    supply = commands.add_parser('supply-resource', help='把用户补充文件登记到暂停中的 run')
    supply.add_argument('--run-dir', required=True, type=Path)
    supply.add_argument('--execution-card-sha256', required=True)
    supply.add_argument('--asset-id', required=True)
    supply.add_argument('--file', required=True, type=Path)
    supply.add_argument('--source-note', required=True)
    run = commands.add_parser('run', help='兼容入口：按显式 target 保存或恢复历史运行')
    add_run_command(run)
    resume = commands.add_parser('resume', help='兼容入口：恢复历史运行')
    add_resume_command(resume)
    status = commands.add_parser('status', help='兼容入口：读取历史运行状态')
    add_read_command(status)
    audit = commands.add_parser('audit', help='兼容入口：审计历史运行')
    add_read_command(audit)
    export = commands.add_parser('export', help='兼容入口：导出历史运行材料')
    add_read_command(export, export=True)
    rebuild = commands.add_parser('rebuild-index', help='重建历史运行的检索索引')
    rebuild.add_argument('--run-dir', required=True, type=Path)
    rebuild.add_argument('--role', choices=['policy','proposer','scientific_reviewer'], default='policy')

    research = commands.add_parser('research', help='原始 Topic 主入口；使用审计权威和三份 Store')
    research_commands = research.add_subparsers(dest='research_command', required=True)
    research_run = research_commands.add_parser('run', help='从原始 topic 创建新的三 Store run')
    research_run.add_argument('--topic', required=True, type=Path)
    research_run.add_argument('--config', required=True, type=Path)
    research_run.add_argument('--reference', action='append', default=[],
                              help='未核验研究线索 URL；可重复提供')
    research_run.add_argument(
        '--checkpoint',
        type=Path,
        help='已验证研究前缀 checkpoint；只导入科学制品，不导入旧控制状态',
    )
    research_run.add_argument('--run-dir', required=True, type=Path)
    research_resume = research_commands.add_parser('resume', help='恢复三 Store run')
    research_resume.add_argument('--run-dir', required=True, type=Path)
    research_resume.add_argument(
        '--allow-source-update',
        action='store_true',
        help='工程修复后显式授权同一 run 使用更新源码并从失败点重试',
    )
    research_status = research_commands.add_parser('status', help='读取三 Store run 状态')
    add_read_command(research_status)
    research_audit = research_commands.add_parser('audit', help='审计三 Store run')
    add_read_command(research_audit)
    research_export = research_commands.add_parser('export', help='导出三 Store run 材料')
    add_read_command(research_export, export=True)

    legacy = commands.add_parser('legacy', help='显式进入历史 target 兼容路径')
    legacy_commands = legacy.add_subparsers(dest='legacy_command', required=True)
    legacy_run = legacy_commands.add_parser('run')
    add_run_command(legacy_run)
    legacy_resume = legacy_commands.add_parser('resume')
    add_resume_command(legacy_resume)
    legacy_status = legacy_commands.add_parser('status')
    add_read_command(legacy_status)
    legacy_audit = legacy_commands.add_parser('audit')
    add_read_command(legacy_audit)
    legacy_export = legacy_commands.add_parser('export')
    add_read_command(legacy_export, export=True)

    projection_status = commands.add_parser('projection-status', help='读取三份 Store 的 head manifest')
    projection_status.add_argument('--run-dir', required=True, type=Path)
    projection_rebuild = commands.add_parser('rebuild-projections', help='从审计 Store 重建科学与上下文投影')
    projection_rebuild.add_argument('--run-dir', required=True, type=Path)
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
    projected = False
    if args.command in {'research', 'legacy'}:
        action = getattr(args, f'{args.command}_command')
        projected = args.command == 'research'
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
        if args.config is not None:
            config = json.loads(args.config.read_text(encoding='utf-8'))
            campaign_ready = config.get('campaign') is not None
            if campaign_ready:
                from .campaign_budget import read_campaign_report
                campaign_report = read_campaign_report(config['campaign'])
            try:
                experiment_probe = probe_experiment_image(config)
            except ValueError as error:
                experiment_error = str(error)
        result = build_preflight(summary, campaign_ready=campaign_ready,
                                 experiment_probe=experiment_probe)
        if experiment_error is not None:
            result['status'] = 'resources_pending'
            result['reasons'].append('experiment_image_unavailable')
            result['experiment_image_error'] = experiment_error
        if args.config is not None:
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
                basis_path=getattr(args, 'basis', None),
                experiment_input_path=getattr(args, 'experiment_input', None),
                reference_urls=args.reference,
                projected=projected,
                checkpoint_path=getattr(args, 'checkpoint', None),
            )
        else:
            task = runtime.resume_run(
                args.run_dir,
                projected=projected,
                allow_source_update=getattr(args, 'allow_source_update', False),
            )
        with task:
            try:
                status = task.loop.run(clock=runtime.now,policy_model=task.policy)
            except KeyboardInterrupt:
                status = task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
            except Exception as error:
                status = task.loop.pause(
                    created_at=runtime.now(),
                    reason_code='engineering_failure',
                )
                status['engineering_failure'] = {
                    'error_type': type(error).__name__,
                    'message': str(error),
                }
                return status, 1
            ledger=getattr(task.policy.transport,'ledger',None)
            if hasattr(ledger,'report'):
                status['current_campaign_budget']=ledger.report()
            if task.projections is not None:
                status['projections'] = task.projections.status().as_dict()
            return status,0 if status['status']=='completed' else 2
    if args.command == 'projection-status':
        from .projection_store import open_projection_stores
        with runtime.open_store(args.run_dir) as store:
            try:
                science, context_projection = open_projection_stores(
                    args.run_dir, writable=False)
                from .projection_store import ProjectionCoordinator
                coordinator = ProjectionCoordinator(store, science, context_projection)
                try:
                    result = coordinator.status().as_dict()
                finally:
                    coordinator.close()
            except (StateStoreError, OSError) as error:
                result = {
                    'schema_version': 'edara.derived-projection/v1',
                    'audit_sequence': store.head().sequence,
                    'science_sequence': None,
                    'context_sequence': None,
                    'current': False,
                    'error': str(error),
                }
            result['audit_state_ref'] = store.head().as_dict()
            return result, 0 if result['current'] else 2
    if args.command == 'recover-unknown-model-call':
        from .model_recovery import recover_unknown_dispatch
        with runtime.open_store(
            args.run_dir,
            writable=True,
            allow_source_mismatch=True,
            incremental_audit=True,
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
    if args.command == 'rebuild-projections':
        from .projection_store import rebuild_projection_stores
        with runtime.open_store(args.run_dir, writable=True) as store:
            coordinator = rebuild_projection_stores(args.run_dir, store)
            try:
                result = coordinator.status().as_dict()
            finally:
                coordinator.close()
            result['audit_state_ref'] = store.head().as_dict()
            return result, 0 if result['current'] else 2
    writable = action in {'rebuild-index', 'supply-resource'}
    with runtime.open_store(args.run_dir, writable=writable,
                            allow_source_mismatch=not writable, audit_on_open=writable) as store:
        if action == 'supply-resource':
            from .resource_supply import register_resource
            return register_resource(store,
                execution_card_sha256=args.execution_card_sha256,
                asset_id=args.asset_id,
                file=args.file,
                source_note=args.source_note), 0
        reference = StateRef.parse(json.loads(args.state_ref)) if getattr(args,'state_ref',None) else None
        projection_result = None
        projection_coordinator = None
        if projected:
            from .projection_store import ProjectionCoordinator, open_projection_stores
            science, context_projection = open_projection_stores(args.run_dir, writable=False)
            projection_coordinator = ProjectionCoordinator(store, science, context_projection)
            try:
                projection_coordinator.assert_current()
            except StateStoreError as error:
                failure = projection_coordinator.status().as_dict()
                projection_coordinator.close()
                return {
                    'status': 'projection_pending',
                    'error_type': type(error).__name__,
                    'message': str(error),
                    'projections': failure,
                    'audit_state_ref': store.head().as_dict(),
                }, 2
            projection_result = projection_coordinator.status().as_dict()
            projection_coordinator.close()
            projection_coordinator = None
        if action=='status':
            status=run_status(store.view(), fast=True)
            status['source_manifest_matches']=getattr(store,'source_manifest_matches',True)
            status['integrity_scope']='fixed_projection_and_requested_objects; full_audit_not_run'
            if projection_result is not None:
                status['projections'] = projection_result
            binding=runtime.stored_config(store).get('campaign')
            if binding is not None:
                from .campaign_budget import read_campaign_report
                status['current_campaign_budget']=read_campaign_report(binding)
            return status,0
        if action=='audit':
            result = store.verify()
            if projection_result is not None:
                result['projections'] = projection_result
            if reference is not None:
                historic = export_payload(store,reference=reference)
                result['historical_state'] = {k:historic[k] for k in ('state_ref','status','evidence','completion')}
            return result,0
        if action=='export':
            result = export_run(store,args.output,reference=reference)
            if projection_result is not None:
                result['projections'] = projection_result
            if args.paper_output is not None:
                from .paper_phase import export_accepted_paper
                result['paper'] = export_accepted_paper(
                    store,args.paper_output,reference=reference)
            return result,0
        if action != 'rebuild-index':
            raise StateStoreError('Unsupported compatibility command.')
        from .research_memory import ResearchMemoryIndex
        from .task_state import read_task_root
        context = runtime.create_context(runtime.stored_config(store))
        try:
            view = store.view()
            index = ResearchMemoryIndex(view,role=args.role,research_scope=read_task_root(view)['task_id'],
                encoder=context.encoder,mode=context.mode)
            try:
                path = index.persist(store)
                return dict(state_ref=view.state_ref.as_dict(),role=args.role,index_sha256=index.index_sha256,
                    mode=context.mode,path=str(path)),0
            finally:
                index.close()
        finally:
            context.close()


def main(argv=None):
    from edara.errors import ArtifactValidationError
    args = parser().parse_args(argv)
    try:
        output,code = execute(args)
    except (StateStoreError,ArtifactValidationError,OSError,ValueError) as error:
        output,code = dict(status='failed',error_type=type(error).__name__,message=str(error)),1
    print(json.dumps(output,ensure_ascii=True,sort_keys=True))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
