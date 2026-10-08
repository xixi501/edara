"""Versioned formal limitations; original scientific blockers keep their validators."""
from copy import deepcopy
import json
from .output_feedback import ModelOutputError
from .skill_contracts import canonical_sha256 as digest
from .proposal_review_v3 import _exact, _text
from . import proposal_review_staged as staged
from . import proposal_review_readable as readable

CONTRACT = 'edara.staged-review-output/v2'
SCHEMA = 'edara.proposal-review-dossier/v11'
IMPLEMENTATION = 'proposal-review/v13'


def limitation_id(question, row, field='limitations'):
    return question + (':comment:' if field == 'comments' else ':limitation:') + digest({k: row[k] for k in ('statement', 'source_refs')})


def validate_limitations(rows, inputs, question, field='limitations'):
    if not isinstance(rows, list):
        raise ModelOutputError('limitations must be a list of formal sourced limitations.')
    seen = set()
    for row in rows:
        _exact(row, ('statement', 'source_refs'), 'A limitation needs its statement and sources.')
        _text(row['statement']); readable._references(row['source_refs'], inputs)
        if not any(readable._specific_reference(inputs, p) for p in row['source_refs']):
            raise ModelOutputError('A limitation requires concrete original scientific fields.')
        key = limitation_id(question, row, field)
        if key in seen: raise ModelOutputError('Duplicate formal limitation.')
        seen.add(key)


def validate_unit(payload, inputs, phase):
    _exact(payload, ('assessment', 'issues', 'finding_dispositions', 'limitations', 'comments'), 'Invalid prospective question review.')
    staged.validate_unit({k: v for k, v in payload.items() if k not in {'limitations', 'comments'}}, inputs, phase)
    if set(payload['assessment']['issue_indexes']) != set(range(len(payload['issues']))):
        raise ModelOutputError('Every question issue must be represented in its blocking assessment.')
    validate_limitations(payload['limitations'], inputs, phase)
    validate_limitations(payload['comments'], inputs, phase, 'comments')
    return deepcopy(payload)


def limitation_findings(units, field='limitations'):
    return [dict(finding_id=limitation_id(q, row, field), question_id=q, **deepcopy(row))
            for q, unit in units.items() for row in unit[field]]


def validate_final(payload, inputs, units):
    _exact(payload, ('assessments', 'issues', 'finding_dispositions', 'stage_dispositions',
        'limitation_dispositions', 'comment_dispositions'), 'Whole Review must dispose of every formal limitation, comment and blocker.')
    for q, unit in units.items(): validate_unit(unit, inputs, q)
    staged.validate_final({k: v for k, v in payload.items() if k not in {'limitation_dispositions', 'comment_dispositions'}}, inputs,
        {q: {k: v for k, v in unit.items() if k not in {'limitations', 'comments'}} for q, unit in units.items()})
    _dispositions(payload, inputs, units, 'limitations', 'limitation_dispositions', {'retained', 'resolved', 'escalated'})
    _dispositions(payload, inputs, units, 'comments', 'comment_dispositions', {'resolved', 'escalated'})
    return deepcopy(payload)


def _dispositions(payload, inputs, units, field, name, statuses):
    expected = {r['finding_id']: r for r in limitation_findings(units, field)}
    rows = payload[name]; seen = set()
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ModelOutputError('Whole Review omitted a formal limitation disposition.')
    for row in rows:
        _exact(row, ('finding_id', 'status', 'issue_indexes', 'source_refs', 'reason'), 'Invalid limitation disposition.')
        key = row['finding_id']
        if key not in expected or key in seen: raise ModelOutputError('Unknown or duplicate limitation disposition.')
        seen.add(key); _text(row['reason']); readable._references(row['source_refs'], inputs)
        readable._indexes(row['issue_indexes'], payload['issues'])
        if not set(expected[key]['source_refs']) <= set(row['source_refs']):
            raise ModelOutputError('Limitation disposition lost its original sources.')
        if row['status'] not in statuses:
            raise ModelOutputError('Unknown limitation disposition status.')
        if (row['status'] == 'escalated') != bool(row['issue_indexes']):
            raise ModelOutputError('Only escalated limitations must link to actual blocking issues.')


def messages(inputs, phase, units=None, feedback=None):
    from .review_output_contract import messages as previous
    original_units = None if units is None else {q: {k: v for k, v in u.items() if k not in {'limitations', 'comments'}} for q, u in units.items()}
    message = previous(inputs, phase, original_units, feedback)
    body = json.loads(message['prompt']); schema = body['output_schema']
    text = dict(type='string', minLength=1)
    refs = dict(type='array', items=dict(type='string', pattern='^/'), minItems=1, uniqueItems=True)
    if phase == 'final':
        for q, unit in units.items(): validate_unit(unit, inputs, q)
        body['inputs']['question_reviews'] = deepcopy(units)
        body['inputs']['question_limitations'] = limitation_findings(units)
        body['inputs']['question_comments'] = limitation_findings(units, 'comments')
        name = 'limitation_dispositions'
        row = dict(finding_id=text, status=dict(type='string', enum=['retained', 'resolved', 'escalated']),
            issue_indexes=dict(type='array', items=dict(type='integer', minimum=0), uniqueItems=True),
            source_refs=refs, reason=text)
    else:
        name = 'limitations'; row = dict(statement=text, source_refs=refs)
    schema['properties'][name] = dict(type='array', items=dict(type='object', properties=row,
        required=list(row), additionalProperties=False))
    schema['required'].append(name)
    body['contract'][name] = schema['properties'][name]
    comment_name = 'comment_dispositions' if phase == 'final' else 'comments'
    schema['properties'][comment_name] = deepcopy(schema['properties'][name])
    if phase == 'final':
        schema['properties'][comment_name]['items']['properties']['status']['enum'] = ['resolved', 'escalated']
    schema['required'].append(comment_name)
    body['contract'][comment_name] = schema['properties'][comment_name]
    body['instruction'] = body['instruction'].replace('Return exactly assessment, issues, finding_dispositions.',
        'Return exactly assessment, issues, finding_dispositions, limitations, comments.').replace(
        'Return exactly assessments, issues, finding_dispositions, stage_dispositions.',
        'Return exactly assessments, issues, finding_dispositions, stage_dispositions, limitation_dispositions, comment_dispositions.')
    body['output_contract_version'] = CONTRACT
    body['inputs']['review_composition']['implementation'] = IMPLEMENTATION
    body['inputs']['review_composition']['root_sha256'] = digest(dict(implementation=IMPLEMENTATION, frozen_inputs=inputs))
    body['instruction'] += (' Also return ' + name + '. Distinguish an acceptable explicitly bounded inference limitation '
        'from a scientific blocker requiring revision. Keep blockers in issues under the unchanged rules. '
        'The pending final whole Review is not by itself a scientific defect of the assigned question. '
        'The independent whole Reviewer must retain, resolve with cited grounds, or escalate every limitation; '
        'classification never disposes of an existing blocker. Delivery-invalid output is diagnosed by the Harness, '
        'not a scientific rejection. Put nonblocking opinions needing a response in comments; the final reviewer '
        'must resolve each with cited grounds or escalate it to an issue. No comment may remain open. '
        'Only formal judgments and necessary sources belong in the response.')
    message['prompt'] = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return message
