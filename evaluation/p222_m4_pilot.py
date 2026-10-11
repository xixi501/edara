"""One fresh native topic run, shared USD campaign, and offline evidence replay."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil

from edara.agent import runtime
from edara.agent.contracts import canonical_json_bytes
from edara.agent.resource_fetch import atomic_bytes


def freeze(path, value):
    raw=canonical_json_bytes(value)
    if path.exists() and path.read_bytes()!=raw:
        raise RuntimeError('Frozen evidence differs: '+path.name)
    atomic_bytes(path,raw)


def prepare(root, previous, preflight):
    from edara.agent.runtime_config import template,validate_config
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.campaign_pricing import amend_usd_quota_policy
    root.mkdir(parents=True,exist_ok=True)
    if (root/'campaign').exists():raise RuntimeError('Campaign already exists; never reset its spending.')
    policy=deepcopy(previous['billing_policy'])
    policy['max_cost_microusd']=20_000_000
    for price in policy['pricing']:price['source_checked_on']=preflight['checked_on']
    binding=create_usd_campaign(root/'campaign',policy=policy,scope_limits_microusd={})
    amend_usd_quota_policy(binding,expected_receipt_sha256=hashlib.sha256((root/'campaign'/'research.json').read_bytes()).hexdigest(),
        reason='Authorized one-topic M4 campaign; all roles, Subjects, failures and unknown charges share the 20 USD limit.')
    policy=json.loads((root/'campaign'/'research.json').read_bytes())['policy']
    config=template('exploratory-experiment',proposal_rubrics=True,policy_source_context=True,
        preparation_workspace=True,resource_discovery=True,prepared_subject_data=True)
    config.update(roles=deepcopy(previous['roles']),billing_policy=policy,campaign=binding,
        analysis=deepcopy(previous['analysis']),parser=preflight['parser'])
    config['memory']=dict(mode='lexical_baseline',model_root=None,resource_manifest_sha256=None)
    config['hard_budget']['max_cost_microusd']=20_000_000
    remaining=1024**3-preflight['download_bytes']
    config['control']['limits']['max_download_bytes']=remaining
    config['resource_discovery']['max_download_bytes']=remaining
    config['resource_discovery']['formats']=['csv','tsv','json','jsonl']
    deepseek=config['roles']['proposer']
    config['subject_api']=dict(schema_version='edara.subject-api-catalog/v1',ports={'deepseek':dict(
        schema_version='edara.subject-api-runtime/v1',identity=dict(adapter_id='openai-compatible-subject-v1',
            model_id=deepseek['identity']['model_id'],provider_endpoint_id=deepseek['identity']['provider_endpoint_id']),
        base_url=deepseek['base_url'],api_key_env=deepseek['api_key_env'],ledger_path=str(root/'campaign'/'research.json'),
        billing_policy=policy,limits=dict(request_input_token_bound=32768,request_output_token_bound=4096),
        parameters=dict(max_tokens=2048,temperature=0,json_mode=True,response_format_json=True,request_options={'reasoning_effort':'low'}))})
    config['research']['constraints'] += [
        'Use multiple independent agents of the same declared Subject model. Author scenarios, hypotheses, controls, metrics and scale autonomously.',
        'Start literature search and source-bound evidence from this topic; no previous proposal or approval is inherited.',
        'One formal collection only; after result Review save a specific Policy next-step decision and pause.',
        'All roles, Subjects, failures, repairs and unknown charges share the 20 USD campaign; total downloads including preflight are at most 1 GiB.',
        'Use only source-bound observed binary outcomes or genuinely documented generative probabilities; no invented item truth.',
        'CPU container and binary wheels only. Preparation data are bound before experimental parts; truths are authors-only.']
    validate_config(config)
    freeze(root/'config.json',config)
    topic='低概率事件的概率判断与风险决策——多智能体讨论相对于独立聚合的影响\n'
    atomic_bytes(root/'topic.md',topic.encode('utf8'))
    freeze(root/'preflight-evidence.json',preflight)
    print(json.dumps(dict(prepared=True,campaign=binding),ensure_ascii=True),flush=True)


def freeze_sources(root):
    import edara
    if (root/'source-binding.json').exists():
        raise RuntimeError('Source snapshot is already frozen; preserve the original evidence.')
    source=Path(edara.__file__).parent
    destination=root/'frozen-src'/'edara'
    for path in source.rglob('*.py'):
        target=destination/path.relative_to(source)
        atomic_bytes(target,path.read_bytes())
    freeze(root/'source-binding.json',dict(package_sources=runtime.package_sources(),
        files={p.relative_to(root/'frozen-src').as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in destination.rglob('*.py')},pilot_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
    shutil.copyfile(__file__,root/'p222_m4_pilot.py')


def probe(root):
    from evaluation.passage_pilot import PilotCalls
    from edara.agent.decisions import UTF8_ENCODING
    from edara.agent.campaign_budget import CampaignLedger
    from edara.llm.client import LLMClient
    config=json.loads((root/'config.json').read_bytes())
    for role in ('proposer','scientific_reviewer'):
        config['roles'][role]['parameters']['max_tokens']=256
    freeze(root/'probe-config.json',config)
    with CampaignLedger(config['campaign'],scope_id='p222-m4-preflight') as ledger:
        LLMClient.configure_budget(ledger)
        calls=PilotCalls(root/'probes',config,ledger,canonical_chat=True,native_encoding=UTF8_ENCODING,replay_from=root/'probes')
        try:
            for role in ('proposer','scientific_reviewer'):
                setting=deepcopy(config['roles'][role])
                calls.call(role,setting,messages=[dict(role='user',content='Return exactly JSON {"ready":true}.')])
            freeze(root/'probe-result.json',dict(calls=calls.observations,budget=ledger.report()))
        finally:LLMClient.clear_budget()


def audit_progress(value):
    print(json.dumps(dict(audit=value),ensure_ascii=True),flush=True)


def run(root, *, run_dir=None, recover=False, defer_intermediate_audit=False):
    from edara.agent.cooperative_pause import interrupt_scope
    bound=json.loads((root/'source-binding.json').read_bytes())
    if runtime.package_sources()!=bound['package_sources']:raise RuntimeError('Live source differs from frozen package.')
    config=json.loads((root/'config.json').read_bytes())
    run_dir=run_dir or root/'run'
    task=(runtime.resume_run(run_dir) if recover else
          runtime.create_run(run_dir,topic_path=root/'topic.md',config=config,target='exploratory-experiment'))
    with task, interrupt_scope(run_dir,run_id=task.store.run_id) as stop_requested:
        try:
            for step in range(config['control']['limits']['max_steps']):
                if stop_requested():
                    state=task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
                    break
                state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                print(json.dumps(dict(step=step+1,status=state['status'],reason=state.get('reason_code'),state_ref=task.store.head().as_dict()),ensure_ascii=True),flush=True)
                if state['status']!='running':break
            else:state=task.loop.pause(created_at=runtime.now(),reason_code='step_budget_exhausted')
            if (defer_intermediate_audit and state['status']=='paused'
                    and state.get('reason_code')!='first_result_decision_saved'):
                freeze(root/'run-pause.json',dict(state=state,state_ref=task.store.head().as_dict(),
                    audit_deferred=True,reason='Intermediate recovery pause; full frozen audit and offline replay remain required before final delivery.'))
                return
        except Exception as error:
            freeze(root/'run-failure.json',dict(error_type=type(error).__name__,message=str(error),state_ref=task.store.head().as_dict()))
            task.loop.pause(created_at=runtime.now(),reason_code='engineering_failure',diagnostic=dict(error_type=type(error).__name__,message=str(error)))
            raise
    # Close live ports and the writer before the one complete saved-evidence audit.
    receipt=replay(root,run_dir=run_dir)
    freeze(root/'run-result.json',dict(state=state,verification=receipt['verification'],
        replay_result_sha256=hashlib.sha256((root/'replay-result.json').read_bytes()).hexdigest()))


def replay(root, *, run_dir=None):
    from edara.agent.store_v2 import ObjectRef
    bound=json.loads((root/'source-binding.json').read_bytes())
    if runtime.package_sources()!=bound['package_sources']:raise RuntimeError('Replay must use frozen sources.')
    run_dir=run_dir or root/'run'
    with runtime.open_store(run_dir,audit_on_open=False) as store:
        task=store.view().get('task','root')
        config=json.loads(store.read_blob(ObjectRef.parse(task['config_capsule'])))
        binding=config['campaign']
        ledger=Path(binding['directory'])/(binding['bucket']+'.json');before=ledger.read_bytes()
        def artifacts():
            operational={store.root/'.writer.lock',store.root/'state.sqlite3-shm'}
            paths=(p for p in run_dir.rglob('*')
                if not p.is_relative_to(store.root/'indexes') and p not in operational)
            return {p.relative_to(run_dir).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                for p in paths if p.is_file()}
        original=artifacts()
        head=store.head();result=store.verify(audit_progress=audit_progress)
        if head!=store.head() or ledger.read_bytes()!=before or artifacts()!=original:
            raise RuntimeError('Offline replay changed evidence.')
        receipt=dict(verification=result,state_ref=head.as_dict(),model_sends=0,downloads=0,
            container_create_or_start=0,ledger_sha256=hashlib.sha256(before).hexdigest(),
            artifact_files=len(original),artifact_manifest_sha256=hashlib.sha256(canonical_json_bytes(original)).hexdigest(),
            artifacts_unchanged=True,
            mechanism='Read-only store audit with no live model, acquisition or executor ports.')
        freeze(root/'replay-result.json',receipt)
        return receipt


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','freeze','probe','run','resume','replay'])
    p.add_argument('--output',type=Path,required=True);p.add_argument('--previous-config',type=Path);p.add_argument('--preflight',type=Path)
    p.add_argument('--run-dir',type=Path,help='Existing native run for a separately frozen recovery or its replay.')
    p.add_argument('--defer-intermediate-audit',action='store_true',
        help='Save an intermediate pause without repeating a full audit; final result decisions and completed runs still audit.')
    a=p.parse_args()
    if a.action=='prepare':prepare(a.output,json.loads(a.previous_config.read_bytes()),json.loads(a.preflight.read_bytes()))
    else:
        try:
            if a.action in {'run','resume'}:
                if a.action=='resume' and a.run_dir is None:p.error('resume requires --run-dir')
                run(a.output,run_dir=a.run_dir,recover=a.action=='resume',defer_intermediate_audit=a.defer_intermediate_audit)
            elif a.action=='replay':replay(a.output,run_dir=a.run_dir)
            else:{'freeze':freeze_sources,'probe':probe}[a.action](a.output)
        except Exception as error:
            if a.action in {'run','resume'} and not (a.output/'run-failure.json').exists():
                freeze(a.output/'startup-failure.json',dict(error_type=type(error).__name__,message=str(error)))
            raise


if __name__=='__main__':main()
