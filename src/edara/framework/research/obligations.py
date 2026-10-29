"""Explicit Designer interpretations of retained requirements; no prose classification."""
from __future__ import annotations

from copy import deepcopy

from ..domain.contracts import FrameworkError
from ..execution.store import digest


def classify_source_requirement(source, declaration):
    """Stage tags never acquire authority to rewrite or strengthen source words."""
    from ..experiments.models import RequirementClassification
    value = RequirementClassification.model_validate(declaration).model_dump(mode='json')
    if value['requirement_id'] != source['requirement_id'] or source.get('verification_stage') is not None:
        raise FrameworkError('requirement_classification_unbound','Only the exact unclassified original requirement may be classified')
    text = source['text']
    if value.get('verification_stage'):
        pieces = [(0,len(text),value['verification_stage'])]
    else:
        pieces = []
        for part in value['parts']:
            quote = part['quote']
            if text.count(quote) != 1:
                raise FrameworkError('requirement_quote_invalid','Each part must uniquely quote the exact original requirement')
            start = text.index(quote)
            pieces.append((start,start+len(quote),part['verification_stage']))
        pieces.sort()
        cursor = 0
        for start,end,_ in pieces:
            if start < cursor or text[cursor:start].strip():
                raise FrameworkError('requirement_quote_incomplete','Quoted parts must not overlap and must retain the complete original wording')
            cursor=end
        if text[cursor:].strip():
            raise FrameworkError('requirement_quote_incomplete','Quoted parts omit original requirement wording')
    parts = []
    for start,end,stage in pieces:
        part={'text':text[start:end],'verification_stage':stage,'source_span':{'start':start,'end':end}}
        parts.append({**deepcopy(source), **part, 'requirement_id':'rqp-'+digest([source,part])[:32],
                      'original_requirement_id':source['requirement_id'],'classification_kind':'verbatim_source/v1'})
    return {'original_requirement':deepcopy(source),'reason':value['reason'],'parts':parts,
            'classification_kind':'verbatim_source/v1'}


def plan_requirements(version, due=None):
    """Project exact Plan parts; Review, not this function, judges preservation.

    Readiness must additionally require this Plan's valid independent qualification
    and actual receipts for readiness parts. Projection never marks a part complete.
    """
    original = {r['requirement_id']: r for r in version.get('requirements', [])}
    selected = set(original) if due is None else {r['requirement_id'] for r in due}
    interpreted = {}
    payload = version.get('payload', {})
    source_only = payload.get('design_contract') == 'plan-design/v2'
    classifications = payload.get('requirement_classifications', [])
    if classifications and not source_only:
        raise FrameworkError('requirement_classification_unbound','Source classification requires its versioned design contract')
    for value in classifications:
        identity=value['requirement_id']
        if identity not in original or identity in interpreted:
            raise FrameworkError('requirement_classification_unbound','Each classification needs one retained original requirement')
        interpreted[identity]=classify_source_requirement(original[identity],value)
    # Old paraphrases remain evidence, not newly inherited source authority.
    historical = payload.get('requirement_interpretations', []) if source_only else []
    for value in ([] if source_only else payload.get('requirement_interpretations', [])):
        identity = value['requirement_id']
        source = original.get(identity)
        if source is None or identity in interpreted:
            raise FrameworkError('requirement_interpretation_unbound', 'Each interpretation needs one retained original requirement')
        if source.get('verification_stage') is not None:
            raise FrameworkError('requirement_interpretation_stage', 'An explicitly typed obligation cannot silently change its verification stage')
        parts = []
        for part in value['parts']:
            piece = {**deepcopy(source), 'text': part['text'], 'verification_stage': part['verification_stage'],
                     'requirement_id': 'rqp-' + digest([source, part])[:32], 'original_requirement_id': identity}
            if any(p['requirement_id'] == piece['requirement_id'] for p in parts):
                raise FrameworkError('requirement_interpretation_duplicate', 'Duplicate requirement parts are not separate obligations')
            parts.append(piece)
        interpreted[identity] = {'original_requirement': deepcopy(source), 'reason': value['reason'], 'parts': parts}
    result = {'design_requirements': [], 'readiness_requirements': [], 'unclassified_requirements': [],
              'interpretations': [value for key, value in interpreted.items() if key in selected]}
    if source_only:
        result['historical_interpretations']=[{'interpretation':deepcopy(value),
            'authority':'historical_author_paraphrase','original_requirement':deepcopy(original.get(value.get('requirement_id')))}
            for value in historical if value.get('requirement_id') in selected]
    for identity in sorted(selected):
        source = original[identity]
        parts = interpreted[identity]['parts'] if identity in interpreted else [deepcopy(source)]
        for part in parts:
            stage = part.get('verification_stage')
            if stage in {'preparation', 'execution'}:
                result['readiness_requirements'].append(part)
            else:
                result['design_requirements'].append(part)
                if stage is None:
                    result['unclassified_requirements'].append(part)
    return result
