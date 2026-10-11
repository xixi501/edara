"""Flat, source-bound catalogue pagination for Policy decisions."""
from __future__ import annotations

import json

from .contracts import canonical_json_bytes
from .store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate, digest


def operation(fixed, page, attempt):
    return f'policy:{digest(fixed)}:page:{page}:{attempt}'


def original_view(state, query):
    body = json.loads(query)
    if 'catalogue_page' in body:
        return state.read_object(ObjectRef.parse(body['catalogue_page']['view_ref']))
    if 'policy_view_ref' in body:
        ref = ObjectRef.parse(body['policy_view_ref'])
        if ref.kind != 'policy_view':
            raise StateStoreError('Policy projection lacks its complete decision view.')
        return state.read_object(ref)
    return body['policy_view']


def selection_view(state, query):
    """Restore Kernel bindings, restricted to the page actually presented."""
    body = json.loads(query)
    fixed = original_view(state, query)
    if 'catalogue_page' in body:
        return fixed | {'materials': pages(state, fixed)[body['catalogue_page']['page']]}
    return fixed


def pending_catalogues(state):
    resolved = {digest(state.read_object(ref)) for _, ref in state.references('policy_views')}
    resolved.update(digest(row['policy_view']) for _, ref in state.references('output_feedback')
                    if (row := state.read_object(ref))['role'] == 'policy')
    return [state.read_object(ref) for key, ref in state.references('policy_catalogues') if key not in resolved]


def validate_catalogues(state, batch):
    for update in batch.updates:
        if update.collection != 'policy_catalogues':
            continue
        fixed = state.read_object(update.value)
        if (update.value.kind != 'policy_view' or update.key != digest(fixed)
                or fixed['source_state_ref'] != state.state_ref.as_dict()
                or state.reference(update.collection, update.key) is not None
                or pending_catalogues(state)):
            raise StateStoreError('Policy catalogue must freeze one new decision at its current state.')


def pages(state, fixed):
    from .model_budget_state import context_budget_for_role, read_model_authorization
    from .exploration_design import native_policy_messages
    from .research_context import request_token_upper_bound
    from .policy_output_context import PolicyOutputManagementBlocked
    materials = fixed.get('materials', [])
    if not materials:
        raise PolicyOutputManagementBlocked('Policy input has no partitionable material catalogue.')
    system, prompt = native_policy_messages(state, fixed | {'materials': []})
    core = request_token_upper_bound([dict(role='system', content=system), dict(role='user', content=prompt)])
    limit = context_budget_for_role(state, 'policy')['input_limit']
    target = min(read_model_authorization(state)['roles']['policy'].get('context_batch_target', 6000), limit // 4)
    result, current, size = [], [], core + 1024
    from .parameterized_planning import model_materials
    for material in materials:
        amount = len(canonical_json_bytes(model_materials([material])[0]))
        if current and size + amount > target:
            result.append(current)
            current, size = [], core + 1024
        current.append(material)
        size += amount
    if current:
        result.append(current)
    return result


def page_prompt(state, fixed, ref, partitions, page, attempt, previous):
    from .exploration_design import native_policy_messages
    system, prompt = native_policy_messages(state, fixed | {'materials': partitions[page]})
    body = json.loads(prompt)
    body['policy_view_ref'] = ref.as_dict()
    body['catalogue_page'] = dict(view_ref=ref.as_dict(), page=page, total_pages=len(partitions),
        total_materials=len(fixed['materials']), attempt=attempt, previous_call_id=previous,
        instruction='The complete immutable catalogue is paginated, not summarized. '
        'Task constraints and all legal actions remain unchanged. Select current-page materials '
        'using the ordinary decision contract, or return exactly {"context_action":"next_page"} '
        'to inspect the next page. Unseen pages have not been evaluated. A material choice is '
        'not a scientific completeness claim. On the last page choose a legal action. '
        'Return compact complete JSON; never continue truncated JSON.')
    return system, canonical_json_bytes(body).decode().strip()


def _content(state, call):
    from .model_transport import read_provider_delivery, provider_response_content
    request = state.read_object(ObjectRef.parse(call['request_ref']))
    response, _ = read_provider_delivery(state.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=state)
    return provider_response_content(response)


def call_chain(state, call_id, fixed):
    from .model_transport import ProviderOutputTruncated
    from .research_memory import context_query
    from .task_state import read_task_root
    from edara.llm.client import parse_json_response
    partitions = pages(state, fixed)
    ids, records = [], []
    while call_id is not None:
        if call_id in ids or len(ids) >= len(partitions) * 4:
            raise StateStoreError('Policy catalogue chain is cyclic or exceeds its flat page limit.')
        call = state.get('model_calls', call_id)
        if call is None:
            raise StateStoreError('Policy catalogue predecessor is missing.')
        req = state.read_object(ObjectRef.parse(call['request_ref']))
        captured = state.read_object(ObjectRef.parse(req['context_ref']))
        query = context_query(captured)
        try:
            meta = json.loads(query)['catalogue_page']
            page, attempt = meta['page'], meta['attempt']
            ref = ObjectRef.parse(meta['view_ref'])
        except (KeyError, TypeError, ValueError) as error:
            raise StateStoreError('Policy page lacks its complete catalogue binding.') from error
        if (type(page) is not int or not 0 <= page < len(partitions)
                or type(attempt) is not int or not 0 <= attempt <= 3
                or ref.kind != 'policy_view' or state.read_object(ref) != fixed
                or req['operation_id'] != operation(fixed, page, attempt)
                or captured['role'] != 'policy'
                or req['model_identity'] != read_task_root(state)['policy_identity']):
            raise StateStoreError('Policy page identity differs from its frozen catalogue.')
        system, prompt = page_prompt(state, fixed, ref, partitions, page, attempt, meta['previous_call_id'])
        if query != prompt or captured['messages'][0]['content'] != system:
            raise StateStoreError('Policy page changed its materials, constraints or predecessor.')
        ids.append(call_id)
        records.append((call, page, attempt))
        call_id = meta['previous_call_id']
    records.reverse()
    if records[0][1:] != (0, 0):
        raise StateStoreError('Policy catalogue must start at its first page.')
    first_request = state.read_object(ObjectRef.parse(records[0][0]['request_ref']))
    first_context = state.read_object(ObjectRef.parse(first_request['context_ref']))
    if (state.reference('policy_catalogues', digest(fixed)) != ref
            or first_context['state_ref']['sequence'] <= fixed['source_state_ref']['sequence']):
        raise StateStoreError('Policy catalogue started from another decision state.')
    for (prior, page, attempt), (_, next_page, next_attempt) in zip(records, records[1:]):
        if prior['phase'] != 'received':
            raise StateStoreError('Policy navigation requires an unconsumed response.')
        try:
            payload, _ = parse_json_response(_content(state, prior))
        except ProviderOutputTruncated:
            expected = page, attempt + 1
        else:
            if payload != {'context_action': 'next_page'}:
                raise StateStoreError('Policy advanced without an explicit next-page decision.')
            expected = page + 1, 0
        if (next_page, next_attempt) != expected:
            raise StateStoreError('Policy navigation skipped a page or reordered regeneration.')
    return list(reversed(ids))


def decide(model, fixed):
    from .policy_source_context import effective, decide as source_decide
    if effective(model.transport.journal.store.view()) is not None:
        return source_decide(model, fixed)
    from .model_transport import ProviderOutputEmpty, ProviderOutputTruncated
    from .model_budget_state import affordable_parameters
    from .output_feedback import ModelOutputError
    from .policy import validate_policy_decision_v2
    from .policy_output_context import PolicyOutputManagementBlocked
    from edara.llm.client import parse_json_response
    from edara.errors import ArtifactValidationError
    journal = model.transport.journal
    partitions = pages(journal.store.view(), fixed)
    ref = journal.store.put_object('policy_view', fixed)
    if journal.store.view().reference('policy_catalogues', digest(fixed)) is None:
        journal.store.commit(journal.store.head(), CommitBatch(
            (StateUpdate('policy_catalogues', digest(fixed), ref),), reason='policy_catalogue_paginated'))
    previous = None
    for page in range(len(partitions)):
        for attempt in range(4):
            op = operation(fixed, page, attempt)
            old = journal.find_operation(op)
            if old is None:
                system, prompt = page_prompt(journal.store.view(), fixed, ref, partitions, page, attempt, previous)
                context = model.context_factory(journal.store.view(), role='policy', system=system,
                    prompt=prompt, identity=model.transport.identity)
                from .research_memory import context_query
                if (context['role'] != 'policy'
                        or context['state_ref'] != journal.store.head().as_dict()
                        or context['messages'][0]['content'] != system
                        or context_query(context) != prompt):
                    raise StateStoreError('Policy page context differs from its frozen request.')
                params = affordable_parameters(model.transport, context, op, model.parameters,
                    default_limit=model.parameters['max_tokens'])
                identifier = journal.prepare(op, context, parameters=params)
            else:
                identifier = old['call_id']
            call_chain(journal.store.view(), journal.latest(identifier)['call_id'], fixed)
            try:
                content, _ = model.transport.obtain(identifier)
            except ProviderOutputTruncated:
                previous = journal.latest(identifier)['call_id']
                model.last_call_id = previous
                model.last_call_ids = call_chain(journal.store.view(), previous, fixed)
                if attempt == 3:
                    raise PolicyOutputManagementBlocked('Policy page remains truncated after compact regeneration.')
                continue
            except ProviderOutputEmpty as error:
                model.last_call_id = journal.latest(identifier)['call_id']
                model.last_call_ids = call_chain(journal.store.view(), model.last_call_id, fixed)
                raise ModelOutputError(str(error)) from error
            model.last_call_id = journal.latest(identifier)['call_id']
            model.last_call_ids = call_chain(journal.store.view(), model.last_call_id, fixed)
            try:
                payload, _ = parse_json_response(content)
                if payload == {'context_action': 'next_page'}:
                    if page + 1 == len(partitions):
                        raise ValueError('No further catalogue page; choose a legal action from this page.')
                    previous = model.last_call_id
                    break
                validate_policy_decision_v2(payload, view=fixed | {'materials': partitions[page]})
                return validate_policy_decision_v2(payload, view=fixed)
            except (ValueError, ArtifactValidationError) as error:
                raise ModelOutputError(str(error)) from error
    raise PolicyOutputManagementBlocked('Policy catalogue exhausted without a legal decision.')
