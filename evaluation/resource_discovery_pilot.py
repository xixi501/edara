"""Two native engineering tasks with one new, bounded USD campaign."""
import argparse
import hashlib
import json
from pathlib import Path

from edara.agent import runtime
from edara.agent.contracts import canonical_json_bytes
from edara.agent.resource_fetch import atomic_bytes
from edara.agent.runtime_config import template,validate_config
from edara.agent.campaign_budget import create_usd_campaign


def freeze(path,value):
    atomic_bytes(path,canonical_json_bytes(value))


def prepare(root,previous,container):
    root.mkdir(parents=True,exist_ok=True)
    policy=dict(previous['billing_policy'])
    policy['pricing']=[p for p in policy['pricing'] if p['model'] in {'deepseek-flash','GLM-5.3-flash'}]
    policy['max_cost_microusd']=20_000_000
    binding=create_usd_campaign(root/'campaign',policy=policy,scope_limits_microusd={})
    from edara.agent.resource_discovery import configuration
    for source in ('github','huggingface'):
        config=template('resource-preparation')
        config['analysis']=dict(container=container,timeout_seconds=600)
        config['resource_discovery']=configuration(sources=(source,))
        config['resource_discovery']['formats']=['csv','tsv']
        config['control']['limits'].update(max_steps=100,max_executor_calls=64)
        config['hard_budget']['max_cost_microusd']=20_000_000
        config.update(billing_policy=policy,campaign=binding)
        for role in ('policy','proposer','scientific_reviewer'):
            setting=previous['roles'][role]
            for key in ('identity','base_url','api_key_env','parameters'):config['roles'][role][key]=setting[key]
            limits=config['roles'][role]['limits']
            limits.update(request_input_token_bound=102400,request_output_token_bound=16384,
                model_context_window=131072,output_reserve=16384)
            if role!='policy':
                config['roles'][role]['parameters']=dict(config['roles'][role]['parameters'],max_tokens=32768)
                limits.update(request_input_token_bound=96000,request_output_token_bound=32768,output_reserve=32768)
        validate_config(config);freeze(root/(source+'-config.json'),config)
        text=('Complete a small public tabular data overview and integrity engineering task. '
            'Autonomously formulate searches, compare at least two suitable public candidates from '+source+', '
            'inspect their documentation and usage conditions, choose one small UTF-8 CSV or TSV with a header, '
            'and choose at least one PyPI binary package that actually processes the data. '
            'Acquire and pin the actual files and full binary dependency closure, author preparation requirements, '
            'generate a program, obtain independent review and execute it in the authorized offline CPU container. '
            'Report row and column counts, literal empty field counts, SHA256 input identity, and actual imported package versions. '
            'Use independent standard-library observations as acceptance references; never hardcode or copy them as computed results. '
            'Prefer files below 2 MiB and few dependencies, but select the concrete data, files, package and implementation yourself. '
            'Do not run repository code or dataset scripts. If no suitable candidate is available, preserve the failures and stop.\n')
        atomic_bytes(root/(source+'-topic.md'),text.encode())
    freeze(root/'source-binding.json',dict(package_sources=runtime.package_sources(),campaign=binding,
        budget_microusd=20_000_000,network_bytes_per_task=1024**3,network_bytes_total=2*1024**3,
        single_file_bytes=256*1024**2,original_jev='stopped; outside this campaign'))


def run(root,source):
    frozen=json.loads((root/'source-binding.json').read_bytes())
    if frozen['package_sources']!=runtime.package_sources():raise RuntimeError('Pilot sources differ from their frozen binding.')
    config=json.loads((root/(source+'-config.json')).read_bytes());run_dir=root/('run-'+source)
    with runtime.create_run(run_dir,topic_path=root/(source+'-topic.md'),config=config,target='resource-preparation') as task:
        try:
            for step in range(config['control']['limits']['max_steps']):
                state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                print(json.dumps(dict(source=source,step=step+1,status=state['status'],reason=state.get('reason_code')),ensure_ascii=True),flush=True)
                if state['status']!='running':break
            else:state=task.loop.pause(created_at=runtime.now(),reason_code='step_budget_exhausted')
            freeze(root/(source+'-result.json'),dict(state=state,verification=task.store.verify(),
                source_binding_sha256=hashlib.sha256((root/'source-binding.json').read_bytes()).hexdigest()))
        except Exception as error:
            freeze(root/(source+'-failure.json'),dict(error_type=type(error).__name__,message=str(error),state_ref=task.store.head().as_dict()))
            task.loop.pause(created_at=runtime.now(),reason_code='engineering_failure',
                diagnostic=dict(error_type=type(error).__name__,message=str(error)))
            raise


def replay(root,source):
    config=json.loads((root/(source+'-config.json')).read_bytes())
    ledger=Path(config['campaign']['directory'])/'research.json';before=ledger.read_bytes()
    with runtime.open_store(root/('run-'+source),audit_on_open=False) as store:
        head=store.head();result=store.verify()
        if store.head()!=head or ledger.read_bytes()!=before:raise RuntimeError('Read-only replay changed state or campaign.')
        freeze(root/(source+'-replay.json'),dict(verification=result,state_ref=head.as_dict(),
            model_sends=0,downloads=0,container_create_or_start=0,ledger_sha256=hashlib.sha256(before).hexdigest(),
            mechanism='Native read-only audit; no live ports assembled.'))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['prepare','run','replay']);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--previous-config',type=Path);p.add_argument('--docker');p.add_argument('--context');p.add_argument('--image')
    p.add_argument('--source',choices=['github','huggingface']);a=p.parse_args()
    if a.action=='prepare':
        prepare(a.output,json.loads(a.previous_config.read_bytes()),dict(executable=a.docker,context=a.context,image=a.image,
            cpus=1,memory_bytes=1024**3,pids_limit=64))
    elif a.action=='run':run(a.output,a.source)
    else:replay(a.output,a.source)


if __name__=='__main__':main()
