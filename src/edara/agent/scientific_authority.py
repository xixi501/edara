"""Prospective activation; historical preparation authorizations remain unchanged."""
from .store_v2 import ObjectCodec, StateRef, StateStoreError, StateUpdate, CommitBatch
from .skill_contracts import build_skill_spec

SCHEMA = 'edara.scientific-feasibility-authorization/v1'
CAPABILITIES = ('science.define', 'science.review')


def specs(*, rubrics=False, current_sources=False, stage_aware=False):
    return [build_skill_spec(skill_id='skill.' + cap, skill_version=('v4' if stage_aware else 'v3' if current_sources else 'v2') if rubrics else 'v1', capability_id=cap,
        input_schema={'input_sha256':'sha256', 'definition_sha256':'sha256'},
        output_schema={'record_sha256':'sha256', 'passed':'boolean'},
        required_permissions=['filesystem_read','filesystem_write','model_calls'],
        evidence_requirement='independent_evaluator',
        failure_classes=['gate_rejected','harness_failure','plan_error','budget_exhausted'],
        idempotency='content_hash', compensation_action=None) for cap in CAPABILITIES]


def current_source_request(view, invocation_id):
    prepared = view.get('skill_invocations', invocation_id)
    return (prepared is not None and prepared['invocation']['capability_id'] in CAPABILITIES
            and prepared['skill_spec']['skill_version'] in {'v3','v4'})


def enabled(view):
    root = view.get('task', 'root')
    return (view.get('scientific_feasibility_authorization','current') is not None
            or set(CAPABILITIES) <= set((root or {}).get('allowed_capabilities', [])))


def validate(value):
    from .resources import exact, string
    exact(value, {'schema_version','source_state_ref','authorization','created_at','skill_specs'}, 'science authorization')
    if value['schema_version'] != SCHEMA or value['skill_specs'] != specs():
        raise StateStoreError('Scientific feasibility authorization differs from its capability pack.')
    StateRef.parse(value['source_state_ref'])
    string(value['authorization'], 'authorization')
    from .contracts import _created_at
    _created_at(value['created_at'], 'authorization time')
    return value


CODEC = ObjectCodec('scientific_feasibility_authorization', SCHEMA, validate, 'artifact_json')


def activate(store, *, expected, authorization, created_at):
    from .task_state import read_task_root
    view = store.view()
    if view.state_ref != expected or enabled(view):
        raise StateStoreError('Scientific activation is stale or already present.')
    control = view.get('run_control','current')
    if control is None or control['status'] != 'paused':
        raise StateStoreError('Scientific activation requires a settled pause.')
    from .preparation_revision import _safe_model_boundary
    from .turn_state import pending_turn
    if pending_turn(view) is not None:raise StateStoreError('Scientific activation requires an idle decision boundary.')
    _safe_model_boundary(view)
    root = read_task_root(view)
    if any(not root['permission_ceiling'].get(p) for s in specs() for p in s['required_permissions']):
        raise StateStoreError('Scientific activation cannot expand permissions.')
    value = validate(dict(schema_version=SCHEMA, source_state_ref=expected.as_dict(),
        authorization=authorization, created_at=created_at, skill_specs=specs()))
    ref = store.put_object('scientific_feasibility_authorization', value)
    store.commit(expected, CommitBatch((StateUpdate('scientific_feasibility_authorization','current',ref),),
        audit_refs=(ref,), reason='scientific_feasibility_enabled'))
    return ref


def validate_transition(view, batch):
    entries = [u for u in batch.updates if u.collection == 'scientific_feasibility_authorization']
    for update in entries:
        value = validate(view.read_object(update.value))
        from .preparation_revision import _safe_model_boundary
        from .turn_state import pending_turn
        if pending_turn(view) is not None:raise StateStoreError('Scientific activation requires an idle decision boundary.')
        _safe_model_boundary(view)
        if (len(entries) != 1 or len(batch.updates) != 1 or enabled(view) or update.key != 'current'
                or StateRef.parse(value['source_state_ref']) != view.state_ref
                or view.get('run_control','current')['status'] != 'paused'):
            raise StateStoreError('Scientific authorization must be prospective and append-only.')
        from .task_state import read_task_root
        if any(not read_task_root(view)['permission_ceiling'].get(p)
               for s in specs() for p in s['required_permissions']):
            raise StateStoreError('Scientific authorization expands original permissions.')
