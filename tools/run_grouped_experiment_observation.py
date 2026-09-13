"""Observe one adopted-design experiment through interpretation, before X4-B."""
from __future__ import annotations
import argparse
import hashlib
import json
import traceback
from pathlib import Path
from edara.agent import runtime
from edara.agent.contracts import canonical_json_bytes
from edara.agent.execution_state import read_skill_executions
from edara.agent.runtime_config import load_config,GROUPED_SCHEMA,REPAIRABLE_SCHEMA
from edara.agent.runtime_export import export_payload,export_run
from edara.agent.store_v2 import StateStoreError


def write_json(path,value):
    path.write_bytes(canonical_json_bytes(value))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('config','topic','experiment-input','run-dir','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    args=parser.parse_args()
    config=load_config(args.config,target='exploratory-experiment')
    # v10 carries the separated collection/verification qualification while
    # retaining the grouped observation runner and result export contract.
    if config['schema_version'] not in {GROUPED_SCHEMA,REPAIRABLE_SCHEMA,'edara.agent-runtime-config/v10'}:
        raise StateStoreError('This observation requires explicit grouped measurements.')
    output=runtime.local_directory(args.output,must_exist=False)
    output.mkdir(parents=True,exist_ok=False)
    write_json(output/'observation-inputs.json',dict(schema_version='edara.grouped-observation-inputs/v1',
        created_at=runtime.now(),boundary='first_experiment_interpreted_before_feedback',
        files={key:dict(path=str(path.resolve()),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
               for key,path in [('config',args.config),('topic',args.topic),('experiment_input',args.experiment_input),('driver',Path(__file__))]},
        package_sources=runtime.package_sources()))
    error=None;reached=False
    with runtime.create_run(args.run_dir,topic_path=args.topic,config=config,target='exploratory-experiment',
                            experiment_input_path=args.experiment_input) as task:
        try:
            while task.loop.status()['status']=='running':
                status=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                executions=read_skill_executions(task.store.view())
                last=None if not executions else executions[-1]
                write_json(output/'current-status.json',dict(timestamp=runtime.now(),status=status,last_execution=last))
                print(json.dumps(dict(state_ref=task.store.head().as_dict(),
                    capability=None if last is None else last['skill_invocation']['capability_id'],status=status['status']),ensure_ascii=False),flush=True)
                if any(e['skill_invocation']['capability_id']=='experiment.result.review' and e['skill_result']['status']=='completed' for e in executions):
                    reached=True
                    break
        except (Exception,KeyboardInterrupt) as failure:
            error=dict(type=type(failure).__name__,message=str(failure),traceback=traceback.format_exc())
            write_json(output/'failure.json',error)
        # The external observation boundary is an authorized pause, not a completion.
        boundary=task.store.head()
        if reached:task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
        exported=export_payload(task.store,reference=boundary)
        export_run(task.store,output/'delivery',reference=boundary)
        values=[r['value'] for r in exported['materials']]
        reviews=[v for v in values if v['schema_version'] in {'edara.experiment-result-review/v1','edara.experiment-result-review/v2'}]
        results={r['ref']['sha256']:r['value'] for r in exported['materials'] if r['ref']['object_schema']=='edara.experiment-result/v3'}
        review=reviews[-1] if reviews else None
        result=results.get(review['result_sha256']) if review else None
        verdict=dict(schema_version='edara.grouped-observation-verdict/v1',state_ref=boundary.as_dict(),
            observation_boundary_reached=reached,source_scope='adopted reviewed design; no new full research prefix',
            passed=bool(reached and result and result['execution_validity']=='valid' and review['verdict']!='execution_invalid'),
            numerical_verification='not_completed' if result is None else result['execution_validity'],
            independent_interpretation='not_completed' if review is None else review['verdict'],
            result_ref=None if result is None else review['result_sha256'],
            x4_b='not_executed',error=error,status=task.loop.status(),
            current_campaign_budget=task.policy.transport.ledger.report(),audit=task.store.verify())
        write_json(output/'verdict.json',verdict)
        print(json.dumps(verdict,ensure_ascii=False),flush=True)
    return 0 if verdict['passed'] else 2


if __name__=='__main__':
    raise SystemExit(main())
