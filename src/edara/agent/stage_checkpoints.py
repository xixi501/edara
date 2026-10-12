"""Stable stage boundaries and explicit, audited execution continuations.

A continuation keeps immutable research references, but has a new execution
branch and billing scope. No old event, response, or scientific result is edited.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from .store_v2 import (AgentStateStoreV2, CommitBatch, ObjectRef, StateRef,
                      StateStoreError, StateUpdate, canonical_bytes, digest, _checked_path)

SCHEMA = 'edara.stage-checkpoint/v1'
SCHEMA_V2 = 'edara.stage-checkpoint/v2'
CONTINUATION = 'edara.checkpoint-continuation/v1'
CONTINUATION_V2 = 'edara.checkpoint-continuation/v2'
CONTINUATION_V3 = 'edara.checkpoint-continuation/v3'
CHANGES = 'edara.checkpoint-changes/v1'
PREVIEW = 'edara.checkpoint-preview/v3'
STAGES = ('parsed', 'atoms_reviewed', 'evidence_ready', 'design_ready', 'data_collected')
IMPACT_STAGES = (*STAGES, 'analysis')
# Processing boundaries do not change the historical scientific impact order.
PROCESSING_BOUNDARIES = {
    'evidence.statement.extract': 'statements_extracted',
    'evidence.graph.build': 'relation_graph_built',
}
BOUNDARIES = {
    'literature.pdf.parse': 'parsed',
    'literature.atom.review': 'atoms_reviewed',
    'proposal.evidence.bind': 'evidence_ready',
    'proposal.execution_card.compile': 'design_ready',
    'experiment.subject_api.run': 'data_collected',
    **PROCESSING_BOUNDARIES,
}


def continuations(view):
    rows = [(view.version_sequence('checkpoint_continuations', key),
             json.loads(view.read_blob(ref)))
            for key, ref in view.references('checkpoint_continuations')]
    return [row for _, row in sorted(rows)]


def continuation_refs(view, *, cutoff=None):
    rows = [(view.version_sequence('checkpoint_continuations', key), ref)
        for key, ref in view.references('checkpoint_continuations')]
    return sorted((row for row in rows if cutoff is None or row[0] <= cutoff), key=lambda row: row[0], reverse=True)


def latest_continuation(view):
    refs = continuation_refs(view)
    return None if not refs else view.continuation_metadata(refs[0][1])


def execution_scope(view):
    row = latest_continuation(view)
    return row['branch_id'] if row else view.state_ref.run_id


def ancestor_scopes(view):
    refs = continuation_refs(view)
    if refs:
        latest = view.continuation_metadata(refs[0][1])
        if latest.get('schema_version') in {'edara.checkpoint-continuation/v8', 'edara.checkpoint-continuation/v9'}:
            return list(dict.fromkeys([*latest['source_ancestor_scopes'], latest['parent_scope']]))
    return [view.state_ref.run_id, *[view.continuation_metadata(ref)['branch_id']
        for _, ref in reversed(refs[1:])]] if refs else []


def effective_sources(view):
    return dict(view.source_manifest).get('package_sources', {})


def continued_skill_specs(view):
    """Newest registry at this fixed state; older seeds need not be decoded."""
    from .resume_state import current
    implementation = current(view)
    if implementation is not None:
        return implementation['skill_specs']
    for _, ref in continuation_refs(view):
        row = view.continuation_metadata(ref)
        if row.get('skill_specs') is not None:
            return row['skill_specs']
    return None


def effective_skill_specs(view):
    from .task_state import read_task_root
    specs = continued_skill_specs(view)
    if specs is not None:
        return specs
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['skill_capsule'])))


def validate_skill_specs(specs):
    from .skill_contracts import validate_skill_spec
    if not isinstance(specs, list) or not specs:
        raise StateStoreError('Continuation requires a complete Skill registry.')
    checked = [validate_skill_spec(spec) for spec in specs]
    names = [spec['capability_id'] for spec in checked]
    if checked != specs or names != sorted(set(names)):
        raise StateStoreError('Continuation Skill registry must be canonical and unique.')
    return checked


def skill_changes(before, after):
    old = {spec['capability_id']: spec for spec in before}
    new = {spec['capability_id']: spec for spec in after}
    return [dict(capability_id=name, before=old.get(name), after=new.get(name))
            for name in sorted(set(old) | set(new)) if old.get(name) != new.get(name)]


def quiet(view):
    from .turn_state import pending_turn
    from .model_recovery import active_calls
    if pending_turn(view) is not None:
        return False
    if any(r['phase'] != 'committed' for _, r in active_calls(view)):
        return False
    for collection, phase in [('network_operations', 'received'), ('subject_calls', 'received')]:
        if any(view.read_object(ref)['phase'] != phase for _, ref in view.references(collection)):
            return False
    return all(view.reference('executions', key) is not None
               for key, _ in view.references('skill_invocations'))


def retained_through(view):
    """Include earlier cycles, including attempted work, in compatibility checks."""
    phases = ['parsed']
    for _, ref in view.references('skill_invocations'):
        capability = view.read_object(ref)['invocation']['capability_id']
        if capability.startswith(('literature.atom.', 'literature.passage.')):
            phase = 'atoms_reviewed'
        elif capability.startswith(('literature.', 'research.topic.')):
            phase = 'parsed'
        elif capability.startswith('evidence.') or capability == 'proposal.evidence.bind':
            phase = 'evidence_ready'
        elif capability.startswith('proposal.'):
            phase = 'design_ready'
        elif capability == 'experiment.subject_api.run':
            phase = 'data_collected'
        else:
            phase = 'analysis'  # Unknown later capabilities are never treated as material-only work.
        phases.append(phase)
    return max(phases, key=IMPACT_STAGES.index)


def prefix_invalidations(prefix, head):
    """Do not resurrect scientific state retired by a later research revision."""
    retired = []
    for key, ref in prefix.references('plan_nodes'):
        if prefix.read_object(ref)['node']['state'] == 'verified':
            current = head.get('plan_nodes', key)
            if current is None or current['node']['state'] != 'verified':
                retired.append(key)
    for key, ref in prefix.references('evidence'):
        if prefix.read_object(ref)['status'] == 'active':
            current = head.get('evidence', key)
            if current is None or current['status'] != 'active':
                retired.append(key)
    return sorted(retired)


def descriptor(view, execution_id):
    from .execution_state import read_skill_execution
    from .task_state import read_task_root
    from .plan_state import read_plan
    ref = view.reference('executions', execution_id)
    if ref is None:
        raise StateStoreError('Checkpoint producer is unavailable.')
    row = read_skill_execution(view, ref)
    call, result = row['skill_invocation'], row['skill_result']
    stage = BOUNDARIES.get(call['capability_id'])
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    node_state = nodes[call['plan_node_id']]['state']
    negative_review = (stage == 'atoms_reviewed' and node_state == 'failed'
                         and result['outputs'].get('accepted_count') == 0
                         and row['observation']['outcome'] == 'negative')
    if (stage is None or result['status'] != 'completed'
            or not (node_state == 'verified' or negative_review) or not quiet(view)):
        raise StateStoreError('Checkpoint requires a completed, validated, quiet stage boundary.')
    if view.version_ref('executions', execution_id) != view.state_ref:
        raise StateStoreError('Checkpoint must bind the exact stage completion commit.')
    outputs = result['outputs']
    if stage == 'parsed' and outputs.get('parsed_count', 0) <= 0:
        raise StateStoreError('No parsed material at this checkpoint.')
    if stage == 'data_collected':
        collection = view.read_object(view.reference('research_artifacts', outputs['collection_sha256']))
        if collection['status'] != 'complete':
            raise StateStoreError('An incomplete collection cannot be a data checkpoint.')
    root = read_task_root(view)
    schema = SCHEMA_V2 if call['capability_id'] in PROCESSING_BOUNDARIES else SCHEMA
    body = dict(schema_version=schema, stage=stage, retained_through=retained_through(view),
                state_ref=view.state_ref.as_dict(),
                producer_ref=ref.as_dict(), execution_id=execution_id,
                source_scope=execution_scope(view), sources=effective_sources(view),
                config_sha256=root['config_capsule']['sha256'], outputs=outputs)
    return dict(body, checkpoint_id='checkpoint-' + digest(body))


def list_checkpoints(store):
    """Derive boundaries from committed history, including older unindexed runs."""
    from .execution_state import read_skill_execution
    head = store.view()
    candidates = []
    for key, ref in head.references('executions'):
        row = read_skill_execution(head, ref)
        if row['skill_invocation']['capability_id'] not in BOUNDARIES:
            continue
        boundary = head.version_ref('executions', key)
        try:
            candidates.append(descriptor(store.view(boundary), key))
        except StateStoreError:
            continue
    return sorted(candidates, key=lambda r: r['state_ref']['sequence'])


def record_latest(store):
    """Cheap derived index; never an alternative to the authoritative event log."""
    from edara.artifacts import atomic_write_json
    from .execution_state import read_skill_execution
    view = store.view()
    if not effective_sources(view):
        return  # Low-level synthetic stores are not source-frozen CLI runs.
    for key, ref in view.references('executions'):
        if view.version_ref('executions', key) != view.state_ref:
            continue
        if read_skill_execution(view, ref)['skill_invocation']['capability_id'] not in BOUNDARIES:
            continue
        try:
            row = descriptor(view, key)
        except StateStoreError:
            continue
        path = _checked_path(store.run_dir / 'control' / 'stage-checkpoints' / (row['checkpoint_id'] + '.json'))
        if not path.exists():
            atomic_write_json(path, row)


def change_template(old_sources, new_sources):
    return dict(schema_version=CHANGES, old_sources_sha256=digest(old_sources),
                new_sources_sha256=digest(new_sources), changes=[
                    dict(path=path, old_sha256=old_sources.get(path), new_sha256=new_sources.get(path),
                         invalidates_from=None, reason='')
                    for path in sorted(set(old_sources) | set(new_sources))
                    if old_sources.get(path) != new_sources.get(path)])


def check_changes(value, old_sources, new_sources, stage):
    template = change_template(old_sources, new_sources)
    if (not isinstance(value, dict) or set(value) != set(template)
            or any(value[k] != template[k] for k in template if k != 'changes')
            or not isinstance(value['changes'], list)
            or len(value['changes']) != len(template['changes'])):
        raise StateStoreError('Compatibility declaration does not bind both complete source manifests.')
    reasons = []
    for actual, expected in zip(value['changes'], template['changes']):
        if (set(actual) != set(expected)
                or any(actual[k] != expected[k] for k in ('path', 'old_sha256', 'new_sha256'))
                or actual['invalidates_from'] not in (*IMPACT_STAGES, 'none')
                or not isinstance(actual['reason'], str) or not actual['reason'].strip()):
            raise StateStoreError('Every source change needs a bound impact stage and reason.')
        impact = actual['invalidates_from']
        if impact != 'none' and IMPACT_STAGES.index(stage) >= IMPACT_STAGES.index(impact):
            reasons.append(dict(path=actual['path'], invalidates_from=impact, reason=actual['reason']))
    return reasons


def preview(store, changes, new_sources, *, checkpoint_id=None, wire_encoding=None):
    from .execution_state import read_skill_execution
    from .model_recovery import active_calls
    candidates = list_checkpoints(store)
    if not candidates:
        raise StateStoreError('No stable stage checkpoint is available.')
    reports = []
    head = store.view()
    from .engineering_repair import checkpoint_repair_blocker
    repair_blocker = checkpoint_repair_blocker(head)
    unfinished = [dict(collection='model_calls', call_id=key, phase=row['phase'])
                  for key, row in active_calls(head) if row['phase'] != 'committed']
    unfinished += [dict(collection='subject_calls', call_id=key, phase=row['phase'])
                   for key, ref in head.references('subject_calls')
                   for row in [head.read_object(ref)] if row['phase'] != 'received']
    unknown_subject = any(row['collection'] == 'subject_calls' and row['phase'] == 'dispatched'
                          for row in unfinished)
    for candidate in reversed(candidates):
        try:
            blocked = check_changes(changes, candidate['sources'], new_sources, candidate['retained_through'])
            retired = prefix_invalidations(store.view(StateRef.parse(candidate['state_ref'])), head)
            error = 'Later research invalidated retained state: ' + ', '.join(retired) if retired else None
            if unknown_subject:
                error = 'Unknown dispatched Subject call must be resolved before checkpoint continuation.'
            if repair_blocker is not None:
                error = repair_blocker
            from .first_result_boundary import checkpoint_blocker
            boundary_error = checkpoint_blocker(store.view(StateRef.parse(candidate['state_ref'])), head)
            if boundary_error is not None:
                error = boundary_error
        except StateStoreError as exc:
            blocked, error = [], str(exc)
        reports.append(dict(checkpoint=candidate, compatible=not blocked and error is None,
                            invalidated_by=blocked, error=error))
    chosen = next((r['checkpoint'] for r in reports if r['compatible']
                   and (checkpoint_id is None or r['checkpoint']['checkpoint_id'] == checkpoint_id)), None)
    suffix = []
    if chosen is not None:
        for key, ref in head.references('executions'):
            sequence = head.version_sequence('executions', key)
            if sequence > chosen['state_ref']['sequence']:
                row = read_skill_execution(head, ref)
                suffix.append(dict(sequence=sequence, capability=row['skill_invocation']['capability_id'],
                                   status=row['skill_result']['status'], execution_id=key))
        suffix.sort(key=lambda row: row['sequence'])
    from . import model_recovery, stage_boundary
    inherited_controls = dict(model_recovery=model_recovery.continuation_snapshot(head, compact='detached'),
                              stage_boundary=stage_boundary.continuation_snapshot(head, compact=True,
                                  retained_view=None if chosen is None else store.view(StateRef.parse(chosen['state_ref']))))
    from . import first_result_boundary
    if first_result_boundary.enabled(head):
        inherited_controls['first_result_boundary'] = first_result_boundary.snapshot(head)
    from .runtime import skill_specs
    from .task_state import read_task_root
    config = json.loads(head.read_blob(ObjectRef.parse(read_task_root(head)['config_capsule'])))
    new_skill_specs = validate_skill_specs(skill_specs(config))
    body = dict(schema_version=PREVIEW, source_head=store.head().as_dict(), candidates=reports,
                selected=chosen, changes=changes, new_sources=new_sources,
                inherited_controls=inherited_controls, new_skill_specs=new_skill_specs,
                skill_changes=skill_changes(effective_skill_specs(head), new_skill_specs),
                work_after_checkpoint=suffix, unfinished_source_calls=unfinished,
                rerun='Only the retained prefix is inherited; all later work remains in the source run.',
                audit_required=True, automatic_dispatch=False)
    report = dict(body, preview_sha256=digest(body))
    if wire_encoding is not None:
        from .checkpoint_recovery import augment_preview
        return augment_preview(store, report, wire_encoding)
    return report


def validate_continuation_transition(view, batch):
    updates = [u for u in batch.updates if u.collection == 'checkpoint_continuations']
    if not updates:
        return
    if len(updates) != 1 or updates[0].value.kind != 'run_capsule':
        raise StateStoreError('Continuation requires one immutable capsule.')
    item = updates[0]
    row = json.loads(view.read_blob(item.value))
    if row.get('schema_version') == 'edara.checkpoint-continuation/v8':
        from .checkpoint_recovery import validate_transition
        return validate_transition(view, batch, row)
    if row.get('schema_version') in {'edara.checkpoint-continuation/v4', 'edara.checkpoint-continuation/v5', 'edara.checkpoint-continuation/v6', 'edara.checkpoint-continuation/v7', 'edara.checkpoint-continuation/v9'}:
        from .engineering_repair import validate_transition
        return validate_transition(view, batch)
    return validate_checkpoint_record(view, batch, row)


def validate_checkpoint_record(view, batch, row):
    """Shared prefix and inherited-control checks; historical schemas stay exact."""
    item = next(u for u in batch.updates if u.collection == 'checkpoint_continuations')
    fields = {'schema_version', 'branch_id', 'checkpoint', 'source_head', 'changes',
              'new_sources', 'parent_scope', 'created_at'}
    if row.get('schema_version') in {CONTINUATION_V2, CONTINUATION_V3}:
        fields.add('inherited_controls')
    if row.get('schema_version') == CONTINUATION_V3:
        fields.add('skill_specs')
    if (set(row) != fields or row['schema_version'] not in {CONTINUATION, CONTINUATION_V2, CONTINUATION_V3}
            or item.key != row['branch_id'] or not item.key.startswith('continuation-')
            or view.reference('checkpoint_continuations', item.key) is not None
            or row['parent_scope'] != execution_scope(view)):
        raise StateStoreError('Continuation identity or parent differs.')
    checkpoint = row['checkpoint']
    if checkpoint != descriptor(view, checkpoint['execution_id']):
        raise StateStoreError('Continuation does not bind its exact stable prefix.')
    source_head = StateRef.parse(row['source_head'])
    if source_head.run_id != view.state_ref.run_id or source_head.sequence < view.state_ref.sequence:
        raise StateStoreError('Continuation source head precedes its checkpoint.')
    if check_changes(row['changes'], checkpoint['sources'], row['new_sources'], checkpoint['retained_through']):
        raise StateStoreError('Continuation reuses an invalidated stage.')
    if row['schema_version'] == CONTINUATION_V3:
        validate_skill_specs(row['skill_specs'])
    allowed = {'checkpoint_continuations', 'run_control', 'control_events', 'run_summaries'}
    if row['schema_version'] in {CONTINUATION_V2, CONTINUATION_V3}:
        snapshots = row['inherited_controls']
        from . import first_result_boundary
        names = {'model_recovery', 'stage_boundary'}
        if first_result_boundary.enabled(view):
            names.add('first_result_boundary')
        if not isinstance(snapshots, dict) or set(snapshots) != names:
            raise StateStoreError('Continuation must bind both inherited operational controls explicitly.')
        for name, collection in [('model_recovery', 'model_recovery'), ('stage_boundary', 'stage_boundaries')]:
            inherited = [u for u in batch.updates if u.collection == collection]
            if len(inherited) != (0 if snapshots[name] is None else 1):
                raise StateStoreError('Inherited operational controls must be committed with their continuation.')
        allowed.update({'model_recovery', 'stage_boundaries'})
        if 'first_result_boundary' in names:
            inherited = [u for u in batch.updates if u.collection == first_result_boundary.COLLECTION]
            if len(inherited) != (0 if snapshots['first_result_boundary'] is None else 1):
                raise StateStoreError('Restoration must inherit the first-result boundary from the source head.')
            allowed.add(first_result_boundary.COLLECTION)
    if any(u.collection not in allowed for u in batch.updates):
        raise StateStoreError('Continuation cannot change inherited scientific state.')
    controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
    if len(controls) != 1 or controls[0]['status'] != 'paused':
        raise StateStoreError('A restored continuation must remain paused until explicitly resumed.')


def restore(store, report, destination, *, created_at):
    """No network or model calls; copy, replay every Gate, then bind new source."""
    # Exclude a live writer without requiring a crashed process to have saved a
    # paused status. The lock changes no event, object, or scientific state.
    owns_lock = store._writer_handle is not None
    if not owns_lock:
        store._lock_writer()
    try:
        if report.get('schema_version') == 'edara.checkpoint-preview/v4':
            from .checkpoint_recovery import restore_locked
            return restore_locked(store, report, destination, created_at=created_at)
        from .task_state import read_task_root
        config = json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
        binding = config.get('campaign')
        if binding is None:
            return _restore_locked(store, report, destination, created_at=created_at)
        from .campaign_budget import CampaignLedger
        from .engineering_repair import checkpoint_repair_blocker
        with CampaignLedger(binding, scope_id=execution_scope(store.view()),
                ancestor_scopes=ancestor_scopes(store.view()),
                response_model_exception=config.get('response_model_exception')) as ledger:
            ledger.assert_repair_owner(execution_scope(store.view()), directory=store.run_dir)
            if (blocker := checkpoint_repair_blocker(store.view())) is not None:
                raise StateStoreError(blocker)
            return _restore_locked(store, report, destination, created_at=created_at)
    finally:
        if not owns_lock:
            store._writer_handle.close()
            store._writer_handle = None


def _restore_locked(store, report, destination, *, created_at):
    from .runtime import package_sources
    from .run_control import control_batch
    from .task_state import CAPSULE_SCHEMA
    if report.get('schema_version') != PREVIEW:
        raise StateStoreError('Checkpoint preview version changed; preview again.')
    if report.get('selected') is None:
        raise StateStoreError('No compatible checkpoint was selected.')
    expected = preview(store, report['changes'], package_sources(),
                       checkpoint_id=report['selected']['checkpoint_id'])
    if expected != report:
        raise StateStoreError('Source, code, impact declaration or preview changed; preview again.')
    checkpoint = report['selected']
    reference = StateRef.parse(checkpoint['state_ref'])
    store.copy_prefix_for_replay(Path(destination), reference)
    with AgentStateStoreV2.open(Path(destination), codecs=tuple(store._codecs.values()),
                                validators=store._validators, writable=True,
                                rebuild_projections=True, expected_head=reference,
                                allow_codec_superset=True) as child:
        audit = child.opening_audit
        branch_id = 'continuation-' + uuid.uuid4().hex
        from . import model_recovery, stage_boundary
        snapshots = report['inherited_controls']
        authority_refs = []
        fields = [('model_recovery', 'authority_ref'), ('stage_boundary', 'source_ref')]
        if 'first_result_boundary' in snapshots:
            fields.append(('first_result_boundary', 'source_ref'))
        for name, field in fields:
            if snapshots[name] is not None:
                original = ObjectRef.parse(snapshots[name][field])
                copied = child.put_blob(original.kind, original.object_schema, store.read_blob(original))
                if copied != original:
                    raise StateStoreError('Checkpoint authority bytes changed during transfer.')
                authority_refs.append(copied)
        inherited = [model_recovery.prepare_inherited_grant(child,
                        snapshot=snapshots['model_recovery'], branch_id=branch_id,
                        source_head=report['source_head'], created_at=created_at),
                     stage_boundary.prepare_inherited_boundary(child,
                        snapshot=snapshots['stage_boundary'], branch_id=branch_id,
                        source_head=report['source_head'], created_at=created_at)]
        if snapshots.get('first_result_boundary') is not None:
            from .first_result_boundary import update
            inherited.append(update(child, snapshots['first_result_boundary']['record']))
        record = dict(schema_version=CONTINUATION_V3, branch_id=branch_id, checkpoint=checkpoint,
                      source_head=report['source_head'], changes=report['changes'],
                      new_sources=report['new_sources'], parent_scope=execution_scope(child.view()),
                      inherited_controls=snapshots, skill_specs=report['new_skill_specs'],
                      created_at=created_at)
        ref = child.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(record))
        paused = control_batch(child, status='paused', reason_code='checkpoint_restored', created_at=created_at)
        child.commit(reference, CommitBatch((*paused.updates,
            StateUpdate('checkpoint_continuations', branch_id, ref),
            *(update for update in inherited if update is not None)), audit_refs=tuple(authority_refs), reason='checkpoint_restored'))
        final_audit = child.verify()
        result = dict(branch_id=branch_id, research_run_id=child.run_id,
                      checkpoint=checkpoint, state_ref=child.head().as_dict(),
                      status='paused', prefix_audit=audit, audit=final_audit,
                      inherited_controls=snapshots,
                      inherited_calls=len(child.view().references('model_calls')), new_model_calls=0)
    from edara.artifacts import atomic_write_json
    target = _checked_path(Path(destination))
    atomic_write_json(target / 'control' / 'checkpoint-restored.json', result)
    (target / 'control' / 'checkpoint-building.json').unlink()
    return result


def open_checkpoint_source(path):
    """Read-only old-source inspection. Full current Gate audit occurs on restore."""
    from .runtime_registration import CODECS, VALIDATORS
    return AgentStateStoreV2.open(Path(path), codecs=CODECS, validators=VALIDATORS,
                                  audit_on_open=False, allow_codec_superset=True)
