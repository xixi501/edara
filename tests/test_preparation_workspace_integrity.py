"""Independent native validators reject forged outcomes and sibling masking."""
from copy import deepcopy
import hashlib
from types import SimpleNamespace

import pytest

from edara.agent import preparation as contract,preparation_workspace as workspace
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef,StateStoreError,digest
from test_preparation_execution import spec


@pytest.mark.parametrize('change',[{'state':'running'},{'exit_code':1},{'source_unchanged':False},
                                    {'stop_reason':'timeout'},{'oom_killed':True}])
def test_environment_cannot_promote_failed_operation(monkeypatch,change):
    from edara.agent import preparation_state as state
    from edara.agent.preparation_acquisition import ENVIRONMENT_PROGRAM,wheel_lock
    from edara.agent.preparation_execution import manifest_entry
    from edara.agent.research_workspace_v2 import _BYTE_KINDS
    old=spec();declared=deepcopy(old['requirement'])
    declared['environment']['wheels']=[dict(name='fixture',version='1.0',filename='fixture-1.0-py3-none-any.whl',
        resource_id='wheel',sha256='d'*64,size_bytes=100)]
    frozen=contract.build_spec(ObjectRef.parse(old['source_ref']),declared,{},created_at=old['created_at'],
                               workspace=workspace.configuration())
    sha=contract.artifact_sha256(frozen);env=declared['environment']
    inputs=[manifest_entry('manifest.json',b'{}'),manifest_entry('requirements.lock',wheel_lock(env['wheels']).encode()),
            dict(path='wheels/'+env['wheels'][0]['filename'],sha256='d'*64,size_bytes=100)]
    binding=dict(operation_id='environment-'+digest(dict(spec=frozen,environment=env)),kind='preparation',purpose='preparation',
        preparation_spec_sha256=sha,image=env['image'],entrypoint='prepare.py',
        arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        source_files=[manifest_entry('prepare.py',ENVIRONMENT_PROGRAM.encode())],input_files=sorted(inputs,key=lambda r:r['path']),
        **{k:env[k] for k in ('cpus','memory_bytes','pids_limit','timeout_seconds')})
    empty=hashlib.sha256(b'').hexdigest()
    operation=dict(state='removed',binding=binding,binding_sha256=hashlib.sha256(canonical_json_bytes(binding)).hexdigest(),
        result=dict(exit_code=0,source_unchanged=True,oom_killed=False,output_files=[],stdout_sha256=empty,stderr_sha256=empty))
    for key,value in change.items():
        (operation if key in {'state','stop_reason'} else operation['result'])[key]=value
    raw=canonical_json_bytes(operation);op_sha=hashlib.sha256(raw).hexdigest()
    record=dict(schema_version=contract.STAGE_RECORD,spec_sha256=sha,previous_sha256='0'*64,phase='environment',passed=True,
        details=dict(environment_id=workspace.environment_identity(env),files=[],operation_sha256=op_sha))
    record_sha=contract.artifact_sha256(record)
    objects={sha:frozen,record_sha:record};blobs={op_sha:raw,empty:b''}
    refs={k:ObjectRef('r','research_artifact',v['schema_version'],k,len(canonical_json_bytes(v))) for k,v in objects.items()}
    refs.update({k:ObjectRef('r',*_BYTE_KINDS['experiment'],k,len(v)) for k,v in blobs.items()})
    view=SimpleNamespace(references=lambda collection:list(refs.items()),read_object=lambda ref:objects[ref.sha256],
                         read_blob=lambda ref:blobs[ref.sha256])
    row=dict(skill_spec=dict(skill_version='v2'),skill_invocation=dict(capability_id='preparation.environment',
        inputs=dict(spec_sha256=sha,previous_sha256='0'*64)),skill_result=dict(status='completed',
        outputs=dict(spec_sha256=sha,record_sha256=record_sha,passed=True)))
    monkeypatch.setattr(state,'read_skill_execution',lambda v,r:row)
    batch=SimpleNamespace(updates=[SimpleNamespace(collection='executions',value=None)],audit_refs=[])
    with pytest.raises(StateStoreError,match='actual execution result'):state.validate_transition(view,batch)
    # Retain the same failed operation and correctly mark its outcome; it remains replayable.
    record['passed']=False;row['skill_result']['outputs']['passed']=False
    state.validate_transition(view,batch)


def test_failed_requirements_and_resource_gaps_are_independent(monkeypatch):
    from edara.agent import execution_state,preparation_revision as revision,preparation_authority,preparation_resources
    source=ObjectRef.parse(spec()['source_ref']);objects={};rows=[]
    frozen={name:dict(schema_version=workspace.SPEC,workspace=workspace.configuration(),source_ref=source.as_dict(),
                      requirement={'requirement_id':name}) for name in ('a','b')}
    for value in frozen.values():objects[contract.artifact_sha256(value)]=value
    def append(name,phase,passed,revision_number=None):
        spec_sha=contract.artifact_sha256(frozen[name]);key=f'{name}-{len(rows)}'
        record=dict(schema_version=contract.STAGE_RECORD,phase=phase,passed=passed)
        if phase=='review':
            program=dict(schema_version=workspace.PROGRAM,spec_sha256=spec_sha,revision=revision_number,environment_sha256='e'*64)
            program_sha=contract.artifact_sha256(program);objects[program_sha]=program
            record=dict(schema_version=contract.REVIEW,approved=passed,program_sha256=program_sha)
        objects[key]=record
        rows.append(dict(skill_invocation=dict(invocation_id=key,capability_id='preparation.'+phase,
            source_state_ref=dict(sequence=len(rows))),skill_result=dict(status='completed',
            outputs=dict(spec_sha256=spec_sha,record_sha256=key,passed=passed))))
        return key
    view=SimpleNamespace(get=lambda collection,key:objects[key],references=lambda collection:
                         [(r['skill_invocation']['invocation_id'],r) for r in rows] if collection=='executions' else [])
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda v:rows)
    monkeypatch.setattr(execution_state,'read_skill_execution',lambda v,r:r)
    failed_a=append('a','environment',False);append('b','verify',True)
    assert workspace.unresolved_failures(view,source)=={failed_a}
    assert revision.failed_preparation(view,source)[0]['skill_invocation']['invocation_id']==failed_a
    append('a','verify',True)
    assert revision.failed_preparation(view,source) is None
    append('a','review',False,0)
    assert revision.failed_preparation(view,source) is None  # Code debugging retains its own obligation.
    exhausted_b=append('b','review',False,2)
    assert workspace.unresolved_failures(view,source)=={exhausted_b}
    append('b','verify',True)
    monkeypatch.setattr(preparation_authority,'current',lambda v:{})
    monkeypatch.setattr(preparation_resources,'active_designs',lambda v:[(source,{},dict(schema_version='edara.method-design/v3'))])
    monkeypatch.setattr(revision,'resource_gaps',lambda v,r:[('independent-b-resource',{'status':'declined'})])
    assert revision.targets(view)==[(source,{})]


def test_operation_manifest_order_preserves_binding_and_rejects_tampering():
    from pathlib import PureWindowsPath
    from edara.agent.preparation_execution import verify_operation_binding,manifest_entry
    frozen=spec();env=frozen['requirement']['environment']
    source={'prepare.py':b'pass','pkg/module.py':b'X=1','pkg-config.py':b'X=2',
            'pkg/NOTICE':b'notice','pkg/alpha.py':b'X=3'}
    inputs=[manifest_entry(path,path.encode()) for path in ('manifest.json','environment/numpy/core.py',
        'environment/numpy-1.dist-info/LICENSE','environment/numpy-1.dist-info/entry_points.txt',
        'environment/numpy/NOTICE','environment/numpy/alpha.py','environment/numpy.libs/lib.so')]
    windows_order=lambda rows:sorted(rows,key=lambda row:PureWindowsPath(row['path']))
    binding=dict(operation_id='manifest-order',kind='preparation',purpose='preparation',
        preparation_spec_sha256=contract.artifact_sha256(frozen),image=env['image'],entrypoint='prepare.py',
        arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        source_files=windows_order([manifest_entry(path,raw) for path,raw in source.items()]),
        input_files=windows_order(inputs),**{k:env[k] for k in ('cpus','memory_bytes','pids_limit','timeout_seconds')})
    assert binding['input_files']!=sorted(inputs,key=lambda row:row['path'])
    assert binding['source_files']!=sorted(binding['source_files'],key=lambda row:row['path'])
    operation=dict(binding=binding,binding_sha256=hashlib.sha256(canonical_json_bytes(binding)).hexdigest())
    before=canonical_json_bytes(operation)
    verify_operation_binding(operation,spec=frozen,operation_id='manifest-order',sources=source,inputs=inputs)
    assert canonical_json_bytes(operation)==before
    for field in ('source_files','input_files'):
        for changed in ('duplicate','sha256','size_bytes','path'):
            wrong=deepcopy(operation);rows=wrong['binding'][field]
            if changed=='duplicate':rows.append(dict(rows[0]))
            elif changed=='sha256':rows[0]['sha256']='f'*64
            elif changed=='size_bytes':rows[0]['size_bytes']+=1
            else:rows[0]['path']='unexpected.txt'
            wrong['binding_sha256']=hashlib.sha256(canonical_json_bytes(wrong['binding'])).hexdigest()
            with pytest.raises(StateStoreError,match='approved code'):
                verify_operation_binding(wrong,spec=frozen,operation_id='manifest-order',sources=source,inputs=inputs)
    with pytest.raises(StateStoreError,match='approved code'):
        verify_operation_binding(operation,spec=frozen,operation_id='manifest-order',sources=source,inputs=inputs+[inputs[0]])
    wrong=deepcopy(operation);wrong['binding_sha256']='0'*64
    with pytest.raises(StateStoreError,match='approved code'):
        verify_operation_binding(wrong,spec=frozen,operation_id='manifest-order',sources=source,inputs=inputs)
