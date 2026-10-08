"""Prospective explicit output shapes; scientific validators remain authoritative."""
import json
from . import proposal_review_readable as readable

CONTRACT = 'edara.staged-review-output/v1'


def concrete_paths(value, path):
    if not isinstance(value, (dict, list)) or not value:
        return [path]
    items = sorted(value.items()) if isinstance(value, dict) else enumerate(value)
    return [p for key, child in items for p in concrete_paths(child, path + '/' + readable._escape(key))]


def output_schema(packet, phase):
    def obj(properties):
        return dict(type='object', properties=properties, required=list(properties), additionalProperties=False)
    def array(items, **kw):
        return dict(type='array', items=items, **kw)
    text = dict(type='string', minLength=1)
    refs = array(dict(type='string', pattern='^/'), minItems=1, uniqueItems=True)
    indexes = array(dict(type='integer', minimum=0), uniqueItems=True)
    assessment = obj(dict(question_id=dict(type='string', enum=[q['question_id'] for q in packet['questions']]),
        status=dict(type='string', enum=['no_blocker','blocking']), conclusion=text,
        source_refs=refs, issue_indexes=indexes))
    assessment['allOf'] = [dict(
        **{'if':dict(properties=dict(status=dict(const='blocking')))},
        then=dict(properties=dict(issue_indexes=dict(minItems=1))),
        **{'else':dict(properties=dict(issue_indexes=dict(maxItems=0)))})]
    issue = obj(dict(rule_id=dict(type='string', enum=packet['allowed_rules']),
        evidence_ids=array(dict(type='string', enum=packet['evidence_ids']) if packet['evidence_ids'] else False), message=text))
    disposition = obj(dict(finding_id=text, status=dict(type='string', enum=['retained','resolved']),
        issue_indexes=indexes, source_ids=refs, reason=text))
    fields = dict(issues=array(issue), finding_dispositions=array(disposition))
    if phase == 'final':
        stage = obj(dict(finding_id=text, status=dict(type='string', enum=['retained','resolved']),
            issue_indexes=indexes, source_refs=refs, reason=text))
        fields.update(assessments=array(assessment, minItems=len(packet['questions']), maxItems=len(packet['questions'])),
            stage_dispositions=array(stage))
    else:
        fields['assessment'] = assessment
        if phase != 'historical_objections': fields['finding_dispositions']['maxItems'] = 0
    return obj(fields)


def messages(inputs, phase, units=None, feedback=None):
    from .proposal_review_staged import messages as legacy_messages
    message = legacy_messages(inputs, phase, units, feedback)
    body = json.loads(message['prompt']); packet = body['inputs']
    # Paths are navigation aids, never selected evidence or substitutes for originals.
    sources = {}
    for question in packet['questions']:
        source = question['required_source']
        if source is not None:
            sources[source] = concrete_paths(readable.pointer(inputs,source),source)
    body['output_contract_version'] = CONTRACT
    body['output_schema'] = output_schema(dict(packet, allowed_rules=body['contract']['allowed_rules']),phase)
    body['citation_contract'] = dict(material_roots=['/'+readable._escape(k) for k in sorted(inputs)],
        required_source_fields=sources,
        instructions='source_refs and source_ids contain exact JSON pointer strings relative to materials, with no annotations, labels or parenthesized explanations. required_source is INPUT metadata: cite that exact pointer inside source_refs, never add an output required_source field. Also cite a scientifically relevant concrete field within that source. Other existing original fields may be cited directly. Only existing pointers are valid; the path catalog does not assert relevance or review completion.')
    body['instruction'] += (' Return one JSON object matching output_schema, with no additional fields, Markdown fences or trailing text. '
        'blocking requires nonempty issue_indexes; no_blocker requires an empty list. Every index addresses the returned issues list. '
        'Keep all scientific blockers and explicitly justify any historical or cross-material resolution. '
        'The schema describes output structure, not a prefilled evaluation. Never copy the schema or source catalog into the answer.')
    message['prompt'] = json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return message
