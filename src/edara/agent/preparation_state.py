"""Recompute preparation provenance and independent checks during native replay."""
from .preparation import artifact_sha256
import json
from . import preparation as contract
from .store_v2 import ObjectRef, StateStoreError, digest
from .execution_state import read_skill_execution


def validate_transition(view, batch):
    executions=[u for u in batch.updates if u.collection=='executions']
    if not executions:
        return
    refs={ref.sha256:ref for _,ref in view.references('research_artifacts')}
    refs.update({ref.sha256:ref for ref in batch.audit_refs})
    refs.update({u.value.sha256:u.value for u in batch.updates if u.collection=='research_artifacts'})
    def read(sha):
        ref=refs.get(sha)
        if ref is None or ref.kind!='research_artifact':
            raise StateStoreError('Preparation artifact is outside its committed source/output set.')
        return view.read_object(ref)
    def blob(sha):
        from .research_workspace_v2 import _BYTE_KINDS
        ref=refs.get(sha)
        if ref is None or (ref.kind,ref.object_schema)!=_BYTE_KINDS['experiment']:
            raise StateStoreError('Preparation output bytes are outside its frozen artifacts.')
        return view.read_blob(ref)
    for update in executions:
        row=read_skill_execution(view,update.value)
        call,result=row['skill_invocation'],row['skill_result']
        if not call['capability_id'].startswith('preparation.') or result['status']!='completed':
            continue
        spec=contract.validate_spec(read(call['inputs']['spec_sha256']))
        from . import preparation_workspace as workspace
        modern=workspace.enabled(spec)
        version=row['skill_spec']['skill_version']
        if modern!=(version=='v2' or version=='v3' and call['capability_id']=='preparation.environment'):
            raise StateStoreError('Preparation invocation version changed its frozen workspace.')
        if result['outputs']['spec_sha256']!=artifact_sha256(spec):
            raise StateStoreError('Preparation result changed its scientific specification.')
        record=read(result['outputs']['record_sha256'])
        if record['spec_sha256']!=artifact_sha256(spec):
            raise StateStoreError('Preparation artifact changed its scientific specification.')
        phase=call['capability_id'].split('.')[1]
        expected={'generate':workspace.PROGRAM if modern else contract.PROGRAM,'review':contract.REVIEW,'verify':contract.RECEIPT}.get(phase,contract.STAGE_RECORD)
        if record['schema_version']!=expected:
            raise StateStoreError('Preparation stage returned another artifact contract.')
        passed=record.get('approved',record.get('passed',True))
        if passed!=result['outputs']['passed']:
            raise StateStoreError('Preparation result contradicts its validation record.')
        previous=call['inputs']['previous_sha256']
        if phase in {'acquire','environment','run','generate'} and record['previous_sha256']!=previous:
            raise StateStoreError('Preparation stage changed its selected predecessor.')
        if phase=='review' and record['program_sha256']!=previous:
            raise StateStoreError('Preparation review belongs to another program.')
        if phase=='generate' and modern:
            workspace.validate_program_lineage(read,spec,record)
        if phase=='acquire':
            expected=[dict(item,artifact_sha256=item['sha256']) for item in spec['requirement']['inputs']]
            if record['details']['files']!=expected:
                raise StateStoreError('Acquisition changed the declared input manifest.')
            for item in expected:
                if len(blob(item['artifact_sha256']))!=item['size_bytes']:
                    raise StateStoreError('Acquired input differs from its frozen size.')
        reused=None
        if phase=='environment' and modern:
            if record['details'].get('environment_id')!=workspace.environment_identity(spec['requirement']['environment']):
                raise StateStoreError('Preparation environment identity changed.')
            if 'reused_from' in record['details']:
                ref=ObjectRef.parse(record['details']['reused_from'])
                if view.reference('research_artifacts',ref.sha256)!=ref:
                    raise StateStoreError('Reusable environment is not a committed predecessor.')
                from .execution_state import read_skill_executions
                if not any(row['skill_invocation']['capability_id']=='preparation.environment'
                           and row['skill_result']['status']=='completed'
                           and row['skill_result']['outputs'].get('passed') is True
                           and row['skill_result']['outputs'].get('record_sha256')==ref.sha256
                           for row in read_skill_executions(view)):
                    raise StateStoreError('Reusable environment lacks its actual verified execution.')
                reused=view.read_object(ref)
                if (reused.get('phase')!='environment' or reused.get('passed') is not True or not record['passed']
                        or record['details']!=dict(reused['details'],reused_from=ref.as_dict())):
                    raise StateStoreError('Reusable environment snapshot changed.')
                for item in reused['details']['files']:
                    if len(blob(item['sha256']))!=item['size_bytes']:
                        raise StateStoreError('Reusable environment file changed.')
            elif not spec['requirement']['environment']['wheels']:
                env=spec['requirement']['environment']
                if (record['details'].get('image')!=env['image'] or not record['details'].get('image_id')
                        or record['details'].get('files')!=[] or not record['passed']):
                    raise StateStoreError('Preparation image verification is incomplete.')
        if phase=='environment' and spec['requirement']['environment']['wheels'] and reused is None:
            from .preparation_acquisition import environment_program,environment_operation_key,wheel_lock
            from .preparation_execution import manifest_entry, verify_operation_binding
            from .contracts import canonical_json_bytes
            env=spec['requirement']['environment']
            op=json.loads(blob(record['details']['operation_sha256']))
            inputs=[manifest_entry('manifest.json',b'{}'),
                    manifest_entry('requirements.lock',wheel_lock(env['wheels']).encode())]
            inputs.extend(dict(path='wheels/'+w['filename'],sha256=w['sha256'],size_bytes=w['size_bytes']) for w in env['wheels'])
            verify_operation_binding(op,spec=spec,operation_id='environment-'+environment_operation_key(spec,version),
                source=environment_program(version).encode(),inputs=inputs)
            if record['details']['files']!=op['result']['output_files']:
                raise StateStoreError('Environment files differ from its actual collection.')
            for item in record['details']['files']:
                if len(blob(item['sha256']))!=item['size_bytes']:
                    raise StateStoreError('Environment file size differs.')
            if modern:
                passed=(op['state'] in {'collected','removed'} and op['result']['exit_code']==0
                    and op['result']['source_unchanged'] and not op.get('stop_reason')
                    and op['result']['oom_killed'] is False)
                if record['passed']!=passed:
                    raise StateStoreError('Preparation environment differs from its actual execution result.')
                for name in ('stdout','stderr'):
                    blob(op['result'][name+'_sha256'])
        if phase=='run':
            request=contract.validate_execution_request(read(record['details']['request_sha256']))
            review=contract.validate_review(read(previous))
            program=contract.validate_program(read(review['program_sha256']))
            environment=contract.validate_stage(read(workspace.environment_ref(program)))
            acquired=contract.validate_stage(read(environment['previous_sha256']))
            if (not review['approved'] or request['invocation']!=call or request['review_sha256']!=previous
                    or request['program_sha256']!=review['program_sha256'] or request['environment']!=environment
                    or request['input_files']!=acquired['details']['files'] or request['resource_refs']!=spec['resource_refs']
                    or any(r['spec_sha256']!=artifact_sha256(spec) for r in (review,program,environment,acquired))
                    or request['limits']!=dict(max_cost_microusd=0,max_output_bytes=sum(o['max_bytes'] for o in spec['requirement']['outputs']))):
                raise StateStoreError('Preparation run lost its exact review, inputs, environment or authority.')
            from .preparation_execution import manifest_entry, verify_operation_binding
            from .contracts import canonical_json_bytes
            op=json.loads(blob(record['details']['operation_sha256']))
            inputs=list(environment['details']['files'])
            inputs.extend(dict(path='data/'+f['path'],sha256=f['sha256'],size_bytes=f['size_bytes']) for f in acquired['details']['files'])
            inputs.append(manifest_entry('manifest.json',canonical_json_bytes(dict(
                inputs=spec['requirement']['inputs'],randomness=spec['requirement']['randomness']))))
            verify_operation_binding(op,spec=spec,operation_id='preparation-'+record['details']['request_sha256'],
                sources=workspace.program_sources(program,environment,spec),inputs=inputs)
            if modern:
                workspace.validate_program_lineage(read,spec,program)
                for name in ('stdout','stderr'):
                    blob(op['result'][name+'_sha256'])
            bounded=sum(f['size_bytes'] for f in op['result']['output_files'])<=request['limits']['max_output_bytes']
            expected_files=op['result']['output_files'] if bounded else []
            expected_checks=[] if bounded else [dict(rule_id='outputs.byte_limit',passed=False,
                detail='Collected output exceeds the frozen total byte limit; payload is not admitted.')]
            passed=bounded and op['result']['exit_code']==0 and op['result']['source_unchanged'] and not op.get('stop_reason') and op['result']['oom_killed'] is False
            if (record['details']['files']!=expected_files or record['details'].get('checks',[])!=expected_checks
                    or record['passed']!=passed):
                raise StateStoreError('Preparation run differs from its actual collection and limits.')
        if phase=='verify':
            execution=contract.validate_stage(read(previous))
            details=execution['details']
            request=contract.validate_execution_request(read(details['request_sha256']))
            operation=json.loads(blob(details['operation_sha256']))
            if (execution['phase']!='run' or execution['spec_sha256']!=artifact_sha256(spec)
                    or record['request_sha256']!=artifact_sha256(request)
                    or record['operation_sha256']!=details['operation_sha256']
                    or request['spec_sha256']!=artifact_sha256(spec)
                    or operation['binding'].get('preparation_spec_sha256')!=artifact_sha256(spec)):
                raise StateStoreError('Preparation verification does not bind its actual run.')
            from .preparation_execution import check_output_bytes
            checked=check_output_bytes(spec,{f['path']:blob(f['sha256']) for f in details['files']},operation)
            from .prepared_subject_data import check_sources
            source_checks=check_sources(spec,{f['path']:blob(f['sha256']) for f in details['files']},blob)
            checked['checks'].extend(source_checks)
            checked['passed']=checked['passed'] and all(c['passed'] for c in source_checks)
            from .resource_usage import check as check_resource_usage
            usage_check=check_resource_usage(spec,operation,blob)
            if usage_check is not None:
                checked['checks'].append(usage_check);checked['passed']=checked['passed'] and usage_check['passed']
            if any(record[k]!=v for k,v in checked.items()) or record['consumption']!=details['consumption']:
                raise StateStoreError('Preparation checks differ from independent offline replay.')
