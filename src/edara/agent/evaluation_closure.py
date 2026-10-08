"""Append-only termination of a failed comparison, without erasing its charges."""
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate

COLLECTION = 'pair_evaluation_closures'
SCHEMA = 'edara.evidence-pair-evaluation-closure/v1'


def closed(view, key):
    return view.get(COLLECTION, key)


def assert_open(view, key):
    if closed(view, key) is not None:
        raise StateStoreError('Evaluation is closed; only historical replay is allowed.')


def excluded_calls(view):
    return {c['call_id'] for _, ref in view.references(COLLECTION)
            for c in view.read_object(ref)['unsent_calls']}


def known_losses(view, key):
    from .evidence_pair_evaluation import grant, RESULTS, result_key
    from .evidence_pair_ranking import select
    protocol = grant(view, key)['protocol']
    losses = []
    for context in protocol['ranking']['contexts']:
        scores = {}; complete = True
        for i, batch in enumerate(protocol['ranking']['batches']):
            if batch['context_id'] != context['context_id']:
                continue
            result = view.get(RESULTS, result_key(key, 'score', i))
            if result is None:
                complete = False; break
            scores.update(result['value'])
        if not complete:
            continue
        chosen = select(context, scores)
        for label in protocol['known_labels'][context['context_id']]:
            if label['status'] == 'accepted' and label['statement_sha256'] not in chosen:
                losses.append(dict(context_id=context['context_id'], label=label, selected=chosen))
    return losses


def snapshot(view, key):
    from .evidence_pair_evaluation import GRANTS, grant
    grant(view, key)
    if view.get('run_control', 'current')['status'] != 'paused':
        raise StateStoreError('Evaluation closure requires a paused research run.')
    calls = []; unsent = []
    for call_id, ref in view.references('model_calls'):
        call = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if not request['operation_id'].startswith('pair-eval-' + key + ':'):
            continue
        calls.append(ref.as_dict())
        if call['phase'] == 'committed':
            continue
        recovery = view.get('connection_recovery', call_id)
        if (call['phase'] != 'prepared' or call['response_ref'] is not None
                or recovery is None or recovery['attempts'] != 0
                or recovery['phase'] != 'waiting' or recovery['first_failure_at'] is not None
                or any(view.read_object(r)['invocation_id'] == call_id
                       for _, r in view.references('network_operations'))):
            raise StateStoreError('Evaluation closure requires committed or proven unsent calls.')
        unsent.append(dict(call_id=call_id, call_ref=ref.as_dict(), request_ref=call['request_ref'],
                           recovery_ref=view.reference('connection_recovery', call_id).as_dict(),
                           reservation_id=recovery['reservation_id']))
    losses = known_losses(view, key)
    if not losses:
        raise StateStoreError('Evaluation closure requires a complete-context known accepted loss.')
    return dict(grant_ref=view.reference(GRANTS, key).as_dict(), calls=calls,
                unsent_calls=unsent, known_losses=losses)


def validate(value):
    if (set(value) != {'schema_version', 'evaluation_id', 'source_state_ref', 'grant_ref', 'calls',
                      'unsent_calls', 'known_losses', 'reason', 'created_at'}
            or value['schema_version'] != SCHEMA or not value['reason'] or not value['created_at']):
        raise StateStoreError('Evaluation closure fields differ.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['grant_ref'])
    return value


def close(store, key, *, expected_state_ref, reason, created_at):
    view = store.view()
    if view.state_ref != StateRef.parse(expected_state_ref):
        raise StateStoreError('Evaluation closure source state changed.')
    prior = closed(view, key)
    if prior is not None:
        return prior
    facts = snapshot(view, key)
    for row in facts['unsent_calls']:
        if any((store.run_dir / 'control' / 'model_transfers').glob(row['call_id'] + '*.json')):
            raise StateStoreError('Unsent evaluation has transport evidence; diagnose before closure.')
    value = dict(schema_version=SCHEMA, evaluation_id=key, source_state_ref=view.state_ref.as_dict(),
                 **facts, reason=reason, created_at=created_at)
    ref = store.put_object('pair_evaluation_closure', value)
    store.commit(view.state_ref, CommitBatch((StateUpdate(COLLECTION, key, ref),),
                 audit_refs=(ref,), reason='failed_pair_evaluation_closed'))
    return value


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection == COLLECTION:
            row = validate(view.read_object(update.value))
            if (len(batch.updates) != 1 or closed(view, update.key) is not None
                    or row['evaluation_id'] != update.key or row['source_state_ref'] != view.state_ref.as_dict()
                    or any(row[k] != v for k, v in snapshot(view, update.key).items())):
                raise StateStoreError('Evaluation closure must append exact paused facts once.')
        elif update.collection in {'model_calls', 'network_operations'} and view.references(COLLECTION):
            value = view.read_object(update.value)
            call = value if update.collection == 'model_calls' else view.get('model_calls', value['invocation_id'])
            if call is None:
                continue
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            for key, _ in view.references(COLLECTION):
                if request['operation_id'].startswith('pair-eval-' + key + ':'):
                    raise StateStoreError('Closed evaluation cannot prepare, dispatch or consume new work.')


CODECS = (ObjectCodec('pair_evaluation_closure', SCHEMA, validate),)
