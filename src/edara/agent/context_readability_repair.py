"""One explicit representation remedy, bound to the actual truncated review."""
import json
from .store_v2 import ObjectRef, StateStoreError
from .context_encoding import LITERAL_WIRE, capsule_body
from .context_structured_encoding import WIRE_ENCODING as STRUCTURED_WIRE, FORMAT

SCHEMA = 'edara.context-readability-remedy/v1'


def validate(value):
    fields = {'schema_version', 'source_draft_ref', 'source_request_ref',
              'source_context_ref', 'source_call_id', 'source_encoding', 'target_encoding'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SCHEMA
            or value['source_encoding'] != STRUCTURED_WIRE or value['target_encoding'] != LITERAL_WIRE
            or not isinstance(value['source_call_id'], str) or not value['source_call_id']):
        raise StateStoreError('Literal-context remedy fields differ.')
    for field, kind in [('source_draft_ref', 'proposal_draft'), ('source_request_ref', 'model_request'),
                        ('source_context_ref', 'context_capsule')]:
        if ObjectRef.parse(value[field]).kind != kind:
            raise StateStoreError('Literal-context remedy source kind differs.')
    return value


def build(view, invocation, entry):
    from .context_wire_policy import effective, READABLE_FIRST
    if effective(view, invocation) != READABLE_FIRST:
        return None
    row = entry['row']
    if (row.get('purpose') != 'dependency_coverage' or row['status'] != 'truncated'
            or row['error'] != 'provider_output_truncated'):
        return None
    draft = view.read_object(ObjectRef.parse(entry['draft_ref']))
    if draft['attempt_row'] != row or draft['call_id'] != row['call_id']:
        raise StateStoreError('Literal-context remedy changes its original failed attempt.')
    call = view.get('model_calls', row['call_id'])
    if call is None or call['request_ref'] != entry['request_ref']:
        raise StateStoreError('Literal-context remedy changes its original request.')
    request = view.read_object(ObjectRef.parse(entry['request_ref']))
    capsule = view.read_object(ObjectRef.parse(request['context_ref']))
    if (capsule.get('wire_encoding') != STRUCTURED_WIRE or capsule['role'] != 'scientific_reviewer'
            or json.loads(capsule['messages'][1]['content']).get('format') != FORMAT):
        return None
    return validate(dict(schema_version=SCHEMA, source_draft_ref=entry['draft_ref'],
        source_request_ref=entry['request_ref'], source_context_ref=request['context_ref'],
        source_call_id=row['call_id'], source_encoding=STRUCTURED_WIRE, target_encoding=LITERAL_WIRE))


def validate_request(view, capsule):
    """The remedy must actually send literal text and preserve scientific inputs."""
    from .proposal_parts_v5 import decode_inputs
    body = capsule_body(capsule)
    query = body.get('query')
    if not isinstance(query, dict) or not isinstance(query.get('inputs'), dict):
        return
    inputs = decode_inputs(query['inputs'])
    remedy = inputs.get('literal_context_repair')
    if remedy is None:
        return
    validate(remedy)
    if capsule.get('wire_encoding') != LITERAL_WIRE or capsule['role'] != 'scientific_reviewer':
        raise StateStoreError('Literal-context remedy did not send a complete literal review request.')
    draft = view.read_object(ObjectRef.parse(remedy['source_draft_ref']))
    entry = dict(row=draft['attempt_row'], draft_ref=remedy['source_draft_ref'],
                 request_ref=remedy['source_request_ref'])
    if build(view, {'source_state_ref': capsule['state_ref']}, entry) != remedy:
        raise StateStoreError('Literal-context remedy lacks its exact failed source and policy binding.')
    original = view.read_object(ObjectRef.parse(remedy['source_context_ref']))
    previous_query = capsule_body(original)['query']
    previous = decode_inputs(previous_query['inputs'])
    def scientific(value):
        return {key: child for key, child in value.items()
            if key not in {'composition', 'previous_error', 'error_history', 'literal_context_repair'}}
    if scientific(inputs) != scientific(previous):
        raise StateStoreError('Literal-context remedy changed the original scientific input.')
    if {k:v for k,v in query.items() if k!='inputs'} != {k:v for k,v in previous_query.items() if k!='inputs'}:
        raise StateStoreError('Literal-context remedy changed the original review instructions.')
