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
    run = commands.add_parser('run',help='按显式目标和配置创建新 run')
    run.add_argument('--target',required=True,choices=['evidence-prefix','proposal-prefix','exploratory-experiment'])
    run.add_argument('--topic',required=True,type=Path)
    run.add_argument('--config',required=True,type=Path)
    inputs = run.add_mutually_exclusive_group()
    inputs.add_argument('--basis',type=Path,help='探索实验的来源绑定材料 JSON')
    inputs.add_argument('--experiment-input',type=Path,help='来源完整的已评审实验设计输入包')
    for command in [run,*(commands.add_parser(name) for name in ['resume','status','audit','rebuild-index','export'])]:
        command.add_argument('--run-dir',required=True,type=Path)
        if command.prog.endswith(('audit','export')):
            command.add_argument('--state-ref',help='完整 StateRef JSON；未指定时使用当前状态')
        if command.prog.endswith('export'):
            command.add_argument('--output',required=True,type=Path)
        if command.prog.endswith('rebuild-index'):
            command.add_argument('--role',choices=['policy','proposer','scientific_reviewer'],default='policy')
    return result


def execute(args):
    from .run_control import run_status
    from .runtime_config import load_config
    from .runtime_export import export_payload, export_run
    if args.command in {'run','resume'}:
        task = (runtime.create_run(args.run_dir,topic_path=args.topic,
            config=load_config(args.config,target=args.target),target=args.target,basis_path=args.basis,
            experiment_input_path=args.experiment_input)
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
    with runtime.open_store(args.run_dir,writable=args.command=='rebuild-index') as store:
        reference = StateRef.parse(json.loads(args.state_ref)) if getattr(args,'state_ref',None) else None
        if args.command=='status':
            status=run_status(store.view())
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
            return export_run(store,args.output,reference=reference),0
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
