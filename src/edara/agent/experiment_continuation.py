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
REVIEWED_SCHEMA = 'edara.reviewed-experiment-input/v3'
CAPTURE_SCHEMA = 'edara.reviewed-experiment-continuation/v1'
TRIAL_SOURCE_SCHEMA = 'edara.coding-trial-source/v1'
TRIAL_JSON_MAX_BYTES = 32768


def validate_trial_source(value):
    """Historical trial bytes remain tied to the original implementation and operation."""
    from .grouped_measurements import _fields
    from .experiment_cycle import validate_implementation
    from .isolated_experiment import validate_collected_operation
    from .container_execution import relative_file
    _fields(value,'schema_version source_state_ref source_code_identity source_implementation round operation files',
            'Historical coding trial')
    if value['schema_version'] != TRIAL_SOURCE_SCHEMA:
        raise ArtifactValidationError('Unsupported historical coding trial.')
    state = StateRef.parse(value['source_state_ref'])
    source = _fields(value['source_implementation'],'ref value','Historical implementation source')
    ref = ObjectRef.parse(source['ref'])
    implementation = validate_implementation(source['value'])
    raw = canonical_json_bytes(implementation)
    original = StateRef.parse(implementation['source_state_ref'])
    if (ref.kind != 'research_artifact' or ref.run_id != state.run_id
            or original.run_id != state.run_id or original.sequence > state.sequence
            or ref.sha256 != hashlib.sha256(raw).hexdigest() or ref.size_bytes != len(raw)
            or ref.object_schema != implementation['schema_version']):
        raise ArtifactValidationError('Historical trial implementation source differs.')
    turns = [r for r in implementation['coding_rounds'] if r['round'] == value['round']]
    operation = validate_collected_operation(value['operation'])
    if (len(turns) != 1 or turns[0]['trial'] != operation or operation['binding']['kind'] != 'trial'
            or operation['binding']['card_sha256'] != implementation['execution_card_sha256']
            or operation['binding']['source_files'] != turns[0]['source_files']):
        raise ArtifactValidationError('Historical trial differs from its original coding round.')
    expected = {r['path']:r for r in operation['result']['output_files']
                if r['path'].lower().endswith('.json') and r['size_bytes'] <= TRIAL_JSON_MAX_BYTES}
    seen = set()
    for row in value['files']:
        _fields(row,'path sha256 size_bytes content_base64','Historical trial output')
        path = relative_file(row['path'])
        raw = base64.b64decode(row['content_base64'],validate=True)
        if (path in seen or expected.get(path) != {k:row[k] for k in ('path','sha256','size_bytes')}
                or len(raw) != row['size_bytes'] or hashlib.sha256(raw).hexdigest() != row['sha256']):
            raise ArtifactValidationError('Historical trial output bytes differ from the operation manifest.')
        json.loads(raw)
        seen.add(path)
    if seen != set(expected):
        raise ArtifactValidationError('Historical trial omits a bounded JSON diagnostic.')
    return value


def _adoption_input_projection(value):
    return dict(roots=value['roots'],source_state_ref=value['source_state_ref'],
        input_sha256=hashlib.sha256(canonical_json_bytes(value)).hexdigest(),
        objects=[r for r in value['objects'] if r['encoding']=='json'])


def captured_continuation(bundle, proof_ref, *, include_adoption_input=True):
    """Small read projection; the complete original bytes remain in the proof blob."""
    original=bundle['continuation']['design_input']
    content={k:v for k,v in bundle['continuation'].items() if k not in {
        'design_input','design_proof','review_inputs','review_calls','review_history'}}
    if original['schema_version']==CAPTURE_SCHEMA:
        content['original_design']=original['continuation']['original_design']
    else:
        content['original_design']={k:original[k] for k in ('roots','source_state_ref')}
        content['original_design'].update(input_sha256=hashlib.sha256(canonical_json_bytes(original)).hexdigest(),
            objects=[r for r in original['objects'] if r['encoding']=='json'])
    if include_adoption_input:
        content['adoption_input']=_adoption_input_projection(original)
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
    source_materials=[value,value['continuation']['original_design']]
    if 'adoption_input' in value['continuation']:
        source=_fields(value['continuation']['adoption_input'],'roots source_state_ref input_sha256 objects',
                       'Immediate adopted input')
        source_materials.append(source)
    for materials in source_materials:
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
    if captured_continuation(bundle,ref,include_adoption_input='adoption_input' in value['continuation'])!=value:
        raise ArtifactValidationError('Continuation projection differs from its original review proof.')


def original_adoption_input(captured, read_blob):
    """Read the immediate reviewed input, not the first ancestor's design."""
    validate_capture(captured)
    if 'adoption_input' in captured['continuation']:
        return captured['continuation']['adoption_input']
    # Older captures retain the same full proof but have no immediate-input
    # projection. Preserve their identity; do not reinterpret or rewrite them.
    validate_capture_proof(captured,read_blob)
    raw=gzip.decompress(read_blob(ObjectRef.parse(captured['proof_ref'])))
    return _adoption_input_projection(json.loads(raw)['continuation']['design_input'])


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
    if bundle['schema_version'] not in {SCHEMA,REVIEWED_SCHEMA}:
        raise ArtifactValidationError('Unsupported experiment continuation.')
    state = StateRef.parse(bundle['source_state_ref'])
    fields='design_input design_adoption measurement_plan_sha256 measurement_review_sha256 resource_preparation_sha256 resource_summary review_inputs review_calls coding_draft'
    if bundle['schema_version']==REVIEWED_SCHEMA:
        fields+=' design_proof review_history'
    content = _fields(bundle['continuation'], fields, 'Continuation materials')
    original = validate_bundle(content['design_input'])
    if original['schema_version']==CAPTURE_SCHEMA and bundle['schema_version']==REVIEWED_SCHEMA:
        proof=base64.b64decode(content['design_proof'],validate=True)
        ref=ObjectRef.parse(original['proof_ref'])
        if hashlib.sha256(proof).hexdigest()!=ref.sha256 or len(proof)!=ref.size_bytes:
            raise ArtifactValidationError('Prior design capture proof bytes differ.')
        validate_capture_proof(original,lambda _:proof)
    elif original['schema_version']!='edara.reviewed-experiment-input/v1':
        raise ArtifactValidationError('Continuation requires the complete prior design proof.')
    if original['topic_sha256'] != bundle['topic_sha256']:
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
    if (review['verdict']!='accepted'
            or (bundle['schema_version']==SCHEMA and (review.get('previous_review_sha256') is not None
                or review.get('failure_checker_sha256') is not None))
            or review['measurement_plan_sha256'] != content['measurement_plan_sha256']
            or review.get('resource_preparation_sha256') != content['resource_preparation_sha256']
            or any(plan[key+'_sha256']!=bundle['roots'][key] for key in ('execution_card','method','experiment_plan'))
            or plan['design_origin_sha256'] != hashlib.sha256(canonical_json_bytes(expected_adoption)).hexdigest()
            or plan['resource_summary_sha256'] != hashlib.sha256(canonical_json_bytes(content['resource_summary'])).hexdigest()):
        raise ArtifactValidationError('Continuation qualification requires the complete accepted measurement review.')
    verified={}
    def verify_review(review_sha, inputs, calls):
        review=bundle_read(bundle,review_sha)
        validate_review_coverage(review,plan)
        source=StateRef.parse(review['source_state_ref'])
        if (review['verdict']!='accepted' or review['measurement_plan_sha256']!=content['measurement_plan_sha256']
                or review['resource_preparation_sha256']!=content['resource_preparation_sha256']
                or source.run_id!=state.run_id or source.sequence>state.sequence):
            raise ArtifactValidationError('Review history differs from the frozen plan, resource or state.')
        previous=review.get('previous_review_sha256')
        failure=review.get('failure_checker_sha256')
        if previous is not None:
            from .measurement_revision import failure_context
            from .experiment_checker import validate_checker
            if previous not in verified or inputs.get('previous_case_review')!=verified[previous]:
                raise ArtifactValidationError('Continuation omits the accepted prior case review proof.')
            checker=validate_checker(bundle_read(bundle,failure))
            if (checker['measurement_review_sha256']!=previous
                    or checker['measurement_plan_sha256']!=content['measurement_plan_sha256']
                    or inputs.get('previous_case_review_sha256')!=previous):
                raise ArtifactValidationError('Case review failure source is cross-bound.')
            objects={r['ref']['sha256']:r for r in bundle['objects']}
            def read_bytes(sha):
                row=objects[sha]
                return base64.b64decode(row['value'],validate=True) if row['encoding']=='base64' else canonical_json_bytes(row['value'])
            if inputs.get('case_failures')!=failure_context(checker,verified[previous],read_bytes):
                raise ArtifactValidationError('Case review diagnostics differ from the original failed checker.')
        elif failure is not None or 'previous_case_review' in inputs or inputs.get('case_failures'):
            raise ArtifactValidationError('Initial case review cannot borrow unverified failure inputs.')
        for key,value in dict(measurement_plan=plan, resource_preparation=resources,
                              **{k:design[k] for k in ('execution_card','method','experiment_plan')}).items():
            if inputs.get(key)!=value:
                raise ArtifactValidationError('Original measurement review inputs are cross-bound.')
        if inputs.get('resource_summary') != content['resource_summary']:
            raise ArtifactValidationError('Original review resource context differs.')
        parts = review_parts(inputs)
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
        if review.get('schema_version')=='edara.experiment-measurement-review/v3':
            from .measurement_revision import part_sources
            if review['part_sources']!=part_sources(inputs,review['part_receipt_sha256s']):
                raise ArtifactValidationError('Retained case-review part provenance differs.')
        verified[review_sha]=review
    for item in content.get('review_history',[]):
        _fields(item,'review_sha256 review_inputs review_calls','Prior case review proof')
        if item['review_sha256'] in verified:
            raise ArtifactValidationError('Duplicate case review history.')
        verify_review(item['review_sha256'],item['review_inputs'],item['review_calls'])
    verify_review(content['measurement_review_sha256'],content['review_inputs'],content['review_calls'])
    if set(verified)!={content['measurement_review_sha256'],*(r['previous_review_sha256'] for r in verified.values() if r.get('previous_review_sha256'))}:
        raise ArtifactValidationError('Unrelated case review history.')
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
    if 'source_state_ref' in draft:
        StateRef.parse(draft['source_state_ref'])
    for source in draft.get('trial_sources', []):
        validate_trial_source(source)
        implementation = source['source_implementation']['value']
        if (source['source_state_ref'] != draft.get('source_state_ref')
                or any(implementation[k+'_sha256'] != bundle['roots'][k]
                       for k in ('execution_card','experiment_plan','method'))
                or implementation.get('measurement_plan_sha256') != content['measurement_plan_sha256']):
            raise ArtifactValidationError('Historical coding trial belongs to different continuation materials.')
    if bundle['bundle_id']!=_content_id('reviewed-experiment-input',{k:v for k,v in bundle.items() if k!='bundle_id'}):
        raise ArtifactValidationError('Continuation input identity differs.')
    return bundle


def resources_match(old, current):
    # A continuation is re-bound to the new run's state identity.  Provenance
    # fields (preparation id, source state and generated summary hash) change
    # when that rebinding occurs; compare the actual resource environment and
    # asset identities instead of rejecting an unchanged resource set.
    def identity(value):
        environment=value.get('environment')
        if isinstance(environment, dict):
            environment={k:v for k,v in environment.items() if k!='summary_sha256'}
        return dict(status=value['status'], environment=environment,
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
    current_summary = frozen_resources(view)
    expected_summary = content['resource_summary']
    # The summary is regenerated for each adopted run; its timestamp is
    # provenance, while the resource facts are the compatibility boundary.
    if isinstance(current_summary, dict) and isinstance(expected_summary, dict):
        current_summary = {k:v for k,v in current_summary.items() if k!='checked_at'}
        expected_summary = {k:v for k,v in expected_summary.items() if k!='checked_at'}
    if current_summary!=expected_summary or not resources_match(old,read(inputs['resource_preparation_sha256'])):
        raise StateStoreError('Continuation resources changed; obtain a current measurement review before coding.')
    name='measurement_plan' if call['capability_id']==PLAN_CAPABILITY else 'measurement_review'
    value=bundle_read(bundle,content[name+'_sha256'])
    receipts=([value['proposer_receipt_sha256']] if name=='measurement_plan' else value['part_receipt_sha256s'])
    return name, value, [bundle_read(bundle,sha) for sha in receipts]


def _export_coding_draft(store, view, directory, rounds, last):
    from .store_v2 import _checked_path
    files=[]
    for row in last['source_files']:
        raw=_checked_path(directory/'snapshots'/str(last['round'])/row['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=row['sha256'] or len(raw)!=row['size_bytes']:
            raise StateStoreError('Coding draft bytes differ from the preserved snapshot.')
        files.append(dict(path=row['path'],sha256=row['sha256'],content=raw.decode('utf-8')))
    draft=dict(qualification='unreviewed_draft',source_round=last['round'],files=files,
        prior_feedback=[r['feedback'] for r in rounds if r.get('feedback')],
        source_state_ref=view.state_ref.as_dict(),source_code_identity=store._metadata['source_manifest'],trial_sources=[])
    implementations=[]
    for _,ref in view.references('research_artifacts'):
        if ref.object_schema not in {'edara.experiment-implementation/v2','edara.experiment-implementation/v3',
                                     'edara.experiment-implementation/v4'}:
            continue
        value=view.read_object(ref)
        if Path(value['work_directory']).parent.parent.resolve()==directory.resolve():
            implementations.append((ref,value))
    if len(implementations)>1:
        raise StateStoreError('Coding draft has ambiguous original implementations.')
    if not implementations:
        return draft  # Unsubmitted coding snapshots remain drafts, without invented trial authority.
    ref,implementation=implementations[0]
    if implementation['coding_rounds']!=rounds:
        raise StateStoreError('Coding round file differs from the committed implementation.')
    for turn in rounds:
        operation=turn.get('trial')
        if operation is None:continue
        root=directory/'trials'/str(turn['round'])
        if json.loads(_checked_path(root/'operation.json').read_bytes())!=operation:
            raise StateStoreError('Historical trial operation file changed.')
        outputs=[]
        for item in operation['result']['output_files']:
            if not item['path'].lower().endswith('.json') or item['size_bytes']>TRIAL_JSON_MAX_BYTES:continue
            from .container_execution import relative_file
            raw=_checked_path(root/'outputs'/relative_file(item['path'])).read_bytes()
            outputs.append(dict(item,content_base64=base64.b64encode(raw).decode()))
        value=dict(schema_version=TRIAL_SOURCE_SCHEMA,source_state_ref=view.state_ref.as_dict(),
            source_code_identity=store._metadata['source_manifest'],source_implementation=dict(ref=ref.as_dict(),value=implementation),
            round=turn['round'],operation=operation,files=outputs)
        draft['trial_sources'].append(validate_trial_source(value))
    return draft


def _continued_measurement_source(store, view, original, coding_bundle, draft):
    """A reused review has its original proof, not a new model call in this run."""
    from .experiment_input import bundle_read
    from .exploration_design import frozen_resources
    if original['schema_version']!=CAPTURE_SCHEMA:
        return None
    content=original['continuation']
    if any(coding_bundle[key]!=content[key] for key in ('measurement_plan_sha256','measurement_review_sha256')):
        return None
    raw=gzip.decompress(store.read_blob(ObjectRef.parse(original['proof_ref'])))
    if hashlib.sha256(raw).hexdigest()!=original['source_input_sha256']:
        raise StateStoreError('Captured measurement proof changed.')
    source=validate_continuation(json.loads(raw))
    if (any(coding_bundle[k+'_sha256']!=source['roots'][k] for k in ('execution_card','experiment_plan','method'))
            or frozen_resources(view)!=content['resource_summary']
            or not resources_match(bundle_read(source,content['resource_preparation_sha256']),
                                   coding_bundle['resource_preparation'])):
        raise StateStoreError('Continued coding differs from its original reviewed design or resource scope.')
    body={k:v for k,v in source.items() if k!='bundle_id'}
    body['continuation']=dict(source['continuation'],coding_draft=draft)
    return dict(body,bundle_id=_content_id('reviewed-experiment-input',body))


def export_continuation(store, coding_directory):
    """Called read-only under the source runtime; accepted bytes are never reissued."""
    from .experiment_input import bundle_read
    from .measurement_skills import model_inputs, resource_and_adoption_context, REVIEW_CAPABILITY
    from .model_transport import research_request_sha256
    view=store.view()
    original=view.get('experiment_inputs','current')
    if original is None or original['schema_version'] not in {'edara.reviewed-experiment-input/v1',CAPTURE_SCHEMA}:
        raise StateStoreError('Continuation export requires an adopted original design.')
    read=lambda sha:view.read_object(store.object_ref(sha))
    directory=Path(coding_directory)
    rounds=json.loads((directory/'coding-rounds.json').read_bytes())['rounds']
    usable=[r for r in rounds if r['source_files']]
    if not usable:
        raise StateStoreError('No preserved coding snapshot is available.')
    last=usable[-1]
    request=json.loads((directory/'coding'/str(last['round'])/'request.json').read_bytes())
    bundle=dict(request['bundle'])
    draft=_export_coding_draft(store,view,directory,rounds,last)
    # Coding may precede a case correction. Follow that explicit review lineage,
    # retaining the same scientific plan; the code remains an unreviewed draft.
    reviews={}
    for _,ref in view.references('executions'):
        execution=view.read_object(ref)
        sha=execution['skill_result']['outputs'].get('measurement_review_sha256')
        if sha and execution['skill_result']['status']=='completed':
            reviews[sha]=read(sha)
    while True:
        successors=[sha for sha,value in reviews.items()
            if value.get('previous_review_sha256')==bundle['measurement_review_sha256']
            and value['verdict']=='accepted'
            and value['measurement_plan_sha256']==bundle['measurement_plan_sha256']
            and value['resource_preparation_sha256']==bundle['resource_preparation_sha256']]
        if not successors:break
        if len(successors)!=1:
            raise StateStoreError('Continuation has ambiguous accepted case-review successors.')
        bundle['measurement_review_sha256']=successors[0]
    reused=_continued_measurement_source(store,view,original,bundle,draft)
    if reused is not None:
        return validate_continuation(reused)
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
    def capture_review(digest, review_inputs):
        value=read(digest)
        capture(store.object_ref(digest))
        calls=[]
        for sha in value['part_receipt_sha256s']:
            capture(store.object_ref(sha))
            record,req=indexed[read(sha)['request_sha256']]
            for key in ('request_ref','response_ref'):capture(ObjectRef.parse(record[key]),raw_only=True)
            capture(ObjectRef.parse(req['context_ref']),raw_only=True)
            calls.append({k:record[k] for k in ('request_ref','response_ref','usage')})
        failed=value.get('failure_checker_sha256')
        if failed:
            capture(store.object_ref(failed))
            for run in read(failed)['validation_runs']:
                for row in run['records']:
                    capture(ObjectRef.parse(row['object_ref']))
        return dict(review_sha256=digest,review_inputs=review_inputs,review_calls=calls)
    latest=capture_review(bundle['measurement_review_sha256'],inputs)
    history=[]
    prior=review.get('previous_review_sha256')
    while prior:
        matches=[view.read_object(ref) for _,ref in view.references('executions')
            if view.read_object(ref)['skill_result']['outputs'].get('measurement_review_sha256')==prior]
        if len(matches)!=1:
            raise StateStoreError('Continuation requires the committed prior case review.')
        prior_call=read(ObjectRef.parse(matches[0]['prepared_ref']).sha256)['invocation']
        prior_inputs=model_inputs(REVIEW_CAPABILITY,prior_call,read,lambda sha:view.read_blob(store.object_ref(sha)))
        prior_inputs.update(resource_and_adoption_context(view,prior_call,read))
        history.insert(0,capture_review(prior,prior_inputs))
        prior=read(prior).get('previous_review_sha256')
    extended=bool(history) or original['schema_version']==CAPTURE_SCHEMA
    extra={}
    if extended:
        extra=dict(review_history=history,design_proof=(base64.b64encode(
            store.read_blob(ObjectRef.parse(original['proof_ref']))).decode() if original['schema_version']==CAPTURE_SCHEMA else None))
    body=dict(schema_version=REVIEWED_SCHEMA if extended else SCHEMA,source_state_ref=view.state_ref.as_dict(),source_code_identity=store._metadata['source_manifest'],
        topic_sha256=original['topic_sha256'],roots=roots,objects=list(objects.values()),created_at=call['created_at'],
        continuation=dict(design_input=original,design_adoption=adoption,
            **{k:bundle[k] for k in ('measurement_plan_sha256','measurement_review_sha256','resource_preparation_sha256')},
            resource_summary=inputs['resource_summary'],review_inputs=inputs,review_calls=latest['review_calls'],coding_draft=draft,**extra))
    return dict(body,bundle_id=_content_id('reviewed-experiment-input',body))
