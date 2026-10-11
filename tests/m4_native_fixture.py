"""Synthetic M4 joint workflow. No production science or remote calls."""
from copy import deepcopy
import json
import subprocess
import sys

from edara.agent import prepared_subject_data as prepared, first_result_boundary as boundary


def data():
    return dict(schema_version=prepared.SCHEMA, materials=['Synthetic public features only.'],
        items=[dict(item_id=k, prompt='Estimate the probability for synthetic item '+k) for k in ('x','y')],
        truth_kind='observed_binary_outcome', truths=[dict(item_id=k,outcome=i,generative_probability=None,
            source=dict(input_path='data.csv',format='csv',row_index=i,outcome_column='b',
                outcome_mapping=[dict(value='',outcome=0),dict(value='2',outcome=1)],probability_column=None))
            for i,k in enumerate(('x','y'))])


def plan():
    from test_probability_analysis_v2 import plan as template
    p=template(); parameters=p['oracle_parameters']; analysis=parameters['analyses'][0]
    analysis['arms']=[dict(arm_id='pooled',aggregation='mean',minimum_valid_count=1,
        members=[dict(condition_id='baseline',agent_id=k,round=0,replicate=0) for k in ('analyst','critic')])]
    parameters['outputs']=[dict(key='brier',analysis_id='main',statistic='mean',metric='brier',left='pooled',right=None)]
    p['critical_quantities']=[dict(key='brier',definition='Mean Brier score of the two-agent arithmetic mean.',
        unit='dimensionless',absolute_tolerance=1e-10,relative_tolerance=1e-10)]
    return p


# Two self-contained fixture programs use different selection and arithmetic.
PREFIX='''import argparse,json,math
from decimal import Decimal
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
d=json.load(open(a.input));p=d['analysis_plan']['oracle_parameters'];arm=p['analyses'][0]['arms'][0]
scores=[]
'''
PRIMARY=PREFIX+'''index={(r['item_id'],r['condition_id'],r['agent_id'],r['round'],r['replicate']):r for r in d['observations']}
for item in p['population']:
 values=[]
 for m in arm['members']:
  r=index.get((item['item_id'],m['condition_id'],m['agent_id'],m['round'],m['replicate']))
  if r and r['status']=='completed': values.append(json.loads(r['model_content'])['probability'])
 if len(values)>=arm['minimum_valid_count']:scores.append((math.fsum(values)/len(values)-item['outcome'])**2)
value=math.fsum(scores)/len(scores) if scores else None
'''
INDEPENDENT=PREFIX+'''for item in p['population']:
 values=[]
 for r in d['observations']:
  if r['item_id']==item['item_id'] and r['status']=='completed' and any(all(r[k]==m[k] for k in m) for m in arm['members']):
   values.append(Decimal(str(json.loads(r['model_content'])['probability'])))
 if len(values)>=arm['minimum_valid_count']:scores.append((sum(values,Decimal(0))/len(values)-item['outcome'])**2)
value=float(sum(scores,Decimal(0))/len(scores)) if scores else None
'''
SUFFIX='''json.dump({'schema_version':'edara.api-analysis-result/v1','quantities':[{'key':'brier','unit':'dimensionless','value':value,'n':len(scores),'missing_reason':None if scores else 'no_complete_pairs'}],'limitations':[]},open(a.output,'w'))
'''
PRIMARY+=SUFFIX
INDEPENDENT+=SUFFIX


class Executor:
    image='sha256:'+'a'*64
    def execute(self,*,operation_directory,source_directory,input_directory,**kwargs):
        assert (source_directory/'analyze.py').read_text() in {PRIMARY,INDEPENDENT}
        out=operation_directory/'outputs';out.mkdir(parents=True,exist_ok=True)
        run=subprocess.run([sys.executable,'-I',str(source_directory/'analyze.py'),'--input',
            str(input_directory/'manifest.json'),'--output',str(out/'result.json')],capture_output=True,timeout=10)
        return dict(state='removed',result=dict(exit_code=run.returncode,source_unchanged=True))


class Extension:
    def configure(self,config,root,auth,store):
        from edara.agent import preparation_workspace,resource_discovery,preparation_authority,policy_source_context
        config['research']=dict(intent=root['objective'],constraints=['Synthetic API experiment only.'],
            uncertainties=['Synthetic fixtures do not establish scientific validity.'])
        config.update(prepared_subject_data=prepared.configuration(),research_cycle=dict(boundary.CONFIG),
            preparation_workspace=preparation_workspace.configuration(),resource_discovery=resource_discovery.configuration(),
            policy_source_context=policy_source_context.configuration(),
            analysis=dict(timeout_seconds=1800,container=dict(executable='docker',context='fixture',image=Executor.image,cpus=1,memory_bytes=1024**3,pids_limit=64)))
        root['allowed_capabilities']=sorted(set(root['allowed_capabilities'])|set(resource_discovery.CAPABILITIES)|set(preparation_authority.CAPABILITIES))
        for role in ('proposer','scientific_reviewer','policy'):
            config['roles'].setdefault(role,dict(parameters=dict(max_tokens=32768,temperature=0,
                response_format_json=True,request_options={})))
        self.config=config

    def setup(self,loop,policy,subject,transports,tmp_path,monkeypatch):
        from resource_discovery_fixture import complete_ports
        from edara.agent.api_analysis_skills import AnalysisRunSkill
        self.loop=loop
        self.prior_subject_calls=len(loop.store.view().references('subject_calls'))
        old=loop.registry.resolve('proposal.method.design')
        configuration=deepcopy(self.config)
        configuration['roles']={r:dict(identity=t.identity,parameters=dict(max_tokens=32768,temperature=0,
            response_format_json=True,request_options={})) for r,t in zip(('proposer','scientific_reviewer','policy'),(*transports,policy.transport))}
        def preparation_author(body,payload):
            if body['operation']=='preparation.generate' and 'edara.prepared-subject-data/v1' in json.dumps(body):
                return dict(files={'prepare.py':'# P222_PREPARED\nprint("synthetic source-checked fixture")'})
            return payload
        build,self.http,self.docker=complete_ports(tmp_path,author_fault=preparation_author,prepared_output=data())
        registry,_,models,network=build(loop.store,old.workspace,configuration,loop.research_context)
        loop.registry._skills.update(registry._skills)
        loop.model_ports=tuple(loop.model_ports)+tuple(models)
        loop.network_transport=network
        for role in ('primary','independent'):
            cap='analysis.'+role+'.run'
            loop.registry._skills[cap]=AnalysisRunSkill(old.workspace,Executor(),tmp_path/'m4-analysis',role=role)
        subject.raw=subject.raw.replace(b'error',b'probability')
        subject.ledger=policy.transport.ledger
        subject.bind_request=subject.ledger.bind_request
        previous=policy.transport.decision_transform
        def decision(view,action,value):
            value=previous(view,action,value)
            if value.get('experiment_commitment'):
                value['experiment_commitment']['collection_cost_limit_microusd']=30000
            if value['schema_version']=='edara.agent-skill-selection/v1':
                from edara.agent.policy import _DECISION_ACTION_TYPE
                value=dict(value);value.pop('capability_id')
                value.update(schema_version='edara.agent-policy-decision/v3',selected_action_id=action['action_id'],
                    decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']))
            if action.get('result_action_intent_schema'):
                value['result_action_intent']=dict(schema_version=action['result_action_intent_schema'],objective='Later authorized replication.',
                    rationale='Synthetic sample only.',completion_conditions=['Independent new sample.'])
            return value
        policy.transport.decision_transform=decision
        for transport in transports:
            original=transport.response
            def respond(prompt,original=original):
                body=json.loads(prompt.split('\n<output_correction>',1)[0]);op=body['operation']
                if op.startswith('implement_'):return dict(code=INDEPENDENT if 'independent' in op else PRIMARY)
                if op.endswith('_analysis_code'):return dict(accepted=True,issues=[],known_cases=[])
                if op=='review_scientific_results':return dict(scientifically_valid=True,outcome='inconclusive',
                    conclusions=['Synthetic mean Brier score is 0.3125.'],limitations=['Two synthetic source rows.'],issues=[])
                return original(prompt)
            monkeypatch.setattr(transport,'response',respond)

    def author(self,body,payload):
        op=body['operation'];payload=deepcopy(payload)
        if op=='science.define':
            payload['independent_samples']=2
            payload['acceptance_basis']=[dict(requirement_id='prepared',output='data.json',basis='independent_reference',
                reference='Frozen source CSV rows and explicit label mapping.',independence='Harness rereads original bytes and rows independently of generated preparation code.')]
        elif op=='design_method':
            acquired=body['resource_summary']['discovery_manifests'][0]
            payload['preparation_requirements']=[dict(requirement_id='prepared',description='Source-bound binary-label fixture.',
                scientific_rules='Preserve both source rows; map empty string to zero and 2 to one; keep truths authors-only.',
                inputs=acquired['inputs'],environment=acquired['environment'],outputs=[dict(path='data.json',format='json',max_bytes=10000)],
                acceptance=[dict(rule_id='schema',path='data.json',kind='json_equals',pointer=['schema_version'],expected=prepared.SCHEMA)],
                required_before='experiment_design',randomness=dict(mode='deterministic',seeds=[],repetitions=1),visibility='authors_only',resources=[])]
        elif op.startswith('proposal.composition.'):
            if op.endswith('.core'):payload['scientific_manifest']['sampling']['planned_item_count']=2
            if op.endswith('.analysis'):
                value=plan();value.pop('schema_version');value.pop('unit_of_analysis')
                value['oracle_parameters'].pop('population');value['oracle_parameters'].pop('truth_kind')
                payload['analysis_plan']=value
            if op.endswith('.protocol'):
                payload.pop('item_manifest');payload['protocol'].pop('materials');payload['protocol']['response_fields']=['probability']
            if op.endswith('.execution'):payload['preparation_requirements']=[]
        return payload

    def finish(self,loop,policy,subject,transports):
        from api_research_fixture import NOW
        from test_first_result_boundary import assert_atomic_decision
        status=loop.run(clock=lambda:NOW,policy_model=policy)
        assert loop.store.view().get('run_control','current')['reason_code']=='first_result_decision_saved',status
        assert len(subject.calls)+self.prior_subject_calls==4
        assert len(loop.store.view().references('subject_calls'))==4
        assert_atomic_decision(loop.store)
        card=loop.registry.resolve('proposal.method.design').workspace.read_json(boundary.current(loop.store.view())['collection']['execution_card_sha256'])
        assert card['subject_api']['items']==prepared.items(data())
        assert card['analysis_plan']['oracle_parameters']['population']==prepared.population(data())
        assert card['subject_api']['schema_version']==prepared.SUBJECT_SCHEMA
        from edara.agent.resource_discovery import RECORD
        workspace=loop.registry.resolve('proposal.method.design').workspace
        acquired=[workspace.read_json(ref.sha256) for _,ref in loop.store.view().references('research_artifacts')
            if ref.object_schema==RECORD]
        assert any(record['phase']=='acquire' and record['passed'] for record in acquired)

