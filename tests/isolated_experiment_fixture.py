"""Synthetic code handoffs and Docker responses; never scientific acceptance evidence."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from edara.agent.contracts import canonical_json_bytes


class Coding:
    def __init__(self):
        self.previous = []

    def turn(self, *, directory, bundle, previous):
        directory.mkdir(parents=True,exist_ok=True)
        (directory/'request.json').write_bytes(canonical_json_bytes(dict(bundle=bundle,previous=previous)))
        self.previous.append(deepcopy(previous))
        result = dict(status='request_trial' if previous is None else 'ready_for_review',
            summary='A synthetic execution-adapter test, not a scientific claim.',
            files=[dict(path='experiment.py',content='print("fixture code")\n')],
            entrypoint='experiment.py',arguments=[],metrics_path='metrics.json',
            correspondence=[dict(step_id='measure',paths=['experiment.py'],description='Synthetic measurement output.')],
            dependency_requests=[],checks=['Fake provider; execution checked by Harness.'],
            metric_checks=[dict(metric='error',raw_file='raw.csv',column='prediction',reference_column='target',
                reduction='mae',unit='absolute error',expected_count=2,where=[],absolute_tolerance=1e-12,relative_tolerance=1e-12)],
            output_bindings=[dict(path='raw.csv',step_ids=['measure'],artifact_ids=['raw'],description='Original rows.'),
                             dict(path='metrics.json',step_ids=['measure'],artifact_ids=['aggregate'],description='Reported mean.')])
        card = bundle['execution_card']
        metric = card['measurements'][0]['metric']
        result['metric_checks'][0]['metric'] = metric
        result['correspondence'] = [dict(step_id=r['step_id'],paths=['experiment.py'],description='Synthetic adapter fixture.') for r in card['procedures']]
        for row in result['output_bindings']:
            row['step_ids'] = [r['step_id'] for r in card['procedures']]
            row['artifact_ids'] = [r['artifact_id'] for r in card['expected_artifacts']]
        return result


class Containers:
    def __init__(self, *, reported=0.5, metric="error", network="none"):
        self.container = None
        self.started = 0
        self.outputs = None
        self.reported = reported
        self.metric = metric
        self.network = network

    def __call__(self, command, **kwargs):
        args = command[3:]
        stdout,stderr,code = b'',b'',0
        if args[1]=='inspect':
            if self.container is None:
                code,stderr = 1,b'No such container'
            else:
                stdout = json.dumps([self.container]).encode()
        elif args[1]=='create':
            assert args[args.index('--network')+1]==self.network
            mount = next(a for a in args if 'target=/outputs' in a)
            self.outputs = Path(mount.split('source=',1)[1].split(',target=',1)[0])
            self.container = dict(Id='f'*64,Name='/'+args[args.index('--name')+1],
                Config=dict(Labels={'edara.operation':args[args.index('--label')+1].split('=',1)[1]}),
                State=dict(Status='created',Running=False,ExitCode=0,OOMKilled=False))
        elif args[1]=='start':
            self.started += 1
            self.container['State'].update(Status='running',Running=True)
        elif args[1]=='wait':
            (self.outputs/'raw.csv').write_bytes(b'prediction,target\n2,1\n3,3\n')
            (self.outputs/'metrics.json').write_bytes(canonical_json_bytes(dict(measurements=[dict(metric=self.metric,value=self.reported,unit='absolute error')])))
            self.container['State'].update(Status='exited',Running=False)
        elif args[1]=='logs':
            stdout = b'actual fake-container stdout\n'
        elif args[1]=='rm':
            self.container = None
        else:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command,code,stdout,stderr)
