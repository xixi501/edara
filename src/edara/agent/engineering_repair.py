"""Audited source replacement for an unfinished, bounded Proposal operation.

The original event stream and responses remain intact.  A continuation explicitly
supersedes scheduling rights, never claims that the old scientific work completed.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .store_v2 import (AgentStateStoreV2, CommitBatch, ObjectRef, StateRef,
    StateStoreError, StateUpdate, canonical_bytes, digest, _checked_path)

CONTINUATION_WIRE = 'edara.checkpoint-continuation/v7'
CONTINUATION_RESPONSE = 'edara.checkpoint-continuation/v9'
PREVIEW_RESPONSE = 'edara.engineering-repair-preview/v5'
RESPONSE_REPAIR = 'edara.engineering-repair/v5'
CAPACITY_REPAIR = 'edara.engineering-repair/v6'
PREVIEW_WIRE = 'edara.engineering-repair-preview/v4'
CONTINUATION = 'edara.checkpoint-continuation/v4'
CONTINUATION_PROGRESS = 'edara.checkpoint-continuation/v5'
CONTINUATION_HELD = 'edara.checkpoint-continuation/v6'
PREVIEW_HELD = 'edara.engineering-repair-preview/v3'
HELD_REPAIR = 'edara.engineering-repair/v3'
PREVIEW = 'edara.engineering-repair-preview/v1'
PREVIEW_PROGRESS = 'edara.engineering-repair-preview/v2'
REPAIR = 'edara.engineering-repair/v1'
CAPABILITIES = {'proposal.experiment.design', 'proposal.design.revise'}
STOP_REASONS = {'context_management_blocked', 'engineering_failure', 'model_output_invalid', 'no_legal_action'}


def _records(view, *, metadata=False):
    from .stage_checkpoints import continuation_refs
    rows = [(seq, view.continuation_metadata(ref) if metadata else json.loads(view.read_blob(ref)))
        for seq, ref in continuation_refs(view)]
    return [(seq, row) for seq, row in rows
        if row.get('schema_version') in {CONTINUATION, CONTINUATION_PROGRESS, CONTINUATION_HELD, CONTINUATION_WIRE, CONTINUATION_RESPONSE}]


def _repairs(view):
    from .retained_review import SCHEMA as RECEIVED_REPAIR
    return [row['repair'] for _, row in sorted(_records(view, metadata=True))
        if row['repair']['schema_version'] not in {HELD_REPAIR, RECEIVED_REPAIR}]


def superseded_invocations(view):
    return {row['source_invocation_id'] for row in _repairs(view)}


def superseded_turns(view):
    return {row['source_turn_id'] for row in _repairs(view)}


def superseded_contexts(view):
    return {key for row in _repairs(view) for key in row['superseded_context_ids']}


def superseded_call_ids(view):
    return {key for row in _repairs(view) for key in row['superseded_call_ids']}


def active_repair(view):
    from .retained_review import SCHEMA as RECEIVED_REPAIR
    from .stage_checkpoints import continuation_refs
    refs = continuation_refs(view)
    if not refs:
        return None
    row = view.continuation_metadata(refs[0][1])
    if row.get('repair') is None or row['repair']['schema_version'] in {HELD_REPAIR, RECEIVED_REPAIR}:
        return None
    return deepcopy(json.loads(view.read_blob(refs[0][1]))['repair'])


def _matches(row, call):
    from .skill_contracts import canonical_sha256
    from .retained_review import SCHEMA as RECEIVED_REPAIR
    repair = row['repair']
    return (repair['schema_version'] not in {HELD_REPAIR, RECEIVED_REPAIR}
        and call['capability_id'] == repair['capability_id']
        and call['plan_node_id'] == repair['plan_node_id']
        and call['inputs'] == repair['original_inputs']
        and call['skill_spec_sha256'] == canonical_sha256(repair['target_spec'])
        and call['invocation_id'] != repair['source_invocation_id'])


def seed_for_invocation(view, call):
    """Resolve at the invocation's historical branch, not the latest repair head."""
    from .work_successor import seed_for_invocation as successor_seed
    selected = successor_seed(view, call)
    if selected is not None:
        return selected
    source = StateRef.parse(call['source_state_ref'])
    if (source.run_id != view.state_ref.run_id or source.sequence > view.state_ref.sequence
            or view.state_ref_at(source.sequence) != source):
        raise StateStoreError('Engineering repair invocation has another historical source state.')
    from .stage_checkpoints import continuation_refs
    applicable = continuation_refs(view, cutoff=source.sequence)
    if not applicable:
        return None
    branch_sequence, selected = applicable[0]
    row = json.loads(view.read_blob(selected))
    if row['schema_version'] not in {CONTINUATION, CONTINUATION_PROGRESS, CONTINUATION_WIRE, CONTINUATION_RESPONSE} or row['repair']['schema_version'] == HELD_REPAIR or not _matches(row, call):
        return None
    candidates = [view.read_object(ref)['invocation'] for key, ref in view.references('skill_invocations')
                  if key != row['repair']['source_invocation_id']
                  and _matches(row, view.read_object(ref)['invocation'])
                  and view.read_object(ref)['invocation']['source_state_ref']['sequence'] >= branch_sequence]
    if candidates and min(candidates, key=lambda c:c['source_state_ref']['sequence'])['invocation_id'] != call['invocation_id']:
        raise StateStoreError('The engineering repair seed already belongs to another invocation.')
    return deepcopy(row['repair']['seed'])


def pending_repair(view):
    repair = active_repair(view)
    if repair is None:
        return None
    from .stage_checkpoints import latest_continuation
    row = latest_continuation(view)
    sequence = view.version_sequence('checkpoint_continuations', row['branch_id'])
    prepared = [(key, ref) for key, ref in view.references('skill_invocations')
        if view.read_object(ref)['invocation']['source_state_ref']['sequence'] >= sequence
        and _matches(row, view.read_object(ref)['invocation'])]
    if len(prepared) > 1:
        raise StateStoreError('Engineering repair prepared more than one successor invocation.')
    if prepared and view.reference('executions', prepared[0][0]) is not None:
        return None
    return dict(repair, prepared_ref=None if not prepared else prepared[0][1].as_dict())


def match_new_invocation(view, call):
    """A preserved Policy choice authorizes exactly one newly prepared execution."""
    repair = pending_repair(view)
    if repair is None:
        return False
    _, row = max((seq, row) for seq, row in _records(view, metadata=True)
        if row['repair']['lineage_id'] == repair['lineage_id']
        and row['repair']['source_invocation_id'] == repair['source_invocation_id'])
    if not _matches(row, call):
        return False
    source = StateRef.parse(call['source_state_ref'])
    if source.run_id != view.state_ref.run_id or source.sequence < view.version_sequence('checkpoint_continuations', row['branch_id']):
        return False
    return seed_for_invocation(view, call) is not None


def _part_owner(prompt):
    from .proposal_parts_v5 import decode_inputs
    try:
        body = json.loads(prompt) if isinstance(prompt, str) else prompt
        if not isinstance(body, dict):
            return None
        inputs = decode_inputs(body.get('inputs', {}))
        node = inputs.get('composition', {}).get('node_id')
        return node if isinstance(node, str) and node else None
    except (ValueError, TypeError, KeyError, StateStoreError):
        return None


def inherited_context_allowance(view, invocation, prompt):
    """Keep exhausted helper work spent when only request representation changes."""
    from .work_successor import for_node
    selected = for_node(view, invocation['plan_node_id'])
    if selected is not None:
        source = view.at(StateRef.parse(selected['source_state_ref']))
        prepared_ref = selected['binding']['source_prepared_ref']
        original = source.read_object(ObjectRef.parse(prepared_ref))['invocation']
        prior = inherited_context_allowance(source, original, prompt)
        owner = _part_owner(prompt)
        ids, rounds, durations = set(prior['source_context_ids']), prior['inherited_rounds'], [prior['inherited_activity_ms']]
        for key, ref in source.references('context_plans'):
            plan = source.read_object(ref)
            if plan.get('prepared_ref') != prepared_ref or ref.sha256 in ids:
                continue
            if owner is not None and _part_owner(plan['prompt']) not in {None, owner}:
                continue
            count, duration = _helper_usage(source, key)
            ids.add(ref.sha256); rounds += count; durations.append(duration)
        return dict(source_context_ids=sorted(ids), inherited_rounds=rounds,
            inherited_activity_ms=None if None in durations else sum(durations))
    if seed_for_invocation(view, invocation) is None:
        return dict(source_context_ids=[], inherited_rounds=0, inherited_activity_ms=0)
    source = StateRef.parse(invocation['source_state_ref'])
    records = [(sequence, row) for sequence, row in _records(view, metadata=True) if sequence <= source.sequence]
    _, row = max(records, key=lambda pair: pair[0])
    owner = _part_owner(prompt)
    history = row['repair']['helper_history']
    selected = [item for item in history if owner is None or item['node_id'] in {None, owner}]
    # Historical v3 summaries had no persisted activity duration. Unknown time is
    # explicit; it must not be interpreted as a fresh zero-cost helper window.
    activity = [item.get('activity_ms') for item in selected]
    return dict(source_context_ids=sorted({item['plan_ref']['sha256'] for item in selected}),
        inherited_rounds=sum(item['invalid_round_count'] for item in selected),
        inherited_activity_ms=None if any(value is None for value in activity) else sum(activity))


def assert_active_operation(view, operation_id):
    if any(operation_id.startswith(key + ':') or operation_id == key
           for key in superseded_invocations(view)):
        raise StateStoreError('This model operation was superseded by an engineering repair.')
    if any(key in operation_id for key in superseded_contexts(view)):
        raise StateStoreError('This context helper exhausted or transferred its original repair operation.')


def assert_active_scope(store, ledger):
    from .stage_checkpoints import execution_scope
    view = store.view()
    scope = execution_scope(view)
    from .checkpoint_recovery import assert_owner
    assert_owner(view, ledger)
    if ledger is not None and hasattr(ledger, 'assert_repair_owner'):
        ledger.assert_repair_owner(scope, directory=store.run_dir)
        records = _records(view, metadata=True)
        if records:
            current = [row for _, row in records if row['branch_id'] == scope]
            if len(current) != 1 or current[0]['campaign_claim'] not in ledger.repair_claims():
                raise StateStoreError('Engineering repair scope lacks its complete original campaign ownership claim.')
    elif _records(view, metadata=True):
        raise StateStoreError('Engineering repair requires its original campaign ownership authority.')


def _config(view):
    from .task_state import read_task_root
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))


def _helper_usage(view, plan_id):
    """All transport attempts spend time; replacements retain one logical round."""
    from .model_transport import activity_milliseconds
    durations, operations = [], {}
    for call_id, ref in view.references('model_calls'):
        record = view.read_object(ref)
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        op = request['operation_id']
        prefixes = ('context4:', 'context:', 'context-coverage:')
        if (not any(op.startswith(prefix + plan_id + ':') for prefix in prefixes)
                or record['phase'] == 'prepared'):
            continue
        durations.append(activity_milliseconds(view, call_id))
        if op.startswith('context4:'):
            sequence, step, attempt = op.split(':')[2:]
        else:
            sequence, attempt = op.split(':')[2:]
            step = 'coverage' if op.startswith('context-coverage:') else 'extract'
        operations.setdefault((sequence, step), set()).add(attempt)
    activity = None if any(value is None for value in durations) else sum(durations)
    return max((len(attempts) for attempts in operations.values()), default=0), activity


def _held_design_frontier(view, work_policy, calls):
    from .research_work_policy import POLICY, effective
    from .stage_boundary import status
    from .turn_state import pending_turn
    from .context_management import pending_plans
    boundary = status(view)
    if (work_policy != POLICY or effective(view) != POLICY
            or boundary['state'] != 'awaiting_release' or view.references('subject_calls')
            or pending_turn(view) is not None or pending_plans(view)
            or any(row['phase'] != 'committed' for _, row in calls)):
        raise StateStoreError('Source upgrade requires an idle unreleased development design and no Subject calls.')
    design = {key:deepcopy(value) for key,value in boundary['design'].items() if key != 'oracle'}
    records = _records(view)
    lineage = (max(records, key=lambda pair:pair[0])[1]['repair']['lineage_id'] if records else
        'repair-lineage-' + digest(dict(run_id=view.state_ref.run_id, retained_design=design)))
    return dict(schema_version=HELD_REPAIR, work_policy=deepcopy(work_policy), lineage_id=lineage,
        retained_design=design, prior_completed_execution_ref=design['producer_ref'],
        disposition='retained_reviewed_design_source_upgrade', capacity_reauthorization_required=True,
        automatic_dispatch=False)


def _continuation_schema(repair, wire_encoding=None):
    if repair['schema_version'] in {RESPONSE_REPAIR, CAPACITY_REPAIR}:
        return CONTINUATION_RESPONSE
    if wire_encoding is not None:
        return CONTINUATION_WIRE
    return (CONTINUATION_HELD if repair['schema_version'] == HELD_REPAIR else
        CONTINUATION_PROGRESS if repair.get('work_policy') else CONTINUATION)


def _preview_schema(repair, wire_encoding=None):
    if repair['schema_version'] in {RESPONSE_REPAIR, CAPACITY_REPAIR}:
        return PREVIEW_RESPONSE
    if wire_encoding is not None:
        return PREVIEW_WIRE
    return (PREVIEW_HELD if repair['schema_version'] == HELD_REPAIR else
        PREVIEW_PROGRESS if repair.get('work_policy') else PREVIEW)


def _frontier(view, target_specs, work_policy=None, *, allow_held_design=False, response_recovery=None, capacity_profile=None):
    capacity_change = capacity_profile is not None
    previous_capacity_repair = active_repair(view) if capacity_change else None
    if capacity_change:
        from .model_capacity import validate_profile, PROFILE_V3, _baseline, _after, maximum_profile
        validate_profile(capacity_profile)
        if (capacity_profile['schema_version'] != PROFILE_V3 or previous_capacity_repair is None
                or 'response_window' not in previous_capacity_repair or response_recovery is not None
                or maximum_profile(view) == capacity_profile):
            raise StateStoreError('Capacity transition requires an existing response window and a changed explicit profile.')
        _after(_baseline(view)[1], capacity_profile)
    control = view.get('run_control', 'current')
    unstarted = pending_repair(view) if control and control['reason_code'] == 'engineering_repair_restored' else None
    restored = unstarted is not None and unstarted['prepared_ref'] is None
    held_stop = (allow_held_design and control is not None and
        control['reason_code'] in {'stage_boundary_reached', 'engineering_repair_restored'})
    if control is None or control['status'] != 'paused' or (control['reason_code'] not in STOP_REASONS and not restored and not held_stop
            and not (capacity_change and control['reason_code'] == 'user_paused')):
        raise StateStoreError('Engineering repair requires a paused structural or capacity failure.')
    from .research_revision import pending_requests
    if pending_requests(view):
        raise StateStoreError('Resolve the pending scientific revision before engineering repair.')
    from .model_recovery import active_calls
    calls = active_calls(view)
    if any(row['phase'] == 'dispatched' or row['phase'] == 'prepared' and not capacity_change for _, row in calls):
        raise StateStoreError('Resolve all prepared or unknown model requests before engineering repair.')
    for collection in ('subject_calls', 'network_operations'):
        if any(view.read_object(ref)['phase'] != 'received' for _, ref in view.references(collection)):
            raise StateStoreError('An unresolved external operation prevents engineering repair.')
    unfinished = [(key, ref) for key, ref in view.references('skill_invocations')
        if view.reference('executions', key) is None and key not in superseded_invocations(view)]
    if not unfinished and not capacity_change:
        pending = pending_repair(view)
        if pending is not None and pending['prepared_ref'] is None:
            # No new call or draft exists to rebuild a seed from. Transfer the
            # exact prior repair, under a new campaign ownership claim.
            targets = [spec for spec in target_specs
                if spec['capability_id'] == pending['capability_id']]
            if targets != [pending['target_spec']] or work_policy != pending.get('work_policy'):
                raise StateStoreError('Unstarted repair must retain its target Skill and work policy.')
            return {key: deepcopy(value) for key, value in pending.items() if key != 'prepared_ref'}
    if not unfinished and allow_held_design:
        return _held_design_frontier(view, work_policy, calls)
    if len(unfinished) != 1:
        raise StateStoreError('Engineering repair requires exactly one unfinished Proposal invocation.')
    invocation_id, invocation_ref = unfinished[0]
    prepared = view.read_object(invocation_ref)
    call = prepared['invocation']
    if call['capability_id'] == 'proposal.design.review' and response_recovery is None and not capacity_change:
        from .retained_review import frontier
        return frontier(view, invocation_ref, target_specs, work_policy, calls)
    response_capabilities = {'proposal.hypothesis.select', 'proposal.method.design',
        'proposal.experiment.design', 'proposal.design.review'}
    if response_recovery is not None or capacity_change:
        from .proposal_delivery import enabled
        if not enabled(view) or call['capability_id'] not in response_capabilities:
            raise StateStoreError('Response recovery requires the original research-Proposal boundary.')
        if not capacity_change and any('response_window' in row['repair'] for _, row in _records(view)):
            raise StateStoreError('This case already used its explicit response recovery window.')
    elif call['capability_id'] not in CAPABILITIES:
        raise StateStoreError('Engineering repair only supports Proposal design and linked revision.')
    if view.get('plan_nodes', call['plan_node_id'])['node']['state'] != 'ready':
        raise StateStoreError('The original scientific node is no longer a ready compatible operation.')
    turns = [(key, ref) for key, ref in view.references('turn_invocations') if ref == invocation_ref]
    if turns:
        if len(turns) != 1:
            raise StateStoreError('Engineering repair has ambiguous original scientific selection.')
        turn_id = turns[0][0]
    else:
        previous = active_repair(view)
        if previous is None or seed_for_invocation(view, call) is None:
            raise StateStoreError('Engineering repair lacks its original Policy decision.')
        turn_id = previous['source_turn_id']
    turn_ref = view.reference('turn_decisions', turn_id)
    if turn_ref is None:
        raise StateStoreError('Engineering repair lost the preserved scientific decision.')
    target = [spec for spec in target_specs if spec['capability_id'] == call['capability_id']]
    if len(target) != 1:
        raise StateStoreError('Engineering repair target Skill is missing or ambiguous.')
    from .proposal_repair_seed import build_repair_seed, build_response_seed
    if capacity_change:
        previous = previous_capacity_repair
        if (previous['capability_id'] != call['capability_id'] or previous['original_inputs'] != call['inputs']
                or seed_for_invocation(view, call) is None):
            raise StateStoreError('Capacity transition cannot replace a scientific duty or its preserved inputs.')
        seed = deepcopy(previous['seed'])
    else:
        seed = (build_response_seed(view, invocation_id, response_recovery) if response_recovery is not None
            else build_repair_seed(view, invocation_id, target_spec=target[0]))
    if work_policy is not None and response_recovery is None and not capacity_change:
        from .research_work_policy import validate
        validate(work_policy)
        if seed.get('work_policy') != work_policy:
            raise StateStoreError('Repair work policy differs from its target seed.')
    contexts = [(key, ref, view.read_object(ref)) for key, ref in view.references('context_plans')
        if view.read_object(ref).get('prepared_ref') == invocation_ref.as_dict()
        and key not in superseded_contexts(view)]
    helper_history = []
    for key, ref, plan in contexts:
        records = [dict(ref=r.as_dict(), value=view.read_object(r))
            for _, r in view.references('context_management')
            if view.read_object(r).get('plan_ref') == ref.as_dict()]
        from .context_encoding import capsule_body
        # Ownership needs only the saved query. Valid older capsules do not
        # contain the fragment descriptors used by context-management documents.
        captured_query = (None if plan['snapshot'] is None
            else capsule_body(plan['snapshot'])['query'])
        rounds, activity_ms = _helper_usage(view, key)
        if plan.get('implementation') not in {'context-manager/v4', 'context-manager/v5', 'context-manager/v6'}:
            rounds = max(rounds, sum(r['value']['status'] == 'invalid' for r in records))
        helper_history.append(dict(plan_ref=ref.as_dict(), records=records,
            node_id=_part_owner(captured_query),
            operation_id=plan['operation_id'], activity_ms=activity_ms,
            invalid_round_count=rounds))
    # Preserve helper histories through sequential source repairs as well.
    previous = active_repair(view)
    prior_completed_execution_ref = None
    prior_records = _records(view)
    if previous is None and prior_records:
        latest = max(prior_records, key=lambda pair:pair[0])[1]['repair']
        if latest['schema_version'] == HELD_REPAIR:
            prior_completed_execution_ref = latest['retained_design']['producer_ref']
        from .retained_review import SCHEMA as RECEIVED_REPAIR
        if latest['schema_version'] == RECEIVED_REPAIR:
            completed_ref = view.reference('executions', latest['source_invocation_id'])
            if completed_ref is None:
                raise StateStoreError('Finish the retained Review before starting another repair lineage.')
            prior_completed_execution_ref = completed_ref.as_dict()
    if previous is not None and seed_for_invocation(view, call) is None:
        prior_row = next(row for _,row in _records(view) if row['repair'] == previous)
        prior_calls = [key for key,ref in view.references('skill_invocations')
            if _matches(prior_row, view.read_object(ref)['invocation'])
            and view.read_object(ref)['invocation']['source_state_ref']['sequence'] >=
                view.version_sequence('checkpoint_continuations', prior_row['branch_id'])]
        completed = [view.reference('executions',key) for key in prior_calls
            if view.reference('executions',key) is not None
            and view.get('executions',key)['skill_result']['status'] == 'completed']
        if len(completed) != 1:
            raise StateStoreError('Finish the prior repaired scientific operation before starting another repair lineage.')
        prior_completed_execution_ref = completed[0].as_dict()
        previous = None
    helper_history = ([] if previous is None else previous['helper_history']) + helper_history
    superseded_calls = []
    for key, record in calls:
        if record['phase'] == 'committed':
            continue
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        helper = any(request['operation_id'].startswith(prefix + key + ':')
            for key, _, _ in contexts for prefix in ('context:', 'context-coverage:', 'context4:'))
        if not request['operation_id'].startswith(invocation_id + ':') and not helper:
            raise StateStoreError('An unrelated saved response prevents this bounded engineering repair.')
        superseded_calls.append(key)
    lineage = (previous['lineage_id'] if previous is not None else 'repair-lineage-' + digest(dict(
        run_id=view.state_ref.run_id, source_invocation_id=invocation_id)))
    if response_recovery is not None or capacity_change:
        from .stage_checkpoints import latest_continuation
        parent = latest_continuation(view)
        ownership = None if parent is None else parent.get('campaign_claim', parent.get('ownership_claim'))
        if ownership is not None:
            lineage = ownership['lineage_id']  # Retain the campaign owner chain, including checkpoint/v8 ancestry.
    response_window = None
    if capacity_change:
        response_window = deepcopy(previous_capacity_repair['response_window'])
    elif response_recovery is not None:
        from .proposal_response_protocol import DELIVERY
        response_window = dict(schema_version=DELIVERY,
            window_id='response-window-' + digest(dict(lineage_id=lineage, source_state_ref=view.state_ref.as_dict())),
            source_state_ref=view.state_ref.as_dict(), source_call_id=seed['source_call_id'],
            diagnostic_questions=deepcopy(seed['diagnostic_questions']), assisted_development=True,
            max_stage_remedies=1)
    capacity_binding = None
    if capacity_change:
        capacity_binding = dict(schema_version='edara.response-capacity-transition/v1',
            profile=deepcopy(capacity_profile), profile_sha256=digest(capacity_profile),
            window_id=response_window['window_id'],
            calls=[dict(call_id=key, call_ref=view.reference('model_calls', key).as_dict(),
                request_ref=record['request_ref'], response_ref=record['response_ref'], phase=record['phase'])
                for key, record in sorted(calls) if key in superseded_calls])
        if not capacity_binding['calls']:
            raise StateStoreError('Capacity transition has no failed or unsent request to supersede.')
    return dict(schema_version=CAPACITY_REPAIR if capacity_change else RESPONSE_REPAIR if response_window else 'edara.engineering-repair/v2' if work_policy else REPAIR,
        **({'capacity_transition': capacity_binding} if capacity_change else {}),
        **({'response_window': response_window} if response_window else {}),
        **({'work_policy': deepcopy(work_policy)} if work_policy else {}), lineage_id=lineage, source_invocation_id=invocation_id,
        source_invocation_ref=invocation_ref.as_dict(), source_turn_id=turn_id,
        source_turn_ref=turn_ref.as_dict(), plan_node_id=call['plan_node_id'],
        capability_id=call['capability_id'], original_inputs=deepcopy(call['inputs']),
        prior_completed_execution_ref=prior_completed_execution_ref,
        target_spec=target[0], seed=seed, seed_sha256=digest(seed),
        superseded_call_ids=sorted(superseded_calls), superseded_context_ids=sorted(key for key, _, _ in contexts),
        helper_history=helper_history, disposition='superseded_by_engineering_repair',
        capacity_reauthorization_required=True, automatic_dispatch=False)


def checkpoint_repair_blocker(view):
    """Read-only preview hint; restore repeats it under the campaign writer lock."""
    from .checkpoint_recovery import current
    if current(view) is not None:
        return 'Stage restore cannot discard the bounded Evidence recovery or refresh its anchor repair allowance.'
    if _records(view, metadata=True):
        return 'Ordinary stage restore cannot discard or transfer an engineering repair lineage; use engineering repair continuation.'
    config = _config(view)
    campaign = config.get('campaign')
    if campaign is None:
        return None
    from .stage_checkpoints import execution_scope
    directory = _checked_path(Path(campaign['directory']) / 'engineering-repairs')
    for path in sorted(directory.glob('*.json')) if directory.exists() else ():
        row = json.loads(_checked_path(path).read_bytes())
        if row.get('source_scope') == execution_scope(view):
            return 'The source scope already transferred to an engineering repair successor; ordinary stage restore cannot refresh its counters.'
    return None


def preview(store, changes, new_sources, *, reason, work_policy=None, wire_encoding=None, response_recovery=None, capacity_profile=None):
    from . import stage_checkpoints as cp, model_recovery, stage_boundary
    from .runtime import skill_specs
    view = store.view()
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Engineering repair requires a concrete reason.')
    config = _config(view)
    campaign = config.get('campaign')
    if not isinstance(campaign, dict) or campaign.get('bucket') != 'research':
        raise StateStoreError('Engineering repair requires the original shared research campaign.')
    # Existing evidence-stage scientific material cannot be migrated by this protocol.
    if cp.check_changes(changes, cp.effective_sources(view), new_sources, 'evidence_ready'):
        raise StateStoreError('Engineering repair changes invalidate retained evidence-stage contracts.')
    from .research_work_policy import effective, validate
    selected_policy = effective(view) if work_policy is None else validate(work_policy)
    configured = dict(config, work_policy=selected_policy) if selected_policy else config
    specs = cp.validate_skill_specs(skill_specs(configured))
    repair = _frontier(view, specs, selected_policy, allow_held_design=True, response_recovery=response_recovery, capacity_profile=capacity_profile)
    if (repair['schema_version'] == HELD_REPAIR
            and cp.check_changes(changes, cp.effective_sources(view), new_sources, 'design_ready')):
        raise StateStoreError('Source upgrade invalidates the retained reviewed design.')
    controls = dict(model_recovery=model_recovery.continuation_snapshot(view, compact=True),
                    stage_boundary=stage_boundary.continuation_snapshot(view, retained_view=view, compact=True))
    if response_recovery is None and capacity_profile is None and (controls['stage_boundary'] is None or controls['stage_boundary']['until'] != 'design_ready'):
        raise StateStoreError('Engineering repair requires the design discussion stop boundary.')
    receipt = _checked_path(Path(campaign['directory']) / 'research.json').read_bytes()
    manifest = _checked_path(Path(campaign['directory']) / 'campaign.json').read_bytes()
    if hashlib.sha256(manifest).hexdigest() != campaign['manifest_sha256']:
        raise StateStoreError('Engineering repair campaign manifest differs.')
    from .context_wire_policy import effective as selected_wire, validate as validate_wire
    wire_encoding = selected_wire(view) if wire_encoding is None else validate_wire(wire_encoding)
    body = dict(schema_version=_preview_schema(repair,wire_encoding),
        **({'wire_encoding':wire_encoding} if wire_encoding is not None else {}), source_head=view.state_ref.as_dict(),
        source_scope=cp.execution_scope(view), changes=changes, new_sources=new_sources,
        new_skill_specs=specs, repair=repair, inherited_controls=controls,
        campaign=dict(campaign), campaign_receipt_sha256=hashlib.sha256(receipt).hexdigest(),
        reason=reason, audit_required=True, automatic_dispatch=False)
    return dict(body, preview_sha256=digest(body))


def validate_transition(view, batch):
    """Recompute all source claims from historical state; never read the live ledger."""
    from . import stage_checkpoints as cp, model_recovery, stage_boundary
    updates = [u for u in batch.updates if u.collection == 'checkpoint_continuations']
    if len(updates) != 1:
        raise StateStoreError('Engineering repair requires one continuation record.')
    item = updates[0]
    row = json.loads(view.read_blob(item.value))
    fields = {'schema_version', 'branch_id', 'source_head', 'changes', 'new_sources', 'parent_scope',
        'created_at', 'inherited_controls', 'skill_specs', 'repair', 'campaign_claim', 'preview_sha256', 'reason',
        'campaign_receipt_sha256'}
    if row.get('schema_version') == CONTINUATION_WIRE or row.get('schema_version') == CONTINUATION_RESPONSE and 'wire_encoding' in row:
        from .context_wire_policy import validate as validate_wire
        validate_wire(row.get('wire_encoding'))
        fields.add('wire_encoding')
    if row.get('schema_version') == CONTINUATION_RESPONSE:
        fields.add('source_ancestor_scopes')
        if row.get('source_ancestor_scopes') != cp.ancestor_scopes(view):
            raise StateStoreError('Response continuation changed its budget ancestry.')
    if (set(row) != fields or row['schema_version'] not in {CONTINUATION, CONTINUATION_PROGRESS, CONTINUATION_HELD, CONTINUATION_WIRE, CONTINUATION_RESPONSE}
            or row['branch_id'] != item.key or not item.key.startswith('continuation-')
            or view.reference('checkpoint_continuations', item.key) is not None
            or row['source_head'] != view.state_ref.as_dict()
            or row['parent_scope'] != cp.execution_scope(view)):
        raise StateStoreError('Engineering repair continuation identity differs.')
    specs = cp.validate_skill_specs(row['skill_specs'])
    if cp.check_changes(row['changes'], cp.effective_sources(view), row['new_sources'], 'evidence_ready'):
        raise StateStoreError('Engineering repair invalidated preserved evidence contracts.')
    selected_policy = row['repair'].get('work_policy')
    if _continuation_schema(row['repair'],row.get('wire_encoding')) != row['schema_version']:
        raise StateStoreError('Repair policy and continuation version differ.')
    held = row['repair']['schema_version'] == HELD_REPAIR
    if held and cp.check_changes(row['changes'], cp.effective_sources(view), row['new_sources'], 'design_ready'):
        raise StateStoreError('Source upgrade invalidated the retained reviewed design.')
    capacity_profile = (row['repair']['capacity_transition']['profile']
        if row['repair']['schema_version'] == CAPACITY_REPAIR else None)
    recovery = None if row['schema_version'] != CONTINUATION_RESPONSE or capacity_profile is not None else {
        key: row['repair']['response_window'][key] for key in ('source_call_id', 'diagnostic_questions')}
    if row['repair'] != _frontier(view, specs, selected_policy, allow_held_design=held, response_recovery=recovery, capacity_profile=capacity_profile):
        raise StateStoreError('Engineering repair altered its original drafts, counts or scientific selection.')
    saved_recovery = row['inherited_controls'].get('model_recovery')
    compact = isinstance(saved_recovery, dict) and saved_recovery.get('schema_version') == model_recovery.HANDOFF_SCHEMA
    expected_controls = dict(model_recovery=model_recovery.continuation_snapshot(view, compact=compact),
        stage_boundary=stage_boundary.continuation_snapshot(view, retained_view=view, compact=(row['inherited_controls']['stage_boundary'] or {}).get('schema_version') == 'edara.stage-boundary-handoff/v2'))
    if row['inherited_controls'] != expected_controls or (recovery is None and capacity_profile is None and expected_controls['stage_boundary'] is None):
        raise StateStoreError('Engineering repair changed its inherited operational boundaries.')
    receipt_hash = row['campaign_receipt_sha256']
    if (not isinstance(receipt_hash, str) or len(receipt_hash) != 64
            or any(c not in '0123456789abcdef' for c in receipt_hash)):
        raise StateStoreError('Engineering repair campaign receipt binding is invalid.')
    preview_body = dict(schema_version=_preview_schema(row['repair'],row.get('wire_encoding')),
        **({'wire_encoding':row['wire_encoding']} if 'wire_encoding' in row else {}), source_head=row['source_head'],
        source_scope=row['parent_scope'], changes=row['changes'], new_sources=row['new_sources'],
        new_skill_specs=specs, repair=row['repair'], inherited_controls=row['inherited_controls'],
        campaign=_config(view)['campaign'], campaign_receipt_sha256=receipt_hash,
        reason=row['reason'], audit_required=True, automatic_dispatch=False)
    if row['preview_sha256'] != digest(preview_body):
        raise StateStoreError('Engineering repair continuation differs from its complete frozen preview.')
    claim = row['campaign_claim']
    if (claim.get('schema_version') != 'edara.campaign-engineering-repair/v1'
            or claim.get('lineage_id') != row['repair']['lineage_id']
            or claim.get('source_head') != row['source_head']
            or claim.get('source_scope') != row['parent_scope']
            or claim.get('successor_scope') != row['branch_id']
            or claim.get('preview_sha256') != row['preview_sha256']):
        raise StateStoreError('Engineering repair lost its unique campaign claim.')
    allowed = {'checkpoint_continuations', 'run_control', 'control_events', 'run_summaries',
               'model_recovery', 'stage_boundaries'}
    if any(u.collection not in allowed for u in batch.updates):
        raise StateStoreError('Engineering repair cannot mutate historical scientific or call state.')
    controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
    if len(controls) != 1 or controls[0]['status'] != 'paused':
        raise StateStoreError('An engineering repair continuation must remain paused.')
    for name, collection in [('model_recovery', 'model_recovery'), ('stage_boundary', 'stage_boundaries')]:
        if sum(u.collection == collection for u in batch.updates) != int(expected_controls[name] is not None):
            raise StateStoreError('Engineering repair omitted an inherited operational control.')


def apply(store, report, destination, *, created_at, audit_cache_dir=None, audit_progress=None,
          audit_changes=None):
    from .campaign_budget import CampaignLedger
    from .stage_checkpoints import ancestor_scopes
    from .runtime import package_sources
    from .task_state import CAPSULE_SCHEMA
    from .run_control import control_batch
    from . import model_recovery, stage_boundary
    from edara.artifacts import atomic_write_json
    if audit_cache_dir is not None:
        from .audit_cache import cache_directory
        cache_directory(audit_cache_dir, store.run_dir)
        cache_directory(audit_cache_dir, Path(destination))
    owns_lock = store._writer_handle is not None
    if not owns_lock:
        store._lock_writer()
    try:
        if (report.get('schema_version') not in {PREVIEW, PREVIEW_PROGRESS, PREVIEW_HELD, PREVIEW_WIRE, PREVIEW_RESPONSE}
                or report.get('preview_sha256') != digest({k:v for k,v in report.items() if k != 'preview_sha256'})
                or report.get('source_head') != store.head().as_dict()):
            raise StateStoreError('Engineering repair source or preview changed; preview again.')
        config = _config(store.view())
        if report.get('campaign') != config.get('campaign'):
            raise StateStoreError('Engineering repair differs from the frozen campaign.')
        with CampaignLedger(report['campaign'], scope_id=report['source_scope'],
                ancestor_scopes=ancestor_scopes(store.view()),
                response_model_exception=config.get('response_model_exception')) as ledger:
            existing = next((r for r in ledger.repair_claims() if r['source_scope'] == report['source_scope']), None)
            if existing is None:
                assert_active_scope(store, ledger)
                target_candidate = Path(destination)
                if not target_candidate.is_absolute():
                    raise StateStoreError('Engineering repair requires an explicit absolute destination.')
                target_candidate = _checked_path(target_candidate).resolve()
                source_directory = store.run_dir.resolve()
                if (target_candidate == source_directory or source_directory in target_candidate.parents
                        or target_candidate.exists()):
                    raise StateStoreError('Engineering repair requires a new destination outside its source run.')
                capacity_profile = (report['repair']['capacity_transition']['profile']
                    if report['repair']['schema_version'] == CAPACITY_REPAIR else None)
                recovery = None if report['repair']['schema_version'] != RESPONSE_REPAIR else {
                    key: report['repair']['response_window'][key] for key in ('source_call_id', 'diagnostic_questions')}
                if report != preview(store, report['changes'], package_sources(), reason=report['reason'], work_policy=report['repair'].get('work_policy'), wire_encoding=report.get('wire_encoding'), response_recovery=recovery, capacity_profile=capacity_profile):
                    raise StateStoreError('Engineering repair source, code, ledger or preview changed; preview again.')
            elif (existing['source_head'] != report['source_head']
                  or existing['preview_sha256'] != report['preview_sha256']):
                raise StateStoreError('The source already has a different engineering repair claim.')
            if audit_changes is not None:
                from .stage_checkpoints import check_changes
                if (existing is None or check_changes(audit_changes, report['new_sources'],
                        package_sources(), 'design_ready')):
                    raise StateStoreError('Interrupted repair requires an existing claim and compatible audit sources.')
            claim = ledger.claim_engineering_repair(lineage_id=report['repair']['lineage_id'],
                source_head=report['source_head'], source_scope=report['source_scope'],
                preview_sha256=report['preview_sha256'], destination=destination, created_at=created_at,
                new_scientific_operation=report['repair']['prior_completed_execution_ref'] is not None)
            target = _checked_path(Path(claim['destination']))
            marker = target / 'control' / 'engineering-repair-restored.json'
            if target.exists():
                if not marker.is_file():
                    raise StateStoreError('Claimed engineering repair destination exists without its completion record.')
                result = json.loads(_checked_path(marker).read_bytes())
                if result.get('campaign_claim') != claim:
                    raise StateStoreError('Existing engineering repair destination differs from its claim.')
                with AgentStateStoreV2.open(target, codecs=tuple(store._codecs.values()),
                        validators=store._validators, writable=False, audit_on_open=False,
                        allow_codec_superset=True) as existing_store:
                    saved = existing_store.view().reference('checkpoint_continuations', claim['successor_scope'])
                    if (saved is None or json.loads(existing_store.read_blob(saved)).get('campaign_claim') != claim
                            or (target / 'control' / 'checkpoint-building.json').exists()):
                        raise StateStoreError('Existing successor lacks its committed engineering repair disposition.')
                    if audit_cache_dir is not None:
                        result = dict(result, cache_audit=existing_store.verify(
                            audit_cache_dir=audit_cache_dir, audit_progress=audit_progress))
                return dict(result, idempotent_reuse=True, destination=str(target))
            # An interrupted copy may be rebuilt only by the exact frozen repair implementation.
            if report['new_sources'] != package_sources() and audit_changes is None:
                raise StateStoreError('Interrupted engineering repair must use its frozen new source manifest.')
            # Partial staging copies are never mistaken for completed successors.
            # A retry preserves them and rebuilds an exact source snapshot anew.
            number = 0
            while True:
                staging = target.with_name(target.name + '.repair-building-' + str(number))
                if not staging.exists():
                    break
                number += 1
            reference = StateRef.parse(report['source_head'])
            response_continuation = report['repair']['schema_version'] in {RESPONSE_REPAIR, CAPACITY_REPAIR}
            source_audit = None
            if response_continuation:
                source_audit = store.copy_prefix_for_replay(staging, reference, retain_head_projections=True)
            elif audit_cache_dir is not None:
                source_audit = store.verify(expected_head=reference, audit_cache_dir=audit_cache_dir, audit_progress=audit_progress)
                store.copy_prefix_for_replay(staging, reference, audit_cache_dir=audit_cache_dir)
            else:
                store.copy_prefix_for_replay(staging, reference)
            with AgentStateStoreV2.open(staging, codecs=tuple(store._codecs.values()),
                    validators=store._validators, writable=True, rebuild_projections=not response_continuation,
                    audit_on_open=not response_continuation,
                    expected_head=reference, allow_codec_superset=True,
                    audit_cache_dir=audit_cache_dir, audit_progress=audit_progress) as child:
                prefix_audit = source_audit if response_continuation else child.opening_audit
                branch_id = claim['successor_scope']
                controls = report['inherited_controls']
                inherited = [model_recovery.prepare_inherited_grant(child,
                    snapshot=controls['model_recovery'], branch_id=branch_id,
                    source_head=report['source_head'], created_at=claim['created_at']),
                    stage_boundary.prepare_inherited_boundary(child,
                    snapshot=controls['stage_boundary'], branch_id=branch_id,
                    source_head=report['source_head'], created_at=claim['created_at'])]
                row = dict(schema_version=_continuation_schema(report['repair'],report.get('wire_encoding')),
                    **({'source_ancestor_scopes': ancestor_scopes(store.view())} if response_continuation else {}),
                    **({'wire_encoding':report['wire_encoding']} if 'wire_encoding' in report else {}), branch_id=branch_id,
                    source_head=report['source_head'], changes=report['changes'], new_sources=report['new_sources'],
                    parent_scope=report['source_scope'], created_at=claim['created_at'],
                    inherited_controls=controls, skill_specs=report['new_skill_specs'], repair=report['repair'],
                    campaign_claim=claim, preview_sha256=report['preview_sha256'], reason=report['reason'],
                    campaign_receipt_sha256=report['campaign_receipt_sha256'])
                ref = child.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row))
                paused = control_batch(child, status='paused', reason_code='engineering_repair_restored',
                                       created_at=claim['created_at'])
                child.commit(reference, CommitBatch((*paused.updates,
                    StateUpdate('checkpoint_continuations', branch_id, ref),
                    *(u for u in inherited if u is not None)), reason='engineering_repair_restored'))
                audit = child.verify(incremental=True) if response_continuation else child.verify(audit_cache_dir=audit_cache_dir, audit_progress=audit_progress)
                result = dict(schema_version='edara.engineering-repair-result/v1', branch_id=branch_id,
                    source_head=report['source_head'], state_ref=child.head().as_dict(), status='paused',
                    destination=str(target), campaign_claim=claim, prefix_audit=prefix_audit, audit=audit,
                    new_model_calls=0, capacity_reauthorization_required=True)
                if response_continuation:
                    result.update(audit_scope='checkpoint_integrity_and_new_transition', final_full_audit_required=True)
                if audit_changes is not None:
                    result.update(publication_audit_changes=audit_changes, execution_source_repair_required=True)
                if source_audit is not None:
                    result['source_audit'] = source_audit
            atomic_write_json(staging / 'control' / 'engineering-repair-restored.json', result)
            atomic_write_json(staging / 'control' / 'checkpoint-restored.json', result)
            (staging / 'control' / 'checkpoint-building.json').unlink()
            staging.rename(target)
            if audit_cache_dir is not None and not response_continuation:
                child.publish_audit_cache(audit_cache_dir, run_dir=target)
            return result
    finally:
        if not owns_lock:
            store._writer_handle.close()
            store._writer_handle = None
