"""Observe three synthetic Policy cases three times with the frozen runtime settings."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from evaluation.policy_output_probe import cases,probe_policy
from edara.agent.runtime import local_directory,package_sources
from edara.agent.runtime_config import load_config
from edara.agent.campaign_budget import read_campaign_report
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import StateStoreError
from edara.artifacts import atomic_write_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--live',action='store_true',required=True)
    args=parser.parse_args()
    config=load_config(args.config,target='evidence-prefix')
    root=local_directory(args.output,must_exist=False);root.mkdir(parents=True,exist_ok=True)
    setting=config['roles']['policy']
    frozen=dict(schema_version='edara.policy-output-suite/v1',cases=cases(),samples_per_case=3,
        setting=setting,campaign=config['campaign'],package_sources=package_sources(),
        probe_sources={p:hashlib.sha256((Path(__file__).resolve().parents[1]/p).read_bytes()).hexdigest()
                       for p in ['evaluation/acceptance_probe.py','evaluation/policy_output_probe.py','tools/policy_output_probe.py']})
    path=root/'manifest.json'
    if path.exists() and json.loads(path.read_bytes())!=frozen:
        raise StateStoreError('Probe suite differs from its frozen inputs.')
    atomic_write_json(path,frozen)
    suite_id=hashlib.sha256(str(root).encode()+canonical_json_bytes(frozen)).hexdigest()
    rows=[]
    stop=False
    for case_id,view in frozen['cases'].items():
        for ordinal in range(3):
            observation=f'{suite_id}-{case_id}-{ordinal}'
            result=probe_policy(view=view,observation_id=observation,directory=root/f'{case_id}-{ordinal}',
                campaign=config['campaign'],model=setting['identity']['model_id'],base_url=setting['base_url'],
                api_key_env=setting['api_key_env'],parameters=setting['parameters'],
                input_bound=setting['limits']['request_input_token_bound'])
            rows.append(dict(case=case_id,ordinal=ordinal,result=result))
            atomic_write_json(root/'progress.json',{'observations':rows})
            print(json.dumps({'case':case_id,'ordinal':ordinal,'status':result['status'],
                              'reason_code':result['reason_code']}),flush=True)
            if (result['response_sha256'] is None or result['response_model']!=setting['identity']['model_id']
                    or result['usage'] is None):
                stop=True
                break
        if stop:
            break
    coverage={case:any(row['case']==case and row['result'].get('decision',{}).get('decision_type')==kind
                       for row in rows) for case,kind in [('execute','execute_action'),('plan','plan_delta'),('feedback','plan_delta')]}
    report=dict(schema_version='edara.policy-output-suite-report/v1',shape_coverage=coverage,
        manifest_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),observations=rows,
        verdict='passed' if len(rows)==9 and all(row['result']['status']=='passed' for row in rows) and all(coverage.values()) else 'inconclusive',
        interpretation='Nine bounded observations, not a statistical reliability guarantee or scientific acceptance.',
        budget=read_campaign_report(config['campaign']))
    atomic_write_json(root/'report.json',report)
    return 0 if report['verdict']=='passed' else 2


if __name__=='__main__':
    raise SystemExit(main())
