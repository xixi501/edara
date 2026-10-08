"""Policy-managed flat list work, journaled under its original invocation."""
import json

from . import context_list_work as work
from .store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate, digest

MODES = frozenset({'list_split', 'list_continue', 'list_compact'})
ROUTES = {'context.split': 'list_split', 'context.continue_batch': 'list_continue',
          'context.list_compact': 'list_compact'}


def validate_record(row):
    from .research_memory import _sha256
    interval = row['partition']
    if (not isinstance(interval, list) or len(interval) != 2
            or any(type(n) is not int for n in interval) or not 0 <= interval[0] < interval[1]
            or not isinstance(row['batch_status'], str)
            or row['batch_status'] not in {'split', 'completed', 'invalid', 'truncated'}
            or not isinstance(row['work_ids'], list) or len(row['work_ids']) != interval[1] - interval[0]
            or any(not isinstance(identity, str) for identity in row['work_ids'])
            or len(set(row['work_ids'])) != len(row['work_ids'])
            or not isinstance(row['children'], list)):
        raise StateStoreError('List management work fields differ.')
    for identity in [row['batch_id'], *row['work_ids']]:
        _sha256(identity, 'list work')
    if row['batch_status'] == 'split':
        middle = interval[0] + (interval[1] - interval[0]) // 2
        if row['children'] != [[interval[0], middle], [middle, interval[1]]] or middle == interval[0]:
            raise StateStoreError('List split must partition the exact remaining work.')
    elif row['children'] or not isinstance(row['call_id'], str):
        raise StateStoreError('List response requires its call and cannot create partitions.')
    feedback = row['feedback']
    if row['batch_status'] == 'invalid':
        if (not isinstance(feedback, dict) or set(feedback) != {'field', 'accepted', 'errors'}
                or feedback['field'] is not None and not isinstance(feedback['field'], str)
                or not isinstance(feedback['accepted'], dict) or not isinstance(feedback['errors'], dict)
                or not feedback['errors'] or any(not isinstance(v, str) for v in feedback['errors'].values())):
            raise StateStoreError('Invalid batch requires its local output feedback.')
    elif feedback is not None:
        raise StateStoreError('Only invalid batch output has correction feedback.')


def records(view, ref):
    from .context_management import management_results
    return sorted((row for row in management_results(view, ref) if row['mode'] in MODES),
                  key=lambda row: row['sequence'])


def frontier(view, ref, plan):
    frozen = work.work(plan)
    pending = [(0, len(frozen['work_ids']))]
    completed = []
    for row in records(view, ref):
        interval = tuple(row['partition'])
        if not pending or pending[0] != interval:
            raise StateStoreError('List work changed its frozen order or repeated completed work.')
        if row['batch_status'] == 'split':
            pending[:1] = [tuple(child) for child in row['children']]
        elif row['batch_status'] == 'completed':
            pending.pop(0)
            completed.append(row)
    return pending, completed


def operation(plan, interval, attempt):
    return plan['operation_id'] + ':list:' + work.batch_id(plan, *interval) + ':' + str(attempt)


def next_work(view, ref, plan):
    pending, _ = frontier(view, ref, plan)
    if not pending:
        return None
    interval = pending[0]
    prior = [row for row in records(view, ref) if tuple(row['partition']) == interval
             and row['call_id'] is not None and row['batch_status'] != 'split']
    return interval, len(prior), prior[-1] if prior else None


def request_context(view, ref, plan, route):
    from .context_management import capsule
    messages = request_messages(view, ref, plan, route)
    return capsule(view, plan, **messages)


def request_messages(view, ref, plan, route):
    next_item = next_work(view, ref, plan)
    if next_item is None:
        raise StateStoreError('Completed list work cannot request another batch.')
    interval, _, previous = next_item
    messages = work.messages(plan, *interval, compact=route == 'context.list_compact')
    if previous is not None and previous['batch_status'] == 'invalid':
        body = json.loads(messages['prompt'])
        body['batch_correction'] = dict(previous_call_id=previous['call_id'],
            **previous['feedback'], instruction='Return the complete corrected batch JSON. '
            'Correct only the reported items; copy accepted items unchanged. Keep the original inputs and scientific verdicts.')
        from .store_v2 import canonical_bytes
        messages['prompt'] = canonical_bytes(body).decode().strip()
    return messages


def routes(view, ref, plan):
    if work.work(plan) is None:
        return ()
    if plan['implementation'] in {'context-manager/v3', 'context-manager/v7'}:
        return capacity_routes(view, ref, plan)
    rows = records(view, ref)
    pending, _ = frontier(view, ref, plan)
    if not pending:
        return ()
    interval, attempt, previous = next_work(view, ref, plan)
    candidates = []
    # Preflight the first frozen batch before any provider request.  The
    # source order and IDs stay in ``plan``; only the deterministic parent /
    # child partition is committed when the capability-specific response
    # envelope cannot fit the provider output budget.
    requires_split = (previous is not None and previous['batch_status'] == 'truncated') or (
        plan['capability_id'] == 'literature.screen'
        and work.output_token_upper_bound(plan, *interval) > int(
            plan['budget'].get('output_reserve', plan['budget'].get('request_bound', 0))))
    # Existing extraction/review contracts already use the list split route as
    # their deterministic first action; retain that behavior while applying
    # the new capacity preflight to the previously unbounded screen list.
    if plan['capability_id'] != 'literature.screen' and previous is None:
        requires_split = True
    if work.split(plan, *interval) and requires_split:
        candidates.append('context.split')
    if rows:
        from .research_memory import ContextBudgetExceeded
        route = ('context.list_compact' if previous is not None
                 and previous['batch_status'] == 'truncated' else 'context.continue_batch')
        if attempt < 3:
            try:
                request_context(view, ref, plan, route)
            except ContextBudgetExceeded:
                pass
            else:
                candidates.append(route)
    return tuple(candidates)


def capacity_routes(view, ref, plan):
    """Versioned list capacity policy; v2 replay keeps its original routes."""
    from .research_memory import ContextBudgetExceeded
    next_item = next_work(view, ref, plan)
    if next_item is None:
        return ()
    interval, attempt, previous = next_item
    children = work.split(plan, *interval)
    original_truncated = not records(view, ref) and plan['cause'] == 'output_truncated'
    truncated = original_truncated or previous is not None and previous['batch_status'] == 'truncated'
    if truncated and children:
        return ('context.split',)
    if original_truncated:
        # A single original response is consumed by the existing bounded
        # output_compact transaction; no list partition has been created yet.
        return ()
    if attempt >= 3:
        return ()
    route = 'context.list_compact' if truncated else 'context.continue_batch'
    try:
        request_context(view, ref, plan, route)
    except ContextBudgetExceeded:
        # Splitting correction feedback would lose the accepted-item contract.
        correcting = previous is not None and previous['batch_status'] == 'invalid'
        return ('context.split',) if children and not correcting else ()
    if children and work.workload_size(plan, *interval) > plan['batch_target']:
        return ('context.split',)
    if (children and plan['capability_id'] == 'literature.screen'
            and work.output_token_upper_bound(plan, *interval) > int(
                plan['budget'].get('output_reserve', plan['budget'].get('request_bound', 0)))):
        return ('context.split',)
    return (route,)


def response(view, call_id):
    from .model_transport import read_provider_delivery, provider_response_content
    from edara.llm.client import parse_json_response
    call = view.get('model_calls', call_id)
    if call is None or call['phase'] != 'received':
        raise StateStoreError('List result requires its saved, unconsumed response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    raw, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
    payload, _ = parse_json_response(provider_response_content(raw))
    return payload


def result(view, ref, plan, route, call_id):
    from .context_management import RESULT_SCHEMA
    from .model_transport import ProviderOutputTruncated, ProviderOutputEmpty
    from .output_feedback import ModelOutputError
    if route not in routes(view, ref, plan):
        raise StateStoreError('List management route is not executable.')
    pending, _ = frontier(view, ref, plan)
    interval, attempt, _ = next_work(view, ref, plan)
    children, diagnostic, feedback = [], None, None
    if route == 'context.split':
        children = [list(child) for child in work.split(plan, *interval)]
        status = 'split'
        expected_call = plan['call_id'] if not records(view, ref) else None
        if call_id != expected_call:
            raise StateStoreError('Task split cannot consume another batch response.')
    else:
        call = view.get('model_calls', call_id)
        if call is None or call['phase'] != 'received':
            raise StateStoreError('List batch lacks its saved response.')
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if request['operation_id'] != operation(plan, interval, attempt):
            raise StateStoreError('List response belongs to another frozen partition.')
        try:
            payload = work.validate_payload(plan, *interval, response(view, call_id))
            work.validate_fields(plan, *interval, payload)
            _, _, previous = next_work(view, ref, plan)
            if previous is not None and previous['feedback'] is not None:
                prior = previous['feedback']
                if prior['field'] is not None and any(
                        int(i) >= len(payload[prior['field']]) or payload[prior['field']][int(i)] != item
                        for i, item in prior['accepted'].items()):
                    raise ModelOutputError('Batch correction changed an already accepted item.',
                        field=prior['field'], accepted=prior['accepted'], errors=prior['errors'])
            status = 'completed'
        except ProviderOutputTruncated as error:
            status, diagnostic = 'truncated', str(error)
        except (ModelOutputError, ProviderOutputEmpty, ValueError) as error:
            status, diagnostic = 'invalid', str(error)
            feedback = dict(field=getattr(error, 'field', None), accepted=getattr(error, 'accepted', {}),
                            errors=getattr(error, 'errors', {'response': str(error)}))
    return dict(schema_version=RESULT_SCHEMA, state_ref=view.state_ref.as_dict(), plan_ref=ref.as_dict(),
        mode=ROUTES[route], status='completed' if status == 'completed' and len(pending) == 1 else 'in_progress',
        sequence=len(records(view, ref)), call_id=call_id, diagnostic=diagnostic,
        partition=list(interval), batch_id=work.batch_id(plan, *interval),
        work_ids=work.work(plan)['work_ids'][interval[0]:interval[1]],
        batch_status=status, children=children, feedback=feedback)


def execute(loop, turn, ref, plan):
    from .call_journal import ModelCallJournal
    from .research_memory import ContextBudgetExceeded
    from .output_feedback import ModelOutputError
    view = loop.store.view()
    route = turn['selected_action']['capability_id']
    journal = ModelCallJournal(loop.store)
    if route == 'context.split':
        call_id = plan['call_id'] if not records(view, ref) else None
    else:
        interval, attempt, _ = next_work(view, ref, plan)
        model = next(m for m in loop.model_ports if m.role == plan['role'])
        prepared = view.read_object(ObjectRef.parse(plan['prepared_ref']))
        model.bind_execution(prepared['invocation']['invocation_id'])
        op = operation(plan, interval, attempt)
        existing = journal.find_operation(op)
        captured = (view.read_object(ObjectRef.parse(view.read_object(ObjectRef.parse(existing['request_ref']))['context_ref']))
                    if existing is not None else request_context(view, ref, plan, route))
        try:
            from .research_memory import context_query
            model.call(system=captured['messages'][0]['content'], prompt=context_query(captured),
                       _operation=op, _captured=captured)
        except ContextBudgetExceeded as error:
            if error.management.get('cause') != 'output_truncated':
                raise
        except ModelOutputError:
            pass
        call_id = journal.latest(journal.find_operation(op)['call_id'])['call_id']
    view = loop.store.view()
    row = result(view, ref, plan, route, call_id)
    value = loop.store.put_object('context_management', row)
    updates = [StateUpdate('context_management', value.sha256, value),
               StateUpdate('turn_outcomes', turn['turn_id'], value)]
    if row['status'] == 'completed':
        updates.append(StateUpdate('context_resolutions', ref.sha256, value))
    # Valid responses stay received until the original scientific transaction.
    # Truncation/invalid attempts are consumed here and cannot be silently reused.
    if call_id is not None and row['batch_status'] != 'completed':
        return journal.commit_science([call_id], updates, expected_head=view.state_ref, audit_refs=(ref,))
    return loop.store.commit(view.state_ref, CommitBatch(tuple(updates), audit_refs=(ref,), reason='context_list_work'))


def validate_request(view, request, captured):
    operation_id = request['operation_id']
    if ':list:' not in operation_id:
        return False
    # A compacted invocation can leave a resolved parent plan with the same
    # operation prefix as the new unfinished list plan.  Resolved plans remain
    # part of the immutable history, but cannot own a new list request.
    matches = [(ref, view.read_object(ref)) for _, ref in view.references('context_plans')
               if view.reference('context_resolutions', ref.sha256) is None
               and operation_id.startswith(view.read_object(ref)['operation_id'] + ':list:')]
    if len(matches) != 1:
        raise StateStoreError('List request lacks its unique parent context plan.')
    ref, plan = matches[0]
    next_item = next_work(view, ref, plan)
    if next_item is None:
        raise StateStoreError('List request cannot repeat completed work.')
    interval, attempt, _ = next_item
    turns = [view.read_object(r) for key, r in view.references('turn_decisions')
             if view.reference('turn_outcomes', key) is None
             and view.read_object(r)['selected_action']['action_type'] == 'context_management']
    if len(turns) != 1:
        raise StateStoreError('List request requires its Policy management decision.')
    route = turns[0]['selected_action']['capability_id']
    if (route not in routes(view, ref, plan) or route == 'context.split'
            or operation_id != operation(plan, interval, attempt)
            or captured != request_context(view, ref, plan, route)):
        raise StateStoreError('List request changed its frozen materials, order or shared constraints.')
    return True


def validate_transition(view, batch, update):
    row = view.read_object(update.value)
    ref = ObjectRef.parse(row['plan_ref'])
    if view.reference('context_plans', ref.sha256) != ref:
        raise StateStoreError('List result has no committed parent plan.')
    plan = view.read_object(ref)
    outcomes = [u for u in batch.updates if u.collection == 'turn_outcomes']
    if len(outcomes) != 1 or outcomes[0].value != update.value:
        raise StateStoreError('List result requires its single Policy outcome.')
    turn = view.get('turn_decisions', outcomes[0].key)
    if turn is None or turn['selected_action']['action_type'] != 'context_management':
        raise StateStoreError('List result lacks its management decision.')
    if row != result(view, ref, plan, turn['selected_action']['capability_id'], row['call_id']):
        raise StateStoreError('List result differs from its frozen work or original response.')
    consumed = [u for u in batch.updates if u.collection == 'model_calls']
    expected = int(row['call_id'] is not None and row['batch_status'] != 'completed')
    if len(consumed) != expected or any(u.key != row['call_id'] or view.read_object(u.value)['phase'] != 'committed' for u in consumed):
        raise StateStoreError('List work consumed the wrong response or consumed successful science early.')
    resolutions = [u for u in batch.updates if u.collection == 'context_resolutions']
    summary_updates = [u for u in batch.updates if u.collection == 'run_summaries']
    if (len(resolutions) != int(row['status'] == 'completed')
            or any(u.key != ref.sha256 or u.value != update.value for u in resolutions)
            or len(batch.updates) - len(summary_updates) != 2 + len(consumed) + len(resolutions)):
        raise StateStoreError('List completion requires exact full coverage and atomic release.')


def resolved_calls(view, operation_id, prompt):
    matches = [(ref, view.read_object(ref)) for key, ref in view.references('context_plans')
               if view.read_object(ref)['operation_id'] == operation_id and records(view, ref)]
    if not matches:
        return None
    if len(matches) != 1:
        raise StateStoreError('Scientific operation has ambiguous list management.')
    ref, plan = matches[0]
    pending, completed = frontier(view, ref, plan)
    if pending or view.reference('context_resolutions', ref.sha256) is None or plan['prompt'] != prompt:
        raise StateStoreError('Scientific list reduction requires all original work to complete.')
    rows = []
    for entry in completed:
        call = view.get('model_calls', entry['call_id'])
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        from .research_memory import context_query
        body = json.loads(context_query(view.read_object(ObjectRef.parse(request['context_ref']))))
        rows.append((body, request))
    return rows
