"""Explicit evidence-prefix recovery using the existing checkpoint and owner chain.

The source suffix is diagnostic evidence, never an active plan or pending call.
"""
from copy import deepcopy
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .store_v2 import (AgentStateStoreV2, CommitBatch, ObjectRef, StateRef,
    StateStoreError, StateUpdate, canonical_bytes, digest, _checked_path)

CONTINUATION = 'edara.checkpoint-continuation/v8'
PREVIEW = 'edara.checkpoint-preview/v4'
TAIL = 'edara.checkpoint-source-tail/v1'
ANCHOR = 'proposal.problem.anchor'


def current(view):
    from .stage_checkpoints import continuation_refs
    for _, ref in continuation_refs(view):
        if view.continuation_metadata(ref)['schema_version'] == CONTINUATION:
            return ref, json.loads(view.read_blob(ref))
    return None


def _config(view):
    from .task_state import read_task_root
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))


def _tail(store, checkpoint):
    """Read bounded suffix diagnostics without repeating the source business audit."""
    start = StateRef.parse(checkpoint['state_ref'])
    records = [store._event(i) for i in range(start.sequence + 1, store.head().sequence + 1)]
    from .failed_work import project
    from .model_budget_state import model_budget_usage
    from .run_control import run_usage
    prefix, head = store.view(start), store.view()
    failed_work = project(head)
    seen = {row['feedback_ref']['sha256'] for row in failed_work['failures']}
    for state, event in records:
        introduced = {u['value']['sha256'] for u in event['updates'] if u['collection'] == 'output_feedback'}
        if not introduced - seen:
            continue
        # Selecting a repair can retire the failed node. Keep its original
        # diagnostic fact, without activating the historical plan or pending.
        for row in project(store.view(state))['failures']:
            sha = row['feedback_ref']['sha256']
            if sha in introduced and sha not in seen:
                failed_work['failures'].append(row)
                seen.add(sha)
    before, after = model_budget_usage(prefix), model_budget_usage(head)
    model_delta = {role: {key: after[role][key] - before[role][key] for key in after[role]}
                   for role in after}
    before, after = run_usage(prefix), run_usage(head)
    control_delta = {key: after[key] - before[key] for key in
                     ('steps', 'executor_calls', 'network_requests', 'download_bytes')}
    return dict(schema_version=TAIL, checkpoint_state=start.as_dict(),
        source_head=store.head().as_dict(), events=[event for _, event in records], failed_work=failed_work,
        usage_delta=dict(models=model_delta, control=control_delta))


def augment_preview(store, report, wire_encoding, ledger=None):
    from .context_wire_policy import validate
    from . import stage_checkpoints as cp
    from .campaign_budget import CampaignLedger
    view = store.view()
    config = _config(view)
    if ((config.get('condition_aware_proposal') or {}).get('delivery') != 'research_proposal'
            or config.get('control', {}).get('target') != 'proposal-prefix'
            or report['selected'] is None or report['selected']['stage'] != 'evidence_ready'):
        raise StateStoreError('Explicit recovery requires the condition-aware research proposal Evidence checkpoint.')
    if current(view) is not None:
        raise StateStoreError('Evidence recovery cannot reset its existing anchor repair allowance.')
    if any(row['phase'] in {'prepared', 'dispatched'} for row in report['unfinished_source_calls']):
        raise StateStoreError('Unsettled source calls must be resolved before evidence recovery.')
    campaign = config.get('campaign')
    if not isinstance(campaign, dict) or campaign.get('bucket') != 'research':
        raise StateStoreError('Evidence recovery requires the original research campaign.')
    if ledger is None:
        with CampaignLedger(campaign, scope_id=cp.execution_scope(view),
                ancestor_scopes=cp.ancestor_scopes(view),
                response_model_exception=config.get('response_model_exception')) as ledger:
            return augment_preview(store, report, wire_encoding, ledger)
    ledger.assert_repair_owner(cp.execution_scope(view), directory=store.run_dir)
    budget = ledger.scope_budget_summary()
    allocations = budget['allocations']
    if not allocations:
        raise StateStoreError('Evidence recovery requires an explicit inherited generation allocation.')
    scopes = [*cp.ancestor_scopes(view), cp.execution_scope(view)]
    owners = [row['owner_scope'] for row in allocations]
    owner = next((scope for scope in reversed(scopes) if scope in owners), None)
    if owner is None:
        raise StateStoreError('Evidence recovery lost the original budget owner.')
    body = {k: deepcopy(v) for k, v in report.items() if k != 'preview_sha256'}
    body.update(schema_version=PREVIEW, wire_encoding=validate(wire_encoding),
        source_scope=cp.execution_scope(view), source_ancestor_scopes=cp.ancestor_scopes(view),
        source_tail=_tail(store, report['selected']), budget_owner_scope=owner,
        budget_allocation_owners=owners, scope_budget=budget, campaign=campaign, anchor_structural_repairs=1,
        rerun='Reuse the compatible Evidence prefix; preserve the source suffix only as diagnostics.')
    return dict(body, preview_sha256=digest(body))


def _tail_refs(tail):
    refs = {}
    for event in tail['events']:
        for raw in [*(u['value'] for u in event['updates']), *event['audit_refs']]:
            ref = ObjectRef.parse(raw)
            refs[ref.sha256] = ref
    return list(refs.values())


def _validate_tail(view, tail, checkpoint, source_head):
    from .store_v2 import EVENT_SCHEMA
    from .failed_work import validate as validate_failures
    if (set(tail) != {'schema_version', 'checkpoint_state', 'source_head', 'events', 'failed_work', 'usage_delta'}
            or tail['schema_version'] != TAIL or tail['checkpoint_state'] != checkpoint['state_ref']
            or tail['source_head'] != source_head):
        raise StateStoreError('Recovery source tail differs from its checkpoint and head.')
    previous = StateRef.parse(tail['checkpoint_state'])
    for event in tail['events']:
        if (event['schema_version'] != EVENT_SCHEMA or event['run_id'] != previous.run_id
                or event['sequence'] != previous.sequence + 1 or event['previous'] != previous.as_dict()):
            raise StateStoreError('Recovery source tail is not the complete original event chain.')
        previous = StateRef(previous.run_id, event['sequence'], digest(event))
    if previous.as_dict() != source_head:
        raise StateStoreError('Recovery source tail does not reach the frozen source head.')
    for ref in _tail_refs(tail):
        if ref.run_id != previous.run_id:
            raise StateStoreError('Recovery source tail crossed research runs.')
        # All originals are audit references, not live collection updates.
        try:
            view.read_object(ref)
        except StateStoreError as error:
            if str(error) != 'Binary object requires read_blob.':
                raise
            view.read_blob(ref)
    validate_failures(tail['failed_work'])
    if tail['failed_work']['source_state_ref'] != source_head:
        raise StateStoreError('Recovery failure facts do not bind the latest source head.')
    from .model_budget_state import model_budget_usage
    usage = tail['usage_delta']
    models = model_budget_usage(view)
    if (set(usage) != {'models', 'control'} or set(usage['models']) != set(models)
            or set(usage['control']) != {'steps', 'executor_calls', 'network_requests', 'download_bytes'}
            or any(set(usage['models'][role]) != set(values) for role, values in models.items())
            or any(type(n) is not int or n < 0 for values in [usage['control'], *usage['models'].values()] for n in values.values())):
        raise StateStoreError('Recovery usage must retain every nonnegative source-tail counter.')


def validate_transition(view, batch, row):
    from . import stage_checkpoints as cp
    from .context_wire_policy import validate
    config = _config(view)
    if ((config.get('condition_aware_proposal') or {}).get('delivery') != 'research_proposal'
            or config.get('control', {}).get('target') != 'proposal-prefix' or current(view) is not None):
        raise StateStoreError('Evidence recovery requires its bounded research-proposal profile.')
    fields = {'schema_version', 'branch_id', 'checkpoint', 'source_head', 'changes', 'new_sources',
        'parent_scope', 'created_at', 'inherited_controls', 'skill_specs', 'wire_encoding', 'source_tail',
        'budget_owner_scope', 'budget_allocation_owners', 'scope_budget', 'source_ancestor_scopes', 'ownership_claim',
        'preview_sha256', 'preview_ref', 'anchor_structural_repairs'}
    if (set(row) != fields or row['schema_version'] != CONTINUATION
            or row['anchor_structural_repairs'] != 1
            or row['checkpoint']['stage'] != 'evidence_ready'
            or row['checkpoint'] != cp.descriptor(view, row['checkpoint']['execution_id'])):
        raise StateStoreError('Evidence recovery has an invalid retained boundary or contract.')
    validate(row['wire_encoding'])
    report = json.loads(view.read_blob(ObjectRef.parse(row['preview_ref'])))
    if (report.get('schema_version') != PREVIEW or report.get('preview_sha256') != row['preview_sha256']
            or digest({k:v for k,v in report.items() if k != 'preview_sha256'}) != row['preview_sha256']):
        raise StateStoreError('Evidence recovery changed its frozen preview.')
    for key in ('source_head', 'changes', 'new_sources', 'inherited_controls', 'wire_encoding',
                'source_tail', 'budget_owner_scope', 'budget_allocation_owners', 'scope_budget', 'source_ancestor_scopes', 'anchor_structural_repairs'):
        if row[key] != report[key]:
            raise StateStoreError('Evidence recovery differs from its frozen preview: ' + key)
    if (row['checkpoint'] != report['selected'] or row['parent_scope'] != report['source_scope']
            or row['skill_specs'] != report['new_skill_specs']):
        raise StateStoreError('Evidence recovery changed its retained prefix or consumers.')
    cp.validate_skill_specs(row['skill_specs'])
    if cp.check_changes(row['changes'], row['checkpoint']['sources'], row['new_sources'],
                        row['checkpoint']['retained_through']):
        raise StateStoreError('Evidence recovery invalidates the retained scientific prefix.')
    _validate_tail(view, row['source_tail'], row['checkpoint'], row['source_head'])
    claim = row['ownership_claim']
    if (claim.get('schema_version') != 'edara.campaign-engineering-repair/v1'
            or claim.get('source_head') != row['source_head'] or claim.get('source_scope') != row['parent_scope']
            or claim.get('successor_scope') != row['branch_id']
            or claim.get('preview_sha256') != row['preview_sha256']):
        raise StateStoreError('Evidence recovery lost its unique campaign ownership claim.')
    budget = row['scope_budget']
    if (budget.get('scope_id') != row['parent_scope']
            or row['budget_allocation_owners'] != [a['owner_scope'] for a in budget.get('allocations', [])] or not any(
            a['owner_scope'] == row['budget_owner_scope'] for a in budget.get('allocations', []))):
        raise StateStoreError('Evidence recovery lost its inherited budget allocation.')
    # Reuse the ordinary checkpoint controls validator without changing v1-v3.
    ordinary = {k: row[k] for k in ('branch_id', 'checkpoint', 'source_head', 'changes', 'new_sources',
        'created_at', 'inherited_controls', 'skill_specs')}
    ordinary.update(schema_version=cp.CONTINUATION_V3, parent_scope=cp.execution_scope(view))
    cp.validate_checkpoint_record(view, batch, ordinary)


def _copy_originals(source, child, refs):
    """Copy exact typed bytes and explicit nested references, without activating them."""
    from .store_v2 import OBJECT_REF_SCHEMA, _json_bytes
    pending, copied = list(refs), {}
    def nested(value):
        if isinstance(value, dict):
            if value.get('schema_version') == OBJECT_REF_SCHEMA:
                pending.append(ObjectRef.parse(value))
            else:
                for item in value.values():
                    nested(item)
        elif isinstance(value, list):
            for item in value:
                nested(item)
    while pending:
        ref = pending.pop()
        if ref.sha256 in copied:
            continue
        value = source._verified_content(ref)
        codec = source._codecs[(ref.kind, ref.object_schema)]
        raw = value if isinstance(value, bytes) else _json_bytes(value, codec.encoding)
        if child._put_encoded(ref.kind, ref.object_schema, raw) != ref:
            raise StateStoreError('Recovery changed original source bytes.')
        copied[ref.sha256] = ref
        if isinstance(value, bytes):
            try:
                nested(json.loads(value))
            except (ValueError, UnicodeError):
                pass
        else:
            nested(value)
    return tuple(copied.values())


@contextmanager
def _open_prefix(store, staging, reference):
    # Never seed this recovery with a prior audit certificate. Only its own
    # completed rebuild may spare the opening audit a second domain replay.
    store.copy_prefix_for_replay(staging, reference)
    with TemporaryDirectory(prefix=staging.name + '.audit-', dir=staging.parent) as cache:
        with AgentStateStoreV2.open(staging, codecs=tuple(store._codecs.values()), validators=store._validators,
                writable=True, rebuild_projections=True, expected_head=reference, allow_codec_superset=True,
                audit_on_open=True, incremental_audit=False, audit_cache_dir=Path(cache)) as child:
            yield child


def restore_locked(store, report, destination, *, created_at):
    from . import stage_checkpoints as cp, model_recovery, stage_boundary
    from .campaign_budget import CampaignLedger
    from .runtime import package_sources
    from .task_state import CAPSULE_SCHEMA
    from .run_control import control_batch, summary_updates
    from edara.artifacts import atomic_write_json
    if (report.get('preview_sha256') != digest({k:v for k,v in report.items() if k != 'preview_sha256'})
            or report['source_head'] != store.head().as_dict()):
        raise StateStoreError('Evidence recovery source or preview changed.')
    config = _config(store.view())
    if report['campaign'] != config.get('campaign'):
        raise StateStoreError('Evidence recovery changed the frozen campaign.')
    with CampaignLedger(report['campaign'], scope_id=cp.execution_scope(store.view()),
            ancestor_scopes=cp.ancestor_scopes(store.view()),
            response_model_exception=config.get('response_model_exception')) as ledger:
        existing = next((r for r in ledger.repair_claims() if r['source_scope'] == report['source_scope']), None)
        if existing is None:
            target = _checked_path(Path(destination))
            if not Path(destination).is_absolute() or target.exists() or store.run_dir.resolve() in target.parents:
                raise StateStoreError('Evidence recovery requires a new absolute destination outside its source.')
            ordinary = cp.preview(store, report['changes'], package_sources(), checkpoint_id=report['selected']['checkpoint_id'])
            if augment_preview(store, ordinary, report['wire_encoding'], ledger) != report:
                raise StateStoreError('Evidence recovery code, budget, or source changed; preview again.')
        lineage = 'repair-lineage-' + digest(dict(source_head=report['source_head'], checkpoint=report['selected']['checkpoint_id']))
        claim = ledger.claim_engineering_repair(lineage_id=lineage, source_head=report['source_head'],
            source_scope=report['source_scope'], preview_sha256=report['preview_sha256'],
            destination=destination, created_at=created_at)
        created_at = claim['created_at']
        target = _checked_path(Path(claim['destination']))
        marker = target / 'control' / 'checkpoint-restored.json'
        if target.exists():
            if not marker.is_file():
                raise StateStoreError('Claimed evidence recovery has no completion record.')
            result = json.loads(marker.read_bytes())
            with AgentStateStoreV2.open(target, codecs=tuple(store._codecs.values()), validators=store._validators,
                    audit_on_open=False, allow_codec_superset=True) as child:
                saved = cp.latest_continuation(child.view())
                if (result.get('ownership_claim') != claim or saved is None or saved.get('ownership_claim') != claim
                        or (target / 'control' / 'checkpoint-building.json').exists()):
                    raise StateStoreError('Existing evidence successor differs from its owner claim.')
            return dict(result, idempotent_reuse=True, destination=str(target))
        if package_sources() != report['new_sources']:
            raise StateStoreError('Interrupted evidence recovery requires its frozen implementation.')
        number = 0
        while True:
            staging = target.with_name(target.name + '.checkpoint-building-' + str(number))
            if not staging.exists():
                break
            number += 1
        checkpoint = report['selected']
        reference = StateRef.parse(checkpoint['state_ref'])
        with _open_prefix(store, staging, reference) as child:
            branch_id = claim['successor_scope']
            snapshots = report['inherited_controls']
            refs = _tail_refs(report['source_tail'])
            for name, field in [('model_recovery', 'authority_ref'), ('stage_boundary', 'source_ref'),
                                ('first_result_boundary', 'source_ref')]:
                if snapshots.get(name) is not None:
                    refs.append(ObjectRef.parse(snapshots[name][field]))
            originals = _copy_originals(store, child, refs)
            inherited = [model_recovery.prepare_inherited_grant(child, snapshot=snapshots['model_recovery'],
                branch_id=branch_id, source_head=report['source_head'], created_at=created_at),
                stage_boundary.prepare_inherited_boundary(child, snapshot=snapshots['stage_boundary'],
                branch_id=branch_id, source_head=report['source_head'], created_at=created_at)]
            if snapshots.get('first_result_boundary') is not None:
                from .first_result_boundary import update
                inherited.append(update(child, snapshots['first_result_boundary']['record']))
            preview_ref = child.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(report))
            row = dict(schema_version=CONTINUATION, branch_id=branch_id, checkpoint=checkpoint,
                source_head=report['source_head'], changes=report['changes'], new_sources=report['new_sources'],
                parent_scope=report['source_scope'], inherited_controls=snapshots, skill_specs=report['new_skill_specs'],
                created_at=created_at, ownership_claim=claim, preview_sha256=report['preview_sha256'], preview_ref=preview_ref.as_dict(),
                **{k:report[k] for k in ('wire_encoding', 'source_tail', 'budget_owner_scope', 'budget_allocation_owners', 'scope_budget',
                    'source_ancestor_scopes', 'anchor_structural_repairs')})
            ref = child.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row))
            paused = control_batch(child, status='paused', reason_code='checkpoint_restored', created_at=created_at)
            updates = (*[u for u in paused.updates if u.collection != 'run_summaries'],
                StateUpdate('checkpoint_continuations', branch_id, ref),
                *(u for u in inherited if u is not None))
            updates = (*updates, *summary_updates(child, status='paused', reason_code='checkpoint_restored',
                created_at=created_at, pending_updates=updates))
            child.commit(reference, CommitBatch(updates, audit_refs=(*originals, preview_ref), reason='checkpoint_restored'))
            result = dict(branch_id=branch_id, research_run_id=child.run_id, checkpoint=checkpoint,
                state_ref=child.head().as_dict(), status='paused', prefix_audit=child.opening_audit,
                ownership_claim=claim, source_head=report['source_head'], budget_owner_scope=report['budget_owner_scope'],
                inherited_controls=snapshots, inherited_calls=len(child.view().references('model_calls')), new_model_calls=0)
        atomic_write_json(staging / 'control' / 'checkpoint-restored.json', result)
        (staging / 'control' / 'checkpoint-building.json').unlink()
        staging.rename(target)
        return dict(result, destination=str(target))


def inherited_failures(view):
    record = current(view)
    return [] if record is None else deepcopy(record[1]['source_tail']['failed_work']['failures'])


def inherited_usage(view, kind):
    from .stage_checkpoints import continuation_refs
    for _, ref in continuation_refs(view):
        row = view.continuation_metadata(ref)
        if row['schema_version'] == CONTINUATION:
            return row['usage_delta'][kind]
    return {}


def assert_owner(view, ledger):
    from .stage_checkpoints import latest_continuation
    row = latest_continuation(view)
    if row is None or row['schema_version'] != CONTINUATION:
        return
    if ledger is None or row['ownership_claim'] not in ledger.repair_claims():
        raise StateStoreError('Evidence recovery requires its original campaign ownership authority.')


def exhausted_anchor(view, invocation):
    """A fresh anchor plus one structural repair; old failures remain diagnostic."""
    if invocation['capability_id'] != ANCHOR:
        return None
    record = current(view)
    if record is None:
        return None
    from .execution_state import read_skill_executions
    boundary = view.version_sequence('checkpoint_continuations', record[1]['branch_id'])
    failed = [row for row in read_skill_executions(view)
        if row['skill_invocation']['capability_id'] == ANCHOR
        and view.version_sequence('executions', row['skill_invocation']['invocation_id']) > boundary
        and row['skill_result']['reason_code'] == 'model_output_invalid']
    if len(failed) > record[1]['anchor_structural_repairs']:
        return view.reference('executions', failed[-1]['skill_invocation']['invocation_id'])
    return None
