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
