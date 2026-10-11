"""Explicit wire representation selection at the invocation's historical state."""
import json
from .store_v2 import ObjectRef,StateStoreError
from .context_structured_encoding import WIRE_ENCODING
from .context_encoding import LITERAL_WIRE

READABLE_FIRST = 'utf8-readable-first/v1'


def validate(value):
    if value not in {WIRE_ENCODING, READABLE_FIRST}:raise StateStoreError('Unsupported explicit context wire encoding.')
    return value


def effective(view,invocation=None):
    cutoff=view.state_ref.sequence if invocation is None else invocation['source_state_ref']['sequence']
    from .stage_checkpoints import continuation_refs
    for _, ref in continuation_refs(view, cutoff=cutoff):
        row = view.continuation_metadata(ref)
        if row.get('wire_encoding') is not None:
            return validate(row['wire_encoding'])
    root=view.get('task','root')
    if root is None:return None
    config=json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    selected=config.get('context_wire_encoding')
    return None if selected is None else validate(selected)


def validate_capture(view,capsule, *, invocation_id=None):
    """A captured representation must be authorized at its original state."""
    from .decisions import CAPSULE_SCHEMA as DECISIONS_SCHEMA, validate_capsule, validate_bound_context
    if capsule.get('schema_version') == DECISIONS_SCHEMA:
        validate_capsule(capsule)
        if invocation_id is not None and invocation_id != capsule['invocation_id']:
            raise StateStoreError('Decisions context differs from the requested invocation.')
        validate_bound_context(view, capsule)
        return
    from .research_memory import context_query
    try:
        query = json.loads(context_query(capsule))
    except (ValueError, TypeError):
        query = {}
    from .work_successor import readable_skill, PROFILE
    invocation_id = invocation_id or capsule.get('invocation_id')
    prepared = view.get('skill_invocations', invocation_id) if invocation_id else None
    if prepared is not None and readable_skill(prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version']):
        meta = query.get('inputs', {}).get('composition', {}) if isinstance(query, dict) else {}
        if (capsule.get('wire_encoding') != LITERAL_WIRE or capsule['role'] != 'proposer'
                or meta.get('implementation') not in {'proposal-parts/v10', 'proposal-parts/v11'} or meta.get('delivery_profile') != PROFILE):
            raise StateStoreError('Readable Proposal changed its registered literal delivery binding.')
        from .proposal_parts_v6 import projected_inputs
        projected_inputs(query['inputs'])
        return
    if isinstance(query, dict) and query.get('operation') == 'proposal.review.readable':
        from .review_handoff import COLLECTION
        from .proposal_review_readable import messages
        from .proposal_review_v3 import saved_full_inputs
        matches = [view.read_object(r) for _, r in view.references(COLLECTION)
                   if query == json.loads(messages(saved_full_inputs(view, view.read_object(r)['invocation_id']))['prompt'])]
        if len(matches) != 1 or capsule.get('wire_encoding') != LITERAL_WIRE:
            raise StateStoreError('Readable context lacks exact original materials and literal authorization.')
        return
    if isinstance(query, dict) and query.get('operation') == 'proposal.review.staged':
        from .review_cycle import current
        from .proposal_review_staged import IMPLEMENTATION
        from .skill_contracts import canonical_sha256 as digest
        inputs = query.get('inputs', {})
        meta = inputs.get('review_composition', {})
        from .review_semantics import IMPLEMENTATION as semantic_implementation
        from .proposal_final_adjudication import IMPLEMENTATION as dialogue_implementation
        rubric_round = meta.get('implementation') == 'proposal-review/v15'
        if rubric_round:
            from .proposal_rubrics_review import IMPLEMENTATION as dialogue_implementation
        if meta.get('implementation') == dialogue_implementation:
            from .review_cycle import ROUNDS, DIALOGUE_ROUND_SCHEMA, RUBRICS_ROUND_SCHEMA
            row=view.get(ROUNDS,invocation_id) if invocation_id else None
            if (row is None or row['schema_version']!=(RUBRICS_ROUND_SCHEMA if rubric_round else DIALOGUE_ROUND_SCHEMA)
                    or row['frozen_inputs_sha256']!=digest(inputs.get('materials'))
                    or row['dialogue_context']!=inputs.get('scientific_dialogue')
                    or row['semantics']['implementation']!=dialogue_implementation
                    or not current(view) or capsule.get('wire_encoding')!=LITERAL_WIRE
                    or capsule['role']!='scientific_reviewer'
                    or meta.get('root_sha256')!=digest(dict(implementation=dialogue_implementation,
                        frozen_inputs=inputs.get('materials'),dialogue_context=row['dialogue_context']))):
                raise StateStoreError('Final dialogue context lost its exact invocation, materials or formal history.')
            return
        if meta.get('implementation') == semantic_implementation:
            from .review_cycle import ROUNDS, SEMANTIC_ROUND_SCHEMA
            matched = [view.read_object(r) for _, r in view.references(ROUNDS)
                if r.object_schema == SEMANTIC_ROUND_SCHEMA
                and view.read_object(r)['frozen_inputs_sha256'] == digest(inputs.get('materials'))
                and view.read_object(r)['semantics']['implementation'] == semantic_implementation]
            if not matched:
                raise StateStoreError('Semantic review context lacks its frozen round.')
            IMPLEMENTATION = semantic_implementation
        if (not current(view) or capsule.get('wire_encoding') != LITERAL_WIRE
                or capsule['role'] != 'scientific_reviewer' or meta.get('implementation') != IMPLEMENTATION
                or meta.get('root_sha256') != digest(dict(implementation=IMPLEMENTATION, frozen_inputs=inputs.get('materials')))):
            raise StateStoreError('Staged context changed its literal scientific binding.')
        return
    selected=effective(view,{'source_state_ref':capsule['state_ref']})
    actual=capsule.get('wire_encoding')
    if actual==WIRE_ENCODING and selected not in {WIRE_ENCODING,READABLE_FIRST}:
        raise StateStoreError('Structured context lacks its historical encoding binding.')
    if actual==LITERAL_WIRE and selected!=READABLE_FIRST:
        raise StateStoreError('Literal context lacks its historical encoding binding.')
    if selected==READABLE_FIRST:
        from .context_readability_repair import validate_request
        validate_request(view,capsule)
