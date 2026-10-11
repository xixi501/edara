from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

from edara.agent import preparation as contract, preparation_workspace as workspace
from edara.agent.store_v2 import StateStoreError
from test_preparation_execution import spec


def test_multifile_contract_and_legacy_bytes():
    legacy=dict(schema_version=contract.PROGRAM,spec_sha256='a'*64,previous_sha256='b'*64,
                model_receipt_sha256='c'*64,files={'prepare.py':'print(1)'})
    assert contract.validate_program(deepcopy(legacy))==legacy
    with pytest.raises(StateStoreError):contract.validate_program(dict(legacy,files={**legacy['files'],'helper.py':'X=1'}))
    modern=dict(legacy,schema_version=workspace.PROGRAM,environment_sha256='b'*64,revision=0,
                files={'prepare.py':'from helper import X','helper.py':'X=1','config.json':'{}'})
    assert contract.validate_program(modern)==modern
    assert set(workspace.program_sources(modern,{'details':{'files':[]}}))==set(modern['files'])


@pytest.mark.parametrize('path',['../x.py','/x.py','C:/x.py','a\\x.py','NUL.py','aux/a.py','x./a.py','prepare.py/a'])
def test_snapshot_paths_reject_escape_and_collisions(path):
    with pytest.raises(StateStoreError):workspace.files({'prepare.py':'pass',path:'text'})


def test_snapshot_bounds_and_environment_identity():
    with pytest.raises(StateStoreError):workspace.files({'prepare.py':'pass','PREPARE.py':'pass'})
    with pytest.raises(StateStoreError):workspace.files({'prepare.py':'x'*262145})
    env=spec()['requirement']['environment']
    same=dict(env,resource_id='renamed')
    assert workspace.environment_identity(env)==workspace.environment_identity(same)
    changed=deepcopy(env);changed['image']='sha256:'+'b'*64
    assert workspace.environment_identity(env)!=workspace.environment_identity(changed)


@pytest.fixture(scope='module')
def native_seed(tmp_path_factory):
    import api_research_fixture as base
    from preparation_workspace_fixture import setup
    root=tmp_path_factory.mktemp('workspace-seed')
    with pytest.MonkeyPatch.context() as patch,base.open_store(root/'run') as store:
        loop,_,_=setup(store,root,patch)
        loop.research_context.close()
    return root/'run'


def native_open(root):
    import api_research_fixture as base
    codecs=tuple({(c.kind,c.schema):c for c in (*base.CODECS,*base.native.CODECS)}.values())
    return base.AgentStateStoreV2.open(root,codecs=codecs,validators=base.VALIDATORS,writable=True,audit_on_open=False)


@pytest.mark.parametrize('malformed_revision',[False,True])
def test_native_multifile_failure_revision_and_replay(tmp_path,monkeypatch,native_seed,malformed_revision):
    from preparation_workspace_fixture import setup,finish
    shutil.copytree(native_seed,tmp_path/'run')
    with native_open(tmp_path/'run') as store:
        loop,policy,seen=setup(store,tmp_path,monkeypatch,fail_first=True,existing=True)
        generate=seen['transports'][0].response
        def response(prompt):
            value=generate(prompt)
            if malformed_revision and len(seen['generations'])==2 and json.loads(prompt.split('\n<output_correction>',1)[0])['operation']=='preparation.generate':
                return dict(value,unexpected='Repair formatting while retaining the failed execution dependency.')
            return value
        monkeypatch.setattr(seen['transports'][0],'response',response)
        try:
            receipts=finish(loop,policy)
            assert receipts[0]['passed']
            assert len(seen['generations'])==2+int(malformed_revision)
            assert len(seen['reviews'])==2
            repair=seen['generations'][1]['previous']
            assert repair['failure']['passed'] is False
            assert repair['logs']==dict(stdout='actual experiment log\n',stderr='warning\n')
            assert repair['program']['revision']==0
            programs=[store.read_object(ref) for _,ref in store.view().references('research_artifacts') if ref.object_schema==workspace.PROGRAM]
            assert sorted(p['revision'] for p in programs)==[0,1]
            assert all(set(p['files'])=={'prepare.py','helper.py','config.json'} for p in programs)
            assert seen['starts']==[True,True]
            assert not seen['subject'].calls
            assert store.verify()['verdict']=='passed'
            root=store.run_dir
        finally:loop.research_context.close()
    with native_open(root) as reopened:
        assert reopened.verify()['verdict']=='passed'


@pytest.mark.parametrize('phase',['response_received','collected'])
def test_native_resume_reuses_received_response_and_collected_operation(tmp_path,monkeypatch,native_seed,phase):
    from preparation_workspace_fixture import setup,finish
    from edara.agent.container_execution import DockerExperimentExecutor
    class Crash(BaseException):pass
    shutil.copytree(native_seed,tmp_path/'run')
    with pytest.MonkeyPatch.context() as patch,native_open(tmp_path/'run') as store:
        loop,policy,seen=setup(store,tmp_path,patch,existing=True)
        if phase=='response_received':
            transport=seen['transports'][0];obtain=transport.obtain
            def crash(call_id):
                obtain(call_id)
                assert transport.journal.record(call_id)['phase']=='received'
                raise Crash()
            patch.setattr(transport,'obtain',crash)
        else:
            execute=DockerExperimentExecutor.execute
            def crash(self,**kwargs):
                result=execute(self,**kwargs)
                assert result['state']=='removed'
                raise Crash()
            patch.setattr(DockerExperimentExecutor,'execute',crash)
        try:
            with pytest.raises(Crash):finish(loop,policy)
            first_sends=sum(t.sends for t in seen['transports'])
            assert first_sends==(1 if phase=='response_received' else 2)
        finally:loop.research_context.close()
    with native_open(tmp_path/'run') as store:
        loop,policy,seen=setup(store,tmp_path,monkeypatch,existing=True)
        try:
            assert finish(loop,policy)[0]['passed']
            assert seen['transports'][0].sends==0
            assert seen['transports'][1].sends==(1 if phase=='response_received' else 0)
            assert len(seen['starts'])==(1 if phase=='response_received' else 0)
            assert store.verify()['verdict']=='passed'
        finally:loop.research_context.close()


def test_revision_cannot_repeat_program_or_change_environment():
    env=dict(schema_version=contract.STAGE_RECORD,phase='environment',passed=True,spec_sha256='a'*64,details={})
    env_sha=contract.artifact_sha256(env)
    frozen=dict(schema_version=workspace.SPEC,workspace=workspace.configuration())
    frozen_sha=contract.artifact_sha256(frozen);env['spec_sha256']=frozen_sha;env_sha=contract.artifact_sha256(env)
    old=dict(schema_version=workspace.PROGRAM,spec_sha256=frozen_sha,previous_sha256=env_sha,
             environment_sha256=env_sha,revision=0,files={'prepare.py':'pass'},model_receipt_sha256='c'*64)
    old_sha=contract.artifact_sha256(old)
    failure=dict(schema_version=contract.REVIEW,approved=False,program_sha256=old_sha,spec_sha256=frozen_sha)
    failure_sha=contract.artifact_sha256(failure)
    records={env_sha:env,old_sha:old,failure_sha:failure}
    new=dict(old,previous_sha256=failure_sha,revision=1)
    with pytest.raises(StateStoreError,match='unchanged'):workspace.validate_program_lineage(records.__getitem__,frozen,new)
    workspace.validate_program_lineage(records.__getitem__,frozen,dict(new,files={'prepare.py':'print(1)'}))
    with pytest.raises(StateStoreError):workspace.validate_program_lineage(records.__getitem__,frozen,dict(new,revision=2))
    exhausted=dict(old,revision=2);records[old_sha]=exhausted
    with pytest.raises(StateStoreError,match='exhausted'):workspace.generation_metadata(records.__getitem__,frozen,failure)


def test_frozen_configuration_is_explicit():
    from edara.agent.runtime_config import template
    assert 'preparation_workspace' not in template()
    assert template(preparation_workspace=True)['preparation_workspace']==workspace.configuration()
    with pytest.raises(StateStoreError):template('proposal-prefix',preparation_workspace=True)
    with pytest.raises(StateStoreError):workspace.validate_config(dict(workspace.configuration(),max_code_revisions=3))


def test_delivery_identity_survives_renaming():
    from types import SimpleNamespace
    from edara.agent import preparation_delivery as delivery
    frozen=spec();frozen.update(schema_version=workspace.SPEC,workspace=workspace.configuration())
    environment=dict(schema_version=contract.STAGE_RECORD,phase='environment',passed=True)
    env_sha=contract.artifact_sha256(environment)
    call=dict(capability_id='preparation.generate',inputs=dict(spec_sha256='a'*64,previous_sha256=env_sha))
    class View:
        def get(self,collection,key):
            return dict(invocation=call) if collection=='skill_invocations' else environment
        def reference(self,collection,key):return SimpleNamespace(sha256='a'*64)
        def read_object(self,ref):return frozen
    first=delivery.binding(View(),dict(operation_id='first:model:proposer:0'))
    frozen['requirement']['requirement_id']='renamed'
    frozen['requirement']['description']='different prose'
    frozen['requirement']['environment']['resource_id']='renamed-image'
    frozen['requirement']['acceptance'][0]['rule_id']='renamed-acceptance'
    second=delivery.binding(View(),dict(operation_id='another:model:proposer:0'))
    assert first==second and first['profile']=='native-preparation/v2' and first['code_revision']==0


def test_environment_reuse_requires_actual_verified_stage(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.preparation_skills import PreparationSkill
    frozen=spec();raw=b'VALUE=42';sha=hashlib.sha256(raw).hexdigest()
    old=dict(schema_version=contract.STAGE_RECORD,phase='environment',passed=True,
        details=dict(environment_id=workspace.environment_identity(frozen['requirement']['environment']),
            image=frozen['requirement']['environment']['image'],files=[dict(path='environment/example.py',sha256=sha,size_bytes=len(raw))]))
    ref=ObjectRef('r','research_artifact',contract.STAGE_RECORD,contract.artifact_sha256(old),len(json.dumps(old)))
    view=SimpleNamespace(references=lambda c:[('old',ref)])
    blobs={sha:raw}
    store=SimpleNamespace(view=lambda:view,read_object=lambda r:old)
    local=SimpleNamespace(store=store,read_bytes=lambda sha,**kw:blobs[sha])
    skill=PreparationSkill(local,'preparation.environment',version='v2')
    call=dict(inputs=dict(spec_sha256='a'*64,previous_sha256='b'*64),created_at='2026-10-09T00:00:00Z')
    import edara.agent.execution_state as executions
    monkeypatch.setattr(executions,'read_skill_executions',lambda v:[])
    assert skill.reuse_environment(call,frozen,None) is None
    monkeypatch.setattr(executions,'read_skill_executions',lambda v:[dict(skill_invocation=dict(capability_id='preparation.environment'),
        skill_result=dict(status='completed',outputs=dict(passed=True,record_sha256=ref.sha256)))])
    result=skill.reuse_environment(call,frozen,None)
    assert result['details']['reused_from']==ref.as_dict() and result['passed']
    blobs[sha]=b'changed-size'
    with pytest.raises(StateStoreError,match='changed'):skill.reuse_environment(call,frozen,None)


def test_v2_budget_reserves_complete_generation_and_review_segment(monkeypatch):
    from types import SimpleNamespace
    from edara.agent import preparation_delivery as delivery, model_budget_state,work_continuation
    parameters=dict(max_tokens=1000,temperature=0,json_mode=True,request_options={},response_format_json=True)
    roles={role:dict(identity=dict(model_id=role),base_url='https://fixture.invalid',request_input_token_bound=1000)
           for role in ('proposer','scientific_reviewer')}
    config=dict(roles={role:dict(parameters=parameters) for role in roles},billing_policy=dict(pricing=[
        dict(base_url='https://fixture.invalid',model=role,input_microusd_per_million_tokens=1000000,
             output_microusd_per_million_tokens=1000000) for role in roles]))
    fixed=dict(profile='native-preparation/v2',requirement={'scientific_rules':'fixed'},phase='preparation.generate',
               program_sha256=None,code_revision=0)
    monkeypatch.setattr(delivery,'binding',lambda view,request:fixed)
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda view:dict(roles=roles))
    monkeypatch.setattr(work_continuation,'_config',lambda view:config)
    view=SimpleNamespace(references=lambda collection:[])
    request=dict(parameters=parameters,model_identity=roles['proposer']['identity'])
    frozen=delivery.facts(view,request)
    assert frozen['cost_upper_microusd']==36000
    assert all(r['max_deliveries']==6 and r['transport_replacements']==3 for r in frozen['roles'].values())
    assert delivery.remaining_upper(view,frozen,request)==36000
    with pytest.raises(StateStoreError):delivery.facts(view,dict(request,parameters=dict(parameters,max_tokens=1001)))
