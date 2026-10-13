"""Implementation provenance for in-place recovery, without copying run history."""
import json
from copy import copy, deepcopy

from .store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate
from .task_state import CAPSULE_SCHEMA, read_task_root
from .contracts import canonical_json_bytes

SCHEMA = 'edara.resume-implementation/v1'
SCHEMA_V2 = 'edara.resume-implementation/v2'
SCHEMA_V3 = 'edara.resume-implementation/v3'
SCHEMA_V4 = 'edara.resume-implementation/v4'
CONTINUATION_CONTRACT = 'registered-continuation/v1'


def current(view):
    ref = view.reference('resume_implementation', 'current')
    if ref is None:
        return None
    continuations = view.references('checkpoint_continuations')
    if any(view.version_sequence('checkpoint_continuations', key) >
           view.version_sequence('resume_implementation', 'current') for key, _ in continuations):
        return None
    return json.loads(view.read_blob(ref))


def authorized_specs(view, specs):
    """Installed Skills do not grant capabilities to an existing task."""
    root = read_task_root(view)
    from .preparation_authority import capabilities
    return [spec for spec in specs if spec['capability_id'] in capabilities(view)
            and all(root['permission_ceiling'].get(p) is True for p in spec['required_permissions'])]


def ensure_implementation_binding(store, *, sources, skill_specs, created_at, capacity_profile=None):
    from .stage_checkpoints import effective_skill_specs
    view = store.view()
    skill_specs = authorized_specs(view, skill_specs)
    if store._event(view.state_ref.sequence)[1]['terminal']:
        return None  # There is no new consumer or task to bind after completion.
    active = current(view)
    from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
    from .model_capacity import PROFILE_V3, validate_profile, _after, _baseline
    if capacity_profile is None and active is not None and active.get('schema_version') == SCHEMA_V4:
        capacity_profile = active['capacity_profile']
    if capacity_profile is None:
        from .engineering_repair import active_repair
        repair = active_repair(view)
        if repair is not None and repair.get('schema_version') == 'edara.engineering-repair/v6':
            capacity_profile = repair['capacity_transition']['profile']
    if capacity_profile is None:
        configured = _baseline(view)[2].get('model_capacity')
        if isinstance(configured, dict) and configured.get('schema_version') == PROFILE_V3:
            capacity_profile = configured
    if capacity_profile is not None:
        validate_profile(capacity_profile)
        if capacity_profile['schema_version'] != PROFILE_V3:
            raise StateStoreError('Prospective maximum capacity requires profile/v3.')
        _after(_baseline(view)[1], capacity_profile)
    delivery = DELIVERY_V3 if capacity_profile is not None else DELIVERY_V2
    response_delivery = 'agent/proposal_response_protocol.py' in sources
    if capacity_profile is not None and not response_delivery:
        raise StateStoreError('Maximum capacity requires the response protocol source in its implementation binding.')
    if (active is not None and active.get('continuation_contract') == CONTINUATION_CONTRACT
            and dict(view.source_manifest).get('package_sources') == sources
            and effective_skill_specs(view) == skill_specs
            and (not response_delivery or active.get('proposal_response_delivery') == delivery)
            and (capacity_profile is None or active.get('capacity_profile') == capacity_profile)):
        return None
    value = dict(schema_version=SCHEMA_V4 if capacity_profile is not None else SCHEMA_V3 if response_delivery else SCHEMA_V2, source_state_ref=view.state_ref.as_dict(),
                 package_sources=sources, skill_specs=skill_specs, created_at=created_at,
                 continuation_contract=CONTINUATION_CONTRACT,
                 proposal_consumer='proposal-evidence-routing/v2')
    if response_delivery:
        value['proposal_response_delivery'] = delivery
    if capacity_profile is not None:
        from .store_v2 import digest
        value.update(capacity_profile=deepcopy(capacity_profile), capacity_profile_sha256=digest(capacity_profile))
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(value))
    store.commit(view.state_ref, CommitBatch(
        (StateUpdate('resume_implementation', 'current', ref),),
        audit_refs=(ref,), reason='resume_implementation'))
    return ref


bind = ensure_implementation_binding


def continuation_enabled(view):
    binding = current(view)
    return binding is not None and binding.get('continuation_contract') == CONTINUATION_CONTRACT


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection != 'resume_implementation':
            continue
        row = json.loads(view.read_blob(update.value))
        fields = {'schema_version', 'source_state_ref', 'package_sources', 'skill_specs', 'created_at', 'proposal_consumer'}
        if row.get('schema_version') in {SCHEMA_V2, SCHEMA_V3, SCHEMA_V4}:
            fields.add('continuation_contract')
            if row.get('continuation_contract') != CONTINUATION_CONTRACT:
                raise StateStoreError('Resume implementation has an unregistered continuation contract.')
        if row.get('schema_version') in {SCHEMA_V3, SCHEMA_V4}:
            from .proposal_response_protocol import DELIVERY_V2, DELIVERY_V3
            fields.add('proposal_response_delivery')
            if row.get('proposal_response_delivery') != (DELIVERY_V3 if row['schema_version'] == SCHEMA_V4 else DELIVERY_V2):
                raise StateStoreError('Resume implementation has an unregistered response delivery contract.')
        if row.get('schema_version') == SCHEMA_V4:
            from .model_capacity import PROFILE_V3, validate_profile, _after, _baseline
            from .store_v2 import digest
            fields |= {'capacity_profile', 'capacity_profile_sha256'}
            profile = validate_profile(row.get('capacity_profile'))
            if profile['schema_version'] != PROFILE_V3 or digest(profile) != row['capacity_profile_sha256']:
                raise StateStoreError('Resume capacity profile binding differs.')
            _after(_baseline(view)[1], profile)
        if (update.key != 'current' or set(row) != fields
                or row['schema_version'] not in {SCHEMA, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4}
                or row['proposal_consumer'] != 'proposal-evidence-routing/v2'
                or StateRef.parse(row['source_state_ref']) != view.state_ref):
            raise StateStoreError('Resume implementation differs from its fixed source state.')
        from .stage_checkpoints import validate_skill_specs
        validate_skill_specs(row['skill_specs'])
        sources = row['package_sources']
        if not isinstance(sources, dict) or not sources or any(
                not isinstance(k, str) or not isinstance(v, str) or len(v) != 64
                or any(c not in '0123456789abcdef' for c in v) for k, v in sources.items()):
            raise StateStoreError('Resume implementation lacks source identities.')
        if row['schema_version'] == SCHEMA_V4 and 'agent/proposal_response_protocol.py' not in sources:
            raise StateStoreError('Maximum capacity requires the response protocol source in its implementation binding.')
        root = read_task_root(view)
        from .preparation_authority import capabilities
        authority_view = view.preview_updates(tuple(u for u in batch.updates if u.collection == 'preparation_authorization'))
        for spec in row['skill_specs']:
            if spec['capability_id'] not in capabilities(authority_view) or any(
                    root['permission_ceiling'].get(p) is not True for p in spec['required_permissions']):
                raise StateStoreError('Resume cannot expand original task permissions.')


def prepared_consumer(skill, prepared):
    """Run the current consumer against the saved contract and permissions."""
    spec = prepared['skill_spec']
    if skill.skill_spec == spec:
        return skill
    if (skill.skill_spec['capability_id'] != spec['capability_id']
            or not set(skill.skill_spec['required_permissions']) <=
            set(prepared['invocation']['granted_permissions']) or not hasattr(skill, '_spec')):
        raise StateStoreError('Current consumer cannot execute the saved task permissions/contract.')
    bound = copy(skill)
    bound._spec = deepcopy(spec)
    if spec['capability_id'] == 'proposal.method.design':
        bound.proposer = copy(skill.proposer)
        bound.proposer.typed_method_parameters = spec['skill_version'] == 'v5'
    # A saved invocation owns its representation as well as its permissions.
    offsets = {'proposal.experiment.design': 6, 'proposal.design.revise': 2}
    offset = offsets.get(spec['capability_id'])
    if offset is not None and hasattr(skill, '_composite'):
        number = int(spec['skill_version'][1:]) - offset
        if number >= 1:
            bound._composite = 'v' + str(number)
            bound.proposer = copy(skill.proposer)
            bound.proposer.parts_version = bound._composite
    return bound
