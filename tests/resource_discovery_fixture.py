"""Journaled synthetic discovery task using the production runtime and Kernel."""
import json
from types import SimpleNamespace
import runtime_fixture as base
import native_proposal_fixture as model_fixture
import control_fixture as policy_fixture
from edara.agent.model_transport import NativeResearchJSONModel
from edara.agent.native_policy import NativePolicyModel
from edara.agent.resource_discovery import CAPABILITIES
from edara.agent.resource_skills import ResourceSkill
from edara.agent.preparation_skills import PreparationSkill
from edara.agent.preparation_authority import CAPABILITIES as PREPARATION
from edara.agent.skill import SkillRegistry


def configuration():
    config=base.configuration('resource-preparation')
    config['analysis']['container']=dict(executable='docker',context='fixture',image='sha256:'+'a'*64,
        cpus=1,memory_bytes=1024**3,pids_limit=64)
    return config


def ports(*,response=None,fetch_factory=None,executor=None):
    def build(store,workspace,config,context):
        transports=[model_fixture.ProposalTransport(store,SimpleNamespace(identity=config['roles'][role]['identity']))
                    for role in ('proposer','scientific_reviewer')]
        for transport in transports:
            transport.response=response or (lambda prompt:dict(decision='stop',need='No suitable authorized data',queries=[],rationale='Synthetic explicit stop.'))
        models=[NativeResearchJSONModel(t,role=role,context_factory=context,parameters=config['roles'][role]['parameters'])
                for t,role in zip(transports,('proposer','scientific_reviewer'))]
        policy_transport=policy_fixture.PolicyTransport(store)
        def decision(view,action,value):
            if value['schema_version']=='edara.agent-skill-selection/v1':
                from edara.agent.policy import _DECISION_ACTION_TYPE
                value=dict(value);value.pop('capability_id')
                value.update(schema_version='edara.agent-policy-decision/v3',selected_action_id=action['action_id'],
                    decision_type=next(k for k,v in _DECISION_ACTION_TYPE.items() if v==action['action_type']))
            return value
        policy_transport.decision_transform=decision
        policy=NativePolicyModel(policy_transport,context_factory=context,parameters=config['roles']['policy']['parameters'])
        from edara.agent.network_state import NetworkTransport
        network=NetworkTransport(store)
        fetch=None if fetch_factory is None else fetch_factory(network,store.run_dir/'discovery-http',config['resource_discovery'])
        skills=[ResourceSkill(workspace,c,model=models[0],identity=transports[0].identity,fetch=fetch,executor=executor,
                              root=store.run_dir/'resource-discovery',
                              model_version='v2' if config.get('prepared_subject_data') else 'v1') for c in CAPABILITIES]
        from edara.agent.preparation_acquisition import PreparationAcquirer
        skills.extend(PreparationSkill(workspace,c,version='v2',environment_version='v3' if config.get('prepared_subject_data') else None,model=models[int(c.endswith('review'))],
            identity=transports[int(c.endswith('review'))].identity,executor=executor,root=store.run_dir/'preparation',
            acquirer=PreparationAcquirer(network)) for c in PREPARATION)
        return SkillRegistry(skills),policy,tuple(models),network
    return build


def complete_ports(root,*,author_fault=None,unlicensed=False,unlicensed_first=False,transient_document=False,prepared_output=None):
    """HTTP and Docker are synthetic; every native record/validator is real."""
    import hashlib
    from pathlib import Path
    from urllib.parse import urlsplit
    from test_resource_discovery import PackageIndex,target,Response
    from edara.agent.resource_fetch import ResourceFetch
    from edara.agent.resource_skills import tabular_profile
    from test_container_execution import Docker
    from edara.agent.container_execution import DockerExperimentExecutor
    raw=b'a,b\nx,\n,2\n';revision='b'*40;data_hash=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    packages=PackageIndex(root);packages.add('table','1.0')
    http=[];docker=Docker(root/'unused');code=None
    def run(command,**kwargs):
        nonlocal code
        args=command[3:]
        if args[1]=='create':
            mounts={a.split(',target=')[1].split(',')[0]:Path(a.split('source=',1)[1].split(',target=')[0]) for a in args if a.startswith('type=bind,source=')}
            docker.outputs=mounts['/outputs'];code=(mounts['/code']/'prepare.py').read_text()
        result=docker(command,**kwargs)
        if args[1]=='logs' and code and '_ed_profile' in code:
            import subprocess
            usage=dict(input_paths=['/inputs/data/data.csv'],packages=[dict(name='table',version='1.0',calls_after_input_open=3,modules=['table'])])
            result=subprocess.CompletedProcess(command,0,('EDARA_RESOURCE_USAGE:'+json.dumps(usage)+'\n').encode(),b'')
        if args[1]=='wait':
            (docker.outputs/'raw.csv').unlink()
            value=target() if 'sys_tags' in code else {'packages':[{'name':'table','version':'1.0'}]} if 'pip' in code and '--target' in code else {'profiles':[tabular_profile(raw,'data.csv')]}
            (docker.outputs/'result.json').write_text(json.dumps(value),encoding='utf8')
            if prepared_output is not None and 'P222_PREPARED' in code:
                (docker.outputs/'result.json').unlink()
                (docker.outputs/'data.json').write_text(json.dumps(prepared_output),encoding='utf8')
        return result
    executor=DockerExperimentExecutor(executable=Path('docker'),context='fixture',image='sha256:'+'a'*64,
        cpus=1,memory_bytes=1024**3,pids_limit=64,timeout_seconds=1800,run_command=run)
    class Opener:
        handlers=[]
        def open(self,request,timeout):
            url=request.full_url;http.append(url);path=urlsplit(url).path
            if transient_document and path.endswith('README.md') and http.count(url)==1:
                from urllib.error import URLError
                raise URLError('synthetic TLS EOF before body')
            if 'pypi.org' in url or 'files.pythonhosted.org' in url:data=packages.get('pypi',url)[0]
            elif path=='/search/repositories':data=json.dumps({'items':[dict(full_name='sample/'+name,description='Small table',license=None if unlicensed or unlicensed_first and name=='one' else {'spdx_id':'MIT'},default_branch='main') for name in ('one','two')]}).encode()
            elif '/commits/' in path:data=json.dumps({'sha':revision}).encode()
            elif '/git/trees/' in path:data=json.dumps({'tree':[dict(type='blob',path='README.md',sha='c'*40,size=9),dict(type='blob',path='data.csv',sha=data_hash,size=len(raw))]}).encode()
            elif path.endswith('README.md'):data=b'MIT licensed fixture data.'
            elif path.endswith('data.csv'):data=raw
            else:raise AssertionError(url)
            return Response(data)
    def fetch(network,path,config):return ResourceFetch(network,path,config,opener_factory=lambda *args:Opener())
    def response(prompt):
        p=json.loads(prompt);op=p['operation']
        if op=='resource.plan':return dict(decision='search',need='Profile a small public table.',queries=[dict(source='github',query='small csv')],rationale='Compare bounded public fixtures.')
        if op=='resource.select':return dict(decision='select',comparisons=[dict(candidate_id='github:sample/'+name,suitability='MIT; documented small CSV.') for name in ('one','two')],candidate_id='github:sample/one',paths=['data.csv'],packages=['table'],rationale='Small documented data and a compatible binary table package.')
        if op=='resource.prepare':
            a=p['prior']['acquire']['payload']
            return {'preparation_requirements':[dict(requirement_id='profile',description='Tabular profile',scientific_rules='Use the table package to count rows, columns and literal empty strings; report hashes and imported package versions.',
                inputs=a['inputs'],environment=a['environment'],outputs=[dict(path='result.json',format='json',max_bytes=10000)],
                acceptance=[dict(rule_id='profiles',path='result.json',kind='json_equals',pointer=['profiles'],expected=a['independent_profiles'])],
                required_before='analysis',randomness=dict(mode='deterministic',seeds=[],repetitions=1),visibility='authors_only',resources=[])]}
        if op=='preparation.generate':return {'files':{'prepare.py':'# synthetic program\nprint("fixture")'}}
        if op=='preparation.review':return dict(approved=True,issues=[])
        raise AssertionError(op)
    def answer(prompt):
        body,end=json.JSONDecoder().raw_decode(prompt)
        if prompt[end:].strip():assert '<output_correction>' in prompt[end:]
        result=response(json.dumps(body))
        return result if author_fault is None else author_fault(body,result)
    return ports(response=answer,fetch_factory=fetch,executor=executor),http,docker
