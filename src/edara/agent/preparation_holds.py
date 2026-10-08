"""Append-only admission holds for previously prepared downstream work.

A hold preserves requests, deliveries and fees. It never invents an execution
outcome; native scientific revision must retire obsolete downstream nodes.
"""
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate

SCHEMA = 'edara.preparation-admission-hold/v1'
COLLECTION = 'preparation_holds'


def validate(value):
    fields = {'schema_version','source_state_ref','invocation_id','prepared_ref','turn_id','turn_ref','blockers','call_refs'}
    if not isinstance(value,dict) or set(value)!=fields or value['schema_version']!=SCHEMA or not value['blockers']:
        raise StateStoreError('Invalid preparation admission hold.')
    StateRef.parse(value['source_state_ref'])
    for field in ('prepared_ref','turn_ref'): ObjectRef.parse(value[field])
    for ref in value['call_refs']: ObjectRef.parse(ref)
    return value


CODEC = ObjectCodec('preparation_hold',SCHEMA,validate)


def held_turns(view):
    return {view.read_object(ref)['turn_id'] for _,ref in view.references(COLLECTION)}


def held_invocations(view):
    return {key for key,_ in view.references(COLLECTION)}


def facts(view, invocation_id):
    from .preparation_planning import blockers
    from .model_recovery import active_calls
    prepared_ref=view.reference('skill_invocations',invocation_id)
    if prepared_ref is None or view.reference('executions',invocation_id) is not None:
        raise StateStoreError('Only incomplete prepared work can be held.')
    call=view.read_object(prepared_ref)['invocation']
    missing=blockers(view,call['capability_id'],call['inputs'])
    turns=[(key,ref) for key,ref in view.references('turn_invocations')
           if ref==prepared_ref and view.reference('turn_outcomes',key) is None]
    if len(turns)!=1 or not missing or view.reference(COLLECTION,invocation_id) is not None:
        raise StateStoreError('Hold requires one unheld pending turn with unmet dependencies.')
    refs=[]
    for key,row in active_calls(view):
        request=view.read_object(ObjectRef.parse(row['request_ref']))
        if not request['operation_id'].startswith(invocation_id+':'): continue
        if row['phase']=='dispatched':
            raise StateStoreError('Unknown transmission must be reconciled before an admission hold.')
        refs.append(view.reference('model_calls',key).as_dict())
    # An unsent prepared model request is safe to hold; a prepared network
    # operation is not evidence of no transmission.
    ids={view.read_object(ObjectRef.parse(ref))['call_id'] for ref in refs}
    for _,ref in view.references('network_operations'):
        row=view.read_object(ref)
        if row.get('invocation_id') in ids and row.get('phase')!='received':
            raise StateStoreError('Unresolved network transmission prevents preparation hold.')
    turn_id=turns[0][0]
    return validate(dict(schema_version=SCHEMA,source_state_ref=view.state_ref.as_dict(),
        invocation_id=invocation_id,prepared_ref=prepared_ref.as_dict(),turn_id=turn_id,
        turn_ref=view.reference('turn_decisions',turn_id).as_dict(),blockers=missing,call_refs=refs))


def reconcile(store):
    from .preparation_planning import pending_blockers
    for row in pending_blockers(store.view()):
        key=row['invocation_id']
        if key in held_invocations(store.view()): continue
        value=facts(store.view(),key)
        ref=store.put_object('preparation_hold',value)
        store.commit(store.head(),CommitBatch((StateUpdate(COLLECTION,key,ref),),
            audit_refs=(ref,),reason='prepared_work_dependency_hold'))
        return True
    return False


def validate_transition(view,batch):
    changes=[u for u in batch.updates if u.collection==COLLECTION]
    if not changes: return
    if len(changes)!=1 or len(batch.updates)!=1:
        raise StateStoreError('Preparation hold must be an isolated native admission fact.')
    update=changes[0]
    if view.read_object(update.value)!=facts(view,update.key):
        raise StateStoreError('Preparation hold differs from its exact pending work.')
