"""Prospective, exact-state work and per-request recovery extensions."""
import hashlib
import json
from pathlib import Path
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest, canonical_bytes

WORK = 'work_continuations'
RECOVERY = 'recovery_extensions'
SCHEMA = 'edara.work-continuation/v1'
RECOVERY_SCHEMA = 'edara.recovery-extension/v1'
STREAM_RECOVERY_SCHEMA = 'edara.recovery-extension/v2'
DEADLINE_RECOVERY_SCHEMA = 'edara.recovery-extension/v3'
METRICS = ('steps', 'executor_calls', 'network_requests', 'download_bytes')


def effective_limits(view, config):
    limits = dict(config['limits'])
    for _, ref in view.references(WORK):
        row = view.read_object(ref)
        for k, v in row['after'].items():
            limits[k] = max(limits[k], v)
    return dict(config, limits=limits)


def _config(view):
    from .task_state import read_task_root
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))


def budget_evidence(view):
    from .campaign_budget import read_campaign_report
    from .store_v2 import _checked_path
    binding = _config(view)['campaign']
    report = read_campaign_report(binding)
    root = Path(binding['directory'])
    raw = _checked_path(root / (binding['bucket'] + '.json')).read_bytes()
    receipt = json.loads(raw)
    if receipt['totals']['charged_cost_microusd'] != report['charged_cost_microusd']:
        raise StateStoreError('Campaign changed during continuation preflight.')
    manifest_utf8 = _checked_path(root / 'campaign.json').read_text(encoding='utf-8')
    result = dict(binding=binding, manifest_utf8=manifest_utf8,
                  receipt_utf8=raw.decode('utf-8'), receipt_sha256=hashlib.sha256(raw).hexdigest())
    if receipt['policy']['max_cost_microusd'] != json.loads(manifest_utf8)['policy']['max_cost_microusd']:
        from .campaign_budget import _effective_campaign, _authority_read
        files = {}
        def reader(name):
            value = _authority_read(root, name, optional=True)
            files[name] = None if value is None else value.decode('utf-8')
            return value
        _effective_campaign(root, json.loads(manifest_utf8), binding, receipt, authority_reader=reader)
        result['policy_files'] = files
    return result


def check_money(view, evidence, needed):
    from edara.llm.budget import validate_budget_receipt
    binding = _config(view)['campaign']
    if (evidence['binding'] != binding
            or hashlib.sha256(evidence['manifest_utf8'].encode()).hexdigest() != binding['manifest_sha256']
            or hashlib.sha256(evidence['receipt_utf8'].encode()).hexdigest() != evidence['receipt_sha256']):
        raise StateStoreError('Continuation campaign identity differs.')
    receipt = json.loads(evidence['receipt_utf8']); validate_budget_receipt(receipt)
    ceiling = json.loads(evidence['manifest_utf8'])['policy']['max_cost_microusd']
    if receipt['policy']['max_cost_microusd'] != ceiling:
        from .campaign_budget import _effective_campaign
        files = evidence.get('policy_files', {})
        def reader(name):
            value = files.get(name)
            return None if value is None else value.encode('utf-8')
        policy, _ = _effective_campaign(Path(binding['directory']),
            json.loads(evidence['manifest_utf8']), binding, receipt, authority_reader=reader)
        ceiling = policy['max_cost_microusd']
    remaining = ceiling - receipt['totals']['charged_cost_microusd']
    if type(needed) is not int or needed < 0 or needed > remaining:
        raise StateStoreError('Next work exceeds remaining campaign money.')
    return dict(max_cost_microusd=ceiling, remaining_microusd=remaining,
                next_cost_upper_microusd=needed, receipt_sha256=evidence['receipt_sha256'])


def work_facts(view, task):
    from .run_control import control_config, run_usage
    if (set(task) != {'description', 'source_refs', 'required', 'cost_upper_microusd'}
            or not isinstance(task['description'], str) or not task['description'].strip()
            or not task['source_refs'] or set(task['required']) != set(METRICS)
            or any(type(v) is not int or v < 0 for v in task['required'].values())
            or not any(task['required'].values())):
        raise StateStoreError('Continuation requires a concrete source-bound next work segment.')
    for ref in task['source_refs']:
        ref = ObjectRef.parse(ref)
        if ref.run_id != view.state_ref.run_id:
            raise StateStoreError('Continuation work source belongs to another run.')
        if ref.kind == 'run_capsule': view.read_blob(ref)
        else: view.read_object(ref)
    before = control_config(view)['limits']; usage = run_usage(view)
    used = {k: usage[k] for k in METRICS}
    after = {k: max(v, used[k.removeprefix('max_')] + task['required'][k.removeprefix('max_')])
             for k, v in before.items()}
    return dict(before=before, after=after, used=used, next_task=task)


def preview(view, task):
    facts = work_facts(view, task)
    return dict(source_state_ref=view.state_ref.as_dict(), **facts,
                money=check_money(view, budget_evidence(view), task['cost_upper_microusd']))


def _paused(view, expected):
    if view.state_ref != StateRef.parse(expected) or view.get('run_control', 'current')['status'] != 'paused':
        raise StateStoreError('Continuation requires the exact paused StateRef.')


def _commit(store, collection, schema, facts, evidence, reason, created_at):
    from .task_state import CAPSULE_SCHEMA
    evidence_ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(evidence))
    row = dict(schema_version=schema, source_state_ref=store.head().as_dict(), **facts,
               budget_evidence_ref=evidence_ref.as_dict(), reason=reason, created_at=created_at)
    key = collection + '-' + digest(row)
    ref = store.put_object('work_continuation', row)
    audit_refs = (evidence_ref, ref)
    if schema == STREAM_RECOVERY_SCHEMA:
        audit_refs += (ObjectRef.parse(facts['replacement_request_ref']),)
    store.commit(store.head(), CommitBatch((StateUpdate(collection, key, ref),),
        audit_refs=audit_refs, reason=collection + '_authorized'))
    return row


def apply(store, plan, *, reason, created_at):
    view = store.view(); _paused(view, plan['source_state_ref'])
    facts = work_facts(view, plan['next_task'])
    if any(plan[k] != v for k, v in facts.items()) or facts['before'] == facts['after']:
        raise StateStoreError('Continuation must add only the missing next work allowance.')
    evidence = budget_evidence(view)
    money = check_money(view, evidence, plan['next_task']['cost_upper_microusd'])
    if money != plan['money']:
        raise StateStoreError('Continuation monetary preflight changed.')
    return _commit(store, WORK, SCHEMA, dict(**facts, money=money), evidence, reason, created_at)


def request_cost(view, call):
    from .run_control import authorized_models, output_reservation
    from .model_budget_state import read_model_authorization
    from edara.llm.budget import _priced_microusd
    req = view.read_object(ObjectRef.parse(call['request_ref']))
    ctx = view.read_object(ObjectRef.parse(req['context_ref']))
    limits = authorized_models(read_model_authorization(view))[ctx['role']]
    price = next(p for p in _config(view)['billing_policy']['pricing']
                 if p['base_url'] == limits['base_url'] and p['model'] == req['model_identity']['model_id'])
    from .review_cycle import for_call as cycle_call
    cycle = cycle_call(view, call)
    bound = limits['request_input_token_bound'] if cycle is None else cycle['input_bound']
    return (_priced_microusd(bound, price['input_microusd_per_million_tokens'])
            + _priced_microusd(output_reservation(req), price['output_microusd_per_million_tokens']))


def recovery_delay(view, old, index):
    from .review_cycle import for_call as cycle_call
    cycle = cycle_call(view, old)
    if cycle:
        from .review_cycle import transport_allowed
        return 30 if transport_allowed(view, old, index, cycle) else None
    from .proposal_delivery_admission import transport_allowance
    allowed = transport_allowance(view, old, index)
    if allowed is None:
        from .preparation_delivery import transport_allowance as preparation_allowance
        allowed = preparation_allowance(view,old,index)
    if allowed is not None:
        from .model_recovery import policy
        configured = policy(view)
        return configured['retry_delays_seconds'][0] if allowed and configured is not None else None
    from .review_handoff import for_call
    if for_call(view, old):
        return None  # This authorization permits one actual send, never a replacement.
    from .model_recovery import policy
    configured = policy(view)
    if configured is None: return None
    delays = configured['retry_delays_seconds']
    if index <= len(delays): return delays[index - 1]
    for _, ref in view.references(RECOVERY):
        row = view.read_object(ref)
        if row['previous_ref'] == view.reference('model_calls', old['call_id']).as_dict() and row['replacement_index'] == index:
            return row['delay_seconds']
    return None


def stream_request(view, old, diagnostic):
    """Only delivery changes; the failed scientific request remains immutable."""
    from .call_journal import REQUEST_SCHEMA
    request = view.read_object(ObjectRef.parse(old['request_ref']))
    if (request['schema_version'] != REQUEST_SCHEMA
            or request['parameters']['request_options'].get('stream') not in (None, False)
            or diagnostic.get('status') != 'interrupted'
            or diagnostic.get('phase') != 'response_headers'
            or diagnostic.get('http_status') is not None
            or diagnostic.get('received_bytes') != 0
            or diagnostic.get('model_request_write_started') is not True):
        raise StateStoreError('Streaming recovery requires a captured non-streaming header timeout.')
    parameters = dict(request['parameters'], request_options=dict(request['parameters']['request_options'], stream=True))
    return dict(request, parameters=parameters)


def replacement_request(view, old, index):
    for _, ref in view.references(RECOVERY):
        row = view.read_object(ref)
        if (row['schema_version'] == STREAM_RECOVERY_SCHEMA
                and row['previous_ref'] == view.reference('model_calls', old['call_id']).as_dict()
                and row['replacement_index'] == index):
            return row['replacement_request_ref'], view.read_linked_object(ref, 'replacement_request_ref')
    return old['request_ref'], view.read_object(ObjectRef.parse(old['request_ref']))


def permits_stream_options(view, request, configured_options):
    """A per-call grant never changes the client's defaults for later work."""
    for _, ref in view.references(RECOVERY):
        row = view.read_object(ref)
        if row['schema_version'] != STREAM_RECOVERY_SCHEMA:
            continue
        if view.read_linked_object(ref, 'replacement_request_ref') == request:
            original = view.read_object(ObjectRef.parse(row['request_ref']))
            return configured_options == original['parameters']['request_options']
    return False


def extended_response_timeout(view, old, diagnostic):
    """One bounded backoff for a proven streaming total-deadline interruption."""
    request = view.read_object(ObjectRef.parse(old['request_ref']))
    timeout = diagnostic.get('timeout_seconds')
    if (request['parameters']['request_options'].get('stream') is not True
            or diagnostic.get('status') != 'interrupted' or diagnostic.get('phase') != 'body'
            or diagnostic.get('http_status') != 200 or diagnostic.get('received_bytes', 0) <= 0
            or diagnostic.get('model_request_write_started') is not True
            or type(timeout) not in (int, float) or not 0 < timeout <= 1800
            or diagnostic.get('elapsed_seconds', 0) < timeout
            or not any(e.get('type') == 'TimeoutError' for e in diagnostic.get('errors', []))):
        raise StateStoreError('Deadline recovery requires a captured streaming total-deadline timeout at most 1800 seconds.')
    return timeout * 2


def response_timeout(view, call, default):
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    prepared=view.get('skill_invocations',request['operation_id'].split(':model:',1)[0])
    if prepared is not None and prepared['invocation']['capability_id'] in {'science.review','science.clarify','science.adjudicate'}:
        return 900
    from .review_cycle import for_call as cycle_call
    cycle = cycle_call(view, call)
    if cycle:
        return cycle['response_timeout_seconds']
    from .review_handoff import for_call
    grant = for_call(view, call)
    if grant:
        return grant['response_timeout_seconds']
    retry = call.get('retry', {})
    for _, ref in view.references(RECOVERY):
        row = view.read_object(ref)
        if (row['schema_version'] == DEADLINE_RECOVERY_SCHEMA
                and row['previous_ref'] == retry.get('previous_ref')
                and row['replacement_index'] == retry.get('index')
                and row['request_ref'] == call['request_ref']):
            return row['response_timeout_seconds']
    return default


def extend_recovery(store, call_id, *, expected_state_ref, reason, created_at, stream=False, double_response_timeout=False):
    import time
    from . import model_recovery as recovery
    view = store.view(); _paused(view, expected_state_ref)
    old = recovery.latest_call(view, call_id)
    index = old.get('retry', {}).get('index', 0) + 1
    if stream and double_response_timeout:
        raise StateStoreError('Choose one delivery recovery strategy.')
    if (stream or double_response_timeout) and old['call_id'] != call_id:
        raise StateStoreError('Delivery recovery requires the exact latest call identity.')
    if old['phase'] != 'dispatched' or recovery.policy(view) is None or recovery_delay(view, old, index) is not None:
        raise StateStoreError('Recovery extension requires one exhausted unresolved request chain.')
    diagnostic, ended, classification = recovery._diagnostic(store, old, reason=reason, clock=time.time)
    if classification != 'eligible':
        raise StateStoreError('Recovery extension requires eligible transport evidence: ' + classification)
    changed_request = stream_request(view, old, diagnostic) if stream else None
    timeout = extended_response_timeout(view, old, diagnostic) if double_response_timeout else None
    recovery._preflight_replacement(view, old)
    evidence = budget_evidence(view); money = check_money(view, evidence, request_cost(view, old))
    if view.reference('model_interruptions', old['call_id']) is None:
        recovery._record_interruption(store, diagnostic, ended)
    view = store.view()
    facts = dict(previous_ref=view.reference('model_calls', old['call_id']).as_dict(),
                 request_ref=old['request_ref'], interruption_ref=view.reference('model_interruptions', old['call_id']).as_dict(),
                 replacement_index=index, delay_seconds=30, money=money)
    schema = RECOVERY_SCHEMA
    if changed_request is not None:
        schema = STREAM_RECOVERY_SCHEMA
        facts['replacement_request_ref'] = store.put_object('model_request', changed_request).as_dict()
    if timeout is not None:
        schema = DEADLINE_RECOVERY_SCHEMA
        facts['response_timeout_seconds'] = timeout
    return _commit(store, RECOVERY, schema, facts, evidence, reason, created_at)


def validate(row):
    common = {'schema_version', 'source_state_ref', 'budget_evidence_ref', 'reason', 'created_at', 'money'}
    extra = ({'before', 'after', 'used', 'next_task'} if row.get('schema_version') == SCHEMA else
             {'previous_ref', 'request_ref', 'interruption_ref', 'replacement_index', 'delay_seconds'})
    if row.get('schema_version') == STREAM_RECOVERY_SCHEMA:
        extra.add('replacement_request_ref')
        ObjectRef.parse(row['replacement_request_ref'])
    if row.get('schema_version') == DEADLINE_RECOVERY_SCHEMA:
        extra.add('response_timeout_seconds')
        if type(row.get('response_timeout_seconds')) not in (int, float) or not 0 < row['response_timeout_seconds'] <= 3600:
            raise StateStoreError('Deadline recovery requires a bounded response timeout.')
    if row.get('schema_version') not in {SCHEMA, RECOVERY_SCHEMA, STREAM_RECOVERY_SCHEMA, DEADLINE_RECOVERY_SCHEMA} or set(row) != common | extra or not row['reason'] or not row['created_at']:
        raise StateStoreError('Continuation authorization fields differ.')
    StateRef.parse(row['source_state_ref']); ObjectRef.parse(row['budget_evidence_ref'])
    return row


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection not in {WORK, RECOVERY}: continue
        row = validate(view.read_object(update.value)); _paused(view, row['source_state_ref'])
        if (len(batch.updates) != 1 or view.reference(update.collection, update.key) is not None
                or update.key != update.collection + '-' + digest(row)):
            raise StateStoreError('Continuation authorization is append-only.')
        evidence = json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
        if update.collection == WORK:
            facts = work_facts(view, row['next_task']); needed = row['next_task']['cost_upper_microusd']
            if row['schema_version'] != SCHEMA or any(row[k] != v for k, v in facts.items()) or row['before'] == row['after']:
                raise StateStoreError('Continuation changed usage or granted unrelated work.')
        else:
            from . import model_recovery as recovery
            old = view.read_object(ObjectRef.parse(row['previous_ref']))
            index = old.get('retry', {}).get('index', 0) + 1
            interruption = view.read_object(ObjectRef.parse(row['interruption_ref']))
            if (row['schema_version'] not in {RECOVERY_SCHEMA, STREAM_RECOVERY_SCHEMA, DEADLINE_RECOVERY_SCHEMA} or old['phase'] != 'dispatched'
                    or recovery.policy(view) is None or recovery.latest_call(view, old['call_id']) != old
                    or row['previous_ref'] != view.reference('model_calls', old['call_id']).as_dict()
                    or row['request_ref'] != old['request_ref'] or row['replacement_index'] != index
                    or recovery_delay(view, old, index) is not None or row['delay_seconds'] != 30
                    or view.reference('model_interruptions', old['call_id']).as_dict() != row['interruption_ref']
                    or not recovery.retryable(recovery.transfer(view, interruption))):
                raise StateStoreError('Recovery extension differs from its exact unresolved predecessor.')
            if row['schema_version'] == STREAM_RECOVERY_SCHEMA:
                expected = stream_request(view, old, recovery.transfer(view, interruption))
                if view.read_object(ObjectRef.parse(row['replacement_request_ref'])) != expected:
                    raise StateStoreError('Streaming recovery changed the scientific request.')
            if row['schema_version'] == DEADLINE_RECOVERY_SCHEMA:
                expected = extended_response_timeout(view, old, recovery.transfer(view, interruption))
                if row['response_timeout_seconds'] != expected:
                    raise StateStoreError('Deadline recovery differs from its captured timeout.')
            needed = request_cost(view, old)
        if row['money'] != check_money(view, evidence, needed):
            raise StateStoreError('Continuation monetary evidence differs.')


CODECS = tuple(ObjectCodec('work_continuation', schema, validate)
               for schema in (SCHEMA, RECOVERY_SCHEMA, STREAM_RECOVERY_SCHEMA, DEADLINE_RECOVERY_SCHEMA))
