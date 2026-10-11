"""Immutable, provider-bound local Proposal drafts for the fixed part workflow."""
from __future__ import annotations

import json
from .skill_contracts import canonical_sha256 as digest
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate

SCHEMA = 'edara.proposal-local-draft/v1'
COLLECTION = 'proposal_drafts'


def validate(value):
    fields = {'schema_version', 'implementation', 'contract_version', 'invocation_id',
        'source_state_ref', 'root_sha256', 'node_id', 'ordinal', 'attempt',
        'dependencies_sha256', 'work_sha256', 'call_id', 'receipt_ref', 'candidate',
        'candidate_sha256', 'status', 'diagnostics', 'error_history', 'previous_draft_sha256'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA
            or (value['implementation'], value['contract_version']) not in {
                ('proposal-parts/v3', 'edara.proposal-part-contract/v1'),
                ('proposal-parts/v4', 'edara.proposal-part-contract/v2')}
            or value['status'] not in {'unvalidated', 'validated', 'invalidated'}
            or type(value['ordinal']) is not int or value['ordinal'] < 0
            or type(value['attempt']) is not int or not 1 <= value['attempt'] <= 3
            or not isinstance(value['diagnostics'], list) or not isinstance(value['error_history'], list)):
        raise StateStoreError('Proposal local draft fields differ.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['receipt_ref'])
    for key in ('root_sha256', 'dependencies_sha256', 'work_sha256'):
        if not isinstance(value[key], str) or len(value[key]) != 64:
            raise StateStoreError('Proposal local draft binding differs.')
    if value['candidate_sha256'] != (None if value['candidate'] is None else digest(value['candidate'])):
        raise StateStoreError('Proposal local draft candidate hash differs.')
    for issue in [*value['diagnostics'], *value['error_history']]:
        if not isinstance(issue, dict) or not {'path', 'code', 'message', 'owner', 'kind'} <= set(issue):
            raise StateStoreError('Proposal local draft diagnostic differs.')
    return value


CODEC = ObjectCodec('proposal_draft', SCHEMA, validate, 'artifact_json')


def validate_transition(view, batch):
    from .output_context import scientific_prompt
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .proposal_part_contract import VERSION, VERSION_V2, validate_part
    from edara.llm.client import parse_json_response
    for update in batch.updates:
        if update.collection != COLLECTION:
            continue
        if update.value.object_schema in {SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6', 'edara.proposal-local-draft/v7', 'edara.proposal-local-draft/v8'}:
            _validate_v3_update(view, update)
            continue
        if update.value.object_schema == SCHEMA_V2:
            _validate_v2_update(view, update)
            continue
        value = validate(view.read_object(update.value))
        if update.value.kind != 'proposal_draft' or update.key != digest(value) or view.reference(COLLECTION, update.key):
            raise StateStoreError('Proposal drafts must be appended once under their content identity.')
        prepared = view.get('skill_invocations', value['invocation_id'])
        if prepared is None or value['source_state_ref'] != prepared['invocation']['source_state_ref']:
            raise StateStoreError('Proposal draft lacks its actual prepared invocation.')
        version = prepared['skill_spec']['skill_version']
        capability = prepared['invocation']['capability_id']
        expected = {
            ('proposal.experiment.design', 'v9'): ('proposal-parts/v3', VERSION),
            ('proposal.design.revise', 'v5'): ('proposal-parts/v3', VERSION),
            ('proposal.experiment.design', 'v10'): ('proposal-parts/v4', VERSION_V2),
            ('proposal.design.revise', 'v6'): ('proposal-parts/v4', VERSION_V2)}.get((capability, version))
        if expected != (value['implementation'], value['contract_version']):
            raise StateStoreError('Proposal local draft belongs to another contract version.')
        call = view.get('model_calls', value['call_id'])
        if call is None or call['phase'] not in {'received', 'committed'}:
            raise StateStoreError('Proposal draft lacks its received source response.')
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        body = json.loads(scientific_prompt(view, request))
        inputs = body['inputs']; source = inputs['composition']
        if (not request['operation_id'].startswith(value['invocation_id'] + ':model:proposer:')
                or request['operation_id'].rsplit(':', 1)[-1] != str(value['ordinal'])
                or source['implementation'] != value['implementation']
                or any(value[k] != source[k] for k in ('root_sha256', 'node_id', 'attempt', 'dependencies_sha256'))
                or value['dependencies_sha256'] != digest(inputs['dependencies'])
                or value['work_sha256'] != digest(inputs.get('work'))):
            raise StateStoreError('Proposal draft dependencies or source request were changed.')
        response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
            model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
        content = provider_response_content(response, allow_incomplete=True)
        receipt = view.read_object(ObjectRef.parse(value['receipt_ref']))
        import hashlib
        if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
                or receipt['response_sha256'] != hashlib.sha256(content.encode()).hexdigest()):
            raise StateStoreError('Proposal draft receipt does not bind its original response.')
        try:
            candidate, _ = parse_json_response(content)
            if not isinstance(candidate, dict):
                candidate = None
        except ValueError:
            candidate = None
        if response['choices'][0].get('finish_reason') == 'length':
            candidate = None
        if candidate != value['candidate']:
            raise StateStoreError('Proposal draft candidate was not the complete source JSON.')
        typed = value['node_id'].split('/')[0] in {'core', 'analysis', 'protocol', 'items', 'execution', 'procedures'} or value['implementation'] == 'proposal-parts/v4'
        if value['status'] == 'validated' and typed:
            validate_part(value['node_id'].split('/')[0], candidate, inputs['dependencies'], work=inputs.get('work'),
                contract_version=value['contract_version'])
        if value['status'] != 'invalidated':
            expected_history = [*inputs.get('error_history', []),
                *(dict(issue, call_id=value['call_id']) for issue in value['diagnostics'])]
            if value['error_history'] != expected_history:
                raise StateStoreError('Proposal draft diagnostic history differs from its original request and response.')
        if value['status'] == 'validated' and value['diagnostics']:
            raise StateStoreError('A structurally validated draft cannot carry unresolved diagnostics.')
        if value['status'] == 'unvalidated' and candidate is not None and typed:
            from .proposal_part_contract import PartContractError
            try:
                validate_part(value['node_id'].split('/')[0], candidate, inputs['dependencies'], work=inputs.get('work'),
                    contract_version=value['contract_version'])
            except PartContractError as exc:
                if not all(issue in value['diagnostics'] for issue in exc.issues):
                    raise StateStoreError('Proposal draft omitted its independently reproducible field diagnostics.')
        previous = value['previous_draft_sha256']
        if value['status'] == 'invalidated' and previous is None:
            raise StateStoreError('An invalidated draft must link its accepted source part.')
        if previous is not None:
            old = view.get(COLLECTION, previous)
            if old is None or any(old[k] != value[k] for k in ('root_sha256', 'node_id', 'call_id', 'candidate_sha256')):
                raise StateStoreError('Proposal draft invalidation lacks its earlier validated part.')
            if value['status'] != 'invalidated' or old['status'] != 'validated':
                raise StateStoreError('Proposal draft invalidation status differs.')
            expected_history = [*old['error_history'],
                *(dict(issue, call_id=value['call_id']) for issue in value['diagnostics'] if issue['kind'] != 'dependency')]
            if value['error_history'] != expected_history:
                raise StateStoreError('Proposal invalidation changed its earlier diagnostic history.')


def save(model, record, *, receipt=None):
    """Persist after validation; replay checks the same record without appending."""
    if record['contract_version'] in {'edara.proposal-part-contract/v4', 'edara.proposal-part-contract/v5', 'edara.proposal-part-contract/v6', 'edara.proposal-part-contract/v7', 'edara.proposal-part-contract/v8', 'edara.proposal-part-contract/v9'}:
        return _save_v3(model, record, receipt=receipt)
    if record['contract_version'] == 'edara.proposal-part-contract/v3':
        return _save_v2(model, record, receipt=receipt)
    journal = model.transport.journal
    store = journal.store
    prepared = store.view().get('skill_invocations', model._operation_prefix)
    receipt = store.put_object('research_artifact', model.last_receipt if receipt is None else receipt)
    implementation = 'proposal-parts/v4' if record['contract_version'] == 'edara.proposal-part-contract/v2' else 'proposal-parts/v3'
    value = validate(dict(schema_version=SCHEMA, implementation=implementation,
        invocation_id=model._operation_prefix, source_state_ref=prepared['invocation']['source_state_ref'],
        receipt_ref=receipt.as_dict(), **record))
    key = digest(value)
    existing = store.view().reference(COLLECTION, key)
    if existing is not None:
        if store.read_object(existing) != value:
            raise StateStoreError('Proposal draft replay differs.')
        return key
    ref = store.put_object('proposal_draft', value)
    store.commit(store.head(), CommitBatch((StateUpdate(COLLECTION, key, ref),),
        (ref, receipt), reason='proposal_local_draft'))
    return key

SCHEMA_V2 = 'edara.proposal-local-draft/v2'


def validate_v2(value):
    fields = {'schema_version', 'implementation', 'contract_version', 'invocation_id',
        'source_state_ref', 'root_sha256', 'node_id', 'ordinal', 'model_ordinal', 'attempt',
        'dependencies_sha256', 'work_sha256', 'call_id', 'receipt_ref', 'candidate',
        'candidate_sha256', 'status', 'diagnostics', 'error_history', 'previous_draft_sha256',
        'raw_output', 'raw_output_sha256', 'authored_candidate', 'request_inputs_sha256', 'attempt_row'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA_V2
            or value['implementation'] != 'proposal-parts/v5'
            or value['contract_version'] != 'edara.proposal-part-contract/v3'
            or value['status'] not in {'unvalidated', 'validated', 'invalidated'}):
        raise StateStoreError('Owned Proposal draft fields differ.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['receipt_ref'])
    for name in ('ordinal', 'model_ordinal'):
        if type(value[name]) is not int or value[name] < 0:
            raise StateStoreError('Owned Proposal draft ordinal differs.')
    if type(value['attempt']) is not int or not 1 <= value['attempt'] <= 3:
        raise StateStoreError('Owned Proposal draft attempt differs.')
    for name in ('root_sha256', 'dependencies_sha256', 'work_sha256', 'request_inputs_sha256'):
        if not isinstance(value[name], str) or len(value[name]) != 64:
            raise StateStoreError('Owned Proposal draft identity differs.')
    for name in ('candidate', 'raw_output'):
        if value[name + '_sha256'] != (None if value[name] is None else digest(value[name])):
            raise StateStoreError('Owned Proposal draft output hash differs.')
    for name in ('diagnostics', 'error_history'):
        if not isinstance(value[name], list) or any(not isinstance(i, dict)
                or not {'path', 'code', 'message', 'owner', 'kind'} <= set(i) for i in value[name]):
            raise StateStoreError('Owned Proposal draft diagnostics differ.')
    row = value['attempt_row']
    if not isinstance(row, dict) or any(row.get(k) != value[k] for k in
            ('ordinal', 'model_ordinal', 'node_id', 'attempt', 'call_id', 'dependencies_sha256')):
        raise StateStoreError('Owned Proposal draft attempt record differs.')
    return value


CODEC_V2 = ObjectCodec('proposal_draft', SCHEMA_V2, validate_v2, 'artifact_json')


def _validate_v2_update(view, update):
    from .output_context import scientific_prompt
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .proposal_parts_v5 import decode_inputs, materialize_response
    from .proposal_part_contract import PartContractError, field_repair_plan
    from edara.errors import ArtifactValidationError
    from edara.llm.client import parse_json_response
    import hashlib
    value = validate_v2(view.read_object(update.value))
    if update.key != digest(value) or view.reference(COLLECTION, update.key):
        raise StateStoreError('Owned Proposal drafts must be appended under their exact content identity.')
    prepared = view.get('skill_invocations', value['invocation_id'])
    if (prepared is None or value['source_state_ref'] != prepared['invocation']['source_state_ref']
            or (prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']) not in {
                ('proposal.experiment.design', 'v11'), ('proposal.design.revise', 'v7')}):
        raise StateStoreError('Owned Proposal draft lacks its versioned invocation.')
    call = view.get('model_calls', value['call_id'])
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Owned Proposal draft lacks its actual delivery.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    body = json.loads(scientific_prompt(view, request))
    inputs = decode_inputs(body['inputs'])
    source = inputs['composition']
    if (request['operation_id'] != value['invocation_id'] + ':model:proposer:' + str(value['model_ordinal'])
            or source['implementation'] != value['implementation']
            or source['compound_ordinal'] != value['ordinal']
            or any(source[k] != value[k] for k in ('model_ordinal', 'root_sha256', 'node_id', 'attempt', 'dependencies_sha256'))
            or digest(inputs['dependencies']) != value['dependencies_sha256']
            or digest(inputs.get('work')) != value['work_sha256']
            or digest(body['inputs']) != value['request_inputs_sha256']):
        raise StateStoreError('Owned Proposal draft source request differs.')
    delivered, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    content = provider_response_content(delivered, allow_incomplete=True)
    try:
        raw, _ = parse_json_response(content)
        raw = raw if isinstance(raw, dict) else None
    except ValueError:
        raw = None
    if delivered['choices'][0].get('finish_reason') == 'length':
        raw = None
    receipt = view.read_object(ObjectRef.parse(value['receipt_ref']))
    if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
            or receipt['response_sha256'] != hashlib.sha256(content.encode()).hexdigest()
            or value['attempt_row']['receipt_sha256'] != digest(receipt)):
        raise StateStoreError('Owned Proposal draft receipt differs from its actual response.')
    if raw != value['raw_output']:
        raise StateStoreError('Owned Proposal draft raw output differs from its source JSON.')
    repair = inputs.get('field_repair')
    if repair:
        from .engineering_repair import seed_for_invocation
        seed = seed_for_invocation(view, prepared['invocation'])
        allowed_calls = {e['row']['call_id'] for e in seed['entries']} if seed else set()
        matches = [view.read_object(ref) for _, ref in view.references(COLLECTION)
            if view.read_object(ref)['call_id'] == repair['candidate_source_call_id']]
        matches = [v for v in matches if v['invocation_id'] == value['invocation_id'] or v['call_id'] in allowed_calls]
        if not matches:
            raise StateStoreError('Owned Proposal repair baseline lacks an authorized source draft.')
        baseline = next((v for v in matches if v['status'] == 'invalidated'), matches[0])
        base = baseline['candidate'] if repair['project_materialized_base'] else baseline.get('raw_output', baseline['candidate'])
        if base != repair['base_candidate']:
            raise StateStoreError('Owned Proposal repair baseline differs from its complete source.')
        confirmation = bool(repair['confirmation_required'])
        if confirmation and (baseline['call_id'] not in allowed_calls
                or baseline['contract_version'] != 'edara.proposal-part-contract/v2'
                or baseline['node_id'] != 'analysis' or baseline['status'] != 'unvalidated'
                or any(i['code'] != 'frozen_binding' or i['path'] not in {'/analysis_plan/unit_of_analysis', '/measurements'}
                       for i in baseline['diagnostics'])):
            raise StateStoreError('Inherited Proposal confirmation is not authorized by its failed frozen bindings.')
        expected = field_repair_plan(value['node_id'], base, baseline['diagnostics'],
            source_call_id=baseline['call_id'], dependencies=inputs['dependencies'], work=inputs.get('work'),
            inherited_confirmation=confirmation, materialized_base=repair['project_materialized_base'])
        if expected != repair:
            raise StateStoreError('Owned Proposal repair permissions differ from the source diagnostics.')
    authored = candidate = None
    issues = []
    if raw is not None:
        try:
            authored, candidate = materialize_response(value['node_id'], raw, inputs)
        except PartContractError as error:
            issues = error.issues
        except ArtifactValidationError:
            pass
    if authored != value['authored_candidate'] or candidate != value['candidate']:
        raise StateStoreError('Owned Proposal derived candidate differs from deterministic source assembly.')
    if value['status'] == 'validated' and (candidate is None or value['diagnostics']):
        raise StateStoreError('Owned Proposal validated draft has unresolved errors.')
    if value['status'] == 'unvalidated' and any(i not in value['diagnostics'] for i in issues):
        raise StateStoreError('Owned Proposal draft omitted reproducible diagnostics.')
    if value['status'] != 'invalidated':
        expected_history = [*inputs.get('error_history', []),
            *(dict(i, call_id=value['call_id']) for i in value['diagnostics'])]
        if value['error_history'] != expected_history or value['previous_draft_sha256'] is not None:
            raise StateStoreError('Owned Proposal draft diagnostic history differs.')
    else:
        old = view.get(COLLECTION, value['previous_draft_sha256'])
        if old is None or old['status'] != 'validated' or any(old[k] != value[k] for k in
                ('call_id', 'candidate_sha256', 'raw_output_sha256', 'request_inputs_sha256')):
            raise StateStoreError('Owned Proposal invalidation lacks its accepted source.')
        expected_history = [*old['error_history'],
            *(dict(i, call_id=value['call_id']) for i in value['diagnostics'] if i['kind'] != 'dependency')]
        if value['error_history'] != expected_history:
            raise StateStoreError('Owned Proposal invalidation history differs.')


def _save_v2(model, record, *, receipt=None):
    store = model.transport.journal.store
    prepared = store.view().get('skill_invocations', model._operation_prefix)
    receipt = store.put_object('research_artifact', model.last_receipt if receipt is None else receipt)
    value = validate_v2(dict(schema_version=SCHEMA_V2, implementation='proposal-parts/v5',
        invocation_id=model._operation_prefix, source_state_ref=prepared['invocation']['source_state_ref'],
        receipt_ref=receipt.as_dict(), **record))
    key = digest(value)
    existing = store.view().reference(COLLECTION, key)
    if existing is not None:
        if store.read_object(existing) != value:
            raise StateStoreError('Owned Proposal draft replay differs.')
        return key
    ref = store.put_object('proposal_draft', value)
    store.commit(store.head(), CommitBatch((StateUpdate(COLLECTION, key, ref),),
        (ref, receipt), reason='proposal_owned_local_draft'))
    return key


SCHEMA_V3 = 'edara.proposal-local-draft/v3'


SCHEMA_V4 = 'edara.proposal-local-draft/v4'
SCHEMA_V5 = 'edara.proposal-local-draft/v5'
SCHEMA_V6 = 'edara.proposal-local-draft/v6'
SCHEMA_V7 = 'edara.proposal-local-draft/v7'
SCHEMA_V8 = 'edara.proposal-local-draft/v8'


def validate_v3(value):
    rubric = isinstance(value, dict) and value.get('schema_version') == SCHEMA_V8
    readable = rubric or isinstance(value, dict) and value.get('schema_version') == SCHEMA_V7
    full = readable or isinstance(value, dict) and value.get('schema_version') == SCHEMA_V6
    normalized = full or isinstance(value, dict) and value.get('schema_version') == SCHEMA_V5
    development = normalized or isinstance(value, dict) and value.get('schema_version') == SCHEMA_V4
    fields = {'schema_version', 'implementation', 'contract_version', 'invocation_id',
        'source_state_ref', 'root_sha256', 'node_id', 'ordinal', 'model_ordinal', 'attempt',
        'dependencies_sha256', 'work_sha256', 'call_id', 'receipt_ref', 'candidate',
        'candidate_sha256', 'status', 'diagnostics', 'error_history', 'previous_draft_sha256',
        'raw_output', 'raw_output_sha256', 'authored_candidate', 'request_inputs_sha256', 'attempt_row', 'role', 'purpose', 'accounting_owner', 'authority_inputs'}
    if development:
        from .research_work_policy import validate as validate_policy, validate_progress
        fields.add('work_policy')
        validate_policy(value['work_policy'])
        validate_progress(value['attempt_row']['work_progress'])
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != (SCHEMA_V8 if rubric else SCHEMA_V7 if readable else SCHEMA_V6 if full else SCHEMA_V5 if normalized else SCHEMA_V4 if development else SCHEMA_V3)
            or value['implementation'] != ('proposal-parts/v11' if rubric else 'proposal-parts/v10' if readable else 'proposal-parts/v9' if full else 'proposal-parts/v8' if normalized else 'proposal-parts/v7' if development else 'proposal-parts/v6')
            or value['contract_version'] != ('edara.proposal-part-contract/v9' if rubric else 'edara.proposal-part-contract/v8' if readable else 'edara.proposal-part-contract/v7' if full else 'edara.proposal-part-contract/v6' if normalized else 'edara.proposal-part-contract/v5' if development else 'edara.proposal-part-contract/v4')
            or value['status'] not in {'unvalidated', 'validated', 'invalidated'}):
        raise StateStoreError('Owned Proposal draft fields differ.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['receipt_ref'])
    for name in ('ordinal', 'model_ordinal'):
        if type(value[name]) is not int or value[name] < 0:
            raise StateStoreError('Owned Proposal draft ordinal differs.')
    if type(value['attempt']) is not int or value['attempt'] < 1 or (not development and value['attempt'] > 3):
        raise StateStoreError('Owned Proposal draft attempt differs.')
    for name in ('root_sha256', 'dependencies_sha256', 'work_sha256', 'request_inputs_sha256'):
        if not isinstance(value[name], str) or len(value[name]) != 64:
            raise StateStoreError('Owned Proposal draft identity differs.')
    for name in ('candidate', 'raw_output'):
        if value[name + '_sha256'] != (None if value[name] is None else digest(value[name])):
            raise StateStoreError('Owned Proposal draft output hash differs.')
    for name in ('diagnostics', 'error_history'):
        if not isinstance(value[name], list) or any(not isinstance(i, dict)
                or not {'path', 'code', 'message', 'owner', 'kind'} <= set(i) for i in value[name]):
            raise StateStoreError('Owned Proposal draft diagnostics differ.')
    row = value['attempt_row']
    if not isinstance(row, dict) or any(row.get(k) != value[k] for k in
            ('ordinal', 'model_ordinal', 'node_id', 'attempt', 'call_id', 'dependencies_sha256')):
        raise StateStoreError('Owned Proposal draft attempt record differs.')
    if (value['role'] not in {'proposer', 'scientific_reviewer'}
            or value['purpose'] not in {'part', 'dependency_declaration', 'dependency_coverage'}
            or any(value[k] != row.get(k) for k in ('role', 'purpose', 'accounting_owner'))):
        raise StateStoreError('Proposal v6 role or accounting owner differs.')
    return value


CODEC_V3 = ObjectCodec('proposal_draft', SCHEMA_V3, validate_v3, 'artifact_json')
CODEC_V4 = ObjectCodec('proposal_draft', SCHEMA_V4, validate_v3, 'artifact_json')
CODEC_V5 = ObjectCodec('proposal_draft', SCHEMA_V5, validate_v3, 'artifact_json')
CODEC_V6 = ObjectCodec('proposal_draft', SCHEMA_V6, validate_v3, 'artifact_json')
CODEC_V7 = ObjectCodec('proposal_draft', SCHEMA_V7, validate_v3, 'artifact_json')
CODEC_V8 = ObjectCodec('proposal_draft', SCHEMA_V8, validate_v3, 'artifact_json')


def _validate_v3_update(view, update):
    from .output_context import scientific_prompt
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from .proposal_parts_v6 import projected_inputs, materialize_response
    from .proposal_part_contract import PartContractError, field_repair_plan
    from edara.errors import ArtifactValidationError
    from edara.llm.client import parse_json_response
    import hashlib
    value = validate_v3(view.read_object(update.value))
    if update.key != digest(value) or view.reference(COLLECTION, update.key):
        raise StateStoreError('Owned Proposal drafts must be appended under their exact content identity.')
    prepared = view.get('skill_invocations', value['invocation_id'])
    if (prepared is None or value['source_state_ref'] != prepared['invocation']['source_state_ref']
            or (prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']) not in {
                ('proposal.experiment.design', 'v12'), ('proposal.design.revise', 'v8'),
                ('proposal.experiment.design', 'v13'), ('proposal.design.revise', 'v9'),
                ('proposal.experiment.design', 'v14'), ('proposal.design.revise', 'v10'),
                ('proposal.experiment.design', 'v15'), ('proposal.design.revise', 'v11'),
                ('proposal.experiment.design', 'v16'), ('proposal.design.revise', 'v12'),
                ('proposal.experiment.design', 'v17'), ('proposal.design.revise', 'v13')}):
        raise StateStoreError('Owned Proposal draft lacks its versioned invocation.')
    call = view.get('model_calls', value['call_id'])
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Owned Proposal draft lacks its actual delivery.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    body = json.loads(scientific_prompt(view, request))
    inputs = value['authority_inputs']
    if projected_inputs(inputs) != body['inputs']:
        raise StateStoreError('Proposal v6 request differs from its exact authority projection.')
    _validate_dependency_proofs(view, inputs, invocation_id=value['invocation_id'])
    from .proposal_dependency_recheck import validate_source as validate_recheck_source
    validate_recheck_source(view, prepared, inputs)
    source = inputs['composition']
    from .model_capacity import validate_request_capacity
    validate_request_capacity(view, value['role'], source)
    if value['schema_version'] in {SCHEMA_V4, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7, SCHEMA_V8}:
        from .research_work_policy import effective, admit
        from .proposal_parts_v7 import authority_progress
        operation = 'design_experiment' if prepared['invocation']['capability_id'] == 'proposal.experiment.design' else 'revise_linked_design'
        if source['work_progress'] != authority_progress(inputs, operation):
            raise StateStoreError('Development progress differs from the original source obligations.')
        if value['work_policy'] != effective(view, prepared['invocation']) or source['work_policy'] != value['work_policy'] or source['work_progress'] != value['attempt_row']['work_progress']:
            raise StateStoreError('Development draft differs from its frozen work policy.')
        prior = [view.read_object(ref)['attempt_row'] for _,ref in view.references(COLLECTION)
            if ref.object_schema in {SCHEMA_V4, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7, SCHEMA_V8} and view.read_object(ref)['invocation_id'] == value['invocation_id']
            and view.read_object(ref)['ordinal'] < value['ordinal']]
        from .engineering_repair import seed_for_invocation
        seed = seed_for_invocation(view, prepared['invocation'])
        if seed and value['schema_version'] not in {SCHEMA_V7, SCHEMA_V8}:
            prior.extend(e['row'] for e in seed['entries'])
        admit(source['work_progress'], prior)
    if (request['operation_id'] != value['invocation_id'] + ':model:' + value['role'] + ':' + str(value['model_ordinal'])
            or source['implementation'] != value['implementation']
            or source['compound_ordinal'] != value['ordinal']
            or any(source[k] != value[k] for k in ('model_ordinal', 'root_sha256', 'node_id', 'attempt', 'dependencies_sha256'))
            or digest(inputs['dependencies']) != value['dependencies_sha256']
            or digest(inputs.get('work')) != value['work_sha256']
            or digest(body['inputs']) != value['request_inputs_sha256']):
        raise StateStoreError('Owned Proposal draft source request differs.')
    delivered, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    content = provider_response_content(delivered, allow_incomplete=True)
    try:
        raw, _ = parse_json_response(content)
        raw = raw if isinstance(raw, dict) else None
    except ValueError:
        raw = None
    if delivered['choices'][0].get('finish_reason') == 'length':
        raw = None
    receipt = view.read_object(ObjectRef.parse(value['receipt_ref']))
    if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
            or receipt['response_sha256'] != hashlib.sha256(content.encode()).hexdigest()
            or value['attempt_row']['receipt_sha256'] != digest(receipt)):
        raise StateStoreError('Owned Proposal draft receipt differs from its actual response.')
    if raw != value['raw_output']:
        raise StateStoreError('Owned Proposal draft raw output differs from its source JSON.')
    repair = inputs.get('field_repair')
    if repair:
        from .engineering_repair import seed_for_invocation
        seed = seed_for_invocation(view, prepared['invocation'])
        allowed_calls = {e['row']['call_id'] for e in seed['entries']} if seed else set()
        matches = [view.read_object(ref) for _, ref in view.references(COLLECTION)
            if view.read_object(ref)['call_id'] == repair['candidate_source_call_id']]
        matches = [v for v in matches if v['invocation_id'] == value['invocation_id'] or v['call_id'] in allowed_calls]
        if not matches:
            raise StateStoreError('Owned Proposal repair baseline lacks an authorized source draft.')
        baseline = next((v for v in matches if v['status'] == 'invalidated'), matches[0])
        base = baseline['candidate'] if repair['project_materialized_base'] else baseline.get('raw_output', baseline['candidate'])
        if base != repair['base_candidate']:
            raise StateStoreError('Owned Proposal repair baseline differs from its complete source.')
        confirmation = bool(repair['confirmation_required'])
        if confirmation and (baseline['call_id'] not in allowed_calls
                or baseline['contract_version'] != 'edara.proposal-part-contract/v2'
                or baseline['node_id'] != 'analysis' or baseline['status'] != 'unvalidated'
                or any(i['code'] != 'frozen_binding' or i['path'] not in {'/analysis_plan/unit_of_analysis', '/measurements'}
                       for i in baseline['diagnostics'])):
            raise StateStoreError('Inherited Proposal confirmation is not authorized by its failed frozen bindings.')
        expected = field_repair_plan(value['node_id'], base, baseline['diagnostics'],
            source_call_id=baseline['call_id'], dependencies=inputs['dependencies'], work=inputs.get('work'),
            inherited_confirmation=confirmation, materialized_base=repair['project_materialized_base'])
        if expected != repair:
            raise StateStoreError('Owned Proposal repair permissions differ from the source diagnostics.')
    authored = candidate = None
    issues = []
    if raw is not None:
        try:
            authored, candidate = materialize_response(value['node_id'], raw, inputs)
        except PartContractError as error:
            issues = error.issues
        except ArtifactValidationError:
            pass
    if authored != value['authored_candidate'] or candidate != value['candidate']:
        raise StateStoreError('Owned Proposal derived candidate differs from deterministic source assembly.')
    if value['status'] == 'validated' and (candidate is None or value['diagnostics']):
        raise StateStoreError('Owned Proposal validated draft has unresolved errors.')
    if value['status'] == 'unvalidated' and any(i not in value['diagnostics'] for i in issues):
        raise StateStoreError('Owned Proposal draft omitted reproducible diagnostics.')
    if value['status'] != 'invalidated':
        expected_history = [*inputs.get('error_history', []),
            *(dict(i, call_id=value['call_id']) for i in value['diagnostics'])]
        if value['error_history'] != expected_history or value['previous_draft_sha256'] is not None:
            raise StateStoreError('Owned Proposal draft diagnostic history differs.')
    else:
        old = view.get(COLLECTION, value['previous_draft_sha256'])
        if old is None or old['status'] != 'validated' or any(old[k] != value[k] for k in
                ('call_id', 'candidate_sha256', 'raw_output_sha256', 'request_inputs_sha256')):
            raise StateStoreError('Owned Proposal invalidation lacks its accepted source.')
        expected_history = [*old['error_history'],
            *(dict(i, call_id=value['call_id']) for i in value['diagnostics'] if i['kind'] != 'dependency')]
        if value['error_history'] != expected_history:
            raise StateStoreError('Owned Proposal invalidation history differs.')


def _save_v3(model, record, *, receipt=None):
    store = model.transport.journal.store
    prepared = store.view().get('skill_invocations', model._operation_prefix)
    receipt = store.put_object('research_artifact', model.last_receipt if receipt is None else receipt)
    rubric = record['contract_version'] == 'edara.proposal-part-contract/v9'
    readable = rubric or record['contract_version'] == 'edara.proposal-part-contract/v8'
    full = readable or record['contract_version'] == 'edara.proposal-part-contract/v7'
    normalized = full or record['contract_version'] == 'edara.proposal-part-contract/v6'
    development = normalized or record['contract_version'] == 'edara.proposal-part-contract/v5'
    value = validate_v3(dict(schema_version=SCHEMA_V8 if rubric else SCHEMA_V7 if readable else SCHEMA_V6 if full else SCHEMA_V5 if normalized else SCHEMA_V4 if development else SCHEMA_V3, implementation='proposal-parts/v11' if rubric else 'proposal-parts/v10' if readable else 'proposal-parts/v9' if full else 'proposal-parts/v8' if normalized else 'proposal-parts/v7' if development else 'proposal-parts/v6',
        invocation_id=model._operation_prefix, source_state_ref=prepared['invocation']['source_state_ref'],
        receipt_ref=receipt.as_dict(), **record))
    key = digest(value)
    existing = store.view().reference(COLLECTION, key)
    if existing is not None:
        if store.read_object(existing) != value:
            raise StateStoreError('Owned Proposal draft replay differs.')
        return key
    ref = store.put_object('proposal_draft', value)
    store.commit(store.head(), CommitBatch((StateUpdate(COLLECTION, key, ref),),
        (ref, receipt), reason='proposal_owned_local_draft'))
    return key


def _validate_dependency_proofs(view, inputs, *, invocation_id=None):
    for proof in inputs.get('dependency_proofs', []):
        for key, purpose, field, role in (
                ('declaration_draft_sha256', 'dependency_declaration', 'declaration', 'proposer'),
                ('coverage_draft_sha256', 'dependency_coverage', 'coverage', 'scientific_reviewer')):
            saved = view.get(COLLECTION, proof[key])
            if (saved is None or saved.get('schema_version') not in {SCHEMA_V3, SCHEMA_V4, SCHEMA_V5, SCHEMA_V6}
                    or saved['role'] != role or saved['purpose'] != purpose
                    or saved['authority_inputs']['source_ids'] != proof['source_ids']
                    or saved['dependencies_sha256'] != digest(inputs['dependencies'])):
                raise StateStoreError('Step task view lacks its source-bound independent dependency proof.')
            if field + '_normalization' in proof:
                from .proposal_dependency_format import validate_proof
                validate_proof(view, proof, field, saved, inputs, invocation_id)
            elif saved['status'] != 'validated' or saved['candidate'] != proof[field]:
                raise StateStoreError('Step task view lacks its validated dependency candidate.')
        coverage = view.get(COLLECTION, proof['coverage_draft_sha256'])
        if coverage['authority_inputs']['candidate_declaration'] != proof['declaration']:
            raise StateStoreError('Dependency coverage binds another declaration.')
