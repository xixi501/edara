from copy import deepcopy
import hashlib
import json
from edara.agent.preparation import build_spec,requirement
from edara.agent.preparation_execution import check_outputs
from edara.agent.container_execution import file_manifest
from edara.agent.store_v2 import ObjectRef,StateStoreError
import pytest
from test_container_execution import setup


def spec():
    source=ObjectRef('r','research_artifact','edara.method-design/v2','a'*64,1)
    return build_spec(source,dict(requirement_id='fixed-conversion',description='Convert fixed fixture',
        scientific_rules='Preserve each given value exactly, preserving order.',inputs=[],resources=[],
        environment=dict(resource_id='image',image='sha256:'+'a'*64,wheels=[],cpus=1,
            memory_bytes=1024**3,pids_limit=64,timeout_seconds=10),
        outputs=[dict(path='values.json',format='json',max_bytes=1024)],
        acceptance=[dict(rule_id='reference',path='values.json',kind='json_equals',pointer=[],expected=[1,2,3])],
        required_before='experiment_design',visibility='authors_only',
        randomness=dict(mode='deterministic',seeds=[],repetitions=1)),{},created_at='2026-01-01T00:00:00Z')


def operation(root):
    return dict(state='removed',result=dict(exit_code=0,source_unchanged=True,oom_killed=False,
                                          output_files=file_manifest(root)))


def test_successful_exit_does_not_validate_wrong_output(tmp_path):
    root=tmp_path/'outputs';root.mkdir();(root/'values.json').write_text('[1,2,4]')
    result=check_outputs(spec(),root,operation(root))
    assert not result['passed']
    assert not next(c for c in result['checks'] if c['rule_id']=='reference')['passed']


def test_two_data_shapes_use_independent_acceptance(tmp_path):
    root=tmp_path/'outputs';root.mkdir();path=root/'values.json';path.write_text('[1,2,3]')
    assert check_outputs(spec(),root,operation(root))['passed']
    value=spec();r=value['requirement'];r['scientific_rules']='All declared identifiers unique; probabilities in [0,1].'
    r['acceptance']=[dict(rule_id='ids',path='values.json',kind='json_unique',pointer=['ids'],expected=True),
        dict(rule_id='probability',path='values.json',kind='json_range',pointer=['p'],expected=[0,1])]
    value=build_spec(ObjectRef.parse(value['source_ref']),r,{},created_at=value['created_at'])
    path.write_text('{"ids":["x","y"],"p":[0.1,0.9]}')
    assert check_outputs(value,root,operation(root))['passed']
    path.write_text('{"ids":["x","x"],"p":[0.1,1.1]}')
    assert not check_outputs(value,root,operation(root))['passed']


def test_preparation_container_has_no_collection_binding_and_recovers(tmp_path):
    executor,docker,args=setup(tmp_path)
    source=args['source_directory'];(source/'analyze.py').rename(source/'prepare.py')
    args.update(entrypoint='prepare.py',kind='preparation',preparation_spec_sha256='d'*64,
                source_files=file_manifest(source));args.pop('card_sha256')
    result=executor.execute(**args)
    assert result['schema_version']=='edara.container-operation/v2'
    assert result['binding']['purpose']=='preparation'
    assert 'card_sha256' not in result['binding']
    assert executor.execute(**args)==result
    assert sum(c[1]=='start' for c in docker.calls)==1
    with pytest.raises(StateStoreError,match='pretend'):
        executor.execute(**args,card_sha256='b'*64)


def test_preparation_rejects_missing_scientific_and_randomness_rules():
    value=spec()['requirement'];value['scientific_rules']=''
    with pytest.raises(StateStoreError): requirement(value)
    value=spec()['requirement'];value['randomness']['mode']='seeded'
    with pytest.raises(StateStoreError): requirement(value)

def test_preparation_content_hash_uses_actual_artifact_encoding():
    from edara.agent.preparation import artifact_sha256
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.store_v2 import digest
    value=spec()
    assert artifact_sha256(value)==hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    assert artifact_sha256(value)!=digest(value)


def test_operation_identity_checks_exact_code_inputs_and_limits():
    from edara.agent.preparation_execution import verify_operation_binding,manifest_entry
    from edara.agent.preparation import artifact_sha256
    from edara.agent.contracts import canonical_json_bytes
    value=spec();env=value['requirement']['environment'];source=b'print(1)'
    files=[manifest_entry('manifest.json',b'{}')]
    binding=dict(operation_id='fixed',kind='preparation',purpose='preparation',
        preparation_spec_sha256=artifact_sha256(value),image=env['image'],entrypoint='prepare.py',
        arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
        source_files=[manifest_entry('prepare.py',source)],input_files=files,
        **{k:env[k] for k in ('cpus','memory_bytes','pids_limit','timeout_seconds')})
    operation=dict(binding=binding,binding_sha256=hashlib.sha256(canonical_json_bytes(binding)).hexdigest())
    verify_operation_binding(operation,spec=value,operation_id='fixed',source=source,inputs=files)
    for key,replacement in [('purpose','analysis'),('input_files',[]),('source_files',[]),('cpus',2)]:
        wrong=deepcopy(operation);wrong['binding'][key]=replacement
        wrong['binding_sha256']=hashlib.sha256(canonical_json_bytes(wrong['binding'])).hexdigest()
        with pytest.raises(StateStoreError,match='approved code'):
            verify_operation_binding(wrong,spec=value,operation_id='fixed',source=source,inputs=files)
