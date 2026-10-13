"""Context suspensions belong to the original execution, never failed attempts."""
from __future__ import annotations

from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateStoreError, StateUpdate, digest
from .research_memory import CONTEXT_PLAN_SCHEMA, validate_context_plan
from copy import deepcopy
import json
import re

SUMMARY_SCHEMA = 'edara.agent-extractive-context-summary/v3'
BATCH_SCHEMA = 'edara.agent-context-batch/v2'
RESULT_SCHEMA = 'edara.agent-context-management/v3'
SUMMARY_SYSTEM = ('Select concise verbatim excerpts from the supplied descriptive text. '
    'Return exactly this JSON object: {"spans":[[start,end],...]}, using Python character offsets. '
    'Keep the key meaning; no new text, explanations or scientific conclusions. '
    'Use at most four nonoverlapping spans and at most the requested character allowance. '
    'Use reading_context to preserve the original question, relevant support, counterevidence, '
    'conditions and unresolved questions; never infer missing relationships or narrow the goal.')
# Scientific claims, conditions, evidence, review instructions and the goal are
# never implicitly made compressible by their length.
DESCRIPTIVE_FIELDS = frozenset({'abstract', 'background', 'description', 'overview'})
TOPIC_SCHEMAS = frozenset({'edara.research-topic-input/v2', 'edara.research-topic-input/v3'})
PROTECTED_PATHS = frozenset({'review_history', 'constraints', 'counterevidence', 'qualifiers',
    'limitations', 'limitation_notes', 'assumptions', 'unknowns', 'boundaries', 'condition',
    'source_clause', 'statement', 'output_contract', 'instruction', 'objective'})
EVIDENCE_PROSE = frozenset({'source_clause', 'statement', 'source_statement', 'source_quote',
                           'exact_quote', 'detail_spec', 'design_rationale', 'cross_domain_hooks'})


PLAN_CODEC = ObjectCodec('context_plan', CONTEXT_PLAN_SCHEMA, validate_context_plan)


def pending_plans(view):
    from .engineering_repair import superseded_contexts
    replaced = superseded_contexts(view)
    return [(key, ref, view.read_object(ref)) for key, ref in view.references('context_plans')
            if view.reference('context_resolutions', key) is None and key not in replaced]


def suspended_turns(view):
    return {plan['turn_id'] for _, _, plan in pending_plans(view)}


def document(plan):
    """The input projection is reconstructed without any retrieval index."""
    from .context_encoding import capsule_body
    snapshot = plan['snapshot']
    if snapshot is None:
        return None
    body = capsule_body(snapshot)
    query = body['query']
    if isinstance(query, str):
        try:
            query = json.loads(query)
        except ValueError:
            pass
    sources = []
    for descriptor, row in zip(snapshot['fragments'], body['sources']):
        sources.append(dict(source_ref=descriptor['source_ref'], text_field=descriptor['text_field'],
            start=descriptor['start'], end=descriptor['end'], text=row[3]))
    return dict(query=query, required_sources=sources)


def compressible_fields(plan):
    if plan.get('capacity_diagnostic') is not None:
        # Query atoms are indivisible scientific input; use frozen list work.
        return []
    body = document(plan)
    if body is None:
        return []
    query = body.get('query')
    from .proposal_response_protocol import VERSION
    if isinstance(query, dict) and query.get('response_contract', {}).get('schema_version') == VERSION:
        return []  # This bounded response window permits lossless encoding, no paid helper loop.
    if isinstance(query, dict) and isinstance(query.get('original_request'), dict):
        original_query = query['original_request'].get('query')
        if isinstance(original_query, str):
            try:
                original_query = json.loads(original_query)
            except ValueError:
                original_query = None
        if (isinstance(original_query, dict)
                and original_query.get('response_contract', {}).get('schema_version') == VERSION):
            return []
    if isinstance(query, dict) and (
            query.get('inputs', {}).get('review_composition', {}).get('implementation') in {'proposal-review/v13','proposal-review/v14','proposal-review/v15'}
            or query.get('inputs', {}).get('composition', {}).get('implementation') in {'proposal-parts/v10', 'proposal-parts/v11'}):
        # These contracts require complete readable scientific material at every
        # receiver. Input overflow cannot authorize a summary of that material.
        return []
    def contains_proposal_projection(value):
        if isinstance(value, dict):
            if value.get('schema_version') in {'edara.proposal-model-input/v1','edara.proposal-model-input/v2'}:
                return True
            return any(contains_proposal_projection(child) for child in value.values())
        if isinstance(value, list):
            return any(contains_proposal_projection(child) for child in value)
        return False
    has_projection = contains_proposal_projection(body.get('query'))
    fields = []
    def walk(value, path):
        # Proposal evidence projection is a complete semantic source binding.
        # Generic excerpt summaries would change strings into an incompatible
        # object shape; capacity must remain an explicit blocker instead.
        if has_projection and 'evidence_view' in path:
            return
        if plan.get('implementation') in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'} and path[:2] == ['query', 'inputs']:
            # Typed scientific inputs belong to their generating contracts.
            # A generic excerpt must not turn their strings into objects.
            return
        if (isinstance(value, str) and len(value) > 512 and path[-1] in EVIDENCE_PROSE
                and 'evidence_view' in path
                and not any(key in PROTECTED_PATHS for key in path[:-1] if isinstance(key, str))):
            fields.append((path, value))
            return
        if any(key in PROTECTED_PATHS for key in path if isinstance(key, str)):
            return
        if isinstance(value, str) and len(value) > 512 and path[-1] in DESCRIPTIVE_FIELDS:
            fields.append((path, value))
        elif isinstance(value, dict):
            for key in sorted(value):
                if (key == 'source_text' and value.get('schema_version') in TOPIC_SCHEMAS
                        and isinstance(value[key], str) and len(value[key]) > 512):
                    fields.append(([*path, key], value[key]))
                else:
                    walk(value[key], [*path, key])
        elif isinstance(value, list):
            for i, child in enumerate(value):
                walk(child, [*path, i])
    walk(body['query'], ['query'])
    for i, source in enumerate(body['required_sources']):
        parts = source['text_field'].split('/')[1:]
        descriptive = bool(parts and parts[-1] in DESCRIPTIVE_FIELDS)
        topic_source = (source['text_field'] == '/source_text'
                        and source['source_ref']['object_schema'] in TOPIC_SCHEMAS)
        evidence_prose = (parts and parts[-1] in EVIDENCE_PROSE
            and not set(parts[:-1]) & PROTECTED_PATHS
            and plan['capability_id'].startswith('proposal.')
            and source['source_ref']['object_schema'].startswith(('edara.technical-atom-set/', 'edara.evidence-statement/')))
        if (((descriptive or topic_source) and not set(parts) & PROTECTED_PATHS or evidence_prose)
                and len(source['text']) > 512):
            fields.append((['required_sources', i, 'text'], source['text']))
    return fields


def reading_context(plan, path):
    body = document(plan)
    source = body['required_sources'][path[1]] if path[0] == 'required_sources' else None
    return dict(original_goal=plan['research_goal'], material_path=path,
        source=None if source is None else {key: source[key] for key in ('source_ref', 'text_field', 'start', 'end')},
        interpretation='Preserve relevant support, negative findings, constraints and unknowns. '
            'Uncertain relevance remains pending; excerpts are reading aids, not scientific approval.')


def summary_prompt(piece, feedback=None):
    if piece.get('sentence_protocol') == 'sentence-ids/v1':
        from .context_helper_v4 import excerpt_prompt
        return excerpt_prompt(piece, feedback)
    from .contracts import canonical_json_bytes
    body = dict(text=piece['text'], character_allowance=piece['allowance'],
                reading_context=piece['reading_context'])
    if feedback is not None:
        body['previous_attempt'] = feedback
    return canonical_json_bytes(body).decode().strip()


def summary_feedback(view, plan_ref, sequence):
    """Use persisted feedback so recovery constructs the identical repair input."""
    failed = [row for row in management_results(view, plan_ref)
              if row['sequence'] == sequence and row['status'] == 'invalid']
    if not failed:
        return None
    latest = max(failed, key=lambda row: row['state_ref']['sequence'])
    from .output_composition import raw_content
    from edara.llm.client import parse_json_response
    from .model_transport import ProviderOutputEmpty, ProviderOutputTruncated
    feedback = dict(diagnostic=latest['diagnostic'][:512])
    source_length = len(pieces(view.read_object(plan_ref))[sequence]['text'])
    for name, key in (('excerpt', 'call_id'), ('coverage', 'coverage_call_id')):
        if latest[key] is None:
            continue
        try:
            payload, _ = parse_json_response(raw_content(view, latest[key]))
        except (ValueError, ProviderOutputEmpty, ProviderOutputTruncated):
            continue
        if not isinstance(payload, dict):
            continue
        field = 'spans' if name == 'excerpt' else 'missing_spans'
        spans = payload.get(field)
        if isinstance(spans, list):
            valid = [span for span in spans if isinstance(span, list) and len(span) == 2
                     and all(type(n) is int and 0 <= n <= source_length
                             for n in span)]
            feedback[name] = {field: valid[:16], 'additional_span_count': max(0, len(valid) - 16)}
        if name == 'coverage':
            feedback.setdefault(name, {}).update({key: payload[key] for key in
                ('constraints_preserved', 'counterevidence_preserved', 'boundaries_preserved')
                if type(payload.get(key)) is bool})
    return feedback


def capsule(view, plan, *, system, prompt, limit=None):
    from .research_memory import MemoryQuery, MemoryResult, build_context_capsule
    from .research_context import request_token_upper_bound
    from .task_state import read_task_root
    budget = plan['budget']
    bound = budget['input_limit'] if limit is None else limit
    query = MemoryQuery(view.state_ref, plan['role'], read_task_root(view)['task_id'], 'context management')
    return build_context_capsule(MemoryResult(query, digest(plan), (), 'lexical_baseline'),
        instructions=system, model_identity=budget['model_identity'],
        count_tokens=request_token_upper_bound, tokenizer_identity=budget['tokenizer_identity'],
        token_limit=bound, request_token_limit=bound, request_prompt=prompt,
        compact_request=True, capture_sources=True,
        wire_encoding=((plan.get('snapshot') or {}).get('wire_encoding') or 'utf8-structured/v1'
            if plan['implementation'] == 'context-manager/v8' else
            (plan.get('snapshot') or {}).get('wire_encoding') if plan['implementation'] == 'context-manager/v7'
            else 'utf8-min/v1' if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'} else None),
        capture_overflow=plan['implementation'] == 'context-manager/v8')


def pieces(plan):
    """Flat narrative batches; each partition has its exact source offsets."""
    from .research_context import request_token_upper_bound
    from .store_v2 import canonical_bytes
    rows = []
    if plan['cause'] == 'output_truncated':
        return rows
    for path, text in compressible_fields(plan):
        boundaries = [match.end() for match in re.finditer(r'(?:[.!?。！？](?=\s|$)|\n\s*\n)', text)]
        boundaries.append(len(text))
        start = 0
        while start < len(text):
            end = min(len(text), start + plan['batch_target'])
            while end > start:
                whole = [boundary for boundary in boundaries if start < boundary <= end]
                if not whole:
                    # An indivisible passage needs another management route;
                    # cutting a condition away from its claim is not compression.
                    return []
                end = whole[-1]
                row = dict(path=path, start=start, end=end, text=text[start:end],
                           text_sha256=digest(text), allowance=max(32, (end-start)//8),
                           reading_context=reading_context(plan, path))
                if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
                    row['sentence_protocol'] = 'sentence-ids/v1'
                from .context_summary_coverage import SYSTEM as REVIEW_SYSTEM, messages as review_messages
                # batch_target bounds material; both role envelopes also include
                # goal, provenance and protocol overhead. Reserve four spans for review.
                if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
                    from .context_helper_v4 import EXTRACT_SYSTEM, COVERAGE_SYSTEM, sentences
                    prompts = [(EXTRACT_SYSTEM, summary_prompt(row)), (COVERAGE_SYSTEM,
                        review_messages(row, {'sentence_ids': [r['sentence_id'] for r in sentences(row)][:4]}))]
                else:
                    prompts = [(SUMMARY_SYSTEM, summary_prompt(row)), (REVIEW_SYSTEM,
                        review_messages(row, {'spans': [[len(row['text']), len(row['text'])]] * 4}))]
                counts = []
                for system, prompt in prompts:
                    body = dict(query=prompt, source_columns=['source_index','source_group','field','text','required'], sources=[])
                    counts.append(request_token_upper_bound([dict(role='system', content=system),
                        dict(role='user', content=canonical_bytes(body).decode())]))
                if max(counts) <= min(plan['budget']['input_limit'], plan['batch_target'] * 4):
                    break
                end = start + (end-start)//2
            if end <= start:
                return []
            rows.append(row)
            start = end
    return rows


def summaries(view, plan_ref):
    rows = [view.read_object(ref) for _, ref in view.references('context_summaries')
            if view.read_object(ref)['plan_ref'] == plan_ref.as_dict()]
    return sorted(rows, key=lambda row: row['sequence'])


def summary_text(piece, payload):
    if piece.get('sentence_protocol') == 'sentence-ids/v1':
        from .context_helper_v4 import selected_spans
        return [piece['text'][start:end] for start, end in selected_spans(piece, payload)]
    if not isinstance(payload, dict) or set(payload) != {'spans'}:
        raise ValueError('Summary must contain only source spans.')
    spans = payload['spans']
    if not isinstance(spans, list) or not 1 <= len(spans) <= 4:
        raise ValueError('Summary requires one to four exact source spans.')
    end, length, quotes = 0, 0, []
    for span in spans:
        if (not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span)
                or not end <= span[0] < span[1] <= len(piece['text'])):
            raise ValueError('Summary spans overlap or exceed their original source.')
        end = span[1]
        length += span[1]-span[0]
        quotes.append(piece['text'][span[0]:span[1]])
    if length > piece['allowance'] or not ''.join(quotes).strip():
        raise ValueError('Summary exceeds its frozen allowance or contains no text.')
    return quotes


def merged_prompt(view, plan_ref, rows=None):
    from .contracts import canonical_json_bytes
    plan = view.read_object(plan_ref)
    partitions = pieces(plan)
    rows = summaries(view, plan_ref) if rows is None else rows
    if [row['sequence'] for row in rows] != list(range(len(partitions))) or not partitions:
        raise StateStoreError('Context merge requires complete, ordered, unique batch coverage.')
    body = deepcopy(document(plan))
    by_path, coverage = {}, []
    for piece, row in zip(partitions, rows):
        quotes = ([piece['text']] if row['implementation'] == 'source-retention/v1'
                  else summary_text(piece, row['payload']))
        by_path.setdefault(tuple(piece['path']), []).extend(quotes)
        if piece.get('sentence_protocol') == 'sentence-ids/v1' and row['implementation'] != 'source-retention/v1':
            from .context_helper_v4 import selected_spans
            spans = selected_spans(piece, row['payload'])
        else:
            spans = ([[0, len(piece['text'])]] if row['implementation'] == 'source-retention/v1' else row['payload']['spans'])
        coverage.append(dict(path=piece['path'], source_text_sha256=piece['text_sha256'],
            read_range=[piece['start'], piece['end']],
            retained_ranges=[[piece['start'] + first, piece['start'] + last] for first, last in spans]))
    for path, quotes in by_path.items():
        parent = body
        for key in path[:-1]:
            parent = parent[key]
        original = parent[path[-1]]
        parent[path[-1]] = dict(excerpts=quotes, original_text_sha256=digest(original),
            coverage='Independently reviewed excerpts; full original remains in the context plan.')
    body['context_plan_sha256'] = plan_ref.sha256
    body['reading_coverage'] = coverage
    body['management'] = ('All declared source partitions have been read. Excerpts retain exact positions; '
        'unchanged fields include original goals and explicit constraints. Reading coverage is not scientific '
        'acceptance: synthesize the whole goal and resolve cross-source conflicts in the final joint review.')
    return canonical_json_bytes(body).decode().strip()


def validate_summary(value):
    fields = {'schema_version', 'plan_ref', 'sequence', 'call_id', 'coverage_call_id', 'payload', 'model_identity', 'implementation'}
    if isinstance(value, dict) and value.get('implementation') == 'reused-extractive-summary/v1':
        fields.add('source_summary_ref')
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SUMMARY_SCHEMA
            or type(value['sequence']) is not int or value['sequence'] < 0
            or value['implementation'] not in {'reviewed-extractive-summary/v2', 'reviewed-sentence-summary/v1', 'source-retention/v1', 'reused-extractive-summary/v1'}):
        raise StateStoreError('Context summary fields differ.')
    if value['implementation'] == 'reused-extractive-summary/v1':
        if (value['call_id'] is not None or value['coverage_call_id'] is not None
                or ObjectRef.parse(value['source_summary_ref']).kind != 'context_summary'):
            raise StateStoreError('Summary reuse cannot claim a new model call.')
    elif value['implementation'] == 'source-retention/v1':
        if value['call_id'] is not None or value['coverage_call_id'] is not None or value['payload'] != {}:
            raise StateStoreError('Exact source retention cannot claim a model summary.')
    elif not isinstance(value['coverage_call_id'], str) or not value['coverage_call_id']:
        raise StateStoreError('Context summary requires its independent review.')
    ObjectRef.parse(value['plan_ref'])
    if not isinstance(value['payload'], dict) or not isinstance(value['model_identity'], dict):
        raise StateStoreError('Context summary output or model identity is missing.')
    return value


def validate_batch(value):
    fields = {'schema_version', 'plan_ref', 'sequence', 'path', 'start', 'end', 'text_sha256', 'allowance', 'reading_context'}
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != BATCH_SCHEMA
            or type(value['sequence']) is not int or value['sequence'] < 0
            or not isinstance(value['path'], list) or not value['path']
            or any(type(k) not in (str, int) for k in value['path'])
            or any(type(value[k]) is not int for k in ('start', 'end', 'allowance'))
            or not 0 <= value['start'] < value['end'] or value['allowance'] <= 0
            or not isinstance(value['reading_context'], dict)):
        raise StateStoreError('Context batch fields differ.')
    ObjectRef.parse(value['plan_ref'])
    from .research_memory import _sha256
    _sha256(value['text_sha256'], 'batch source')
    return value


def batch_records(plan_ref, plan):
    return [dict(schema_version=BATCH_SCHEMA, plan_ref=plan_ref.as_dict(), sequence=i,
                 **{key: piece[key] for key in ('path', 'start', 'end', 'text_sha256', 'allowance', 'reading_context')})
            for i, piece in enumerate(pieces(plan))]


def validate_result(value):
    if isinstance(value, dict) and value.get('schema_version') == 'edara.agent-context-management/v6':
        from .context_regeneration_encoding import validate
        return validate(value)
    if isinstance(value, dict) and value.get('schema_version') in {'edara.agent-context-management/v4', 'edara.agent-context-management/v5'}:
        from .context_helper_v4 import validate_result as validate_helper_result
        return validate_helper_result(value)
    fields = {'schema_version', 'state_ref', 'plan_ref', 'mode', 'status', 'sequence', 'call_id', 'diagnostic'}
    if isinstance(value, dict) and value.get('mode') in {'summarize', 'continue'}:
        fields.add('coverage_call_id')
    from .context_list_batches import MODES
    if isinstance(value, dict) and value.get('mode') in MODES:
        fields.update({'partition', 'batch_id', 'work_ids', 'batch_status', 'children', 'feedback'})
    if (not isinstance(value, dict) or set(value) != fields or value['schema_version'] != RESULT_SCHEMA
            or value['mode'] not in {'summarize', 'continue', 'output_compact', 'retain_source', 'reuse'} | MODES
            or value['status'] not in {'in_progress', 'completed', 'blocked', 'invalid'}):
        raise StateStoreError('Context management result fields differ.')
    from .store_v2 import StateRef
    StateRef.parse(value['state_ref'])
    ObjectRef.parse(value['plan_ref'])
    if type(value['sequence']) is not int or value['sequence'] < 0:
        raise StateStoreError('Context batch sequence is invalid.')
    if value['mode'] in MODES:
        from .context_list_batches import validate_record
        validate_record(value)
    return value


CODECS = (PLAN_CODEC, ObjectCodec('context_batch', BATCH_SCHEMA, validate_batch),
          ObjectCodec('context_summary', SUMMARY_SCHEMA, validate_summary),
          ObjectCodec('context_management', RESULT_SCHEMA, validate_result))
from .context_helper_v4 import CODEC as HELPER_V4_CODEC, PROGRESS_CODEC as HELPER_PROGRESS_CODEC
CODECS += (HELPER_V4_CODEC, HELPER_PROGRESS_CODEC)
from .context_regeneration_encoding import CODEC as REGENERATION_ENCODING_CODEC
CODECS += (REGENERATION_ENCODING_CODEC,)


def management_results(view, plan_ref):
    return [view.read_object(ref) for _, ref in view.references('context_management')
            if view.read_object(ref).get('plan_ref') == plan_ref.as_dict()]


def management_routes(view, plan_ref, plan):
    from .context_regeneration_encoding import available, CAPABILITY
    if available(view, plan_ref):
        return (CAPABILITY,)
    from .context_list_batches import routes as list_routes, records as list_records
    alternatives = list_routes(view, plan_ref, plan)
    if list_records(view, plan_ref):
        return alternatives
    if plan['implementation'] in {'context-manager/v3', 'context-manager/v4', 'context-manager/v5', 'context-manager/v6', 'context-manager/v7'}:
        from .context_list_work import work
        if work(plan) is not None:
            if alternatives or plan['cause'] != 'output_truncated':
                return alternatives
            # An indivisible original truncated call retains the existing
            # finite regeneration path, including atomic call consumption.
            from .output_context import route
            compact = route(view, plan)
            return () if compact is None else (compact,)
    if plan['cause'] == 'output_truncated':
        from .output_context import route
        compact = route(view, plan)
        return alternatives + (() if compact is None else (compact,))
    if plan['implementation'] == 'context-manager/v8':
        return ()  # Fixed duties retain complete inputs; no implicit summarizer.
    if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
        from .context_helper_v4 import routes
        return alternatives + routes(view, plan_ref, plan)
    rows = management_results(view, plan_ref)
    if any(row['status'] == 'blocked' for row in rows):
        return alternatives
    sequence = len(summaries(view, plan_ref))
    partitions = pieces(plan)
    if sequence >= len(partitions):
        return alternatives
    routes = []
    from .context_summary_reuse import reusable_summary
    if reusable_summary(view, plan, partitions[sequence]) is not None:
        routes.append('context.reuse')
    if sum(row['status'] == 'invalid' and row['sequence'] == sequence for row in rows) >= 3:
        routes.append('context.retain_source')
    else:
        routes.append('context.continue' if rows else 'context.summarize')
    return (*alternatives, *routes)


def retention_records(view, plan_ref):
    plan = view.read_object(plan_ref)
    sequence = len(summaries(view, plan_ref))
    summary = dict(schema_version=SUMMARY_SCHEMA, plan_ref=plan_ref.as_dict(), sequence=sequence,
        call_id=None, coverage_call_id=None, payload={}, model_identity=plan['budget']['model_identity'],
        implementation='source-retention/v1')
    status = 'in_progress'
    diagnostic = 'Summary attempts exhausted; retain the complete original passage without inference.'
    if sequence + 1 == len(pieces(plan)):
        from .research_memory import ContextBudgetExceeded
        try:
            capsule(view, plan, system=plan['system'],
                    prompt=merged_prompt(view, plan_ref, [*summaries(view, plan_ref), summary]))
            status = 'completed'
        except ContextBudgetExceeded:
            status = 'blocked'
            diagnostic = 'Complete retained passages and protected inputs exceed the frozen window.'
    result = dict(schema_version=RESULT_SCHEMA, state_ref=view.state_ref.as_dict(),
        plan_ref=plan_ref.as_dict(), mode='retain_source', status=status, sequence=sequence,
        call_id=None, diagnostic=diagnostic)
    return summary, result


def retain_source(loop, turn, plan_ref):
    view = loop.store.view()
    summary, result = retention_records(view, plan_ref)
    summary_ref = loop.store.put_object('context_summary', summary)
    result_ref = loop.store.put_object('context_management', result)
    updates = [StateUpdate('context_summaries', plan_ref.sha256 + ':' + str(summary['sequence']), summary_ref),
               StateUpdate('context_management', result_ref.sha256, result_ref),
               StateUpdate('turn_outcomes', turn['turn_id'], result_ref)]
    if result['status'] == 'completed':
        updates.append(StateUpdate('context_resolutions', plan_ref.sha256, result_ref))
    return loop.store.commit(view.state_ref, CommitBatch(tuple(updates), reason='context_source_retained',
                                                        audit_refs=(plan_ref,)))


def validate_retention(view, batch, plan_ref):
    plan = view.read_object(plan_ref)
    if 'context.retain_source' not in management_routes(view, plan_ref, plan):
        raise StateStoreError('Source retention requires exhausted summary attempts.')
    summary, result = retention_records(view, plan_ref)
    summaries_added = [u for u in batch.updates if u.collection == 'context_summaries']
    results = [u for u in batch.updates if u.collection == 'context_management']
    outcomes = [u for u in batch.updates if u.collection == 'turn_outcomes']
    resolutions = [u for u in batch.updates if u.collection == 'context_resolutions']
    summary_updates = [u for u in batch.updates if u.collection == 'run_summaries']
    if (len(summaries_added) != 1 or len(results) != 1 or len(outcomes) != 1
            or view.read_object(summaries_added[0].value) != summary
            or summaries_added[0].key != plan_ref.sha256 + ':' + str(summary['sequence'])
            or view.read_object(results[0].value) != result or results[0].key != digest(result)
            or outcomes[0].value != results[0].value
            or len(resolutions) != int(result['status'] == 'completed')
            or any(u.key != plan_ref.sha256 or u.value != results[0].value for u in resolutions)
            or len(batch.updates) - len(summary_updates) != 3 + len(resolutions)):
        raise StateStoreError('Source retention must atomically preserve its exact original passage and outcome.')
    turn = view.get('turn_decisions', outcomes[0].key)
    if (turn is None or turn['selected_action']['action_type'] != 'context_management'
            or turn['selected_action']['capability_id'] != 'context.retain_source'):
        raise StateStoreError('Source retention lacks its Policy decision.')


def execute_management(loop, turn):
    from .call_journal import ModelCallJournal
    from .research_memory import ContextBudgetExceeded
    from .model_transport import ProviderOutputEmpty, ProviderOutputTruncated
    from edara.llm.client import parse_json_response
    choices = pending_plans(loop.store.view())
    if len(choices) != 1:
        raise StateStoreError('Context management requires exactly one suspended execution.')
    _, plan_ref, plan = choices[0]
    from .context_regeneration_encoding import CAPABILITY, execute as execute_encoding
    if turn['selected_action']['capability_id'] == CAPABILITY:
        return execute_encoding(loop, turn, plan_ref)
    from .context_list_batches import ROUTES, execute as execute_list
    if turn['selected_action']['capability_id'] in ROUTES:
        return execute_list(loop, turn, plan_ref, plan)
    if plan['cause'] == 'output_truncated':
        from .output_context import execute
        return execute(loop, turn, plan_ref, plan)
    if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
        if turn['selected_action']['capability_id'] == 'context.reuse':
            from .context_summary_reuse import execute
            return execute(loop, turn, plan_ref)
        from .context_helper_v4 import execute
        return execute(loop, turn, plan_ref, plan)
    view = loop.store.view()
    if turn['selected_action']['capability_id'] not in management_routes(view, plan_ref, plan):
        raise StateStoreError('Context route differs from its remaining source-bound work.')
    if turn['selected_action']['capability_id'] == 'context.retain_source':
        return retain_source(loop, turn, plan_ref)
    if turn['selected_action']['capability_id'] == 'context.reuse':
        from .context_summary_reuse import execute
        return execute(loop, turn, plan_ref)
    sequence = len(summaries(view, plan_ref))
    piece = pieces(plan)[sequence]
    model = next((model for model in loop.model_ports if model.role == plan['role']), None)
    if model is None:
        raise StateStoreError('Context summary lacks its frozen role transport.')
    journal = ModelCallJournal(loop.store)
    attempt = sum(row['sequence'] == sequence and row['status'] == 'invalid'
                  for row in management_results(view, plan_ref))
    operation = f'context:{plan_ref.sha256}:{sequence}:{attempt}'
    existing = journal.find_operation(operation)
    if existing is None:
        context = capsule(view, plan, system=SUMMARY_SYSTEM,
                          prompt=summary_prompt(piece, summary_feedback(view, plan_ref, sequence)))
        from .model_budget_state import affordable_parameters
        parameters = affordable_parameters(model.transport, context, operation, model.parameters,
                                           default_limit=model.parameters['max_tokens'])
        call_id = journal.prepare(operation, context, parameters=parameters)
    else:
        call_id = existing['call_id']
    status, diagnostic, summary_ref, coverage_call_id = 'in_progress', None, None, None
    try:
        content, _ = model.transport.obtain(call_id)
        payload, _ = parse_json_response(content)
        summary_text(piece, payload)
        from . import context_summary_coverage as coverage
        review = coverage.review_plan(loop.store.view(), plan)
        reviewer = next((item for item in loop.model_ports if item.role == review['role']), None)
        if reviewer is None:
            raise StateStoreError('Summary coverage lacks its independent frozen role transport.')
        review_operation = coverage.operation(plan_ref, sequence, attempt)
        existing_review = journal.find_operation(review_operation)
        if existing_review is None:
            captured = coverage.context(loop.store.view(), plan, piece, payload)
            from .model_budget_state import affordable_parameters
            parameters = affordable_parameters(reviewer.transport, captured, review_operation,
                reviewer.parameters, default_limit=reviewer.parameters['max_tokens'])
            coverage_call_id = journal.prepare(review_operation, captured, parameters=parameters)
        else:
            coverage_call_id = existing_review['call_id']
        reviewer.transport.obtain(coverage_call_id)
        coverage_call_id = journal.latest(coverage_call_id)['call_id']
        coverage.read_review(loop.store.view(), coverage_call_id, plan_ref, sequence, attempt, piece, payload)
    except (ValueError, ProviderOutputEmpty, ProviderOutputTruncated) as error:
        if coverage_call_id is not None:
            coverage_call_id = journal.latest(coverage_call_id)['call_id']
        status, diagnostic = 'invalid', str(error)
    else:
        row = dict(schema_version=SUMMARY_SCHEMA, plan_ref=plan_ref.as_dict(), sequence=sequence,
            call_id=journal.latest(call_id)['call_id'], payload=payload,
            coverage_call_id=coverage_call_id,
            model_identity=plan['budget']['model_identity'], implementation='reviewed-extractive-summary/v2')
        summary_ref = loop.store.put_object('context_summary', row)
        rows = [*summaries(loop.store.view(), plan_ref), row]
        if len(rows) == len(pieces(plan)):
            try:
                capsule(loop.store.view(), plan, system=plan['system'], prompt=merged_prompt(loop.store.view(), plan_ref, rows))
                status = 'completed'
            except ContextBudgetExceeded:
                status, diagnostic = 'blocked', 'Protected scientific input still exceeds the frozen window after descriptive summarization.'
    view = loop.store.view()
    result = dict(schema_version=RESULT_SCHEMA, state_ref=view.state_ref.as_dict(), plan_ref=plan_ref.as_dict(),
        mode='summarize' if turn['selected_action']['capability_id'] == 'context.summarize' else 'continue',
        status=status, sequence=sequence, call_id=journal.latest(call_id)['call_id'], diagnostic=diagnostic,
        coverage_call_id=coverage_call_id)
    ref = loop.store.put_object('context_management', result)
    updates = [StateUpdate('context_management', ref.sha256, ref), StateUpdate('turn_outcomes', turn['turn_id'], ref)]
    if summary_ref is not None:
        updates.append(StateUpdate('context_summaries', plan_ref.sha256 + ':' + str(sequence), summary_ref))
    if status == 'completed':
        updates.append(StateUpdate('context_resolutions', plan_ref.sha256, ref))
    calls = [result['call_id'], *([] if coverage_call_id is None else [coverage_call_id])]
    return journal.commit_science(calls, updates, expected_head=view.state_ref,
                                  audit_refs=(plan_ref, *(() if summary_ref is None else (summary_ref,))))


def managed_context(view, operation, *, system, prompt):
    from .context_regeneration_encoding import context
    encoded = context(view, operation, system=system, prompt=prompt)
    if encoded is not None:
        return encoded
    for key, ref in view.references('context_plans'):
        plan = view.read_object(ref)
        if plan['cause'] != 'input_capacity' or plan['operation_id'] != operation or view.reference('context_resolutions', key) is None:
            continue
        if plan['system'] != system or plan['prompt'] != prompt:
            raise StateStoreError('Managed retry differs from its original request.')
        return capsule(view, plan, system=system, prompt=merged_prompt(view, ref))
    return None


def validate_managed_request(view, request, captured):
    if request.get('capacity_decision') is not None:
        # Future maximum-capacity requests recapture complete sources. Historical
        # input-management resolutions keep their original request authority.
        from .output_context import validate_request
        return validate_request(view, request, captured)
    from .context_regeneration_encoding import validate_request as validate_encoding
    if validate_encoding(view, request, captured):
        return True
    from .context_list_batches import validate_request as validate_list_request
    if validate_list_request(view, request, captured):
        return True
    from .context_helper_v4 import validate_request as validate_helper_request
    if validate_helper_request(view, request, captured):
        return True
    operation = request['operation_id']
    if operation.startswith('context-coverage:'):
        from . import context_summary_coverage as coverage
        _, sha, sequence, attempt = operation.split(':')
        ref = view.reference('context_plans', sha)
        if ref is None:
            raise StateStoreError('Summary coverage has no source plan.')
        plan = view.read_object(ref)
        if (int(sequence) != len(summaries(view, ref)) or int(attempt) != sum(
                row['sequence'] == int(sequence) and row['status'] == 'invalid'
                for row in management_results(view, ref))):
            raise StateStoreError('Summary coverage is outside its next incomplete batch.')
        from .model_transport import read_provider_delivery, provider_response_content
        from edara.llm.client import parse_json_response
        matching = []
        for _, call in view.references('model_calls'):
            record = view.read_object(call)
            req = view.read_object(ObjectRef.parse(record['request_ref']))
            if req['operation_id'] == f'context:{sha}:{sequence}:{attempt}' and record['phase'] == 'received':
                matching.append((record, req))
        if len(matching) != 1:
            raise StateStoreError('Summary coverage requires exactly one saved excerpt response.')
        record, req = matching[0]
        response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
            model_id=req['model_identity']['model_id'], usage=record['usage'], view=view)
        payload, _ = parse_json_response(provider_response_content(response))
        piece = pieces(plan)[int(sequence)]
        summary_text(piece, payload)
        if captured != coverage.context(view, plan, piece, payload):
            raise StateStoreError('Summary coverage changed its full source or selected excerpts.')
        return True
    if operation.startswith('context:'):
        _, sha, sequence, attempt = operation.split(':')
        ref = view.reference('context_plans', sha)
        if ref is None:
            raise StateStoreError('Summary request has no source plan.')
        plan = view.read_object(ref)
        rows = management_results(view, ref)
        if (int(sequence) != len(summaries(view, ref)) or int(attempt) != sum(
                row['sequence'] == int(sequence) and row['status'] == 'invalid' for row in rows)
                or not {'context.summarize', 'context.continue'}.intersection(management_routes(view, ref, plan))):
            raise StateStoreError('Summary request is outside its next incomplete batch.')
        expected = capsule(view, plan, system=SUMMARY_SYSTEM,
            prompt=summary_prompt(pieces(plan)[int(sequence)], summary_feedback(view, ref, int(sequence))))
    else:
        expected = None
        for key, ref in view.references('context_plans'):
            plan = view.read_object(ref)
            if plan['cause'] == 'input_capacity' and plan['operation_id'] == operation and view.reference('context_resolutions', key) is not None:
                expected = capsule(view, plan, system=plan['system'], prompt=merged_prompt(view, ref))
                break
        if expected is None:
            from .output_context import validate_request
            return validate_request(view, request, captured)
    if expected != captured:
        raise StateStoreError('Managed request changed its bound sources, summaries or budget.')
    return True


def batch_target(view, role):
    from .model_budget_state import context_budget_for_role, read_model_authorization
    roles = read_model_authorization(view)['roles']
    reviewer = 'scientific_reviewer' if role == 'proposer' else 'proposer'
    limits = [context_budget_for_role(view, name)['input_limit'] // 4
              for name in (role, reviewer) if name in roles]
    return max(1, min(roles[role].get('context_batch_target', 6000), *limits))


def list_implementation(prepared):
    """Only newly versioned Skills opt into mechanical list continuation."""
    current = (prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version'])
    return ('context-manager/v7' if current in {
        ('evidence.statement.extract', 'v6'), ('evidence.relation.review', 'v5')}
        else 'context-manager/v3')


def mechanical_action(view, plan, actions):
    from .context_reencoding_action import eligible
    list_action = (plan['implementation'] == 'context-manager/v7' and len(actions) == 1
                   and actions[0]['capability_id'] in {'context.split', 'context.continue_batch'})
    if not list_action and not eligible(view, plan, actions):
        return None
    from .policy_input_context import pending_catalogues
    from .model_recovery import active_calls
    if pending_catalogues(view):
        return None
    for _, call in active_calls(view):
        if call['phase'] == 'committed':
            continue
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        context = view.read_object(ObjectRef.parse(request['context_ref']))
        if context['role'] == 'policy':
            return None
    return dict(actions[0])


def helper_implementation(prepared):
    current = (prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version'])
    if current in {('proposal.experiment.design', 'v13'), ('proposal.design.revise', 'v9'), ('proposal.design.review', 'v4'), ('proposal.design.review', 'v5'), ('proposal.experiment.design', 'v14'), ('proposal.design.revise', 'v10'), ('proposal.experiment.design', 'v15'), ('proposal.design.revise', 'v11')}:
        return 'context-manager/v6'
    return ('context-manager/v5' if current in {('proposal.experiment.design', 'v12'),
        ('proposal.design.revise', 'v8'), ('proposal.design.review', 'v3')} else 'context-manager/v4')


def suspend(store, turn, prepared_ref, error):
    from .model_budget_state import context_budget_for_role
    from .design_context_coverage import goal_context
    view = store.view()
    prepared = view.read_object(prepared_ref)
    invocation = prepared['invocation']
    detail = error.management
    role = detail.get('role', 'proposer')
    from .proposal_delivery_admission import response_body
    from .proposal_response_protocol import DELIVERY_V3
    response = response_body(detail.get('prompt', ''))
    if response is not None and response.get('response_delivery', {}).get('schema_version') == DELIVERY_V3:
        from .model_capacity import maximum_context_budget
        budget = maximum_context_budget(view, role)
    else:
        budget = context_budget_for_role(view, role)
    snapshot = detail.get('snapshot')
    sources = [] if snapshot is None else sorted({r['sha256'] for r in snapshot['source_refs']})
    required = [] if snapshot is None else sorted(snapshot['required_ids'])
    body = dict(schema_version=CONTEXT_PLAN_SCHEMA, state_ref=view.state_ref.as_dict(),
        cause=detail.get('cause', 'input_capacity'), call_id=detail.get('call_id'),
        role=role, capability_id=invocation['capability_id'], budget=budget,
        required_ids=required, optional_ids=[], source_hashes=sources, strategy='compact',
        batch_target=batch_target(view, role),
        turn_id=turn['turn_id'], prepared_ref=prepared_ref.as_dict(),
        operation_id=detail.get('operation_id', invocation['invocation_id'] + ':context:unavailable'),
        system=detail.get('system', 'Unavailable request context'),
        prompt=detail.get('prompt', str(error)), snapshot=snapshot, implementation=list_implementation(prepared),
        research_goal=goal_context(view))
    from .proposal_response_protocol import recovery_enabled, STAGES
    from .proposal_delivery_admission import response_body
    response = response_body(body['prompt'])
    if recovery_enabled(view) and response is not None and response['operation'] in STAGES:
        body['implementation'] = 'context-manager/v8'
    if (body['implementation'] != 'context-manager/v8' and snapshot is not None
            and snapshot['schema_version'] == 'edara.agent-context-capsule/v5'
            and body['cause'] == 'input_capacity'):
        from .context_helper_v4 import frozen_limits
        from .engineering_repair import inherited_context_allowance
        implementation = helper_implementation(prepared)
        body.update(implementation=implementation, helper_limits=frozen_limits(view, role, development=implementation == 'context-manager/v6'),
            helper_lineage=inherited_context_allowance(view, invocation, body['prompt']))
    if helper_implementation(prepared) == 'context-manager/v6':
        from .research_work_policy import effective
        body['work_policy'] = effective(view, invocation)
    if detail.get('capacity_diagnostic') is not None:
        body['capacity_diagnostic'] = detail['capacity_diagnostic']
    ref = store.put_object('context_plan', validate_context_plan(body))
    if view.reference('context_plans', ref.sha256) is not None:
        raise StateStoreError('An unresolved context plan cannot be scheduled again unchanged.')
    updates = [StateUpdate('context_plans', ref.sha256, ref)]
    for record in batch_records(ref, body):
        batch_ref = store.put_object('context_batch', record)
        updates.append(StateUpdate('context_batches', ref.sha256 + ':' + str(record['sequence']), batch_ref))
    reason = 'output_management_required' if body['cause'] == 'output_truncated' else 'context_management_required'
    return store.commit(view.state_ref, CommitBatch(tuple(updates), reason=reason))


def validate_transition(view, batch):
    from .model_transport import (read_provider_delivery, provider_response_content,
                                  ProviderOutputEmpty, ProviderOutputTruncated)
    from edara.llm.client import parse_json_response
    plans = {u.value.sha256: u.value for u in batch.updates if u.collection == 'context_plans'}
    for update in batch.updates:
        if update.collection == 'context_batches':
            row = validate_batch(view.read_object(update.value))
            ref = ObjectRef.parse(row['plan_ref'])
            if (plans.get(ref.sha256) != ref or view.reference(update.collection, update.key) is not None
                    or update.key != ref.sha256 + ':' + str(row['sequence'])):
                raise StateStoreError('Context batches must be frozen once with their original plan.')
    for update in batch.updates:
        if update.collection not in {'context_management', 'context_summaries', 'context_resolutions'}:
            continue
        if view.reference(update.collection, update.key) is not None:
            raise StateStoreError('Context records cannot be overwritten.')
        record = view.read_object(update.value)
        if record.get('schema_version') == 'edara.agent-context-management/v6':
            from .context_regeneration_encoding import validate_transition as validate_encoding
            validate_encoding(view, batch, record)
            continue
        if (view.read_object(ObjectRef.parse(record['plan_ref']))['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}
                and record.get('mode') not in {'list_split', 'list_continue', 'list_compact', 'reuse'}
                and record.get('implementation') != 'reused-extractive-summary/v1'):
            from .context_helper_v4 import validate_transition as validate_helper_transition
            validate_helper_transition(view, batch, record)
            continue
        from .context_list_batches import MODES, validate_transition as validate_list_transition
        if record.get('mode') in MODES:
            if update.collection == 'context_management' and update.key != digest(record):
                raise StateStoreError('List management key differs from its result.')
            validate_list_transition(view, batch, update)
            continue
        if record.get('implementation') == 'reused-extractive-summary/v1' or record.get('mode') == 'reuse':
            from .context_summary_reuse import validate_transition as validate_reuse
            validate_reuse(view, batch, ObjectRef.parse(record['plan_ref']))
            continue
        if record.get('implementation') == 'source-retention/v1' or record.get('mode') == 'retain_source':
            validate_retention(view, batch, ObjectRef.parse(record['plan_ref']))
            continue
        if view.read_object(ObjectRef.parse(record['plan_ref']))['cause'] == 'output_truncated':
            from .output_context import validate_result_transition
            validate_result_transition(view, batch, update)
            continue
        if update.collection == 'context_summaries':
            row = validate_summary(view.read_object(update.value))
            ref = ObjectRef.parse(row['plan_ref'])
            plan = view.read_object(ref)
            call = view.get('model_calls', row['call_id'])
            if (call is None or call['phase'] != 'received'
                    or row['model_identity'] != plan['budget']['model_identity']
                    or update.key != ref.sha256 + ':' + str(row['sequence'])
                    or row['sequence'] != len(summaries(view, ref))):
                raise StateStoreError('Summary changed its model, order or source call.')
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            attempt = sum(item['status'] == 'invalid' and item['sequence'] == row['sequence']
                          for item in management_results(view, ref))
            if request['operation_id'] != f"context:{ref.sha256}:{row['sequence']}:{attempt}":
                raise StateStoreError('Summary response belongs to another batch.')
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
                model_id=row['model_identity']['model_id'], usage=call['usage'], view=view)
            payload, _ = parse_json_response(provider_response_content(response))
            if payload != row['payload']:
                raise StateStoreError('Summary differs from its saved response.')
            try:
                summary_text(pieces(plan)[row['sequence']], payload)
                from .context_summary_coverage import read_review
                read_review(view, row['coverage_call_id'], ref, row['sequence'], attempt,
                            pieces(plan)[row['sequence']], payload)
            except ValueError as error:
                raise StateStoreError(str(error)) from error
            matching = [view.read_object(u.value) for u in batch.updates if u.collection == 'context_management'
                        and view.read_object(u.value)['call_id'] == row['call_id']]
            if (len(matching) != 1 or matching[0]['status'] == 'invalid'
                    or matching[0]['coverage_call_id'] != row['coverage_call_id']):
                raise StateStoreError('Summary lacks its atomic successful batch result.')
        elif update.collection == 'context_management':
            row = validate_result(view.read_object(update.value))
            ref = ObjectRef.parse(row['plan_ref'])
            if (view.reference('context_plans', ref.sha256) != ref or row['state_ref'] != view.state_ref.as_dict()
                    or update.key != digest(row)):
                raise StateStoreError('Management result changed its plan or source state.')
            outcomes = [u for u in batch.updates if u.collection == 'turn_outcomes' and u.value == update.value]
            if len(outcomes) != 1:
                raise StateStoreError('Management result requires its Policy outcome.')
            plan = view.read_object(ref)
            turn = view.get('turn_decisions', outcomes[0].key)
            route = None if turn is None else turn['selected_action']['capability_id']
            sequence = len(summaries(view, ref))
            if (turn is None or turn['selected_action']['action_type'] != 'context_management'
                    or route not in management_routes(view, ref, plan)
                    or route not in {'context.summarize', 'context.continue'}
                    or row['mode'] != ('summarize' if route == 'context.summarize' else 'continue')
                    or row['sequence'] != sequence):
                raise StateStoreError('Management result differs from its selected action or next batch.')
            call = view.get('model_calls', row['call_id'])
            if call is None or call['phase'] != 'received':
                raise StateStoreError('Management result lacks its unconsumed response.')
            attempt = sum(item['status'] == 'invalid' and item['sequence'] == sequence
                          for item in management_results(view, ref))
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            if request['operation_id'] != f'context:{ref.sha256}:{sequence}:{attempt}':
                raise StateStoreError('Management result consumed a response from another batch.')
            response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
                model_id=plan['budget']['model_identity']['model_id'], usage=call['usage'], view=view)
            invalid = False
            excerpt_valid = False
            try:
                payload, _ = parse_json_response(provider_response_content(response))
                summary_text(pieces(plan)[sequence], payload)
                excerpt_valid = True
                from .context_summary_coverage import read_review
                if row['coverage_call_id'] is None:
                    raise StateStoreError('Valid excerpts require an independent coverage review.')
                read_review(view, row['coverage_call_id'], ref, sequence, attempt, pieces(plan)[sequence], payload)
            except (ValueError, ProviderOutputEmpty, ProviderOutputTruncated):
                invalid = True
            if not excerpt_valid and row['coverage_call_id'] is not None:
                raise StateStoreError('Invalid excerpts cannot consume an unrelated coverage response.')
            submitted = [view.read_object(u.value) for u in batch.updates if u.collection == 'context_summaries']
            if invalid:
                if row['status'] != 'invalid' or submitted or not row['diagnostic']:
                    raise StateStoreError('Invalid summary must preserve its failed response without a summary.')
            elif (row['status'] == 'invalid' or len(submitted) != 1
                    or submitted[0]['plan_ref'] != ref.as_dict()
                    or submitted[0]['sequence'] != sequence or submitted[0]['call_id'] != row['call_id']):
                raise StateStoreError('Valid summary requires its unique atomic batch result.')
            if row['status'] == 'in_progress' and sequence + 1 >= len(pieces(plan)):
                raise StateStoreError('The last summary must resolve the remaining input capacity.')
            consumed = [u for u in batch.updates if u.collection == 'model_calls' and u.key == row['call_id']
                        and view.read_object(u.value)['phase'] == 'committed']
            if len(consumed) != 1:
                raise StateStoreError('Management result must consume its saved call exactly once.')
            if row['coverage_call_id'] is not None:
                coverage_consumed = [u for u in batch.updates if u.collection == 'model_calls'
                    and u.key == row['coverage_call_id'] and view.read_object(u.value)['phase'] == 'committed']
                if len(coverage_consumed) != 1:
                    raise StateStoreError('Summary coverage must commit atomically with its result.')
            if row['status'] in {'completed', 'blocked'}:
                rows = [*summaries(view, ref), *(view.read_object(u.value) for u in batch.updates
                                                if u.collection == 'context_summaries')]
                prompt = merged_prompt(view, ref, rows)
                from .research_memory import ContextBudgetExceeded
                try:
                    capsule(view, view.read_object(ref), system=view.read_object(ref)['system'], prompt=prompt)
                    expected = 'completed'
                except ContextBudgetExceeded:
                    expected = 'blocked'
                if row['status'] != expected:
                    raise StateStoreError('Management outcome differs from actual remaining input capacity.')
            if row['status'] == 'completed' and not any(u.collection == 'context_resolutions'
                    and u.key == ref.sha256 and u.value == update.value for u in batch.updates):
                raise StateStoreError('Successful context management must release its original execution.')
        else:
            row = validate_result(view.read_object(update.value))
            if (row['status'] != 'completed' or update.key != ObjectRef.parse(row['plan_ref']).sha256
                    or not any(u.collection == 'context_management' and u.value == update.value for u in batch.updates)):
                raise StateStoreError('Context release lacks its completed management result.')
    for update in batch.updates:
        if update.collection != 'context_plans':
            continue
        plan = validate_context_plan(view.read_object(update.value))
        if (update.value.kind != 'context_plan' or update.key != digest(plan)
                or view.reference('context_plans', update.key) is not None
                or plan['state_ref'] != view.state_ref.as_dict()):
            raise StateStoreError('Context plan must be new and bound to its exact source state.')
        turn = view.get('turn_decisions', plan['turn_id'])
        prepared = view.read_object(ObjectRef.parse(plan['prepared_ref']))
        invocation = prepared['invocation']
        from .engineering_repair import match_new_invocation, pending_repair
        repair = pending_repair(view)
        repaired = (repair is not None and repair['source_turn_id'] == plan['turn_id']
                    and match_new_invocation(view, invocation)
                    and repair.get('prepared_ref') == plan['prepared_ref'])
        if (turn is None or turn['selected_action']['action_type'] != 'execute_skill'
                or not repaired and view.reference('turn_invocations', plan['turn_id']) != ObjectRef.parse(plan['prepared_ref'])
                or view.reference('turn_outcomes', plan['turn_id']) is not None
                or invocation['capability_id'] != plan['capability_id']
                or not plan['operation_id'].startswith(invocation['invocation_id'] + ':')):
            raise StateStoreError('Context suspension differs from its unfinished scientific execution.')
        from .model_budget_state import context_budget_for_role
        from .proposal_delivery_admission import response_body
        from .proposal_response_protocol import DELIVERY_V3
        response = response_body(plan['prompt'])
        if response is not None and response.get('response_delivery', {}).get('schema_version') == DELIVERY_V3:
            from .model_capacity import maximum_context_budget
            expected_budget = maximum_context_budget(view, plan['role'])
        else:
            expected_budget = context_budget_for_role(view, plan['role'])
        if plan['budget'] != expected_budget:
            raise StateStoreError('Context plan changed the frozen request budget.')
        from .design_context_coverage import goal_context
        if plan['research_goal'] != goal_context(view):
            raise StateStoreError('Context plan changed the original research goal.')
        if plan['implementation'] == 'context-manager/v8':
            from .proposal_response_protocol import recovery_enabled
            from .proposal_delivery_admission import response_body
            if not recovery_enabled(view) or response_body(plan['prompt']) is None:
                raise StateStoreError('Proposal request representation lacks its explicit prospective binding.')
        if plan['implementation'] == 'context-manager/v7' and list_implementation(prepared) != plan['implementation']:
            raise StateStoreError('Mechanical list plan differs from its frozen Skill version.')
        if plan['implementation'] in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
            from .context_helper_v4 import frozen_limits
            if plan['implementation'] != helper_implementation(prepared):
                raise StateStoreError('Helper implementation differs from the frozen Skill version.')
            if plan['helper_limits'] != frozen_limits(view, plan['role'], development=plan['implementation'] == 'context-manager/v6'):
                raise StateStoreError('Helper limits differ from the frozen role timeouts.')
            from .engineering_repair import inherited_context_allowance
            if plan['helper_lineage'] != inherited_context_allowance(view, invocation, plan['prompt']):
                raise StateStoreError('Helper lineage changed its prior exhausted attempts or elapsed time.')
        if 'work_policy' in plan:
            from .research_work_policy import effective
            if plan['work_policy'] != effective(view, invocation):
                raise StateStoreError('Context work policy differs from its frozen invocation.')
        expected_target = batch_target(view, plan['role'])
        if plan['batch_target'] != expected_target:
            raise StateStoreError('Context partition target differs from the frozen role budget.')
        actual_batches = [view.read_object(u.value) for u in batch.updates if u.collection == 'context_batches'
                          and view.read_object(u.value)['plan_ref'] == update.value.as_dict()]
        if actual_batches != batch_records(update.value, plan):
            raise StateStoreError('Context plan lacks its exact ordered source partitions.')
        if plan['cause'] == 'output_truncated':
            from .output_context import validate_plan
            validate_plan(view, plan)
            continue
        if plan['snapshot'] is not None:
            from .research_context import validate_source_coverage
            from .context_encoding import capsule_body
            from .task_state import read_task_root
            snapshot = plan['snapshot']
            if ':output:' in plan['operation_id']:
                from .output_context import context_for, scientific_prompt
                expected = context_for(view, plan['operation_id'], limit=snapshot['token_limit'])
                if (snapshot != expected or plan['prompt'] != scientific_prompt(view, plan)
                        or plan['system'] != snapshot['messages'][0]['content']
                        or plan['required_ids'] != sorted(snapshot['required_ids'])
                        or plan['source_hashes'] != sorted({r['sha256'] for r in snapshot['source_refs']})):
                    raise StateStoreError('Regeneration input management changed its original bound request.')
                continue
            validate_source_coverage(view, snapshot, invocation=invocation['invocation_id'])
            query = capsule_body(snapshot)['query']
            original = plan['prompt']
            if isinstance(query, dict):
                try:
                    original = json.loads(original)
                except ValueError as error:
                    raise StateStoreError('Snapshot changed its original structured request.') from error
            if (query != original or snapshot['messages'][0]['content'] != plan['system']
                    or snapshot['research_scope'] != read_task_root(view)['task_id']
                    or snapshot['model_identity'] != plan['budget']['model_identity']
                    or snapshot['tokenizer_identity'] != plan['budget']['tokenizer_identity']
                    or plan['required_ids'] != sorted(snapshot['required_ids'])
                    or plan['source_hashes'] != sorted({r['sha256'] for r in snapshot['source_refs']})):
                raise StateStoreError('Context suspension changed its request, sources or accounting.')
