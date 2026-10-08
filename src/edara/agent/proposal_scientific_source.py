"""Frozen scientific failure materials for the existing revision consumers."""
from __future__ import annotations

from copy import deepcopy

from .store_v2 import ObjectRef, StateStoreError, digest

SCHEMA = 'edara.proposal-scientific-source-view/v1'


def scientific_revision_source(view, request):
    """Expose the actual failed candidate once, without declaring it valid."""
    from .research_revision import AUTONOMOUS_SCHEMAS, validate_request
    from .proposal_escalation import COLLECTION, validate
    request = validate_request(request)
    if request['schema_version'] not in AUTONOMOUS_SCHEMAS:
        raise StateStoreError('Scientific source views require an autonomous source-bound request.')
    origin = request['origin']
    ref = ObjectRef.parse(origin['draft_ref'])
    if view.reference(COLLECTION, ref.sha256) != ref:
        raise StateStoreError('Scientific source view lacks its committed escalation.')
    source = validate(view.read_object(ref))
    feedback = view.read_object(ObjectRef.parse(origin['feedback_ref']))
    prepared_ref = ObjectRef.parse(feedback['prepared_ref'])
    invocation = view.read_object(prepared_ref)['invocation']
    if (source['invocation_id'] != invocation['invocation_id']
            or source['source_state_ref'] != invocation['source_state_ref']
            or source['source_kind'] != origin['source_kind']
            or feedback['candidate_source_call_id'] != origin['source_call_id']):
        raise StateStoreError('Scientific source view differs from its actual generating operation.')
    assembly = deepcopy(source['assembly'])
    if assembly is not None:
        candidate = assembly['candidate']
        assembly = dict(schema_version=assembly['schema_version'], kind=assembly['kind'],
            original_inputs_sha256=digest(assembly['original_inputs']),
            assembly_inputs_sha256=digest(assembly['assembly_inputs']),
            components=assembly['components'])
    else:
        part_ref = ObjectRef.parse(source['source_part_ref'])
        part = view.read_object(part_ref)
        if part['invocation_id'] != source['invocation_id'] or part['call_id'] != origin['source_call_id']:
            raise StateStoreError('Scientific source part differs from its generating response.')
        candidate = deepcopy(part['candidate'])
    return dict(schema_version=SCHEMA, request_id=request['request_id'],
        target_ref=deepcopy(request['target_ref']), producer_execution_ref=deepcopy(request['execution_ref']),
        escalation_ref=ref.as_dict(), failed_prepared_ref=prepared_ref.as_dict(),
        source_kind=source['source_kind'], source_part_ref=deepcopy(source['source_part_ref']),
        diagnostics=deepcopy(source['diagnostics']),
        candidate_status='unvalidated_requires_scientific_revision', candidate=candidate,
        assembly_provenance=assembly)
