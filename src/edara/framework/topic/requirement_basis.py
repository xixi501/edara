"""Provenance for proposed research duties; semantic necessity remains reviewed."""
from typing import Literal
from pydantic import ConfigDict, Field
from ..domain.contracts import Contract, FrameworkError

PROTOCOL = 'requirement-basis/v1'
_USER_INPUT_REF_PATTERN = r'^(user_topic|user_constraints:[0-9]+|out_of_scope:[0-9]+)$'
_SHARED_BASIS_RULES = '''source_context is background context, never a user instruction.
Each entry has origin=user_requirement|research_focus|scientific_necessity|optional_extension,
source_ref, quote, reason. User requirements must quote exact original user_topic,
user_constraints:N, or out_of_scope:N text (zero-based); background abstracts are not user requirements.
A scientific necessity must reference another basis key and explain why the minimum
coherent claim cannot be evaluated without it. Do not first expand the claim to justify
extra populations, tasks or transfer studies. A primary question can itself smuggle in
multiple goals: inspect each named setting, not just the number of questions. Keep chosen
research focus distinct from user requirements. Optional extensions must not become required
questions or validation duties. Scientific interpretation, not field presence, decides fidelity.
For every obligation, independently ask whether removing it still permits a faithful,
self-contained test of the user's requested claim. Preserve explicitly requested multiple goals.
'''
GUIDANCE = '''
Return requirement_basis as a JSON object keyed by scope, rq:rq-1 ... and validation:val-1 ...,
where EVERY value is a nested JSON object {"origin":"...","source_ref":"...","quote":"...","reason":"..."}
(never flatten fields with extra colons such as "rq:rq-1:origin"),
covering the entire problem scope, every proposed question and every validation duty.
Additional scope clauses may use scope:LABEL; they retain provenance and do not create extra questions or validation duties.
Do not add keys for optional_extensions (such as optional:*); optional extensions live only in optional_extensions.
Choose source_ref only from context.requirement_basis_sources keys or declared basis keys.
''' + _SHARED_BASIS_RULES
AUDIT_GUIDANCE = '''
Inspect plan.requirement_basis (keyed by scope, scope:LABEL, rq:ID, validation:ID) against
plan.requirement_basis_inputs (such as user_topic, user_constraints:N, and seed reference_id keys).
Only scope, scope:LABEL, rq:ID, and validation:ID keys exist in requirement_basis; when asking to move an item to optional_extensions, instruct removing the duty rather than adding an optional:* basis key.
''' + _SHARED_BASIS_RULES + 'Reject unsupported scope expansion even when every basis field is populated. Explain each disputed duty against the original request.\n'


class Basis(Contract):
    model_config = ConfigDict(json_schema_extra={
        'allOf': [{
            'if': {'properties': {'origin': {'const': 'user_requirement'}}, 'required': ['origin']},
            'then': {'properties': {
                'source_ref': {'pattern': _USER_INPUT_REF_PATTERN},
                'quote': {'minLength': 1},
            }},
        }],
    })
    origin: Literal['user_requirement', 'research_focus', 'scientific_necessity', 'optional_extension']
    source_ref: str = Field(min_length=1)
    quote: str = ''
    reason: str = Field(min_length=3)


def validate(entries, keys, required, inputs):
    missing = set(keys) - set(entries)
    unexpected = {key for key in set(entries) - set(keys) if not key.startswith('scope:') or not key[6:].strip()}
    if missing or unexpected:
        raise FrameworkError('startup_basis_invalid', f'Requirement basis missing={sorted(missing)} unexpected={sorted(unexpected)}')
    values = {key: Basis.model_validate(value).model_dump(mode='json') for key, value in entries.items()}
    for key, value in values.items():
        ref = value['source_ref']
        if ref not in inputs and ref not in values:
            raise FrameworkError('startup_basis_invalid', 'Unknown requirement source '+ref+' for '+key+'; allowed: '+', '.join(sorted(set(inputs) | set(values))))
        if value['origin'] == 'user_requirement':
            if ref != 'user_topic' and not ref.startswith('user_constraints:') and not ref.startswith('out_of_scope:'):
                allowed_user = sorted(
                    k for k in inputs if k == 'user_topic' or k.startswith(('user_constraints:', 'out_of_scope:'))
                )
                raise FrameworkError(
                    'startup_basis_invalid',
                    f"User requirement '{key}' cannot cite non-user source_ref '{ref}'; "
                    f"use one of {allowed_user} (or set origin='research_focus' if citing background context)",
                )
            if ref not in inputs or not value['quote'].strip() or value['quote'] not in inputs[ref]:
                raise FrameworkError(
                    'startup_basis_invalid',
                    f"User requirement '{key}' needs an exact original-input quotation from '{ref}'",
                )
        if value['origin'] == 'scientific_necessity' and ref not in values:
            raise FrameworkError('startup_basis_invalid', 'Scientific necessity must identify its prerequisite claim: '+key)
        if key in required and value['origin'] == 'optional_extension':
            raise FrameworkError('startup_basis_invalid', 'Optional work cannot be a required research duty: '+key)
        visited = {key}
        while ref in values:
            if ref in visited:
                raise FrameworkError('startup_basis_invalid', 'Circular requirement necessity: '+key)
            visited.add(ref)
            ref = values[ref]['source_ref']
    return values


def input_directory(topic, constraints, planning_context=None, out_of_scope=()):
    """Use the same original-input directory for generation and consumption."""
    import json
    result = {
        'user_topic': topic,
        **{f'user_constraints:{i}': text for i, text in enumerate(constraints)},
        **{f'out_of_scope:{i}': text for i, text in enumerate(out_of_scope or ())},
    }
    if planning_context:
        result['source_context'] = planning_context
        try:
            context = json.loads(planning_context)
        except (ValueError, TypeError):
            context = {}
        for reference in context.get('references', []) if isinstance(context, dict) else []:
            if isinstance(reference, dict) and isinstance(reference.get('reference_id'), str):
                identity = reference['reference_id']
                if identity in result or identity.startswith('user_constraints:'):
                    raise FrameworkError('startup_basis_invalid', 'Background source collides with original-input directory')
                result[identity] = json.dumps(reference, ensure_ascii=False, sort_keys=True)
    return result
