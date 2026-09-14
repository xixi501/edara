"""Synthetic native grouped experiment. Model and Docker outputs are explicit fakes."""
from copy import deepcopy
import hashlib
import json
import sys
from pathlib import Path

import control_fixture as c
import evidence_fixture as e
import native_proposal_fixture as n
import proposal_fixture as p
from isolated_experiment_fixture import Coding, Containers
from edara.agent.contracts import canonical_json_bytes
from edara.agent.grouped_measurements import GROUPED_OUTPUT_SCHEMA, specification_key
from edara.agent.measurement_skills import PLAN_CAPABILITY, REVIEW_CAPABILITY, CHECKER_CAPABILITY


def row(condition, value):
    return dict(metric='mean absolute error',component='value',dimensions={'condition':condition},
        value=value,unit='absolute error',sample_count=2,undefined_reason=None)


RAW = b'condition,sample,prediction,target\na,1,2,1\na,2,3,3\nb,1,1,1\nb,2,3,3\n'
ROWS = [row('a',0.5),row('b',0.0)]
CHECKER_SOURCE = '''import argparse,csv,json
from pathlib import Path
import numpy as np
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
root=Path(a.input).parent;m=json.loads(Path(a.input).read_text())
with (root/'raw.csv').open() as f: data=list(csv.DictReader(f))
rows=[]
for q in m['queries']:
    d=[r for r in data if r['condition']==q['dimensions']['condition']]
    value=float(np.mean([abs(float(r['prediction'])-float(r['target'])) for r in d]))
    rows.append(dict(q,value=value,undefined_reason=None))
Path(a.output).write_text(json.dumps(dict(schema_version='edara.grouped-measurements/v1',measurements=rows)))
'''


def plan_payload():
    return dict(raw_tables=[dict(path='raw.csv',columns=[dict(name=k,meaning=k,unit='1',kind='measurement' if k in {'prediction','target'} else 'parameter')
        for k in ('condition','sample','prediction','target')],sample_key=['condition','sample'],
        groups=[dict(where={'condition':x},expected_count=2) for x in ('a','b')],
        pairing=[dict(group_columns=[],sample_columns=['sample'],condition_column='condition',conditions=['a','b'])])],
        metrics=[dict(metric='mean absolute error',component='value',unit='absolute error',purpose='decision',
            definition='Mean absolute prediction minus target over the two paired rows in each condition.',
            groups=[dict(dimensions={'condition':x},expected_count=2) for x in ('a','b')],depends_on=[],
            absolute_tolerance=1e-12,relative_tolerance=1e-12,undefined_reason=None)],
        decision_rules=[dict(rule_id='comparison',kind='claim',statement='Compare the declared paired mean errors; no general claim.',required_metrics=['mean absolute error::value'])])


class Reviewer(p.FakeReviewer):
    identity=e.IDENTITY
    measurement_case=None
    implementation_problem_once=False
    measurement_design_problem_once=False
    def review_experiment_implementation(self, **kwargs):
        if self.implementation_problem_once:
            self.implementation_problem_once=False
            return dict(verdict='revision_required',issues=[dict(code='engineering_fixture',message='Add the missing implementation note without changing the science.',scientific_change=False,paths=['experiment.py'])]),None,p.USAGE
        if kwargs['implementation']['schema_version'].endswith(('/v3','/v4')):
            source=self.measurement_case.CHECKER_SOURCE if self.measurement_case else CHECKER_SOURCE
            assert kwargs['checker_source_files'][0]['content'].startswith(source)
            assert kwargs['measurement_review']['verdict']=='accepted'
        return dict(verdict='accepted',issues=[]),None,p.USAGE
    def review_experiment_result(self, **kwargs):
        valid=kwargs['result']['execution_validity']=='valid'
        return dict(verdict='supports' if valid else 'execution_invalid',findings=['The declared synthetic errors are consistently calculated.' if valid else 'Reported aggregate differs from the independent calculation.'],
            limitations=['Synthetic fixture only; no empirical research claim.']),None,p.USAGE


class Transport(n.ProposalTransport):
    def response(self, prompt_text):
        prompt=json.loads(prompt_text.split('\n<output_correction>',1)[0])
        if 'saved_response' in prompt:
            value,end=json.JSONDecoder().raw_decode(prompt['saved_response'])
            return dict(payload=value,retained_explanation=prompt['saved_response'][end:].strip())
        operation=prompt['operation']
        if operation in {'experiment.measurement.definition.review','experiment.checker.review'}:
            return dict(verdict='accepted',issues=[],rationale='Synthetic deterministic review fixture; no real scientific acceptance claim.')
        if operation=='experiment.implementation.review':
            assert 'checker' not in prompt['inputs']
            assert prompt['inputs']['source_files'] and prompt['inputs']['definition_review']['verdict']=='accepted'
            return dict(verdict='accepted',issues=[])
        if operation==PLAN_CAPABILITY:
            case=getattr(self.delegate,'measurement_case',None)
            return case.plan_payload() if case else plan_payload()
        if operation==REVIEW_CAPABILITY:
            if getattr(self.delegate,'measurement_design_problem_once',False):
                self.delegate.measurement_design_problem_once=False
                return dict(verdict='design_revision_required',issues=['Clarify the synthetic interpretation limit in the experimental claim.'],validation_cases=[])
            case=getattr(self.delegate,'measurement_case',None)
            value = case.review_payload() if case else dict(verdict='accepted',issues=[],validation_cases=[dict(case_id='paired-two',
                explanation='Errors (1,0) average to 0.5; errors (0,0) average to zero.',
                raw_files=[dict(path='raw.csv',content=RAW.decode())],expected_measurements=deepcopy(ROWS))])
            if prompt.get('review_part')=='design':
                value['validation_cases']=[]
            elif prompt.get('review_part'):
                allowed={specification_key(m) for m in prompt['inputs']['metrics']}
                for row in value['validation_cases']:
                    row['expected_measurements']=[r for r in row['expected_measurements'] if specification_key(r) in allowed]
                value['validation_cases']=[r for r in value['validation_cases'] if r['expected_measurements']]
            if 'dispositions' in prompt.get('output_contract',{}):
                problems={d['problem_id'] for failure in (prompt['inputs'].get('case_failures',[]) if prompt.get('review_part')!='design' else [])
                          for d in failure['comparison'].get('diagnostics',[])}
                value['dispositions']=[dict(problem_id=key,action='checker_defect',reason='Direct hand calculation from original paired rows confirms the case.')
                                       for key in sorted(problems)]
            return value
        if operation==CHECKER_CAPABILITY:
            assert not set(prompt['inputs'])-{'measurement_plan','execution_card','method','experiment_plan','previous_checker','formal_checker_diagnostic','qualification_diagnostic'}
            repaired='formal_checker_diagnostic' in prompt['inputs']
            case=getattr(self.delegate,'measurement_case',None)
            source=case.CHECKER_SOURCE if case else CHECKER_SOURCE
            return dict(files=[dict(path='check.py',content=source+('\n# Engineering correction after a recorded execution failure.\n' if repaired else ''))],entrypoint='check.py',summary='Independently recompute reviewed grouped calculations.')
        value=super().response(prompt_text)
        if operation=='design_experiment' and (prompt['inputs'].get('feedback') or {}).get('source')=='measurement_review':
            value['claim']+=' Clarified synthetic limitation: no empirical quality claim.'
        return value


class GroupedCoding(Coding):
    measurement_case=None
    def turn(self, **kwargs):
        result=super().turn(**kwargs)
        if 'measurement_plan' in kwargs['bundle']:
            result.pop('metric_checks')
            source=('import csv,json\nfrom pathlib import Path\n'
                'out=Path("/outputs")\n'
                'raw='+repr(RAW)+'\n(out/"raw.csv").write_bytes(raw)\n'
                'data=list(csv.DictReader(raw.decode().splitlines()))\nrows=[]\n'
                'for condition in ("a","b"):\n'
                '    values=[abs(float(r["prediction"])-float(r["target"])) for r in data if r["condition"]==condition]\n'
                '    rows.append(dict(metric="mean absolute error",component="value",dimensions={"condition":condition},value=sum(values)/len(values),unit="absolute error",sample_count=len(values),undefined_reason=None))\n'
                '(out/"metrics.json").write_text(json.dumps(dict(schema_version="edara.grouped-measurements/v1",measurements=rows)))\n')
            result['files']=[dict(path='experiment.py',content=self.measurement_case.candidate_source() if self.measurement_case else source)]
            if 'implementation_correction' in kwargs['bundle']:
                correction=kwargs['bundle']['implementation_correction']
                assert correction['review']['issues'][0]['code']=='engineering_fixture'
                assert any(row['path']=='experiment.py' for row in correction['files'])
                result['files'][0]['content']+='\n# Implementation note requested by the independent fixture review.\n'
        return result


class GroupedContainers(Containers):
    def __init__(self, *, wrong_formal=False, checker_failure_once=False, missing_checker_output_once=False):
        super().__init__(metric='mean absolute error')
        self.inputs=None
        self.wrong_formal=wrong_formal
        self.checker_failure_once=checker_failure_once
        self.missing_checker_output_once=missing_checker_output_once
    def __call__(self, command, **kwargs):
        args=command[3:]
        if args[1]=='create':
            mount=next(a for a in args if 'target=/inputs' in a)
            self.inputs=Path(mount.split('source=',1)[1].split(',target=',1)[0])
        result=super().__call__(command,**kwargs)
        if args[1]=='wait':
            manifest=self.inputs/'verification-input.json'
            if manifest.exists():
                # The simulated executor returns independently known test values.
                # An actual container integration check executes CHECKER_SOURCE separately.
                (self.outputs/'raw.csv').unlink()
                (self.outputs/'metrics.json').unlink()
                queries=json.loads(manifest.read_text())['queries']
                rows=[dict(q,value=0.5 if q['dimensions']['condition']=='a' else 0.0,undefined_reason=None) for q in queries]
                (self.outputs/'recomputed.json').write_bytes(canonical_json_bytes(dict(schema_version=GROUPED_OUTPUT_SCHEMA,measurements=rows)))
                if self.checker_failure_once and json.loads(manifest.read_text())['mode']=='formal':
                    self.container['State']['ExitCode']=1
                    self.checker_failure_once=False
                if self.missing_checker_output_once and json.loads(manifest.read_text())['mode']=='calculation_test':
                    (self.outputs/'recomputed.json').unlink()
                    self.container['State']['ExitCode']=1
                    self.missing_checker_output_once=False
            else:
                (self.outputs/'raw.csv').write_bytes(RAW)
                rows=deepcopy(ROWS)
                if self.wrong_formal: rows[0]['value']=9.0
                (self.outputs/'metrics.json').write_bytes(canonical_json_bytes(dict(schema_version=GROUPED_OUTPUT_SCHEMA,measurements=rows)))
        return result


def config_and_inputs(tmp_path):
    from edara.agent.runtime_config import template
    from edara.agent.exploration_basis import build_exploration_basis
    from edara.agent.store_v2 import StateRef
    config=template('exploratory-experiment',joint_review=True,coding_container=True,grouped_measurements=True)
    config['network']['mode']='offline';config['memory']['mode']='lexical_baseline'
    topic=tmp_path/'topic.md';topic.write_text('Explore a local correction of synthetic quantization residuals.',encoding='utf-8')
    dataset=tmp_path/'data.json';dataset.write_text('{}')
    config['experiment'].update(python_executable=sys.executable,
        resource_root=str(tmp_path/'resources'),local_catalog={'fixture-dataset':str(dataset)})
    for role,identity in [('policy',c.POLICY_IDENTITY),('proposer',p.PROPOSER_IDENTITY),('scientific_reviewer',e.IDENTITY)]:
        config['roles'][role]['identity']=dict(identity);config['roles'][role]['base_url']='https://offline.invalid/v1'
    config['exploration']['resource_summary']=dict(schema_version='edara.execution-resource-summary/v1',
        probe_sha256='f'*64,experiment_container={'python':'3.13.5','numpy':'2.1.3'})
    config['exploration']['container']=dict(executable='docker',context='offline-docker',image='sha256:'+'a'*64,cpus=1,memory_bytes=1024**3,pids_limit=64)
    basis=build_exploration_basis(source_run_id='source-run',source_state_ref=StateRef('source-run',9,'a'*64).as_dict(),
        source_code_identity='b'*64,topic_sha256=hashlib.sha256(topic.read_bytes()).hexdigest(),
        materials=[dict(material_id='source-1',kind='technical_atom',artifact_sha256='c'*64,review_sha256='d'*64,
            scientific_status='accepted',title='Synthetic source',summary='Local residual correction.',
            source_quote='Local residual correction.',source_locator='https://example.org/source',
            content={'mechanism':'Local residual correction.'})],created_at=c.NOW)
    basis_path=tmp_path/'basis.json';basis_path.write_bytes(canonical_json_bytes(basis))
    return config,topic,basis_path


def ports(*, wrong_formal=False, actual_container=False, checker_failure_once=False, missing_checker_output_once=False, measurement_case=None,
            implementation_problem_once=False,measurement_design_problem_once=False,choose_action=None,decision_transform=None):
    def assemble(store,workspace,frozen,context):
        from edara.agent.model_transport import NativeResearchJSONModel
        from edara.agent.native_policy import NativePolicyModel
        from edara.agent.proposal_model_ports import ProposalModelProposer,ProposalModelReviewer,ExperimentModelReviewer
        from edara.agent.proposal_skills import ProposalDesignCapabilityPack,ExperimentResourceCapabilityPack
        from edara.agent.exploration_basis import NativeExplorationBindSkill
        from edara.agent.experiment_input import AdoptExperimentDesignSkill
        from edara.agent.measurement_skills import MeasurementModelPort,MeasurementModelSkill,ExperimentVerifySkill
        from edara.agent.container_execution import DockerExperimentExecutor
        from edara.agent.isolated_experiment import IsolatedCodingAdapter,IsolatedExperimentRunner
        from edara.agent.experiment_skills import ExperimentCapabilityPack
        from edara.agent.experiment_resources import environment_binding
        from edara.agent.skill import SkillRegistry
        pt=c.PolicyTransport(store)
        if decision_transform is not None:
            pt.decision_transform=decision_transform
        pt.choose_action=choose_action or (lambda view,chosen:next((a for a in view['legal_actions'] if a['capability_id']=='proposal.method.design'),chosen))
        policy=NativePolicyModel(pt,context_factory=context,parameters=frozen['roles']['policy']['parameters'])
        delegates=(p.FakeProposer(),Reviewer())
        delegates[1].implementation_problem_once=implementation_problem_once
        delegates[1].measurement_design_problem_once=measurement_design_problem_once
        for delegate in delegates:delegate.measurement_case=measurement_case
        if measurement_case:delegates[0].experiment_extra=measurement_case.experiment_fields()
        models=[NativeResearchJSONModel(Transport(store,d),role=role,context_factory=context,parameters=frozen['roles'][role]['parameters'])
                for role,d in zip(('proposer','scientific_reviewer'),delegates)]
        summary=frozen['exploration']['resource_summary']
        proposer=ProposalModelProposer(models[0],p.PROPOSER_IDENTITY,resource_summary=summary)
        reviewer=ProposalModelReviewer(models[1],e.IDENTITY,resource_summary=summary)
        import subprocess
        executor=DockerExperimentExecutor(**{**frozen['exploration']['container'],
            'executable':Path(frozen['exploration']['container']['executable'])},timeout_seconds=60,
            run_command=subprocess.run if actual_container else GroupedContainers(wrong_formal=wrong_formal,
                checker_failure_once=checker_failure_once,missing_checker_output_once=missing_checker_output_once))
        exp_root=store.run_dir/'experiments'
        measurement_ports=[MeasurementModelPort(m,d.identity) for m,d in zip(models,delegates)]
        separated=frozen['schema_version']=='edara.agent-runtime-config/v10'
        repairable=frozen['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10'}
        coder=GroupedCoding();coder.measurement_case=measurement_case
        skills=[NativeExplorationBindSkill(workspace),AdoptExperimentDesignSkill(workspace),
            *ProposalDesignCapabilityPack(workspace,proposer,reviewer,joint_review=True,grouped=True,separated=separated).skills(),
            *ExperimentResourceCapabilityPack(workspace,Path(frozen['experiment']['resource_root']),
                {k:Path(v) for k,v in frozen['experiment']['local_catalog'].items()},None,
                environment=environment_binding(summary,frozen['exploration']['container']['image'])).skills(),
            *ExperimentCapabilityPack(workspace,codex_adapter=IsolatedCodingAdapter(coder=coder,executor=executor,
                environment=summary,max_rounds=3,workspace=workspace),work_root=exp_root,
                python_executable=Path(frozen['experiment']['python_executable']),runner=IsolatedExperimentRunner(executor),
                reviewer=ExperimentModelReviewer(models[1],e.IDENTITY),isolated=True,grouped=True,repairable=repairable,separated=separated).skills(),
            MeasurementModelSkill(workspace,measurement_ports[0],PLAN_CAPABILITY,repairable=repairable,separated=separated),
            MeasurementModelSkill(workspace,measurement_ports[1],REVIEW_CAPABILITY,repairable=repairable,separated=separated),
            MeasurementModelSkill(workspace,measurement_ports[0],CHECKER_CAPABILITY,executor=executor,work_root=exp_root,repairable=repairable,separated=separated),
            ExperimentVerifySkill(workspace,executor,exp_root,separated=separated)]
        if separated:
            from edara.agent.experiment_qualification import MeasurementDefinitionReviewSkill,ExperimentCheckerReviewSkill
            skills.extend([MeasurementDefinitionReviewSkill(workspace,measurement_ports[1]),
                           ExperimentCheckerReviewSkill(workspace,measurement_ports[1])])
        return SkillRegistry(skills),policy,models,None
    return assemble


def advance_until(task, capability):
    from edara.agent.execution_state import read_skill_executions
    for _ in range(80):
        task.loop.step(created_at=c.NOW,policy_model=task.policy)
        matches=[x for x in read_skill_executions(task.store.view()) if x['skill_invocation']['capability_id']==capability and x['skill_result']['status']=='completed']
        if matches:return matches[-1]
        assert task.loop.status()['status']=='running',task.loop.status()
    raise AssertionError('Synthetic chain failed to reach '+capability)
