"""Auditable scientific handoff from a Proposal part or full assembly."""
from __future__ import annotations

from copy import deepcopy
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError
from .proposal_composition import validate_composition

SCHEMA = 'edara.proposal-scientific-escalation/v1'
COLLECTION = 'proposal_escalations'


def validate(value):
    fields = {'schema_version','invocation_id','source_state_ref','source_kind','node_id',
        'source_part_ref','composition','diagnostics','assembly'}
    if (not isinstance(value,dict) or set(value) != fields or value['schema_version'] != SCHEMA
            or value['source_kind'] not in {'model_refusal','part_diagnostic','assembly_diagnostic'}):
        raise StateStoreError('Proposal scientific escalation fields differ.')
    StateRef.parse(value['source_state_ref'])
    validate_composition(value['composition'])
    if (not isinstance(value['diagnostics'],list) or not value['diagnostics']
            or any(not isinstance(row,dict) or row.get('kind') != 'scientific_revision'
                or not isinstance(row.get('message'),str) or not row['message'].strip()
                for row in value['diagnostics'])):
        raise StateStoreError('Proposal escalation needs explicit scientific diagnostics.')
    if value['source_kind'] in {'model_refusal','part_diagnostic'}:
        if not isinstance(value['node_id'],str) or value['assembly'] is not None:
            raise StateStoreError('Part scientific refusal has another assembly shape.')
        ObjectRef.parse(value['source_part_ref'])
    elif (value['node_id'] is not None or value['source_part_ref'] is not None
            or not isinstance(value['assembly'],dict)):
        raise StateStoreError('Assembly diagnostics cannot be attributed to one model refusal.')
    return value


CODEC = ObjectCodec('proposal_escalation',SCHEMA,validate,'artifact_json')


def build_record(view, invocation, error):
    source_kind = error.source_kind
    part = None
    if source_kind in {'model_refusal','part_diagnostic'}:
        part = view.reference('proposal_drafts',error.draft_sha256)
        if part is None or view.read_object(part)['invocation_id'] != invocation['invocation_id']:
            raise StateStoreError('Scientific refusal lacks its actual source part.')
    assembly = deepcopy(error.assembly)
    if assembly is not None:
        for component in assembly['components']:
            sha = component.pop('draft_sha256')
            ref = view.reference('proposal_drafts',sha)
            if ref is None or ref.sha256 != sha:
                raise StateStoreError('Assembly escalation lacks its authenticated component draft.')
            component['draft_ref'] = ref.as_dict()
    return validate(dict(schema_version=SCHEMA,invocation_id=invocation['invocation_id'],
        source_state_ref=invocation['source_state_ref'],source_kind=source_kind,node_id=error.node_id,
        source_part_ref=None if part is None else part.as_dict(),composition=deepcopy(error.composition),
        diagnostics=deepcopy(error.diagnostics),assembly=assembly))


def validate_transition(view,batch):
    updates = [u for u in batch.updates if u.collection == COLLECTION]
    executions = [u for u in batch.updates if u.collection == 'executions']
    expected = [u for u in executions if view.read_object(u.value)['skill_result']['reason_code'] ==
        'proposal_scientific_revision_required']
    if not updates and not expected:
        return
    if len(updates) != 1 or len(expected) != 1:
        raise StateStoreError('Scientific generation failure needs one atomic source-bound escalation.')
    update = updates[0]
    value = validate(view.read_object(update.value))
    execution = view.read_object(expected[0].value)
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    if (update.key != update.value.sha256 or view.reference(COLLECTION,update.key) is not None
            or value['invocation_id'] != prepared['invocation']['invocation_id']
            or value['source_state_ref'] != prepared['invocation']['source_state_ref']
            or execution['skill_result']['status'] != 'failed' or update.value not in batch.audit_refs):
        raise StateStoreError('Scientific escalation changed its actual failed invocation.')
    from .proposal_composition_audit import audit_scientific_escalation
    audit_scientific_escalation(view,batch,prepared,value)
