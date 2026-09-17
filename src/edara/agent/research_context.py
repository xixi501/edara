"""Build actual model contexts from committed, role-scoped research materials."""
from __future__ import annotations

import re
import json
from .model_budget_state import read_model_authorization
from .research_memory import (ContextBudgetExceeded, MemoryQuery, MemoryResult, ResearchMemoryIndex,
                             build_context_capsule)
from .research_memory_sources import material_catalog, synchronize_memory
from .research_memory import context_query
from .store_v2 import ObjectRef, StateStoreError, canonical_bytes
from .task_state import read_task_root


def referenced_hashes(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from referenced_hashes(item)
    elif isinstance(value, list):
        for item in value:
            yield from referenced_hashes(item)
    elif isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value):
        yield value


def atom_review_input(view, *, role, invocation_id):
    """The existing port's exact projection, bound to a committed Skill input."""
    if role != 'scientific_reviewer' or invocation_id is None:
        return None
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'literature.atom.review':
        return None
    invocation = prepared['invocation']
    sha = invocation['inputs']['atom_set_sha256']
    ref = view.reference('research_artifacts', sha)
    if ref is None or ref.object_schema not in {
            'edara.technical-atom-set/v1', 'edara.technical-atom-set/v2', 'edara.technical-atom-set/v3'}:
        raise StateStoreError('Atom review requires its committed source atom set.')
    from .research_model_ports import atom_review_messages
    messages = atom_review_messages(view.read_object(ref))
    from .output_feedback import repair_feedback, corrected_output_prompt, previous_output
    feedback = repair_feedback(view, invocation)
    if feedback is not None:
        failed = view.get('model_calls', feedback['call_ids'][-1])
        request = view.read_object(ObjectRef.parse(failed['request_ref']))
        if request['operation_id'].split(':model:', 1)[1] == 'scientific_reviewer:0':
            repair = view.get('repair_requests', invocation['plan_node_id'])
            messages['prompt'] = corrected_output_prompt(messages['prompt'], feedback, repair, role,
                                                          previous=previous_output(view, feedback))
    return ref, messages


def evidence_query_input(view, *, role, invocation_id):
    """Return the exact direct input already rendered by the evidence proposer."""
    if role != 'proposer' or invocation_id is None:
        return None
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'evidence.query.plan':
        return None
    inputs = prepared['invocation']['inputs']
    atom_ref = view.reference('research_artifacts', str(inputs['atom_set_sha256']))
    focus_ref = view.reference('research_artifacts', str(inputs['focus_portfolio_sha256']))
    if atom_ref is None or focus_ref is None:
        raise StateStoreError('Evidence query requires its committed atom and focus inputs.')
    from .research_evidence_contracts import validate_atom_focus_portfolio, validate_technical_atom_set
    atom_set = validate_technical_atom_set(view.read_object(atom_ref))
    focus = validate_atom_focus_portfolio(view.read_object(focus_ref))
    if focus['atom_set_sha256'] != atom_ref.sha256:
        raise StateStoreError('Evidence query focus is bound to a different atom set.')
    from .research_model_ports import evidence_query_messages
    return (atom_ref, focus_ref), evidence_query_messages(focus, atom_set)


def evidence_statement_direct_refs(view, *, role, invocation_id):
    """Return inputs already rendered in the statement proposer prompt."""

    if role != 'proposer' or invocation_id is None:
        return set()
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'evidence.statement.extract':
        return set()
    inputs = prepared['invocation']['inputs']
    refs = set()
    for field in ('atom_set_sha256', 'evidence_plan_sha256'):
        ref = view.reference('research_artifacts', str(inputs[field]))
        if ref is None:
            raise StateStoreError('Evidence statement input lacks its committed source.')
        refs.add(ref.sha256)
    return refs


def evidence_relation_direct_refs(view, *, role, invocation_id):
    """Return inputs already rendered in the relation reviewer prompt."""

    if role != 'scientific_reviewer' or invocation_id is None:
        return set()
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'evidence.relation.review':
        return set()
    inputs = prepared['invocation']['inputs']
    refs = set()
    for field in ('atom_set_sha256', 'evidence_plan_sha256', 'statement_index_sha256'):
        ref = view.reference('research_artifacts', str(inputs[field]))
        if ref is None:
            raise StateStoreError('Evidence relation input lacks its committed source.')
        refs.add(ref.sha256)
    statement_index = view.read_object(
        view.reference('research_artifacts', str(inputs['statement_index_sha256']))
    )
    from .research_evidence_contracts import validate_research_artifact_collection

    statement_index = validate_research_artifact_collection(statement_index)
    for item in statement_index['items']:
        ref = view.reference('research_artifacts', str(item))
        if ref is None:
            raise StateStoreError('Evidence relation statement input is unavailable.')
        refs.add(ref.sha256)
    return refs


def bound_model_input(view, *, role, invocation_id):
    """Return a model prompt whose complete scientific input is already explicit."""
    review = atom_review_input(view, role=role, invocation_id=invocation_id)
    if review is not None:
        return (review[0],), review[1]
    return evidence_query_input(view, role=role, invocation_id=invocation_id)


def validate_atom_review_input(binding, *, system, prompt):
    if binding is not None and binding[1] != dict(system=system, prompt=prompt):
        raise StateStoreError('Atom review prompt differs from its complete source-bound input and authorized correction.')


def validate_bound_model_input(binding, *, system, prompt):
    if binding is not None and binding[1] != dict(system=system, prompt=prompt):
        raise StateStoreError('source-bound input prompt differs from its complete input.')


def context_sources(view, *, role, invocation_id=None, bounded_query_plan=True):
    """Reviewer retrieval follows this invocation, never the whole run history."""
    prepared = view.get('skill_invocations', invocation_id) if invocation_id else None
    if role == 'proposer' and prepared is not None and prepared['invocation']['capability_id'] == 'experiment.checker.generate':
        # The checker receives only the domain-validated design prompt. Research
        # memory, candidate code, golden answers and formal results are excluded.
        return set(), set()
    catalog = material_catalog(view)
    active = {sha for sha, (_, status, roles) in catalog.items() if status == 'active' and role in roles}
    inputs = {ref.sha256 for _, ref in view.references('inputs')}
    required = set(inputs)
    if role == 'policy':
        allowed = active
    else:
        prepared = view.get('skill_invocations', invocation_id) if invocation_id else None
        if prepared is None:
            raise StateStoreError('Research retrieval lacks its prepared Skill invocation.')
        selected = set(referenced_hashes(prepared['invocation']['inputs']))
        known = {ref.sha256: ref for _, ref in view.references('research_artifacts') if ref.kind == 'research_artifact'}
        seen, pending = set(), list(selected)
        # Query planning already receives the complete scope, research intent,
        # gap and parent plan in its prompt. Expanding every indirect hash pulls
        # the whole evidence graph back into retrieval and can exceed the
        # request budget without adding any planner input.
        if not (
            bounded_query_plan
            and role == 'proposer'
            and prepared['invocation']['capability_id'] == 'literature.query.plan'
        ):
            while pending:
                sha = pending.pop()
                if sha in seen or sha not in known:
                    continue
                seen.add(sha)
                pending.extend(set(referenced_hashes(view.read_object(known[sha]))) - seen)
        selected |= seen
        # Skill ports already capture their exact selected passages in prompt.
        # A transitive parsed-paper reference is permission to retrieve, not a
        # demand to duplicate every paragraph of the PDF in every review.
        required |= {sha for sha in selected & active if catalog[sha][0].object_schema in {
            'edara.technical-atom-set/v1', 'edara.technical-atom-set/v2', 'edara.technical-atom-set/v3', 'edara.evidence-statement/v1'}}
        allowed = (inputs | selected) & active if role == 'scientific_reviewer' else active
    # Support, counterevidence and boundaries for the selected atom remain
    # mandatory together. A newer relation cannot overwrite a conflict.
    from .evidence_state import read_evidence
    for evidence in read_evidence(view):
        bindings = evidence['bindings']
        atom_sha = bindings['atom_set']['sha256']
        if role == 'policy' or atom_sha in required:
            required.add(bindings['statement']['sha256'])
            required.add(atom_sha)
            if role != 'scientific_reviewer':
                required.add(evidence['artifact']['sha256'])
    direct = bound_model_input(view, role=role, invocation_id=invocation_id)
    direct_refs = (
        {ref.sha256 for ref in direct[0]}
        if direct is not None
        else (
            evidence_statement_direct_refs(
                view, role=role, invocation_id=invocation_id
            )
            | evidence_relation_direct_refs(
                view, role=role, invocation_id=invocation_id
            )
        )
    )
    if direct is not None or direct_refs:
        if any(sha in catalog and sha not in active for sha in direct_refs):
            raise StateStoreError('Source-bound model input is inactive or outside the role scope.')
        # The request carries the complete source-bound projection. Do not
        # duplicate its fields in retrieval memory.
        required -= direct_refs
        allowed -= direct_refs
    if not required <= active:
        raise StateStoreError('Required context sources are inactive or outside the role scope.')
    return allowed | required, required


def request_token_upper_bound(messages):
    # UTF-8 byte count is a conservative content bound, not a claim to use
    # DeepSeek's or GLM's exact tokenizer. Explicit framing overhead is added.
    return sum(len(m['content'].encode('utf-8')) + 32 for m in messages) + 32


class NativeResearchContext:
    def __init__(self, *, encoder, chunk_spans, mode='hybrid'):
        if mode == 'hybrid' and encoder is None:
            raise StateStoreError('Native hybrid memory requires its frozen local encoder.')
        self.encoder, self.chunk_spans, self.mode = encoder, chunk_spans, mode
        self.invocation_id = None
        self.indexes = {}
        self.context_projection = None

    def bind_projection(self, projection):
        self.context_projection = projection

    def bind_execution(self, invocation_id):
        self.invocation_id = invocation_id

    def synchronize(self, store):
        return synchronize_memory(store, chunk_spans=self.chunk_spans)

    def close(self):
        for index in self.indexes.values():
            index.close()
        self.indexes.clear()

    def __call__(self, view, *, role, system, prompt, identity):
        validate_bound_model_input(bound_model_input(view, role=role, invocation_id=self.invocation_id),
                                   system=system, prompt=prompt)
        scope = read_task_root(view)['task_id']
        allowed, required_sources = context_sources(view, role=role, invocation_id=self.invocation_id)
        previous = self.indexes.get(role)
        index = ResearchMemoryIndex(view, role=role, research_scope=scope, encoder=self.encoder,
                                    mode=self.mode, previous=previous, source_sha256s=allowed)
        if previous is not None:
            previous.close()
        self.indexes[role] = index
        required = tuple(key for key in index.ids if index.items[key][0]['source_ref']['sha256'] in required_sources)
        represented = {index.items[key][0]['source_ref']['sha256'] for key in required}
        if represented != required_sources:
            raise StateStoreError('Required research sources are missing from the synchronized memory.')
        # The embedding query is a bounded research question, not the entire
        # model prompt/JSON envelope. Mandatory sources remain separate.
        query_text = read_task_root(view)['objective']
        if self.invocation_id and role != 'policy':
            query_text += '\n' + view.get('skill_invocations', self.invocation_id)['invocation']['capability_id']
        if self.encoder is not None:
            start,end = self.chunk_spans(query_text)[0]
            query_text = query_text[start:end]
        result = index.query(MemoryQuery(view.state_ref, role, scope, query_text, required, limit=80))
        scoped = MemoryResult(result.query, result.index_sha256,
            tuple(hit for hit in result.hits if hit.source_ref.sha256 in allowed), result.retrieval_mode)
        from .model_budget_state import effective_request_input_limit
        limit = read_model_authorization(view)['roles'][role]['request_input_token_bound']
        fallback = effective_request_input_limit(view, role)
        capsule = build_context_capsule(scoped, instructions=system, model_identity=identity,
            count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
            request_token_limit=limit, request_token_fallback_limit=fallback,
            request_prompt=prompt, compact_request=True)
        if self.context_projection is not None:
            self.context_projection.record_compression(
                view.state_ref,
                key=capsule['capsule_sha256'],
                plan=context_compression_plan(capsule),
            )
        return capsule


def context_compression_plan(capsule):
    """Describe the exact lossless retrieval projection sent to a model.

    This is an audit/context record, not Evidence. Required sources are never
    represented as removed, and optional omissions remain explicit.
    """
    message = json.loads(capsule['messages'][1]['content'])
    rows = message.get('sources', [])
    grouped = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        source_index, source_group, field, text, required = row[:5]
        key = str(source_group)
        item = grouped.setdefault(key, {
            'source_index': source_index,
            'source_group': source_group,
            'fields': [],
            'excerpt_chars': 0,
            'required': bool(required),
        })
        item['fields'].append(str(field))
        item['excerpt_chars'] += len(str(text))
        item['required'] = item['required'] or bool(required)
    reasons = []
    if capsule.get('omitted_ids'):
        reasons.append('optional_sources_omitted_by_request_budget')
    if message.get('source_columns'):
        reasons.append('lossless_structured_source_rows')
    if not reasons:
        reasons.append('within_request_budget')
    return {
        'schema_version': 'edara.context-compression/v1',
        'capsule_sha256': capsule['capsule_sha256'],
        'role': capsule['role'],
        'state_ref': capsule['state_ref'],
        'index_sha256': capsule['index_sha256'],
        'layer': 'lossless_structured',
        'required_ids': list(capsule.get('required_ids', ())),
        'omitted_ids': list(capsule.get('omitted_ids', ())),
        'source_groups': [grouped[key] for key in sorted(grouped)],
        'reasons': reasons,
        'summary': {
            'method': 'source_grouped_lossless_excerpt_manifest',
            'note': 'Context-only plan; source text remains authoritative and is not Evidence by itself.',
        },
    }


def validate_native_context_transition(view, batch):
    for update in batch.updates:
        if update.collection != 'model_requests':
            continue
        request = view.read_object(update.value)
        capsule = view.read_object(ObjectRef.parse(request['context_ref']))
        role = capsule['role']
        invocation = request['operation_id'].split(':model:', 1)[0] if role != 'policy' else None
        import json
        from .output_format import validate_request as validate_format_request
        formatting = validate_format_request(view,request)
        direct = None if formatting else bound_model_input(view, role=role, invocation_id=invocation)
        if direct is not None:
            if request['operation_id'] != invocation + ':model:' + role + ':0':
                raise StateStoreError('Source-bound model input belongs to its single captured model operation.')
        validate_bound_model_input(direct, system=capsule['messages'][0]['content'],
                                   prompt=context_query(capsule))
        allowed, required_sources = (set(),set()) if formatting else context_sources(view, role=role, invocation_id=invocation)
        _, legacy_required_sources = (
            (set(), set())
            if formatting
            else context_sources(
                view,
                role=role,
                invocation_id=invocation,
                bounded_query_plan=False,
            )
        )
        items = [view.read_object(ObjectRef.parse(ref)) for ref in capsule['source_refs']]
        if any(item['source_ref']['sha256'] not in allowed for item in items):
            raise StateStoreError('Captured context exceeds the current action source scope.')

        def required_memory_ids(sources):
            return {
                key
                for key, ref in view.references('memories')
                if (item := view.read_object(ref))['status'] == 'active'
                and role in item['roles']
                and item['source_ref']['sha256'] in sources
            }

        required_options = (
            (required_memory_ids(required_sources), required_sources),
            (required_memory_ids(legacy_required_sources), legacy_required_sources),
        )
        matching = next(
            (
                (required, sources)
                for required, sources in required_options
                if required == set(capsule['required_ids'])
            ),
            None,
        )
        if matching is None:
            raise StateStoreError('Captured context omits mandatory research evidence.')
        required, accepted_sources = matching
        if {
            item['source_ref']['sha256']
            for item in items
            if item['memory_id'] in required
        } != accepted_sources:
            raise StateStoreError('Captured context lacks the complete required source set.')
        retrieval = json.loads(capsule['messages'][1]['content'])['sources']
        from .research_memory import SOURCE_COLUMNS
        retrieval_count = request_token_upper_bound([{'role':'user','content':canonical_bytes(
            {'source_columns':SOURCE_COLUMNS,'sources':retrieval}).decode()}])
        required_retrieval = request_token_upper_bound([{'role':'user','content':canonical_bytes(
            {'source_columns':SOURCE_COLUMNS,'sources':[
                row for row in retrieval if row[4]
            ]}).decode()}])
        expected_retrieval_limit = max(6000, required_retrieval)
        from .model_budget_state import effective_request_input_limit
        configured = read_model_authorization(view)['roles'][role]['request_input_token_bound']
        allowed_limits = {configured, effective_request_input_limit(view, role)}
        if (capsule.get('schema_version') not in {'edara.agent-context-capsule/v2','edara.agent-context-capsule/v3'}
                or capsule.get('retrieval_token_count') != retrieval_count
                or capsule.get('retrieval_token_limit') != expected_retrieval_limit
                or capsule['token_limit'] not in allowed_limits):
            raise StateStoreError('Native context budgets differ from their frozen accounting.')
        if (capsule['tokenizer_identity'] != {'algorithm':'utf8-bytes-plus-framing/v1'}
                or capsule['token_count'] != request_token_upper_bound(capsule['messages'])):
            raise StateStoreError('Native request token bound differs from its actual messages.')
