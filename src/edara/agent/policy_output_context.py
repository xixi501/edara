"""Source-bound complete regeneration of truncated Policy decisions."""
from __future__ import annotations

import json

from .store_v2 import ObjectRef, StateStoreError, digest
from .research_memory import context_query

MAX_REGENERATIONS = 3


class PolicyOutputManagementBlocked(RuntimeError):
    pass


def compact_prompt(prompt, previous_call_id, attempt):
    from .contracts import canonical_json_bytes
    body = json.loads(prompt)
    body['output_management'] = dict(previous_call_id=previous_call_id, attempt=attempt,
        instruction='Generate a new complete decision from the original decision view. '
        'Use concise required fields; do not continue or copy the truncated response. '
        'Preserve all decision constraints and return exactly the decision contract.')
    return canonical_json_bytes(body).decode().strip()


def call_chain(view, call_id, policy_view):
    """Validate every predecessor; only provider-confirmed truncation permits a successor."""
    call = view.get('model_calls', call_id)
    if call is not None:
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if ':sources-v1:' in request['operation_id']:
            from .policy_source_context import call_chain as source_chain
            return source_chain(view, call_id, policy_view)
        if ':page:' in request['operation_id']:
            from .policy_input_context import call_chain as page_chain
            return page_chain(view, call_id, policy_view)
    from .exploration_design import native_policy_messages
    from .model_transport import read_provider_delivery, provider_response_content, ProviderOutputTruncated
    from .task_state import read_task_root
    system, prompt = native_policy_messages(view, policy_view)
    identity = read_task_root(view)['policy_identity']
    operation = 'policy:' + digest(policy_view)
    chain = []
    while True:
        if call_id in chain or len(chain) > MAX_REGENERATIONS:
            raise StateStoreError('Policy output-management chain is cyclic or exceeds its limit.')
        call = view.get('model_calls', call_id)
        if call is None:
            raise StateStoreError('Policy output-management predecessor is missing.')
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        context = view.read_object(ObjectRef.parse(request['context_ref']))
        if (request['model_identity'] != identity or context['role'] != 'policy'
                or context['messages'][0]['content'] != system):
            raise StateStoreError('Policy output-management role or system differs.')
        chain.append(call_id)
        query = context_query(context)
        if request['operation_id'] == operation:
            if query != prompt or context['state_ref'] != policy_view['source_state_ref']:
                raise StateStoreError('Policy original request differs from its fixed view.')
            break
        try:
            management = json.loads(query)['output_management']
            attempt = management['attempt']
            previous = management['previous_call_id']
        except (KeyError, ValueError, TypeError) as error:
            raise StateStoreError('Policy regeneration lacks its original request binding.') from error
        if (type(attempt) is not int or not 1 <= attempt <= MAX_REGENERATIONS
                or request['operation_id'] != operation + ':output-compact:' + str(attempt)
                or query != compact_prompt(prompt, previous, attempt)):
            raise StateStoreError('Policy regeneration changed its complete original input.')
        prior = view.get('model_calls', previous)
        if prior is None or prior['phase'] != 'received':
            raise StateStoreError('Policy regeneration requires an unconsumed received response.')
        response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(prior['response_ref'])),
            model_id=identity['model_id'], usage=prior['usage'], view=view)
        try:
            provider_response_content(response)
        except ProviderOutputTruncated:
            pass
        else:
            raise StateStoreError('Policy regeneration predecessor was not truncated.')
        prior_request = view.read_object(ObjectRef.parse(prior['request_ref']))
        expected = operation if attempt == 1 else operation + ':output-compact:' + str(attempt - 1)
        if prior_request['operation_id'] != expected:
            raise StateStoreError('Policy regeneration skipped or reordered a predecessor.')
        call_id = previous
    return list(reversed(chain))
