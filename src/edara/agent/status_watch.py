"""Read-only live view. Never schedules work or exports full history."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import os
import subprocess
from . import resources
from .store_v2 import ObjectRef, StateStoreError

def _stamp(path):
    if path is None or not path.exists(): return None
    s=path.stat()
    return s.st_mtime_ns,s.st_size

def _budget(path):
    if path is None or not path.exists(): return {'status':'unavailable'}
    value=json.loads(path.read_bytes()); amounts=defaultdict(int)
    attempts=value.get('attempts',[])
    for row in attempts.values() if isinstance(attempts,dict) else attempts:
        amounts[row['status']]+=row.get('charged_cost_microusd',0)
    charged=value['totals']['charged_cost_microusd']
    return dict(status='observed',settled_microusd=amounts['completed'],
        uncertain_microusd=amounts['billing_uncertain'],reserved_microusd=amounts['reserved'],
        charged_microusd=charged,remaining_microusd=value['policy']['max_cost_microusd']-charged)


def native_run_command(args, run_dir):
    if args[1:4]!=['-m','edara.agent.cli','research'] or '--run-dir' not in args:
        return False
    operation=args[4:6]
    owns_loop=(operation[:1]==['resume']
        or operation in [['resources', op] for op in ('import','grant','probe','revoke')]
        or operation==['requests','respond'])
    index=args.index('--run-dir')+1
    return owns_loop and index<len(args) and Path(args[index]).resolve()==Path(run_dir).resolve()


def observe_process(run_dir):
    """Exact native CLI command matching; persistent running state is not a PID."""
    observed=datetime.now(timezone.utc).isoformat()
    if os.name!='nt':
        return dict(status='unavailable',observed_at=observed,pids=[])
    try:
        # Constant command: neither a path nor user input is interpreted as shell code.
        result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
            capture_output=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode: raise OSError('Process inventory unavailable')
        rows=json.loads(result.stdout.decode('utf-8-sig') or '[]')
        if rows is None: rows=[]
        if isinstance(rows,dict): rows=[rows]
        import ctypes
        from ctypes import wintypes
        split=ctypes.windll.shell32.CommandLineToArgvW
        split.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int)]
        split.restype=ctypes.POINTER(wintypes.LPWSTR)
        free=ctypes.windll.kernel32.LocalFree
        free.argtypes=[ctypes.c_void_p];free.restype=ctypes.c_void_p
        pids=[]
        for row in rows:
            text=row.get('CommandLine')
            if not text: continue
            count=ctypes.c_int();pointer=split(text,ctypes.byref(count))
            if not pointer: continue
            try: args=[pointer[i] for i in range(count.value)]
            finally: free(pointer)
            if native_run_command(args,run_dir): pids.append(row['ProcessId'])
        return dict(status='observed_running' if pids else 'observed_absent',observed_at=observed,pids=sorted(pids))
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return dict(status='unavailable',observed_at=observed,pids=[])

class StatusReader:
    def __init__(self,run_dir,*,process_probe=None):
        self.run_dir=Path(run_dir);self.version=None;self.value=None;self.rebuilds=0
        self.process_probe=process_probe or observe_process

    def read(self):
        from .runtime import open_store
        from .task_state import read_task_root
        with open_store(self.run_dir,audit_on_open=False) as store:
            view=store.view()
            config=json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
            campaign=config.get('campaign')
            ledger=None
            if isinstance(campaign,str): ledger=Path(campaign)/'research.json'
            elif isinstance(campaign,dict):
                if campaign.get('ledger_path'): ledger=Path(campaign['ledger_path'])
                elif campaign.get('directory'): ledger=Path(campaign['directory'])/(campaign['bucket']+'.json')
            inbox=self.run_dir/'control'/'operator-inbox'
            files=sorted(inbox.glob('*.json')) if inbox.exists() else []
            process=self.process_probe(self.run_dir)
            signature=(process['status'],tuple(process.get('pids',[])))
            version=(view.state_ref.sha256,_stamp(ledger),tuple((p.name,_stamp(p)) for p in files),signature)
            if version==self.version:
                self.value['process_observation']=process
                return self.value,False
            self.rebuilds+=1
            requests=[resources.get(view,'resource_requests',k) for k,_ in view.references('resource_requests')]
            preparation=[]
            from .plan_state import read_plan
            plan=read_plan(view)
            nodes={} if plan is None else {n['node_id']:n for n in plan['nodes']}
            from .execution_state import read_skill_execution
            by_node={};recent_candidates=[]
            # Only read actual preparation invocations, not the full experiment history.
            for key,ref in view.references('skill_invocations'):
                prepared=view.read_object(ref)
                call=prepared['invocation']
                completed=view.reference('executions',key)
                if completed is None:continue
                result=view.read_object(completed)['skill_result']
                if call['capability_id'].startswith('preparation.'):
                    by_node[call['plan_node_id']]=result
                if result['status']=='completed':
                    for sha in result['output_artifact_sha256']:
                        artifact=view.reference('research_artifacts',sha)
                        if artifact is not None and artifact.object_schema.startswith(('edara.method-design/',
                                'edara.experiment-plan/','edara.preparation-receipt/',
                                'edara.proposal-review-round/','edara.proposal-issue-ledger/')):
                            recent_candidates.append((call['source_state_ref']['sequence'],artifact))
            for key,ref in view.references('preparation_selections'):
                selection=view.read_object(ref)
                result=by_node.get(key)
                preparation.append(dict(node_id=key,phase=selection['capability_id'],
                    state=nodes.get(key,{}).get('state','unknown'),
                    requirement_id=selection['spec']['requirement']['requirement_id'],
                    dependencies=selection['dependencies'],
                    unmet_dependencies=[d for d in selection['dependencies'] if nodes.get(d,{}).get('state')!='verified'],
                    passed=None if result is None else result['outputs'].get('passed'),
                    artifact_sha256=None if result is None else result['outputs'].get('record_sha256')))
            from .preparation_holds import held_invocations
            held=held_invocations(view)
            active_calls=[]
            for key,ref in view.references('model_calls'):
                row=view.read_object(ref)
                if row['phase']=='committed':continue
                request=view.read_object(ObjectRef.parse(row['request_ref']))
                active_calls.append(dict(call_id=key,phase=row['phase'],retry=row.get('retry'),
                    admission='held' if any(request['operation_id'].startswith(i+':') for i in held) else 'current',
                    operation_id=request['operation_id']))
            recent=[]
            # Only dereference the latest scientifically relevant records.
            for _,ref in sorted(recent_candidates,key=lambda item:item[0],reverse=True)[:5]:
                row=view.read_object(ref)
                recent.append(dict(ref=ref.as_dict(),passed=row.get('passed'),accepted=row.get('accepted'),
                    verdict=row.get('verdict'),open_issues=sum(i.get('status')=='open' for i in row.get('issues',[]) if isinstance(i,dict))))
            from .turn_state import pending_turn
            turn=pending_turn(view)
            focus=None if turn is None else turn['selected_action']
            control=view.get('run_control','current') or {}
            waiting=[r for r in requests if r['status'] in {'open','answered','validating','deferred','declined'}]
            summary=dict(stage='preparation' if preparation and any(p['passed'] is not True for p in preparation) else 'research_design',
                capability=None if focus is None else focus['capability_id'],
                next_condition=('Explicit resume required after user pause.' if control.get('reason_code')=='user_paused'
                    else 'Validate the requested resources and replan.' if waiting
                    else 'Complete the selected native action.' if focus
                    else control.get('reason_code')),
                diagnostic=control.get('diagnostic'))
            self.value=dict(schema_version='edara.live-status/v1',source_state_ref=view.state_ref.as_dict(),
                observed_at=datetime.now(timezone.utc).isoformat(),control=view.get('run_control','current'),
                summary=summary,preparation=preparation,requests=requests,active_model_calls=active_calls,recent_artifacts=recent,
                resource_count=len(view.references('resources')),
                queued_operator_commands=sum(view.reference('operator_receipts',json.loads(p.read_bytes())['command_id']) is None for p in files),
                budget=_budget(ledger),subject_count=len(view.references('subject_calls')),
                process_observation=process)
            self.version=version
            return self.value,True

def render(value):
    c=value.get('control') or {};s=value.get('summary') or {};b=value['budget']
    lines=['E-DARA | state #'+str(value['source_state_ref']['sequence']),
        'Status: '+str(c.get('status'))+' / '+str(c.get('reason_code')),
        'Stage: '+str(s.get('stage'))+' | capability: '+str(s.get('capability')),
        'Next: '+str(s.get('next_condition')),
        'Resources: '+str(value['resource_count'])+' | queued replies: '+str(value['queued_operator_commands'])]
    for r in value['requests']:
        if r['status'] not in {'fulfilled','superseded','withdrawn'}:
            lines.append('Request '+r['request_id']+' ['+r['status']+']: '+r['description'])
    for row in value['preparation']:
        lines.append('Preparation: '+str(row.get('phase'))+' | passed='+str(row.get('passed'))+
            ' | waiting='+','.join(row.get('unmet_dependencies',[])))
    for call in value.get('active_model_calls',[]):
        lines.append('Call '+call['call_id']+': '+call['phase']+' / '+call['admission'])
    for item in value.get('recent_artifacts',[]):
        lines.append('Artifact: '+item['ref']['object_schema']+' '+item['ref']['sha256'][:12]+
            ' | passed='+str(item['passed'])+' accepted='+str(item['accepted'])+' open='+str(item['open_issues']))

    if b['status']=='observed':
        lines.append('USD settled={:.6f} uncertain={:.6f} reserved={:.6f} remaining={:.6f}'.format(
            *(b[k]/1000000 for k in ('settled_microusd','uncertain_microusd','reserved_microusd','remaining_microusd'))))
    else: lines.append('Campaign budget: unavailable (not zero)')
    lines+=['Subject: '+str(value['subject_count']),'Process: '+value['process_observation']['status']+' | observed: '+str(value['process_observation']['observed_at']),'Observed: '+value['observed_at']]
    return '\n'.join(lines)

def watch(run_dir,*,interval=5,json_output=False):
    if interval<=0: raise StateStoreError('Watch interval must be positive.')
    reader=StatusReader(run_dir)
    try:
        while True:
            value,changed=reader.read()
            if changed: print(json.dumps(value,ensure_ascii=False) if json_output else render(value),flush=True)
            time.sleep(interval)
    except KeyboardInterrupt: return 0
