"""Reconstruct item repairs from saved responses without rewriting either call."""
from __future__ import annotations

import json
from edara.llm.client import parse_json_response
from .research_memory import context_query
from .store_v2 import ObjectCodec, ObjectRef, StateStoreError, digest
from .output_context import scientific_suffix, scientific_prompt

SCHEMA = 'edara.model-output-composition/v1'
NORMALIZED_SCHEMA = 'edara.model-output-composition/v2'
SCOPED_SCHEMA = 'edara.model-output-composition/v3'


def validate(value):
    if isinstance(value, dict) and value.get('schema_version') in {NORMALIZED_SCHEMA, SCOPED_SCHEMA}:
        from .proposal_response_protocol import VERSION, NORMALIZATION, STAGES
        fields = {'schema_version', 'normalization_schema', 'contract_version', 'operation',
            'call_id', 'request_ref', 'response_ref', 'source_state_ref', 'raw_payload_sha256',
            'payload_sha256', 'changes'}
        scoped = value['schema_version'] == SCOPED_SCHEMA
        if scoped:
            fields.update({'feedback_ref', 'repair_scope'})
            ObjectRef.parse(value['feedback_ref'])
        if (set(value) != fields or value['normalization_schema'] != NORMALIZATION
                or value['contract_version'] != VERSION or value['operation'] not in STAGES
                or not isinstance(value['changes'], list) or not value['changes'] and not scoped):
            raise StateStoreError('Response normalization fields differ.')
        from .store_v2 import StateRef
        StateRef.parse(value['source_state_ref'])
        for name in ('request_ref', 'response_ref'):
            ObjectRef.parse(value[name])
        for name in ('raw_payload_sha256', 'payload_sha256'):
            if not isinstance(value[name], str) or len(value[name]) != 64:
                raise StateStoreError('Response normalization lacks payload identities.')
        return value
    if (not isinstance(value,dict) or set(value) != {'schema_version','call_id','feedback_ref','payload_sha256'}
            or value['schema_version'] != SCHEMA or not isinstance(value['call_id'],str)
            or ObjectRef.parse(value['feedback_ref']).kind != 'output_feedback'
            or not isinstance(value['payload_sha256'],str) or len(value['payload_sha256'])!=64):
        raise StateStoreError('Output composition fields differ.')
    return value


CODEC = ObjectCodec('output_composition',SCHEMA,validate,'artifact_json')
NORMALIZED_CODEC = ObjectCodec('output_composition',NORMALIZED_SCHEMA,validate,'artifact_json')
SCOPED_CODEC = ObjectCodec('output_composition',SCOPED_SCHEMA,validate,'artifact_json')


def normalized_output(view, call_id, operation, *, feedback=None):
    """Derive an auditable value, without changing or accepting the saved call."""
    from .proposal_response_protocol import VERSION, NORMALIZATION, normalize_response
    call = view.get('model_calls', call_id)
    raw = raw_payload(view, call_id)
    value, changes = normalize_response(operation, raw)
    scope = response_repair_scope(view, call_id) if feedback is not None else None
    if not changes and scope is None:
        return value, None
    record = dict(schema_version=SCOPED_SCHEMA if scope is not None else NORMALIZED_SCHEMA, normalization_schema=NORMALIZATION,
        contract_version=VERSION, operation=operation, call_id=call_id,
        request_ref=call['request_ref'], response_ref=call['response_ref'],
        source_state_ref=view.state_ref.as_dict(), raw_payload_sha256=digest(raw),
        payload_sha256=digest(value), changes=changes)
    if scope is not None:
        record.update(feedback_ref=view.reference('output_feedback', feedback['feedback_id']).as_dict(),
            repair_scope=scope)
    return value, validate(record)


def response_repair_scope(view, call_id):
    from .proposal_delivery_admission import response_body
    from .proposal_response_protocol import repair_scope
    call = view.get('model_calls', call_id)
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    body = response_body(scientific_prompt(view, request))
    correction = {} if body is None else body.get('output_correction', {})
    if not isinstance(correction.get('previous_output'), dict):
        return None
    feedback = view.get('output_feedback', correction['feedback_id'])
    if feedback is None:
        raise StateStoreError('Repair scope lacks its original diagnostic.')
    expected = sorted({path.split(' [', 1)[0] for path in feedback['errors']
        if path.startswith('/') and path.split(' [', 1)[0] != '/'})
    if correction.get('allowed_paths') != expected:
        raise StateStoreError('Repair scope differs from the bound diagnostic paths.')
    from .output_feedback import previous_output
    if correction['previous_output'] != previous_output(view, feedback):
        raise StateStoreError('Repair scope changed the original unvalidated draft.')
    return repair_scope(correction['previous_output'], raw_payload(view, call_id),
        diagnostic_paths=expected, operation=body['operation'])


def verify_normalization(view, record):
    from .proposal_response_protocol import normalize_response
    validate(record)
    from .store_v2 import StateRef
    source = StateRef.parse(record['source_state_ref'])
    if source.sequence > view.state_ref.sequence or view.state_ref_at(source.sequence) != source:
        raise StateStoreError('Response normalization changed its historical source state.')
    call = view.get('model_calls', record['call_id'])
    if call is None or any(call[name] != record[name] for name in ('request_ref', 'response_ref')):
        raise StateStoreError('Response normalization changed the original call.')
    raw = raw_payload(view, record['call_id'])
    value, changes = normalize_response(record['operation'], raw)
    if (changes != record['changes'] or digest(raw) != record['raw_payload_sha256']
            or digest(value) != record['payload_sha256']):
        raise StateStoreError('Response normalization is not the declared equivalent transformation.')
    if record['schema_version'] == SCOPED_SCHEMA:
        feedback = view.read_object(ObjectRef.parse(record['feedback_ref']))
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        body = json.loads(scientific_prompt(view, request))
        if (body.get('output_correction', {}).get('feedback_id') != feedback['feedback_id']
                or record['repair_scope'] != response_repair_scope(view, record['call_id'])):
            raise StateStoreError('Repair difference record changed its source responses or allowed paths.')
    return value
REUSE_SCHEMA = 'edara.model-output-reuse/v1'


def validate_reuse(value):
    if isinstance(value, dict) and value.get('schema_version') == 'edara.model-output-reuse/v3':
        ref = ObjectRef.parse(value.get('successor_ref'))
        if ref.object_schema != 'edara.work-successor-selection/v2':
            raise StateStoreError('Candidate reuse lacks its explicit one-use successor.')
        validate_reuse(dict({k:v for k,v in value.items() if k != 'successor_ref'}, schema_version=REUSE_SCHEMA))
        return value
    if isinstance(value, dict) and value.get('schema_version') == 'edara.model-output-reuse/v2':
        ref = ObjectRef.parse(value.get('document_recovery_ref'))
        if ref.kind != 'method_document_recovery':
            raise StateStoreError('Method reuse lacks its explicit document recovery reference.')
        validate_reuse(dict({k:v for k,v in value.items() if k != 'document_recovery_ref'}, schema_version=REUSE_SCHEMA))
        return value
    if (not isinstance(value,dict) or set(value)!={'schema_version','invocation_id','call_id','feedback_ref','prompt_sha256','receipt_ref'}
            or value['schema_version']!=REUSE_SCHEMA or not all(isinstance(value[k],str) for k in ('invocation_id','call_id','prompt_sha256'))
            or ObjectRef.parse(value['feedback_ref']).kind!='output_feedback'
            or ObjectRef.parse(value['receipt_ref']).kind!='research_artifact'):
        raise StateStoreError('Model subcall reuse fields differ.')
    return value


REUSE_CODEC = ObjectCodec('output_reuse',REUSE_SCHEMA,validate_reuse,'artifact_json')
DOCUMENT_REUSE_CODEC = ObjectCodec('output_reuse','edara.model-output-reuse/v2',validate_reuse,'artifact_json')
ID_REUSE_CODEC = ObjectCodec('output_reuse','edara.model-output-reuse/v3',validate_reuse,'artifact_json')


def prior_calls(view,feedback):
    calls, seen = {},set()
    while feedback is not None:
        if feedback['feedback_id'] in seen:
            raise StateStoreError('Repair lineage contains a cycle.')
        seen.add(feedback['feedback_id'])
        for key in feedback['call_ids']:
            call = view.get('model_calls',key)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            suffix = scientific_suffix(request['operation_id'])
            calls.setdefault(suffix,key)
        feedback = None if feedback['previous_id'] is None else view.get('output_feedback',feedback['previous_id'])
    return calls


def reusable_call(view,feedback,role,ordinal):
    current = view.get('model_calls',feedback['call_ids'][-1])
    request = view.read_object(ObjectRef.parse(current['request_ref']))
    failed_role, failed_ordinal = scientific_suffix(request['operation_id']).rsplit(':',1)
    if role!=failed_role or ordinal>=int(failed_ordinal):
        return None
    return prior_calls(view,feedback).get(f'{role}:{ordinal}')


def reuse_output(view,feedback,*,role,ordinal,invocation_id,system,prompt,identity):
    from .method_document_recovery import reuse_output as reuse_document
    recovered = reuse_document(view, role=role, ordinal=ordinal, invocation_id=invocation_id, system=system, prompt=prompt, identity=identity)
    if recovered is not None:
        return recovered
    key = reusable_call(view,feedback,role,ordinal)
    if key is None:
        return None
    call = view.get('model_calls',key)
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    context = view.read_object(ObjectRef.parse(request['context_ref']))
    old_prompt = scientific_prompt(view, request).split('\n<output_correction>\n',1)[0]
    if old_prompt!=prompt or context['messages'][0]['content']!=system or request['model_identity']!=identity:
        raise StateStoreError('Reused subcall does not have the original model inputs.')
    from .model_transport import research_request_sha256
    request_hash = research_request_sha256(identity,request['messages'])
    receipt_refs = {ObjectRef.parse(r) for _,ref in view.references('output_feedback')
                    for r in view.read_object(ref)['receipt_refs']}
    matches = [r for r in receipt_refs if view.read_object(r)['request_sha256']==request_hash]
    if len(matches)!=1:
        raise StateStoreError('Reused subcall lacks its unique original receipt.')
    record = dict(schema_version=REUSE_SCHEMA,invocation_id=invocation_id,call_id=key,
        feedback_ref=view.reference('output_feedback',feedback['feedback_id']).as_dict(),
        prompt_sha256=digest(prompt),receipt_ref=matches[0].as_dict())
    return effective_payload(view,key),view.read_object(matches[0]),record


def raw_content(view, call_id):
    from .model_transport import read_provider_delivery, provider_response_content
    call = view.get('model_calls',call_id)
    if call is None or call['phase'] not in {'received','committed'}:
        raise StateStoreError('Output composition lacks its saved response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    raw,_ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'],usage=call['usage'], view=view)
    return provider_response_content(raw)


def raw_payload(view, call_id):
    payload,_ = parse_json_response(raw_content(view,call_id))
    return payload


def combine(base, feedback, patch):
    from .output_feedback import ModelOutputError
    field = feedback['field']
    accepted = feedback['accepted']
    if not isinstance(base,dict) or not isinstance(base.get(field),list):
        raise StateStoreError('Partial output feedback lacks its original item list.')
    rows = base[field]
    expected = {k.removeprefix(field+'.') for k in feedback['errors']}
    if any(not k.isdecimal() for k in expected) or set(accepted)&expected:
        raise StateStoreError('Partial feedback does not identify distinct problem positions.')
    length = max([len(rows), *(int(k)+1 for k in expected)])
    if set(accepted)|expected != {str(i) for i in range(length)}:
        raise StateStoreError('Partial feedback does not cover the complete candidate positions.')
    if (not isinstance(patch,dict) or set(patch) != {'replacements'}
            or not isinstance(patch['replacements'],dict) or set(patch['replacements']) != expected):
        raise ModelOutputError('Repair must replace exactly the problem item indices.',field=field,
            accepted=accepted, candidate_source_call_id=feedback['candidate_source_call_id'],
            errors={f'{field}.{key}':'Return this replacement and preserve accepted items.' for key in sorted(expected)})
    return dict(base, **{field:[accepted[str(i)] if str(i) in accepted else patch['replacements'][str(i)]
                               for i in range(length)]})


def effective_payload(view, call_id, staged=(), trail=()):
    if call_id in trail:
        raise StateStoreError('Output composition contains a cycle.')
    refs = [r for _,r in view.references('output_compositions')]
    refs += [r for r in staged if r.kind=='output_composition']
    matches = [view.read_object(r) for r in set(refs) if view.read_object(r)['call_id']==call_id]
    if not matches:
        return raw_payload(view,call_id)
    if len(matches)!=1:
        raise StateStoreError('Response has multiple output compositions.')
    raw = raw_payload(view,call_id)
    composition = validate(matches[0])
    if composition['schema_version'] in {NORMALIZED_SCHEMA, SCOPED_SCHEMA}:
        return verify_normalization(view, composition)
    feedback = view.read_object(ObjectRef.parse(composition['feedback_ref']))
    base = effective_payload(view,feedback['candidate_source_call_id'],staged,(*trail,call_id))
    payload = combine(base,feedback,raw)
    if digest(payload)!=composition['payload_sha256']:
        raise StateStoreError('Output composition differs from its saved responses.')
    return payload


def validate_transition(view,batch):
    consumed = {u.key for u in batch.updates if u.collection=='model_calls' and view.read_object(u.value)['phase']=='committed'}
    for update in batch.updates:
        if update.collection=='output_reuses':
            value = validate_reuse(view.read_object(update.value))
            if value['schema_version'] == 'edara.model-output-reuse/v3':
                from .candidate_id_delivery import validate_reuse as validate_id_reuse
                validate_id_reuse(view, batch, update, value)
                continue
            if value['schema_version'] == 'edara.model-output-reuse/v2':
                from .method_document_recovery import validate_reuse as validate_document_reuse
                validate_document_reuse(view, batch, update, value)
                continue
            prepared = view.get('skill_invocations',value['invocation_id'])
            feedback = view.read_object(ObjectRef.parse(value['feedback_ref']))
            repair = None if prepared is None else view.get('repair_requests',prepared['invocation']['plan_node_id'])
            call = view.get('model_calls',value['call_id'])
            if (repair is None or repair['feedback_id']!=feedback['feedback_id'] or call is None or call['phase']!='committed'
                    or not any(u.collection=='executions' and view.read_object(u.value)['prepared_ref']==view.reference('skill_invocations',value['invocation_id']).as_dict() for u in batch.updates)):
                raise StateStoreError('Subcall reuse lacks its selected repair execution.')
            original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
            if prepared['invocation']['inputs']!=original['inputs'] or prepared['invocation']['capability_id']!=original['capability_id']:
                raise StateStoreError('Subcall reuse changed the selected research inputs.')
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            role,ordinal = scientific_suffix(request['operation_id']).rsplit(':',1)
            if (reusable_call(view,feedback,role,int(ordinal))!=value['call_id']
                    or update.key!=value['invocation_id']+':'+role+':'+ordinal
                    or view.reference('output_reuses',update.key) is not None):
                raise StateStoreError('Subcall reuse is outside the verified preceding calls.')
            context = view.read_object(ObjectRef.parse(request['context_ref']))
            prompt = scientific_prompt(view, request).split('\n<output_correction>\n',1)[0]
            if digest(prompt)!=value['prompt_sha256']:
                raise StateStoreError('Reused subcall inputs changed.')
            receipt = view.read_object(ObjectRef.parse(value['receipt_ref']))
            from .model_transport import research_request_sha256
            if receipt['request_sha256']!=research_request_sha256(request['model_identity'],request['messages']):
                raise StateStoreError('Reused receipt belongs to another request.')
            if not any(value['receipt_ref'] in view.read_object(r)['receipt_refs'] for _,r in view.references('output_feedback')):
                raise StateStoreError('Reused receipt is not an original committed diagnostic.')
            continue
        if update.collection!='output_compositions':
            continue
        value = validate(view.read_object(update.value))
        if update.key!=value['call_id'] or update.key not in consumed or view.reference(update.collection,update.key) is not None:
            raise StateStoreError('Composition must commit once with its actual new call.')
        if value['schema_version'] in {NORMALIZED_SCHEMA, SCOPED_SCHEMA}:
            from .proposal_response_protocol import VERSION
            call = view.get('model_calls', update.key)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
            if (body.get('response_contract', {}).get('schema_version') != VERSION
                    or body.get('operation') != value['operation']
                    or value['source_state_ref']['sequence'] > view.state_ref.sequence):
                raise StateStoreError('Normalization lacks its explicit original response contract.')
            verify_normalization(view, value)
            if value['schema_version'] == SCOPED_SCHEMA and value['repair_scope']['out_of_scope']:
                executions = [view.read_object(u.value) for u in batch.updates if u.collection == 'executions']
                if not executions or any(row['skill_result']['status'] != 'failed' for row in executions):
                    raise StateStoreError('An out-of-scope repair cannot produce accepted scientific artifacts.')
            continue
        feedback = view.read_object(ObjectRef.parse(value['feedback_ref']))
        call = view.get('model_calls',update.key)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        invocation_id = request['operation_id'].split(':model:',1)[0]
        prepared = view.get('skill_invocations',invocation_id)
        repair = None if prepared is None else view.get('repair_requests',prepared['invocation']['plan_node_id'])
        if repair is None or repair['feedback_id']!=feedback['feedback_id']:
            raise StateStoreError('Composition does not belong to the selected repair.')
        effective_payload(view,update.key,batch.audit_refs)
