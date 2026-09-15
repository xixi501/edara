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
    run = commands.add_parser('run',help='按显式目标和配置创建新 run')
    run.add_argument('--target',required=True,choices=['evidence-prefix','proposal-prefix','exploratory-experiment'])
    run.add_argument('--topic',required=True,type=Path)
    run.add_argument('--config',required=True,type=Path)
    run.add_argument('--reference', action='append', default=[],
                     help='用户提供的论文、博客、项目或数据集 URL；只作为待核验线索保存')
    inputs = run.add_mutually_exclusive_group()
    inputs.add_argument('--basis',type=Path,help='探索实验的来源绑定材料 JSON')
    inputs.add_argument('--experiment-input',type=Path,help='来源完整的已评审实验设计输入包')
    for command in [run,*(commands.add_parser(name) for name in ['resume','status','audit','rebuild-index','export'])]:
        command.add_argument('--run-dir',required=True,type=Path)
        if command.prog.endswith(('audit','export')):
            command.add_argument('--state-ref',help='完整 StateRef JSON；未指定时使用当前状态')
        if command.prog.endswith('export'):
            command.add_argument('--output',required=True,type=Path)
            command.add_argument('--paper-output',type=Path,
                                 help='同时生成证据绑定的最小 LaTeX 草稿包')
        if command.prog.endswith('rebuild-index'):
            command.add_argument('--role',choices=['policy','proposer','scientific_reviewer'],default='policy')
    return result


def execute(args):
    from .run_control import run_status
    from .runtime_config import load_config
    from .runtime_export import export_payload, export_run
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
    if args.command in {'run','resume'}:
        task = (runtime.create_run(args.run_dir,topic_path=args.topic,
            config=load_config(args.config,target=args.target),target=args.target,basis_path=args.basis,
            experiment_input_path=args.experiment_input, reference_urls=args.reference)
            if args.command=='run' else runtime.resume_run(args.run_dir))
        with task:
            try:
                status = task.loop.run(clock=runtime.now,policy_model=task.policy)
            except KeyboardInterrupt:
                status = task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
            ledger=getattr(task.policy.transport,'ledger',None)
            if hasattr(ledger,'report'):
                status['current_campaign_budget']=ledger.report()
            return status,0 if status['status']=='completed' else 2
    writable = args.command in {'rebuild-index', 'supply-resource'}
    with runtime.open_store(args.run_dir, writable=writable,
                            allow_source_mismatch=not writable, audit_on_open=writable) as store:
        if args.command == 'supply-resource':
            from .resource_supply import register_resource
            return register_resource(store,
                execution_card_sha256=args.execution_card_sha256,
                asset_id=args.asset_id,
                file=args.file,
                source_note=args.source_note), 0
        reference = StateRef.parse(json.loads(args.state_ref)) if getattr(args,'state_ref',None) else None
        if args.command=='status':
            status=run_status(store.view(), fast=True)
            status['source_manifest_matches']=getattr(store,'source_manifest_matches',True)
            status['integrity_scope']='fixed_projection_and_requested_objects; full_audit_not_run'
            binding=runtime.stored_config(store).get('campaign')
            if binding is not None:
                from .campaign_budget import read_campaign_report
                status['current_campaign_budget']=read_campaign_report(binding)
            return status,0
        if args.command=='audit':
            result = store.verify()
            if reference is not None:
                historic = export_payload(store,reference=reference)
                result['historical_state'] = {k:historic[k] for k in ('state_ref','status','evidence','completion')}
            return result,0
        if args.command=='export':
            result = export_run(store,args.output,reference=reference)
            if args.paper_output is not None:
                from .paper_phase import export_accepted_paper
                result['paper'] = export_accepted_paper(
                    store,args.paper_output,reference=reference)
            return result,0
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
