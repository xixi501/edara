"""Explicit, append-only activation of native preparation capabilities."""
from copy import deepcopy
from .store_v2 import CommitBatch, ObjectCodec, StateRef, StateStoreError, StateUpdate, digest
from .skill_contracts import build_skill_spec

SCHEMA = 'edara.preparation-authorization/v1'
CAPABILITIES = tuple('preparation.' + x for x in ('acquire', 'environment', 'generate', 'review', 'run', 'verify'))
CONTRACT = 'native-preparation/v1'


def specs(*, version='v1', environment_version=None):
    if version not in {'v1','v2'}:
        raise StateStoreError('Unknown preparation capability version.')
    if environment_version not in {None,'v3'} or environment_version=='v3' and version!='v2':
        raise StateStoreError('Environment v3 requires preparation workspace v2.')
    result = []
    for capability in CAPABILITIES:
        permissions = ['filesystem_read', 'filesystem_write']
        if capability in {'preparation.generate', 'preparation.review'}:
            permissions.append('model_calls')
        if capability in {'preparation.run', 'preparation.verify', 'preparation.environment'}:
            permissions.append('external_execution')
        if capability in {'preparation.acquire', 'preparation.environment'}:
            permissions.append('network')
        result.append(build_skill_spec(skill_id='skill.' + capability,
            skill_version=environment_version if capability=='preparation.environment' and environment_version else version,
            capability_id=capability, input_schema={'spec_sha256': 'sha256', 'previous_sha256': 'sha256'},
            output_schema={'spec_sha256': 'sha256', 'record_sha256': 'sha256', 'passed': 'boolean'},
            required_permissions=permissions, evidence_requirement='independent_evaluator',
            failure_classes=['gate_rejected', 'harness_failure', 'plan_error'],
            idempotency='content_hash', compensation_action=None))
    return sorted(result, key=lambda x: x['capability_id'])


def validate(value):
    from .resources import exact, string
    exact(value, {'schema_version', 'contract', 'source_state_ref', 'skill_specs',
                  'authorization', 'created_at', 'package_sources', 'auto_resume_resources'}, 'preparation authorization')
    if value['schema_version'] != SCHEMA or value['contract'] != CONTRACT or value['skill_specs'] != specs():
        raise StateStoreError('Preparation authorization differs from the registered capability pack.')
    StateRef.parse(value['source_state_ref'])
    string(value['authorization'], 'preparation.authorization')
    if type(value['auto_resume_resources']) is not bool:
        raise StateStoreError('Resource continuation permission must be explicit.')
    if (not isinstance(value['package_sources'], dict) or not value['package_sources']
            or any(not isinstance(v, str) or len(v) != 64 for v in value['package_sources'].values())):
        raise StateStoreError('Preparation activation requires exact implementation sources.')
    return value


CODEC = ObjectCodec('preparation_authorization', SCHEMA, validate, 'artifact_json')


def current(view):
    value = view.get('preparation_authorization', 'current')
    if value is not None:
        return validate(value)
    from .preparation_workspace import effective
    if effective(view) is None:
        return None
    from .task_state import read_task_root
    root=read_task_root(view)
    if not set(CAPABILITIES)<=set(root['allowed_capabilities']):
        raise StateStoreError('Workspace configuration lacks its original preparation capability authorization.')
    return dict(contract='native-preparation/v2',created_at=root['created_at'],auto_resume_resources=False,
                skill_specs=specs(version='v2'))


def capabilities(view):
    from .task_state import read_task_root
    root = read_task_root(view)
    from .scientific_authority import enabled, CAPABILITIES as SCIENCE_CAPABILITIES
    from .scientific_dialogue import enabled as dialogue_enabled, CAPABILITIES as DIALOGUE_CAPABILITIES
    return ((set(DIALOGUE_CAPABILITIES) if dialogue_enabled(view) else set()) | set(root['allowed_capabilities']) | (set(CAPABILITIES) if current(view) is not None else set())
            | (set(SCIENCE_CAPABILITIES) if enabled(view) else set()))


def preview(view, *, sources, authorization, created_at, auto_resume_resources=False):
    from .task_state import read_task_root
    control = view.get('run_control', 'current')
    if control is None or control['status'] != 'paused':
        raise StateStoreError('Preparation activation requires an exact paused state.')
    root = read_task_root(view)
    if any(not root['permission_ceiling'].get(p) for s in specs() for p in s['required_permissions']):
        raise StateStoreError('Preparation activation cannot expand the original permission ceiling.')
    return validate(dict(schema_version=SCHEMA, contract=CONTRACT, source_state_ref=view.state_ref.as_dict(),
        skill_specs=specs(), authorization=authorization, created_at=created_at, package_sources=sources,
        auto_resume_resources=auto_resume_resources))


def apply(store, value, *, expected_state_ref, all_specs):
    from .resume_state import SCHEMA_V2, CONTINUATION_CONTRACT
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    value = validate(value)
    view = store.view()
    prior = current(view)
    if prior == value:
        return view.reference('preparation_authorization', 'current')
    if StateRef.parse(expected_state_ref) != view.state_ref or StateRef.parse(value['source_state_ref']) != view.state_ref:
        raise StateStoreError('Preparation enable preview is stale.')
    if preview(view, sources=value['package_sources'], authorization=value['authorization'],
               created_at=value['created_at'], auto_resume_resources=value['auto_resume_resources']) != value:
        raise StateStoreError('Preparation enable preview changed.')
    if prior is not None:
        raise StateStoreError('Preparation is already enabled; use ordinary source implementation binding.')
    ref = store.put_object('preparation_authorization', value)
    allowed = capabilities(view) | set(CAPABILITIES)
    selected = sorted((s for s in all_specs if s['capability_id'] in allowed), key=lambda s:s['capability_id'])
    if [s for s in selected if s['capability_id'] in CAPABILITIES] != specs():
        raise StateStoreError('Runtime registry lacks the registered preparation pack.')
    binding = dict(schema_version=SCHEMA_V2, source_state_ref=view.state_ref.as_dict(),
        package_sources=value['package_sources'], skill_specs=selected, created_at=value['created_at'],
        continuation_contract=CONTINUATION_CONTRACT, proposal_consumer='proposal-evidence-routing/v2')
    binding_ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(binding))
    store.commit(view.state_ref, CommitBatch((StateUpdate('preparation_authorization','current',ref),
        StateUpdate('resume_implementation','current',binding_ref)), audit_refs=(ref,binding_ref),
        reason='preparation_enabled'))
    return ref


def validate_transition(view, batch):
    entries = [u for u in batch.updates if u.collection == 'preparation_authorization']
    for u in entries:
        value = validate(view.read_object(u.value))
        if (u.key != 'current' or current(view) is not None or len(entries) != 1
                or value != preview(view,sources=value['package_sources'], authorization=value['authorization'],
                                    created_at=value['created_at'], auto_resume_resources=value['auto_resume_resources'])):
            raise StateStoreError('Preparation activation is stale or repeated.')
        paired = [r for r in batch.updates if r.collection == 'resume_implementation' and r.key == 'current']
        if len(paired) != 1:
            raise StateStoreError('Preparation authorization and implementation must commit together.')
        import json
        binding = json.loads(view.read_blob(paired[0].value))
        if (binding['package_sources'] != value['package_sources']
                or [s for s in binding['skill_specs'] if s['capability_id'] in CAPABILITIES] != value['skill_specs']):
            raise StateStoreError('Preparation implementation does not match its authorization.')
