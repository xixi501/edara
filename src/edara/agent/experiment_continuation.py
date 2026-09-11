"""Reuse one accepted measurement and code draft, never another run's control state."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
from pathlib import Path

from edara.errors import ArtifactValidationError
from edara.llm.client import parse_json_response
from .contracts import canonical_json_bytes
from .experiment_cycle import _content_id
from .store_v2 import ObjectRef, StateRef, StateStoreError

SCHEMA = 'edara.reviewed-experiment-input/v2'
CAPTURE_SCHEMA = 'edara.reviewed-experiment-continuation/v1'


def captured_continuation(bundle, proof_ref):
    """Small read projection; the complete original bytes remain in the proof blob."""
    original=bundle['continuation']['design_input']
    content={k:v for k,v in bundle['continuation'].items() if k not in {'design_input','review_inputs','review_calls'}}
    content['original_design']={k:original[k] for k in ('roots','source_state_ref')}
    content['original_design'].update(input_sha256=hashlib.sha256(canonical_json_bytes(original)).hexdigest(),
        objects=[r for r in original['objects'] if r['encoding']=='json'])
    body={k:v for k,v in bundle.items() if k not in {'schema_version','bundle_id','objects','continuation'}}
    body.update(schema_version=CAPTURE_SCHEMA,objects=[r for r in bundle['objects'] if r['encoding']=='json'],
        continuation=content,proof_ref=proof_ref.as_dict(),source_input_sha256=hashlib.sha256(canonical_json_bytes(bundle)).hexdigest())
    return dict(body,bundle_id=_content_id('experiment-continuation',body))


def validate_capture(value):
    """Ordinary reads check the projection, never reparse streamed model responses."""
    from .grouped_measurements import _fields
    _fields(value,'schema_version bundle_id source_state_ref source_code_identity topic_sha256 roots objects continuation created_at proof_ref source_input_sha256','Captured continuation')
    ref=ObjectRef.parse(value['proof_ref'])
    if value['schema_version']!=CAPTURE_SCHEMA or (ref.kind,ref.object_schema)!=('experiment_file','edara.experiment-file/v1'):
        raise ArtifactValidationError('Continuation proof must use the registered content store.')
    for materials in (value,value['continuation']['original_design']):
        seen=set()
        state=StateRef.parse(materials['source_state_ref'])
        for row in materials['objects']:
            source=ObjectRef.parse(row['ref'])
            raw=canonical_json_bytes(row['value'])
            if (row['encoding']!='json' or source.run_id!=state.run_id or source.sha256 in seen
                    or hashlib.sha256(raw).hexdigest()!=source.sha256 or len(raw)!=source.size_bytes):
                raise ArtifactValidationError('Captured continuation source identity differs.')
            seen.add(source.sha256)
    if value['bundle_id']!=_content_id('experiment-continuation',{k:v for k,v in value.items() if k!='bundle_id'}):
        raise ArtifactValidationError('Captured continuation identity differs.')
    return value


def validate_capture_proof(value, read_blob):
    """Used when capturing and replaying that commit in full audit, not hot reads."""
    validate_capture(value)
    ref=ObjectRef.parse(value['proof_ref'])
    raw=gzip.decompress(read_blob(ref))
    if hashlib.sha256(raw).hexdigest()!=value['source_input_sha256']:
        raise ArtifactValidationError('Continuation proof bytes differ from the source input.')
    bundle=validate_continuation(json.loads(raw))
    if captured_continuation(bundle,ref)!=value:
        raise ArtifactValidationError('Continuation projection differs from its original review proof.')


def capture_continuation(store, bundle):
    raw=canonical_json_bytes(bundle)
    ref=store.put_blob('experiment_file','edara.experiment-file/v1',gzip.compress(raw,mtime=0))
    return captured_continuation(bundle,ref),ref


def validate_continuation(bundle):
    from .experiment_input import validate_bundle, derive_adoption, bundle_read
    from .grouped_measurements import _fields, validate_measurement_plan, validate_review_coverage
    from .measurement_skills import REVIEW_CAPABILITY, request_definition, merge_review_parts, review_parts
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .research_memory import context_query
    _fields(bundle, 'schema_version bundle_id source_state_ref source_code_identity topic_sha256 roots objects continuation created_at', 'Experiment continuation')
    if bundle['schema_version'] != SCHEMA:
        raise ArtifactValidationError('Unsupported experiment continuation.')
    state = StateRef.parse(bundle['source_state_ref'])
    content = _fields(bundle['continuation'], 'design_input design_adoption measurement_plan_sha256 measurement_review_sha256 resource_preparation_sha256 resource_summary review_inputs review_calls coding_draft', 'Continuation materials')
    original = validate_bundle(content['design_input'])
    if original['schema_version'] != 'edara.reviewed-experiment-input/v1' or original['topic_sha256'] != bundle['topic_sha256']:
        raise ArtifactValidationError('Continuation requires one original reviewed design and the same topic.')
    expected_adoption, design = derive_adoption(original, source_state_ref=content['design_adoption']['source_state_ref'])
    if expected_adoption != content['design_adoption']:
        raise ArtifactValidationError('Original design adoption differs from the reviewed source.')
    seen = set()
    for row in bundle['objects']:
        ref = ObjectRef.parse(row['ref'])
        if ref.run_id != state.run_id or ref.sha256 in seen:
            raise ArtifactValidationError('Continuation has mixed source runs or duplicate objects.')
        seen.add(ref.sha256)
        raw = canonical_json_bytes(row['value']) if row['encoding']=='json' else base64.b64decode(row['value'],validate=True)
        if hashlib.sha256(raw).hexdigest()!=ref.sha256 or len(raw)!=ref.size_bytes:
            raise ArtifactValidationError('Continuation source bytes differ.')
    _fields(bundle['roots'], 'candidate method experiment_plan execution_card evidence_view basis', 'Continuation design roots')
    for key, value in design.items():
        if bundle_read(bundle,bundle['roots'][key]) != value:
            raise ArtifactValidationError('Continuation changes the adopted scientific design.')
    if bundle_read(bundle,bundle['roots']['basis']) != bundle_read(original,original['roots']['basis']):
        raise ArtifactValidationError('Continuation changes the original material basis.')
    read = lambda name: bundle_read(bundle, content[name+'_sha256'])
    plan, review, resources = read('measurement_plan'), read('measurement_review'), read('resource_preparation')
    for value in (plan,review,resources,content['design_adoption']):
        source=StateRef.parse(value['source_state_ref'])
        if source.run_id!=state.run_id or source.sequence>state.sequence:
            raise ArtifactValidationError('Continuation source belongs to another run or a future state.')
    validate_measurement_plan(plan)
    validate_review_coverage(review,plan)
    if (review['verdict']!='accepted' or review.get('previous_review_sha256') is not None
            or review.get('failure_checker_sha256') is not None
            or review['measurement_plan_sha256'] != content['measurement_plan_sha256']
            or review.get('resource_preparation_sha256') != content['resource_preparation_sha256']
            or any(plan[key+'_sha256']!=bundle['roots'][key] for key in ('execution_card','method','experiment_plan'))
            or plan['design_origin_sha256'] != hashlib.sha256(canonical_json_bytes(expected_adoption)).hexdigest()
            or plan['resource_summary_sha256'] != hashlib.sha256(canonical_json_bytes(content['resource_summary'])).hexdigest()):
        raise ArtifactValidationError('Continuation qualification requires the complete accepted initial measurement review.')
    inputs = content['review_inputs']
    for key,value in dict(measurement_plan=plan, resource_preparation=resources,
                          **{k:design[k] for k in ('execution_card','method','experiment_plan')}).items():
        if inputs.get(key)!=value:
            raise ArtifactValidationError('Original measurement review inputs are cross-bound.')
    if inputs.get('resource_summary') != content['resource_summary']:
        raise ArtifactValidationError('Original review resource context differs.')
    calls, parts = content['review_calls'], review_parts(inputs)
    if len(calls)!=len(parts) or len(calls)!=len(review['part_receipt_sha256s']):
        raise ArtifactValidationError('Continuation omits an original review part.')
    objects = {r['ref']['sha256']:r for r in bundle['objects']}
    def raw(ref):
        row=objects[ObjectRef.parse(ref).sha256]
        if row['ref'] != ref or row['encoding']!='base64':
            raise ArtifactValidationError('Original review raw object differs.')
        return base64.b64decode(row['value'],validate=True)
    payloads=[]
    for index,(part,call) in enumerate(zip(parts,calls)):
        request=json.loads(raw(call['request_ref']))
        context=json.loads(raw(request['context_ref']))
        if (request['model_identity']!=review['reviewer_identity'] or context['messages']!=request['messages']
                or json.loads(context_query(context).split('\n<output_correction>\n',1)[0]) != request_definition(REVIEW_CAPABILITY,inputs,review_part=part)):
            raise ArtifactValidationError('Continuation review request differs from its fixed design, part or role.')
        response,_=read_provider_delivery(raw(call['response_ref']),model_id=request['model_identity']['model_id'],usage=call['usage'])
        text=provider_response_content(response)
        receipt=bundle_read(bundle,review['part_receipt_sha256s'][index])
        if (receipt['request_sha256']!=research_request_sha256(request['model_identity'],request['messages'])
                or receipt['response_sha256']!=hashlib.sha256(text.encode()).hexdigest()
                or receipt['role']!='research_reviewer' or receipt['configured_model']!=review['reviewer_identity']['model_id']):
            raise ArtifactValidationError('Continuation review receipt differs from the original response.')
        payloads.append(parse_json_response(text)[0])
    payload=merge_review_parts(inputs,payloads)
    if any(review[k]!=value for k,value in payload.items()):
        raise ArtifactValidationError('Continuation acceptance differs from the original independent responses.')
    draft=content['coding_draft']
    from .container_execution import relative_file
    paths=set()
    for row in draft['files']:
        path=relative_file(row['path'])
        if path in paths or hashlib.sha256(row['content'].encode()).hexdigest()!=row['sha256']:
            raise ArtifactValidationError('Continuation code draft identity differs.')
        paths.add(path)
    if draft['qualification']!='unreviewed_draft':
        raise ArtifactValidationError('Coding draft cannot import formal qualification.')
    if bundle['bundle_id']!=_content_id('reviewed-experiment-input',{k:v for k,v in bundle.items() if k!='bundle_id'}):
        raise ArtifactValidationError('Continuation input identity differs.')
    return bundle


def resources_match(old, current):
    def identity(value):
        return dict(status=value['status'], environment=value.get('environment'),
            execution_card_sha256=value['execution_card_sha256'],
            items=sorted([{k:r.get(k) for k in ('asset_id','sha256','size_bytes','status','environment_component')}
                          for r in value['items']],key=lambda r:r['asset_id']))
    return identity(old)==identity(current)


def reusable_measurement(view, call, read):
    """Only the initial, unchanged branch can reuse accepted source materials."""
    from .measurement_skills import PLAN_CAPABILITY, REVIEW_CAPABILITY
    from .experiment_input import bundle_read
    if call['capability_id'] not in {PLAN_CAPABILITY,REVIEW_CAPABILITY}:
        return None
    ref=view.reference('experiment_inputs','current')
    bundle=None if ref is None else view.read_object(ref)
    if bundle is None or bundle['schema_version']!=CAPTURE_SCHEMA:
        return None
    inputs=call['inputs']
    if any(inputs.get(k,'0'*64)!='0'*64 for k in ('previous_review_sha256','failure_checker_sha256')):
        return None
    content=bundle['continuation']
    plan=bundle_read(bundle,content['measurement_plan_sha256'])
    if call['capability_id']==PLAN_CAPABILITY:
        if any(inputs[k]!=plan[k] for k in ('execution_card_sha256','experiment_plan_sha256','method_sha256')):
            return None
    elif inputs['measurement_plan_sha256']!=content['measurement_plan_sha256']:
        return None
    from .exploration_design import frozen_resources
    old=bundle_read(bundle,content['resource_preparation_sha256'])
    if frozen_resources(view)!=content['resource_summary'] or not resources_match(old,read(inputs['resource_preparation_sha256'])):
        raise StateStoreError('Continuation resources changed; obtain a current measurement review before coding.')
    name='measurement_plan' if call['capability_id']==PLAN_CAPABILITY else 'measurement_review'
    value=bundle_read(bundle,content[name+'_sha256'])
    receipts=([value['proposer_receipt_sha256']] if name=='measurement_plan' else value['part_receipt_sha256s'])
    return name, value, [bundle_read(bundle,sha) for sha in receipts]


def export_continuation(store, coding_directory):
    """Called read-only under the source runtime; accepted bytes are never reissued."""
    from .experiment_input import bundle_read
    from .measurement_skills import model_inputs, resource_and_adoption_context, REVIEW_CAPABILITY
    from .model_transport import research_request_sha256
    view=store.view()
    original=view.get('experiment_inputs','current')
    if original is None or original['schema_version']!='edara.reviewed-experiment-input/v1':
        raise StateStoreError('Continuation export requires an adopted original design.')
    read=lambda sha:view.read_object(store.object_ref(sha))
    directory=Path(coding_directory)
    rounds=json.loads((directory/'coding-rounds.json').read_bytes())['rounds']
    usable=[r for r in rounds if r['source_files']]
    if not usable:
        raise StateStoreError('No preserved coding snapshot is available.')
    last=usable[-1]
    request=json.loads((directory/'coding'/str(last['round'])/'request.json').read_bytes())
    bundle=request['bundle']
    review=read(bundle['measurement_review_sha256'])
    executions=[]
    for _,ref in view.references('executions'):
        e=view.read_object(ref)
        if e['skill_result']['outputs'].get('measurement_review_sha256')==bundle['measurement_review_sha256']:
            executions.append(e)
    if len(executions)!=1:
        raise StateStoreError('Continuation requires one committed source measurement review.')
    call=read(ObjectRef.parse(executions[0]['prepared_ref']).sha256)['invocation']
    inputs=model_inputs(REVIEW_CAPABILITY,call,read,lambda sha:view.read_blob(store.object_ref(sha)))
    inputs.update(resource_and_adoption_context(view,call,read))
    adoption=read(bundle['measurement_plan']['design_origin_sha256'])
    card=bundle['execution_card']
    roots=dict(execution_card=bundle['execution_card_sha256'],
        **{k:card[k+'_sha256'] for k in ('candidate','method','experiment_plan','evidence_view')})
    roots['basis']=read(roots['evidence_view'])['basis_sha256']
    objects={}
    def capture(ref, *, raw_only=False):
        if ref.sha256 in objects:return
        codec=store._codecs[ref.kind,ref.object_schema]
        if codec.encoding=='bytes':
            row=dict(ref=ref.as_dict(),encoding='base64',value=base64.b64encode(view.read_blob(ref)).decode())
        else:
            value=view.read_object(ref)
            from .store_v2 import canonical_bytes
            raw=(canonical_json_bytes if codec.encoding=='artifact_json' else canonical_bytes)(value)
            row=dict(ref=ref.as_dict(),encoding='json',value=value) if codec.encoding=='artifact_json' and not raw_only else dict(
                ref=ref.as_dict(),encoding='base64',value=base64.b64encode(raw).decode())
        objects[ref.sha256]=row
    for sha in [*roots.values(),bundle['measurement_plan_sha256'],bundle['measurement_review_sha256'],bundle['resource_preparation_sha256'],
                bundle['measurement_plan']['proposer_receipt_sha256'],*review['part_receipt_sha256s']]:
        capture(store.object_ref(sha))
    indexed={}
    for _,ref in view.references('model_calls'):
        record=view.read_object(ref)
        if record['phase']!='committed':continue
        req=read(ObjectRef.parse(record['request_ref']).sha256)
        indexed[research_request_sha256(req['model_identity'],req['messages'])]=(record,req)
    calls=[]
    for sha in review['part_receipt_sha256s']:
        record,req=indexed[read(sha)['request_sha256']]
        for key in ('request_ref','response_ref'):capture(ObjectRef.parse(record[key]),raw_only=True)
        capture(ObjectRef.parse(req['context_ref']),raw_only=True)
        calls.append({k:record[k] for k in ('request_ref','response_ref','usage')})
    files=[]
    for row in last['source_files']:
        raw=(directory/'snapshots'/str(last['round'])/row['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=row['sha256'] or len(raw)!=row['size_bytes']:
            raise StateStoreError('Coding draft bytes differ from the preserved snapshot.')
        files.append(dict(path=row['path'],sha256=row['sha256'],content=raw.decode('utf-8')))
    draft=dict(qualification='unreviewed_draft',source_round=last['round'],files=files,
        prior_feedback=[r['feedback'] for r in rounds if r.get('feedback')])
    body=dict(schema_version=SCHEMA,source_state_ref=view.state_ref.as_dict(),source_code_identity=store._metadata['source_manifest'],
        topic_sha256=original['topic_sha256'],roots=roots,objects=list(objects.values()),created_at=call['created_at'],
        continuation=dict(design_input=original,design_adoption=adoption,
            **{k:bundle[k] for k in ('measurement_plan_sha256','measurement_review_sha256','resource_preparation_sha256')},
            resource_summary=inputs['resource_summary'],review_inputs=inputs,review_calls=calls,coding_draft=draft))
    return dict(body,bundle_id=_content_id('reviewed-experiment-input',body))
