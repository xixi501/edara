"""Run explicitly declared B/E acceptance faults through the existing runtime."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from edara.agent import runtime
from edara.agent.runtime_config import load_config
from edara.agent.store_v2 import StateStoreError
from edara.artifacts import atomic_write_json
from evaluation.native_scenario_hooks import SourceAccessFailure, ProcessInterruptions


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',required=True,choices=['B','E'])
    parser.add_argument('--directory',required=True,type=Path)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--topic',required=True,type=Path)
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args(argv)
    directory=runtime.local_directory(args.directory,must_exist=False)
    directory.mkdir(parents=True,exist_ok=True)
    target='evidence-prefix' if args.scenario=='B' else 'proposal-prefix'
    config=load_config(args.config,target=target)
    declaration=dict(schema_version='edara.native-scenario-declaration/v1',scenario=args.scenario,
        fault='first_source_provider_access' if args.scenario=='B' else 'atom_commit_then_proposal_response',
        actual_process_exit=args.scenario=='E',package_sources=runtime.package_sources(),
        input_sha256=hashlib.sha256(args.topic.read_bytes()).hexdigest(),
        config_sha256=hashlib.sha256(args.config.read_bytes()).hexdigest(),
        driver_sources={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
            for name in ['tools/run_native_scenario.py','evaluation/native_scenario_hooks.py']})
    path=directory/'declaration.json'
    if args.resume:
        if not path.is_file() or json.loads(path.read_bytes())!=declaration:
            raise StateStoreError('Scenario resume requires the original declaration, code, topic and configuration.')
    elif path.exists() or (directory/'run').exists():
        raise StateStoreError('A new scenario requires a new directory.')
    else:
        atomic_write_json(path,declaration)
    declaration_sha256=hashlib.sha256(path.read_bytes()).hexdigest()
    interruptions=ProcessInterruptions(directory,declaration_sha256)
    def ports(store,workspace,config,context):
        registry,policy,models,network=runtime.build_live_ports(store,workspace,config,context)
        if args.scenario=='B':
            search=registry.resolve('literature.search')
            search.search_port=SourceAccessFailure(search.search_port,store,directory/'source-fault.json',declaration_sha256)
        else:
            interruptions.bind_store(store)
            for model in models:interruptions.bind_journal(model.transport.journal)
        return registry,policy,models,network
    task=(runtime.resume_run(directory/'run',ports_builder=ports) if args.resume else
          runtime.create_run(directory/'run',topic_path=args.topic,config=config,target=target,ports_builder=ports))
    with task:
        status=task.loop.run(clock=runtime.now,policy_model=task.policy)
        report=dict(scenario=args.scenario,status=status,audit=task.store.verify(),
                    campaign_budget=task.policy.transport.ledger.report(),declaration_sha256=declaration_sha256)
        atomic_write_json(directory/'result.json',report)
    print(json.dumps(report,ensure_ascii=True))
    return 0 if status['status']=='completed' else 2


if __name__=='__main__':
    raise SystemExit(main())
