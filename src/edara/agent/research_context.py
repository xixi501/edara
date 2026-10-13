"""Build actual model contexts from committed, role-scoped research materials."""
from __future__ import annotations

import re
import json
from .model_budget_state import context_budget_for_role, read_model_authorization
from .research_memory import (ContextBudgetExceeded, MemoryQuery, MemoryResult, ResearchMemoryIndex,
                             build_context_capsule)
from .research_memory_sources import DerivedMemorySources, material_catalog, text_fields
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
        from .output_context import scientific_suffix
        if scientific_suffix(request['operation_id']) == 'scientific_reviewer:0':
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
    messages = evidence_query_messages(focus, atom_set)
    return (atom_ref, focus_ref), messages


def literature_screen_input(view, *, role, invocation_id):
    """Return the exact compact reviewer input for literature screening.

    The complete candidate set and retrieval receipts remain source-bound
    StateStore inputs.  Only the deterministic screening projection is sent
    to the reviewer, so retrieval history cannot overflow the frozen window.
    """
    if role != 'scientific_reviewer' or invocation_id is None:
        return None
    prepared = view.get('skill_invocations', invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != 'literature.screen':
        return None
    inputs = prepared['invocation']['inputs']
    candidate_ref = view.reference('research_artifacts', str(inputs['candidate_set_sha256']))
    scope_ref = view.reference('research_artifacts', str(inputs['scope_sha256']))
    if candidate_ref is None or scope_ref is None:
        raise StateStoreError('Literature screen requires its committed candidate and scope inputs.')
    from .research_contracts import validate_research_scope
    from .research_evidence_contracts import (
        validate_literature_query_plan_v2,
        validate_literature_search_receipt_v2,
        validate_paper_candidate_set_v2,
    )
    candidate_set = validate_paper_candidate_set_v2(view.read_object(candidate_ref))
    scope = validate_research_scope(view.read_object(scope_ref))
    query_context, seen, pending = {}, set(), list(candidate_set['source_receipt_sha256'])
    while pending:
        digest = pending.pop()
        if digest in seen:
            continue
        seen.add(digest)
        ref = view.reference('research_artifacts', digest)
        if ref is None:
            raise StateStoreError('Literature screen retrieval receipt is unavailable.')
        source = view.read_object(ref)
        if source.get('schema_version') == 'edara.paper-candidate-set/v2':
            pending.extend(validate_paper_candidate_set_v2(source)['source_receipt_sha256'])
            continue
        receipt = validate_literature_search_receipt_v2(source)
        plan_ref = view.reference('research_artifacts', str(receipt['query_plan_sha256']))
        if plan_ref is None:
            raise StateStoreError('Literature screen query plan is unavailable.')
        plan = validate_literature_query_plan_v2(view.read_object(plan_ref))
        query = next(q for q in plan['queries'] if q['query_id'] == receipt['query_id'])
        query_context[query['query_id']] = {
            key: query[key] for key in ('query_id', 'text', 'purpose', 'coverage_targets')
        }
    from .research_model_ports import GLMEvidenceReviewer
    messages = GLMEvidenceReviewer.screen_messages(
        scope=scope, candidate_set=candidate_set, query_context=list(query_context.values())
    )
    from .output_feedback import repair_feedback, corrected_output_prompt, previous_output
    feedback = repair_feedback(view, prepared['invocation'])
    if feedback is not None:
        failed = view.get('model_calls', feedback['call_ids'][-1])
        request = view.read_object(ObjectRef.parse(failed['request_ref']))
        from .output_context import scientific_suffix
        if scientific_suffix(request['operation_id']) == 'scientific_reviewer:0':
            repair = view.get('repair_requests', prepared['invocation']['plan_node_id'])
            messages['prompt'] = corrected_output_prompt(
                messages['prompt'], feedback, repair, role,
                previous=previous_output(view, feedback))
    return (candidate_ref, scope_ref), messages


def evidence_query_capacity_diagnostic(messages, input_limit):
    """Return an actionable preflight record when the direct query cannot fit."""
    bound = request_token_upper_bound([
        {'role': 'system', 'content': messages['system']},
        {'role': 'user', 'content': messages['prompt']},
    ] if isinstance(messages, dict) else messages)
    if bound <= input_limit:
        return None
    return {
        'capability': 'evidence.query.plan',
        'request_token_upper_bound': bound,
        'frozen_input_limit': input_limit,
        'unshardable_fields': ['system', 'instructions', 'required_sources', 'atoms[*]'],
        'shardable_fields': ['atoms', 'focus_portfolio.core', 'focus_portfolio.supporting', 'focus_portfolio.context'],
        'next_route': 'deterministically shard atoms by stable atom_id, generate needs per shard, then merge and validate coverage',
    }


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
    from .resource_selection import model_input as resource_input
    resource=resource_input(view,role=role,invocation_id=invocation_id)
    if resource is not None:return resource
    from .scientific_dialogue_skills import model_input as dialogue_model_input
    dialogue = dialogue_model_input(view, role=role, invocation_id=invocation_id)
    if dialogue is not None:
        from .research_revision import revision_system
        return dialogue[0], dict(dialogue[1], system=revision_system(view, invocation_id, dialogue[1]['system'], role=role))
    from .scientific_skills import model_input as scientific_model_input
    science=scientific_model_input(view,role=role,invocation_id=invocation_id)
    if science is not None:
        from .research_revision import revision_system
        return science[0],dict(science[1],system=revision_system(view,invocation_id,science[1]['system'],role=role))
    from .preparation_selection import model_input
    preparation=model_input(view,role=role,invocation_id=invocation_id)
    if preparation is not None:
        from .research_revision import revision_system
        return preparation[0], dict(preparation[1], system=revision_system(
            view, invocation_id, preparation[1]['system'], role=role))
    review = atom_review_input(view, role=role, invocation_id=invocation_id)
    screen = literature_screen_input(view, role=role, invocation_id=invocation_id)
    bound = ((review[0],), review[1]) if review is not None else (
        screen if screen is not None else evidence_query_input(view, role=role, invocation_id=invocation_id)
    )
    if bound is not None:
        from .research_revision import revision_system
        return bound[0], dict(bound[1], system=revision_system(view, invocation_id, bound[1]['system'], role=role))
    return None


def validate_atom_review_input(binding, *, system, prompt):
    if binding is not None and binding[1] != dict(system=system, prompt=prompt):
        raise StateStoreError('Atom review prompt differs from its complete source-bound input and authorized correction.')


def validate_bound_model_input(binding, *, system, prompt):
    if binding is not None and binding[1] != dict(system=system, prompt=prompt):
        raise StateStoreError('source-bound input prompt differs from its complete input.')


def context_sources(view, *, role, invocation_id=None, catalog=None):
    """Reviewer retrieval follows this invocation, never the whole run history."""
    prepared = view.get('skill_invocations', invocation_id) if invocation_id else None
    if role != 'policy' and prepared is not None and prepared['invocation']['capability_id'].startswith(('analysis.','preparation.','science.','resource.')):
        # Analysis prompts carry their frozen inputs. Independent recomputation
        # must never retrieve the primary implementation or its answers.
        return set(), set()
    catalog = material_catalog(view) if catalog is None else catalog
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
        capability_id = prepared['invocation']['capability_id']
        if (capability_id not in {'literature.query.plan', 'literature.screen'}
                and not capability_id.startswith('proposal.')):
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
    for evidence in read_evidence(view) if role != 'policy' else ():
        bindings = evidence['bindings']
        atom_sha = bindings['atom_set']['sha256']
        if atom_sha in required:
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
    prepared = view.get('skill_invocations', invocation_id) if invocation_id else None
    if (prepared is not None
            and prepared['invocation']['capability_id'].startswith('proposal.')
            and role != 'policy'):
        # Proposal model inputs contain the complete deterministic Evidence
        # projection.  Do not retrieve the same view and its transitive
        # statement/quote objects a second time.
        direct_refs |= {sha for sha in selected if sha in active}
    if direct is not None or direct_refs:
        # Direct Skill bindings authorize their explicit prompt projection;
        # retrieval roles govern additional fragments, not these inputs.
        if any(sha not in catalog or catalog[sha][1] != 'active' for sha in direct_refs):
            raise StateStoreError('Source-bound model input is unavailable or inactive.')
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
        self.sources = None

    def bind_execution(self, invocation_id):
        self.invocation_id = invocation_id

    def synchronize(self, store):
        if self.sources is None:
            self.sources = DerivedMemorySources(store.root / 'indexes' / 'research.sqlite3')
        return self.sources.synchronize(store.view(), chunk_spans=self.chunk_spans)

    def close(self):
        if self.sources is not None:
            self.sources.close()
            self.sources = None

    def __call__(self, view, *, role, system, prompt, identity):
        return self._build(view, role=role, system=system, prompt=prompt, identity=identity)

    def for_capacity(self, view, *, role, system, prompt, identity, input_limit):
        """Probe a batch target without filling spare space with optional hits."""
        return self._build(view, role=role, system=system, prompt=prompt,
                           identity=identity, input_limit=input_limit)

    def _build(self, view, *, role, system, prompt, identity, input_limit=None):
        validate_bound_model_input(bound_model_input(view, role=role, invocation_id=self.invocation_id),
                                   system=system, prompt=prompt)
        scope = read_task_root(view)['task_id']
        if self.sources is None:
            self.sources = DerivedMemorySources()
        historical = (self.sources.state_ref is not None
                      and self.sources.state_ref.sequence > view.state_ref.sequence)
        sources = DerivedMemorySources() if historical else self.sources
        try:
            sources.synchronize(view, chunk_spans=self.chunk_spans)
            return self._capture(view, sources, role=role, scope=scope, system=system,
                                 prompt=prompt, identity=identity, input_limit=input_limit)
        finally:
            if historical:
                sources.close()

    def _capture(self, view, sources, *, role, scope, system, prompt, identity, input_limit=None):
        allowed, required_sources = context_sources(view, role=role, invocation_id=self.invocation_id,
                                                    catalog=sources.catalog())
        index = ResearchMemoryIndex.from_sources(view, sources, role=role, research_scope=scope,
            encoder=self.encoder, mode=self.mode, source_sha256s=allowed)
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
        from .proposal_delivery_admission import response_body
        from .proposal_response_protocol import DELIVERY_V3
        response = response_body(prompt)
        maximum = response is not None and response.get('response_delivery', {}).get('schema_version') == DELIVERY_V3
        if maximum:
            from .model_capacity import maximum_context_budget
            limit = maximum_context_budget(view, role)['input_limit']
        else:
            limit = context_budget_for_role(view, role)['input_limit']
        configured_target = read_model_authorization(view)['roles'][role].get('context_batch_target', 6000)
        optional_target = max(1, min(configured_target, limit // 4))
        if input_limit is not None:
            if type(input_limit) is not int or not 0 < input_limit <= limit:
                raise StateStoreError('Capacity probe must fit the frozen input budget.')
            limit = input_limit
        from .engineering_repair import active_repair
        prepared = view.get("skill_invocations", self.invocation_id) if self.invocation_id else None
        new_parts = prepared is not None and (prepared["invocation"]["capability_id"],
            prepared["skill_spec"]["skill_version"]) in {(
                "proposal.experiment.design", "v11"), ("proposal.design.revise", "v7"),
                ("proposal.experiment.design", "v12"), ("proposal.design.revise", "v8"),
                ("proposal.design.review", "v3"), ("proposal.design.review", "v4"), ("proposal.design.review", "v5"),
                ("proposal.experiment.design", "v13"), ("proposal.design.revise", "v9"),
                ("proposal.experiment.design", "v14"), ("proposal.design.revise", "v10"), ("proposal.experiment.design", "v15"), ("proposal.design.revise", "v11")}
        from .context_encoding import WIRE_ENCODING
        from .context_wire_policy import effective as selected_wire
        wire_encoding = selected_wire(view) or (WIRE_ENCODING if new_parts or active_repair(view) is not None else None)
        try:
            readable = json.loads(prompt).get('operation') == 'proposal.review.readable'
        except (ValueError, AttributeError):
            readable = False
        if readable:
            from .review_handoff import current
            from .context_encoding import LITERAL_WIRE
            if not current(view, self.invocation_id):
                raise StateStoreError('Readable context lacks scoped authorization.')
            wire_encoding = LITERAL_WIRE
        try:
            staged = json.loads(prompt).get('operation') == 'proposal.review.staged'
        except (ValueError, AttributeError):
            staged = False
        if staged:
            from .review_cycle import current
            from .context_encoding import LITERAL_WIRE
            if not current(view):
                raise StateStoreError('Staged context lacks prospective cycle authority.')
            wire_encoding = LITERAL_WIRE
        from .work_successor import readable_skill
        readable_parts = role == 'proposer' and prepared is not None and readable_skill(
            prepared['invocation']['capability_id'], prepared['skill_spec']['skill_version'])
        if readable_parts:
            from .context_encoding import LITERAL_WIRE
            wire_encoding = LITERAL_WIRE
        from .proposal_response_protocol import REQUEST_REPRESENTATION
        try:
            response_request = json.loads(prompt).get('request_representation') == REQUEST_REPRESENTATION
        except (ValueError, AttributeError):
            response_request = False
        if response_request:
            from .context_structured_encoding import WIRE_ENCODING as STRUCTURED_WIRE
            from .context_wire_policy import READABLE_FIRST
            if wire_encoding is None or wire_encoding == READABLE_FIRST:
                wire_encoding = STRUCTURED_WIRE
        def capture(bound, result=scoped):
            return build_context_capsule(result, instructions=system, model_identity=identity,
                count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
                token_limit=bound, request_token_limit=bound,
                request_prompt=prompt, compact_request=True, capture_sources=True,
                optional_token_target=min(optional_target, bound), wire_encoding=wire_encoding,
                capture_overflow=response_request)
        try:
            return capture(limit)
        except ContextBudgetExceeded as error:
            if response_request and error.management.get('snapshot') is not None:
                error.management.update(role=role, system=system, prompt=prompt)
                raise
            if input_limit is not None:
                raise
            # This is a source snapshot for management, never a transport budget.
            mandatory = MemoryResult(scoped.query, scoped.index_sha256,
                                     tuple(hit for hit in scoped.hits if hit.required), scoped.retrieval_mode)
            bound = 4 * (len(system.encode()) + len(prompt.encode())
                         + sum(len(hit.text.encode()) + 2048 for hit in mandatory.hits) + 4096)
            snapshot = capture(bound, mandatory)
            error.management.update(snapshot=snapshot, role=role, system=system, prompt=prompt)
            prepared = view.get('skill_invocations', self.invocation_id) if self.invocation_id else None
            if prepared and prepared['invocation']['capability_id'] == 'evidence.query.plan':
                diagnostic = evidence_query_capacity_diagnostic(snapshot['messages'], limit)
                if diagnostic is not None:
                    error.management['capacity_diagnostic'] = diagnostic
            raise


def validate_source_coverage(view, capsule, *, invocation):
    """Check mandatory coverage equally for requests and overflow snapshots."""
    from .research_memory import CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA, validate_captured_sources
    role = capsule['role']
    validate_captured_sources(view, capsule)
    from .context_encoding import prompt_matches
    from .output_correction_context import replay_version
    from .research_memory import context_query
    with replay_version(context_query(capsule)):
        binding = bound_model_input(view, role=role, invocation_id=invocation)
    # Saved JSON contexts may normalize whitespace; scientific data and system text must match.
    if binding is not None and (capsule['messages'][0]['content'] != binding[1]['system']
                                or not prompt_matches(capsule, binding[1]['prompt'])):
        raise StateStoreError('source-bound input prompt differs from its complete input.')
    allowed, required_sources = context_sources(view, role=role, invocation_id=invocation)
    if capsule['schema_version'] not in {CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}:
        raise StateStoreError('Native requests require direct source capture.')
    items = capsule['fragments']
    if any(item['source_ref']['sha256'] not in allowed
           for item in (*items, *capsule['omitted_fragments'])):
        raise StateStoreError('Captured context exceeds the current action source scope.')
    required = {item['memory_id'] for item in items if item['source_ref']['sha256'] in required_sources}
    if required != set(capsule['required_ids']):
        raise StateStoreError('Captured context omits mandatory research evidence.')
    if {item['source_ref']['sha256'] for item in items if item['memory_id'] in required} != required_sources:
        raise StateStoreError('Captured context lacks the complete required source set.')
    # Full field coverage is independent of the splitter and retrieval index.
    for sha in required_sources:
        fragments = [item for item in items if item['source_ref']['sha256'] == sha]
        source = view.read_object(ObjectRef.parse(fragments[0]['source_ref']))
        for pointer, text in text_fields(source):
            end = 0
            for item in sorted((item for item in fragments if item['text_field'] == pointer), key=lambda item: item['start']):
                if item['start'] > end and text[end:item['start']].strip():
                    break
                end = max(end, item['end'])
            if text[end:].strip():
                raise StateStoreError('Captured context omits mandatory source text.')


def validate_native_context_transition(view, batch):
    for update in batch.updates:
        if update.collection != 'model_requests':
            continue
        request = view.read_object(update.value)
        capsule = view.read_object(ObjectRef.parse(request['context_ref']))
        from .evidence_pair_evaluation import CHAT_SCHEMA, validate_bound
        if capsule['schema_version'] == CHAT_SCHEMA:
            validate_bound(view, capsule, request)
            continue
        from .context_wire_policy import validate_capture
        validate_capture(view,capsule, invocation_id=(request['operation_id'].split(':model:', 1)[0]
            if capsule['role'] != 'policy' else None))
        from .decisions import PROTOCOL, validate_bound_context, SERVICE
        if request.get('protocol') == PROTOCOL:
            validate_bound_context(view, capsule)
            if request['operation_id'] != capsule['invocation_id'] + ':model:' + SERVICE + ':' + str(capsule['batch_index']):
                raise StateStoreError('Decisions operation does not bind its batch.')
            continue
        calls = [item for item in batch.updates
                 if item.collection == 'model_calls' and item.key == update.key]
        if len(calls) > 1:
            raise StateStoreError('Replacement request has ambiguous call bindings.')
        call = view.read_object(calls[0].value) if calls else None
        from .model_recovery import CALL_SCHEMA as RETRY_SCHEMA, validate_retry
        if call is not None and call['schema_version'] == RETRY_SCHEMA:
            from .call_journal import validate_call
            from .research_memory import validate_context_capsule
            from .store_v2 import digest
            validate_call(call)
            if (call['phase'] != 'prepared' or call['call_id'] != update.key
                    or call['request_ref'] != update.value.as_dict()
                    or view.reference('model_calls', update.key) is not None):
                raise StateStoreError('Replacement request differs from its new prepared call.')
            validate_retry(view, call)
            validate_context_capsule(capsule)
            if view.reference('contexts', capsule['capsule_sha256']) != ObjectRef.parse(request['context_ref']):
                raise StateStoreError('Replacement context is not its original committed capture.')
            # The immutable request retains its original StateRef. Only this
            # validation projection uses the current state, so current work,
            # routes and source constraints remain checked without rewriting it.
            capsule = dict(capsule, state_ref=view.state_ref.as_dict())
            capsule['capsule_sha256'] = digest({key: value for key, value in capsule.items()
                                                if key != 'capsule_sha256'})
        from .context_management import validate_managed_request
        if validate_managed_request(view, request, capsule):
            continue
        role = capsule['role']
        invocation = request['operation_id'].split(':model:', 1)[0] if role != 'policy' else None
        direct = bound_model_input(view, role=role, invocation_id=invocation)
        if direct is not None:
            if request['operation_id'] != invocation + ':model:' + role + ':0':
                raise StateStoreError('Source-bound model input belongs to its single captured model operation.')
        validate_source_coverage(view, capsule, invocation=invocation)
        from .research_memory import CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA
        from .context_encoding import capsule_body, render_body, render_wire_body
        retrieval = capsule_body(capsule)['sources']
        from .research_memory import SOURCE_COLUMNS
        retrieval_body = {'source_columns':SOURCE_COLUMNS,'sources':retrieval}
        retrieval_text = (render_wire_body(retrieval_body, encoding=capsule['wire_encoding'])[0] if capsule['schema_version'] == CAPSULE_V5_SCHEMA else
            render_body(retrieval_body, references=capsule['query_encoding']=='references'))
        retrieval_count = request_token_upper_bound([{'role':'user','content':retrieval_text}])
        if request.get('capacity_decision') is not None:
            from .model_capacity import maximum_context_budget
            configured = maximum_context_budget(view, role)['input_limit']
        else:
            configured = context_budget_for_role(view, role)['input_limit']
        if (capsule.get('schema_version') not in {CAPSULE_V4_SCHEMA, CAPSULE_V5_SCHEMA}
                or capsule.get('retrieval_token_count') != retrieval_count
                or capsule.get('retrieval_token_limit') != configured
                or capsule['token_limit'] != configured):
            raise StateStoreError('Native context budgets differ from their frozen accounting.')
        if (capsule['tokenizer_identity'] != {'algorithm':'utf8-bytes-plus-framing/v1'}
                or capsule['token_count'] != request_token_upper_bound(capsule['messages'])):
            raise StateStoreError('Native request token bound differs from its actual messages.')
