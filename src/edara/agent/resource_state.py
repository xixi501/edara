"""Verify discovery lineage and derive grants from actual native acquisitions."""
import json
from . import resource_discovery as contract,resources
from .preparation import artifact_sha256
from .store_v2 import ObjectRef,StateStoreError,StateUpdate,CommitBatch,digest


def acquisitions(view):
    from .resource_selection import history
    result=[]
    for row in history(view):
        if row['skill_invocation']['capability_id']=='resource.acquire' and row['skill_result']['outputs']['passed']:
            ref=view.reference('research_artifacts',row['skill_result']['outputs']['record_sha256'])
            result.append((ref,view.read_object(ref)))
    return result


def desired(view):
    """Generate one atomic batch; an existing declaration or revocation is never overwritten."""
    result={};token='native-resource-acquisition-'+digest(view.state_ref.as_dict())
    if contract.effective(view) is None:return result
    for ref,record in acquisitions(view):
        payload=record['payload']
        rows=[(item,'data',item['local_path'],item['sha256'],item['size_bytes']) for item in payload['files']+payload['wheels']]
        env=payload['environment'];rows.append((env,'environment',env['image'],env['image'],0))
        for item,kind,locator,identity,size in rows:
            rid=item['resource_id']
            if view.reference('resources',rid) is not None or ('resources',rid) in result:continue
            declaration=dict(resource_id=rid,kind=kind,description='Acquired by native discovery '+ref.sha256,
                locator=locator,identity=identity,available='declared')
            def record_for(collection,payload):
                return resources.validate_record(dict(schema_version=resources.SCHEMA,collection=collection,key=rid,
                    payload=payload,source_state_ref=view.state_ref.as_dict(),command_id=token))
            dec=record_for('resources',declaration);declaration_sha=artifact_sha256(dec)
            grant=dict(resource_id=rid,declaration_sha256=declaration_sha,
                actions=['execute','expose_to_models'] if kind=='environment' else ['read','expose_to_models'],
                stages=['design','collection','analysis'],max_bytes=size,max_cost_microusd=0,allowed_hosts=[],revoked=False)
            verify=dict(resource_id=rid,declaration_sha256=declaration_sha,verified=True,
                checks=dict(acquisition_ref=ref.as_dict(),identity=identity,size_bytes=size),checked_at=record['created_at'])
            for collection,value in (('resources',dec),('resource_grants',record_for('resource_grants',grant)),
                                      ('resource_verifications',record_for('resource_verifications',verify))):
                result[collection,rid]=value
    return result


def reconcile(store):
    view=store.view();rows=desired(view)
    if not rows:return False
    updates=tuple(StateUpdate(c,k,store.put_object('resource_record',v)) for (c,k),v in sorted(rows.items()))
    store.commit(view.state_ref,CommitBatch(updates,audit_refs=tuple(u.value for u in updates),reason='native_resource_acquisition'))
    return True


def validate_resource_effect(view,batch,update,row):
    expected=desired(view)
    if (expected.get((update.collection,update.key))!=row
            or {(u.collection,u.key) for u in batch.updates}!=set(expected)):
        raise StateStoreError('Automatic resource registration lacks actual acquisition authority.')
    for u in batch.updates:
        if view.read_object(u.value)!=expected[u.collection,u.key]:
            raise StateStoreError('Automatic grant differs from its same-batch declaration or acquisition.')


def validate_transition(view,batch):
    from .resource_selection import selection,next_request
    from .execution_state import read_skill_execution
    for u in batch.updates:
        if u.collection=='resource_selections':
            row=contract.validate_selection(view.read_object(u.value))
            turn=view.read_object(ObjectRef.parse(row['turn_ref']))
            if row!=selection(view,turn) or view.reference(u.collection,u.key) is not None:
                raise StateStoreError('Resource Policy selection was changed or repeated.')
        if u.collection=='resource_requests_native' and u.key=='initial':
            if view.reference(u.collection,u.key) is not None or view.read_object(u.value)!=next_request(view):
                raise StateStoreError('Initial resource request changed frozen task authority.')
    if not any(u.collection=='executions' for u in batch.updates):return
    refs={ref.sha256:ref for _,ref in view.references('research_artifacts')}
    refs.update({u.value.sha256:u.value for u in batch.updates if u.collection=='research_artifacts'})
    refs.update({r.sha256:r for r in batch.audit_refs})
    def read(sha):
        if sha not in refs:raise StateStoreError('Resource provenance artifact is not committed.')
        return view.read_object(refs[sha])
    def blob(sha):
        if sha not in refs:raise StateStoreError('Resource response bytes are not committed.')
        from .research_workspace_v2 import _BYTE_KINDS
        if (refs[sha].kind,refs[sha].object_schema)!=_BYTE_KINDS['experiment']:
            raise StateStoreError('Resource bytes have the wrong codec.')
        return view.read_blob(refs[sha])
    for u in batch.updates:
        if u.collection!='executions':continue
        execution=read_skill_execution(view,u.value);call=execution['skill_invocation'];result=execution['skill_result']
        if call['capability_id'] not in contract.CAPABILITIES or result['status']!='completed':continue
        record=contract.validate_record(read(result['outputs']['record_sha256']))
        request=contract.validate_request(read(call['inputs']['request_sha256']))
        if (record['request_sha256']!=call['inputs']['request_sha256'] or record['phase']!=request['phase']
                or 'resource.'+record['phase']!=call['capability_id'] or record['passed']!=result['outputs']['passed']
                or set(result['output_artifact_sha256'])!={result['outputs']['record_sha256'],*record['artifacts']}):
            raise StateStoreError('Discovery execution changed its exact source or artifact set.')
        from .resource_skills import materials,validate_author
        prior=materials(request,read);payload=record['payload'];authority=contract.effective(view)
        if authority is None:raise StateStoreError('Discovery is not authorized by the task.')
        if record['phase'] in contract.MODEL_PHASES:
            receipt=read(record['model_receipt_sha256'])
            # Shared native model validators additionally verify request/raw-response and role identity.
            if record['model_receipt_sha256'] not in record['artifacts']:raise StateStoreError('Discovery lost its author receipt.')
            authored=payload
            if record['phase']=='prepare':
                source=contract.validate_requirement(read(payload['requirement_sha256']))
                if source['model_receipt_sha256']!=record['model_receipt_sha256'] or source['acquisition_sha256']!=request['history'][-1]:
                    raise StateStoreError('Requirement changed its author or acquisition.')
                authored={'preparation_requirements':source['preparation_requirements']}
            from .resource_skills import inspection_candidates
            saved=view.get('skill_invocations',call['invocation_id'])
            validate_author(record['phase'],authored,prior,authority,version=saved['skill_spec']['skill_version'],
                remaining=inspection_candidates(request,read,authority,version='v4'))
            if record['passed']!=(authored.get('decision') not in {'stop','inspect_more'}):raise StateStoreError('Author stop or next-batch choice was overridden.')
            from .model_transport import read_provider_delivery,provider_response_content
            from edara.llm.client import parse_json_response
            import hashlib
            answers=[]
            for _,call_ref in view.references('model_calls'):
                model_call=view.read_object(call_ref)
                if model_call.get('response_ref') is None:continue
                model_request=view.read_object(ObjectRef.parse(model_call['request_ref']))
                if not model_request['operation_id'].startswith(call['invocation_id']+':model:'):continue
                response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(model_call['response_ref'])),
                    model_id=model_request['model_identity']['model_id'],usage=model_call['usage'],view=view)
                content=provider_response_content(response)
                if hashlib.sha256(content.encode()).hexdigest()==receipt['response_sha256']:
                    answers.append(parse_json_response(content)[0])
            if answers!=[authored]:raise StateStoreError('Resource author artifact differs from its actual model response.')
        for evidence in payload.get('network',[]):
            raw_record=json.loads(blob(evidence['response_record_sha256']));raw=blob(evidence['sha256'])
            if len(raw)!=evidence['size_bytes'] or raw_record['sha256']!=evidence['sha256'] or raw_record['network_operation_ids']!=evidence['network_operation_ids']:
                raise StateStoreError('Resource response differs from its saved bytes or calls.')
            from .resource_fetch import checked_url
            checked_url(raw_record['request']['url'],raw_record['request']['source'],redirect=bool(raw_record['redirects']))
            for redirect in raw_record['redirects']:checked_url(redirect['to_url'],raw_record['request']['source'],redirect=True)
            if not evidence['network_operation_ids']:raise StateStoreError('Resource bytes lack their actual network reservation.')
            for key in evidence['network_operation_ids']:
                row=view.get('network_operations',key)
                if row is None or row['phase']=='prepared':raise StateStoreError('Resource network outcome is not reconciled.')
                from .store_v2 import StateRef
                source=view.at(StateRef.parse(row['source_state_ref']))
                expected_request=dict(url=raw_record['request']['url'],attempt=len(source.references('network_operations')))
                if row['request_sha256']!=digest(expected_request):raise StateStoreError('Resource network receipt belongs to another URL.')
                if raw_record['status']=='ok' and row['received_bytes']!=len(raw):raise StateStoreError('Resource network bytes differ from its saved response.')
        class SavedFetch:
            config=authority
            def get(self,source,url,**kwargs):
                matches=[e for e in payload.get('network',[]) if (r:=json.loads(blob(e['response_record_sha256'])))['request']['url']==url and r['request']['source']==source
                         and r['request'].get('attempt',0)==kwargs.get('attempt',0)]
                if not matches:raise StateStoreError('Replay requested HTTP evidence outside the saved acquisition.')
                e=matches[-1];r=json.loads(blob(e['response_record_sha256']))
                if r['status']!='ok':
                    from .resource_fetch import ResourceUnavailable
                    message='HTTP '+str(r['http_status']) if r['http_status'] is not None else 'Public resource request failed.'
                    raise ResourceUnavailable(message,evidence=r)
                if r['http_status'] in {301,302,303,307,308}:
                    from urllib.parse import urljoin
                    location=next(v for k,v in r['headers'].items() if k.lower()=='location')
                    return self.get(source,urljoin(url,location),**kwargs)
                return blob(e['sha256']),r
            def json(self,source,url):
                raw,record=self.get(source,url)
                return json.loads(raw),record
            def download(self,source,url,*,expected_sha256=None,expected_size=None):
                raw,record=self.get(source,url)
                import hashlib
                if expected_sha256 is not None and hashlib.sha256(raw).hexdigest()!=expected_sha256 or expected_size is not None and len(raw)!=expected_size:
                    raise StateStoreError('Saved dependency download fails its frozen identity.')
                return raw,record,None
        if record['phase']=='search':
            from .resource_sources import search
            expected=search(SavedFetch(),prior['plan']['payload']['queries'])
            if any(payload[k]!=v for k,v in expected.items()) or record['passed']!=bool(expected['candidates']):
                raise StateStoreError('Search candidates differ from the actual saved provider response.')
        if record['phase']=='inspect':
            from .resource_sources import inspect,eligible
            from .resource_fetch import ResourceUnavailable
            inspections=[];failures=[]
            from .resource_skills import inspection_candidates
            saved=view.get('skill_invocations',call['invocation_id'])
            from .resource_fetch import RetryingInspectionFetch
            fetch=RetryingInspectionFetch(SavedFetch()) if saved['skill_spec']['skill_version'] in {'v3','v4'} else SavedFetch()
            for candidate in inspection_candidates(request,read,authority,version=saved['skill_spec']['skill_version']):
                try:inspections.append(inspect(fetch,candidate))
                except ResourceUnavailable as error:failures.append(dict(candidate_id=candidate['candidate_id'],error=str(error)))
            if payload['inspections']!=inspections or payload['failures']!=failures or record['passed']!=any(eligible(i) for i in inspections):
                raise StateStoreError('Inspection differs from saved source metadata, files and usage conditions.')
        if record['phase']=='resolve' and record['passed']:
            from .resource_resolver import PROBE_PROGRAM,validate_target
            from .preparation_execution import manifest_entry
            from .resource_skills import environment
            target_sha,operation_sha=payload['target_artifacts']
            target=validate_target(json.loads(blob(target_sha)));operation=json.loads(blob(operation_sha))
            binding=operation['binding'];env=environment(view)
            expected=dict(operation_id='resource-target-'+record['request_sha256'],kind='preparation',purpose='preparation',
                preparation_spec_sha256=record['request_sha256'],image=env['image'],entrypoint='prepare.py',
                arguments=['--input','/inputs/manifest.json','--output','/outputs/result.json'],
                source_files=[manifest_entry('prepare.py',PROBE_PROGRAM.encode())],input_files=[manifest_entry('manifest.json',b'{}')],
                **{k:env[k] for k in ('cpus','memory_bytes','pids_limit','timeout_seconds')})
            if (any(binding.get(k)!=v for k,v in expected.items()) or operation['binding_sha256']!=artifact_sha256(binding)
                    or target!=payload['target'] or operation['state'] not in {'collected','removed'}
                    or operation['result']['exit_code']!=0 or not operation['result']['source_unchanged']
                    or operation.get('stop_reason') or operation['result']['oom_killed']
                    or operation['result']['output_files']!=[manifest_entry('result.json',blob(target_sha))]):
                raise StateStoreError('Dependency resolution target differs from the fixed actual container probe.')
            from .resource_resolver import resolve
            expected_lock=resolve(SavedFetch(),prior['select']['payload']['packages'],target)
            if any(payload[k]!=v for k,v in expected_lock.items()):raise StateStoreError('Dependency lock differs from independent replay of saved PyPI evidence.')
        if record['phase']=='acquire' and record['passed']:
            from .resource_skills import selected,environment,tabular_profile
            from .resource_sources import download_url
            from .resource_resolver import metadata_fields,wheel_metadata
            choice,inspection=selected(prior);files=payload['files'];lock=prior['resolve']['payload']
            if [f['path'] for f in files]!=choice['paths']:raise StateStoreError('Acquisition changed the selected data files.')
            profiles=[]
            for item in files:
                raw=blob(item['sha256'])
                if len(raw)!=item['size_bytes'] or item['url']!=download_url(inspection,item['path']) or item['revision']!=inspection['revision']:
                    raise StateStoreError('Acquired dataset changed immutable identity.')
                profile=tabular_profile(raw,item['path'])
                if profile is not None:profiles.append(profile)
            if payload['independent_profiles']!=profiles:raise StateStoreError('Independent data observations changed.')
            if len(payload['wheels'])!=len(lock['wheels']):raise StateStoreError('Dependency closure lost a wheel.')
            for wheel,locked in zip(payload['wheels'],lock['wheels']):
                raw=blob(wheel['sha256']);meta=metadata_fields(wheel_metadata(raw))
                if (any(wheel[k]!=v for k,v in locked.items() if k!='size_bytes') or len(raw)!=wheel['size_bytes']
                        or meta['metadata_sha256']!=locked['metadata_sha256']):raise StateStoreError('Acquired dependency differs from its lock.')
            env=environment(view);env['wheels']=[{k:w[k] for k in ('name','version','filename','resource_id','sha256','size_bytes')} for w in payload['wheels']]
            if payload['environment']!=env or payload['inputs']!=[{k:f[k] for k in ('path','resource_id','sha256','size_bytes')} for f in files]:
                raise StateStoreError('Preparation manifest changed acquired resources.')
