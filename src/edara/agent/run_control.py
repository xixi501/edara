"""Persistent native run control; scientific completion is independently derived."""
from __future__ import annotations

import json
from copy import deepcopy
from .contracts import _created_at
from .completion_checks import evaluate_evidence_state
from .model_budget_state import model_budget_usage, authorized_models, output_reservation
from .plan_state import read_plan
from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .task_state import read_task_root
from .task_control import (
    DIRECTION_CONTROL_V1_SCHEMA,
    TASK_RESULT_SCHEMA,
    read_task_result,
    validate_direction_control,
    validate_task_result_record,
)

CONFIG_SCHEMA = "edara.agent-control-config/v1"
CONTROL_SCHEMA = "edara.agent-run-control/v2"
COMPLETION_SCHEMA = "edara.agent-completion/v1"
SUMMARY_SCHEMA = "edara.agent-run-summary/v1"
LIMITS = ("max_steps", "max_executor_calls", "max_network_requests", "max_download_bytes")


def control_config(view):
    root = read_task_root(view)
    try:
        value = json.loads(view.read_blob(ObjectRef.parse(root["config_capsule"])))['control']
    except (ValueError, KeyError, TypeError) as error:
        raise StateStoreError("Run lacks its frozen control configuration.") from error
    if (set(value) != {"schema_version", "target", "limits"} or value['schema_version'] != CONFIG_SCHEMA
            or value['target'] not in {"evidence-prefix", "proposal-prefix", "exploratory-experiment", "resource-preparation"}
            or set(value['limits']) != set(LIMITS)
            or any(type(value['limits'][k]) is not int or value['limits'][k] < 0 for k in LIMITS)
            or value['limits']['max_steps'] == 0):
        raise StateStoreError("Invalid native control limits or target.")
    from .evidence_pair_evaluation import effective_limits
    from .work_continuation import effective_limits as continued_limits
    return continued_limits(view, effective_limits(view, value))


def validate_control(value):
    fields = {"schema_version", "control_id", "source_state_ref", "previous_ref", "created_at",
              "status", "reason_code", "turn_id", "completion_ref", "diagnostic"}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != CONTROL_SCHEMA:
        raise StateStoreError("Run control fields differ.")
    StateRef.parse(value['source_state_ref'])
    _created_at(value['created_at'], 'Control creation time')
    if value['status'] not in {"running", "paused", "completed"} or not value['reason_code']:
        raise StateStoreError("Run control status or reason is invalid.")
    diagnostic = value['diagnostic']
    if diagnostic is not None:
        if (value['status'] != 'paused' or not isinstance(diagnostic, dict)
                or set(diagnostic) != {'error_type', 'message'}
                or not isinstance(diagnostic['error_type'], str) or not diagnostic['error_type']
                or not isinstance(diagnostic['message'], str)):
            raise StateStoreError('A paused run with a diagnostic requires an error diagnosis.')
    elif value['reason_code'] == 'engineering_failure':
        raise StateStoreError('Engineering pause requires its error diagnosis.')
    for field in ('previous_ref', 'completion_ref'):
        if value[field] is not None:
            ObjectRef.parse(value[field])
    if value['control_id'] != 'control-' + digest({k: v for k, v in value.items() if k != 'control_id'}):
        raise StateStoreError("Run control identity differs.")
    return value


def validate_completion(value):
    fields = {"schema_version", "source_state_ref", "graph_ref", "coverage_ref", "evidence_refs",
              "evaluator_identity", "verdict"}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != COMPLETION_SCHEMA:
        raise StateStoreError("Completion fields differ.")
    StateRef.parse(value['source_state_ref'])
    for ref in [value['graph_ref'], value['coverage_ref'], *value['evidence_refs']]:
        ObjectRef.parse(ref)
    return value


def validate_run_summary(value):
    fields = {"schema_version", "summary_id", "source_state_ref", "version", "created_at",
              "task", "direction", "capability", "stage", "waiting_reason", "next_condition",
              "latest_valid_materials", "latest_research_decision", "problem_solved", "dispute",
              "unresolved_calls", "candidate_actions", "budget", "progress"}
    if not isinstance(value, dict) or set(value) not in (fields, fields | {"target_state_sequence"}) or value["schema_version"] != SUMMARY_SCHEMA:
        raise StateStoreError("Run summary fields differ.")
    StateRef.parse(value["source_state_ref"])
    _created_at(value["created_at"], "Run summary creation time")
    if type(value["version"]) is not int or value["version"] < 1:
        raise StateStoreError("Run summary version is invalid.")
    if "target_state_sequence" in value and (
            type(value["target_state_sequence"]) is not int or value["target_state_sequence"] < 1):
        raise StateStoreError("Run summary target sequence is invalid.")
    if not isinstance(value["task"], dict) or set(value["task"]) != {"task_id", "objective"}:
        raise StateStoreError("Run summary task is invalid.")
    if not isinstance(value["direction"], (dict, type(None))) or not isinstance(value["capability"], (str, type(None))):
        raise StateStoreError("Run summary direction is invalid.")
    for key in ("stage", "waiting_reason", "next_condition"):
        if not isinstance(value[key], (str, type(None))):
            raise StateStoreError("Run summary phase field is invalid.")
    if not isinstance(value["latest_valid_materials"], list) or not isinstance(value["unresolved_calls"], list):
        raise StateStoreError("Run summary material fields are invalid.")
    for item in value["latest_valid_materials"]:
        if (not isinstance(item, dict)
                or set(item) != {"collection", "key", "sha256"}
                or not all(isinstance(item[name], str) and item[name].strip()
                           for name in ("collection", "key", "sha256"))):
            raise StateStoreError("Run summary material entry is invalid.")
    if any(not isinstance(item, str) or not item for item in value["unresolved_calls"]):
        raise StateStoreError("Run summary unresolved call is invalid.")
    if not isinstance(value["latest_research_decision"], (dict, type(None))) or type(value["problem_solved"]) is not bool:
        raise StateStoreError("Run summary decision fields are invalid.")
    for key in ("dispute", "budget", "progress"):
        if not isinstance(value[key], dict):
            raise StateStoreError("Run summary metrics are invalid.")
    if set(value["progress"]) != {
            "event_write", "engineering_recovery", "valid_material_update",
            "research_decision", "problem_solved"} or any(
                type(item) is not int or item < 0 for item in value["progress"].values()):
        raise StateStoreError("Run summary progress is invalid.")
    for key in ("usage", "remaining"):
        if not isinstance(value["budget"].get(key), dict):
            raise StateStoreError("Run summary budget is invalid.")
    if not isinstance(value["candidate_actions"], dict):
        raise StateStoreError("Run summary action diagnostics are invalid.")
    expected = "summary-" + digest({k: v for k, v in value.items() if k != "summary_id"})
    if value["summary_id"] != expected:
        raise StateStoreError("Run summary identity differs.")
    return value


CONTROL_CODECS = (ObjectCodec('run_control', CONTROL_SCHEMA, validate_control, 'artifact_json'),
                  ObjectCodec('completion', COMPLETION_SCHEMA, validate_completion, 'artifact_json'),
                  ObjectCodec('run_summary', SUMMARY_SCHEMA, validate_run_summary, 'artifact_json'),
                  ObjectCodec('research_artifact', DIRECTION_CONTROL_V1_SCHEMA,
                              validate_direction_control, 'artifact_json'),
                  ObjectCodec('research_artifact', TASK_RESULT_SCHEMA,
                              validate_task_result_record, 'artifact_json'))


class _ReportBudget:
    """Reuse accounting only within one report on this exact view object."""

    def __init__(self, view):
        self.view = view
        self.values = {}

    def cached(self, name, compute):
        if name not in self.values:
            self.values[name] = compute()
        return deepcopy(self.values[name])

    def models(self):
        return self.cached('models', lambda: model_budget_usage(self.view))

    def subjects(self):
        return self.cached('subjects', lambda: subject_budget_usage(self.view))

    def usage(self):
        return self.cached('usage', lambda: run_usage(self.view, _budget=self))

    def cost(self):
        return self.cached('cost', lambda: run_model_cost(self.view, _budget=self))


def _report_budget(view, budget):
    if budget is None:
        return _ReportBudget(view)
    if budget.view is not view:
        raise StateStoreError('Report accounting belongs to a different view.')
    return budget


def run_usage(view, *, _budget=None):
    budget = _report_budget(view, _budget)
    from .network_state import network_usage
    models = budget.models() if read_task_root(view)['permission_ceiling']['model_calls'] else {}
    subjects = budget.subjects()
    network = network_usage(view)
    network['network_requests'] += subjects['calls']
    from .evidence_pair_evaluation import executor_usage
    usage = {'steps': len(view.references('turn_decisions')),
            'executor_calls': len(view.references('skill_invocations')) + executor_usage(view),
            **network,
            **{key: subjects[key] + sum(row[key] for row in models.values())
               for key in ('calls', 'input_tokens', 'output_tokens')}}
    from .checkpoint_recovery import inherited_usage
    for key, value in inherited_usage(view, 'control').items():
        usage[key] += value
    return usage


def subject_request_reservation(view, request):
    from edara.llm.budget import _priced_microusd
    from .subject_api import subject_api_ports
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    ports = dict(subject_api_ports(config['subject_api']))
    setting = ports.get(request['port'])
    if setting is None or setting['identity'] != request['model_identity']:
        raise StateStoreError('Subject request differs from its frozen port identity.')
    output_tokens = request['parameters']['max_tokens']
    if output_tokens > setting['limits']['request_output_token_bound']:
        from .model_budget_state import ModelBudgetExceeded
        raise ModelBudgetExceeded('Subject request exceeds its output token reservation.')
    input_tokens = setting['limits']['request_input_token_bound']
    price = next(p for p in setting['billing_policy']['pricing']
                 if p['model'] == request['model_identity']['model_id'] and p['base_url'] == setting['base_url'])
    cost = _priced_microusd(input_tokens, price['input_microusd_per_million_tokens'])
    cost += _priced_microusd(output_tokens, price['output_microusd_per_million_tokens'])
    return dict(calls=1, input_tokens=input_tokens, output_tokens=output_tokens, cost_microusd=cost)


def subject_budget_usage(view):
    """Count stable requests once; unresolved delivery retains its reservation."""
    total = dict(calls=0, input_tokens=0, output_tokens=0, cost_microusd=0)
    for _, ref in view.references('subject_calls'):
        call = view.read_object(ref)
        response = (None if call['response_ref'] is None
                    else view.read_object(ObjectRef.parse(call['response_ref'])))
        if response is not None and response['usage'] is not None and response['status'] != 'uncertain':
            usage = dict(response['usage'])
            usage['calls'] = usage.pop('model_calls')
        else:
            usage = subject_request_reservation(view, view.read_object(ObjectRef.parse(call['request_ref'])))
            if response is not None and response['usage'] is not None:
                for key in usage:
                    usage[key] = max(usage[key], response['usage']['model_calls' if key == 'calls' else key])
        for key in total:
            total[key] += usage[key]
    return total


def remaining_budget(view, *, _budget=None):
    budget = _report_budget(view, _budget)
    limits = control_config(view)['limits']
    used = budget.usage()
    root = read_task_root(view)
    result = {k.removeprefix('max_'): max(0, limit - used[k.removeprefix('max_')]) for k, limit in limits.items()}
    result.update(model_calls=max(0, root['hard_budget']['max_model_calls'] - used['calls']),
                  input_tokens=max(0, root['hard_budget']['max_input_tokens'] - used['input_tokens']),
                  output_tokens=max(0, root['hard_budget']['max_output_tokens'] - used['output_tokens']),
                  cost_microusd=max(0,root['hard_budget']['max_cost_microusd']-budget.cost()))
    from .model_capacity import cost_only
    if cost_only(view):
        result.update(model_calls=None, input_tokens=None, output_tokens=None)
    return result


def run_model_cost(view, *, _budget=None):
    """This run's frozen-view charge bound; the shared ledger also gates sends."""
    from edara.llm.budget import _priced_microusd
    from .model_budget_state import read_model_authorization
    root=read_task_root(view)
    config=json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    policy=config.get('billing_policy')
    total=_report_budget(view, _budget).subjects()['cost_microusd']
    if policy is None:
        return total
    authorization=read_model_authorization(view,root)
    for _,ref in view.references('model_calls'):
        call=view.read_object(ref)
        request=view.read_object(ObjectRef.parse(call['request_ref']))
        context=view.read_object(ObjectRef.parse(request['context_ref']))
        role=authorized_models(authorization)[context['role']]
        price=next(p for p in policy['pricing'] if p['model']==request['model_identity']['model_id'] and p['base_url']==role['base_url'])
        from .model_budget_state import unknown_input_reservation
        usage=call['usage'] or dict(input_tokens=unknown_input_reservation(view,context,authorization,request),output_tokens=output_reservation(request))
        total+=_priced_microusd(usage['input_tokens'],price['input_microusd_per_million_tokens'])
        total+=_priced_microusd(usage['output_tokens'],price['output_microusd_per_million_tokens'])
    return total


def run_status(view, *, fast=False):
    from .connection_recovery import connection_status
    from .model_recovery import recovery_status, delivery_status, policy as recovery_policy
    from .stage_boundary import status as stage_status
    from .model_capacity import status as capacity_status
    record = view.get('run_control', 'current')
    result = {'state_ref': view.state_ref.as_dict(), 'status': 'uninitialized' if record is None else record['status'],
            'reason_code': None if record is None else record['reason_code'],
            'connections': connection_status(view),
            'model_recoveries': recovery_status(view),
            'model_delivery': delivery_status(view),
            'recovery_policy': recovery_policy(view) if view.get('task', 'root') else None,
            'stage_boundary': stage_status(view),
            'model_output_capacity': capacity_status(view)}
    from .evaluation_closure import COLLECTION as CLOSED_EVALUATIONS
    closed_evaluations = [view.read_object(ref) for _, ref in view.references(CLOSED_EVALUATIONS)]
    if closed_evaluations:
        result['closed_evaluations'] = [dict(evaluation_id=row['evaluation_id'], reason=row['reason'],
            unsent_calls=row['unsent_calls'], charges_and_reservations_preserved=True) for row in closed_evaluations]
    from .engineering_repair import active_repair, pending_repair, seed_for_invocation, RESPONSE_REPAIR, CAPACITY_REPAIR
    repair = active_repair(view)
    if repair is not None:
        pending = pending_repair(view)
        successor = [view.read_object(ref)['invocation'] for key,ref in view.references('skill_invocations')
            if key != repair['source_invocation_id']
            and view.read_object(ref)['invocation']['capability_id'] == repair['capability_id']
            and seed_for_invocation(view,view.read_object(ref)['invocation']) == repair['seed']]
        call = None if not successor else successor[-1]
        execution = None if call is None else view.get('executions',call['invocation_id'])
        response_repair = repair['schema_version'] in {RESPONSE_REPAIR, CAPACITY_REPAIR}
        rows, states = {}, {}
        if not response_repair:
            rows = {e['row']['call_id']:e['row'] for e in repair['seed']['entries']}
            states = {e['row']['node_id']:('validated' if e['reusable'] else 'unvalidated')
                for e in repair['seed']['entries']}
        if call is not None and not response_repair:
            drafts = [(view.version_sequence('proposal_drafts',key),view.read_object(ref))
                for key,ref in view.references('proposal_drafts')
                if view.read_object(ref).get('invocation_id') == call['invocation_id']]
            for _,draft in sorted(drafts):
                rows[draft['call_id']] = draft['attempt_row']
                states[draft['node_id']] = draft['status']
        counts = {}
        for row in rows.values():
            counts[row['node_id']] = max(counts.get(row['node_id'],0),row['attempt'])
        result['engineering_repair'] = dict(lineage_id=repair['lineage_id'],
            source_invocation_id=repair['source_invocation_id'],
            successor_invocation_id=None if call is None else call['invocation_id'],
            successor_status='not_started' if call is None else 'pending' if execution is None
                else execution['skill_result']['status'],
            preserved_received_calls=repair['superseded_call_ids'],
            inherited_helper_rounds=sum(h['invalid_round_count'] for h in repair['helper_history']),
            pending=pending is not None)
        if response_repair:
            result['engineering_repair']['response_window'] = repair['response_window']
            result['engineering_repair']['draft_status'] = 'unvalidated_development_feedback'
        else:
            result['engineering_repair'].update(part_status=states, cumulative_part_attempts=counts,
                cumulative_extra_attempts=sum(int(row['extra']) for row in rows.values()))
    from .effective_budget import captured_status
    from .retained_review import current as retained_review, consumption_complete
    retained = retained_review(view)
    if retained is not None:
        result['engineering_repair'] = dict(lineage_id=retained['lineage_id'],
            source_invocation_id=retained['source_invocation_id'],
            disposition=retained['disposition'], consumer_contract=retained['consumer_contract'],
            retained_calls=retained['retained_calls'],
            successor_status='completed' if consumption_complete(view) else 'pending',
            pending=not consumption_complete(view))
    captured_budget = captured_status(view)
    if captured_budget is not None:
        result['effective_budget'] = captured_budget
    summary = view.get('run_summaries', 'current')
    if summary is not None:
        result['summary'] = summary
        target_sequence = summary.get('target_state_sequence')
        if target_sequence is not None:
            if target_sequence > view.state_ref.sequence:
                raise StateStoreError('Run summary target sequence is not committed.')
            result['summary_target_state_ref'] = view.state_ref_at(target_sequence).as_dict()
    if record is not None and record['turn_id'] is not None:
        task_result = read_task_result(view, record['turn_id'])
        if task_result is not None:
            result['task_result'] = task_result
    if record is not None and record['diagnostic'] is not None:
        result['engineering_failure'] = record['diagnostic']
    if not fast:
        budget = _ReportBudget(view)
        result.update(usage=budget.usage(), remaining=remaining_budget(view, _budget=budget))
        from .research_work_policy import effective, admission_report
        if effective(view) is not None:
            result['work_admission'] = admission_report(view, _budget=budget)
        from .execution_preflight import current_preflight
        preflight = current_preflight(view)
        if preflight is not None:
            result['execution_preflight'] = preflight
    return result


def _summary_preview(view, pending_updates):
    pending_updates = tuple(pending_updates or ())
    return view if not pending_updates else view.preview_updates(pending_updates)


def _lightweight_summary(view, previous_summary, *, status, reason_code, created_at,
                         pending_updates):
    """Update a summary from one pending commit without rebuilding history."""
    body = dict(previous_summary)
    pending_updates = tuple(pending_updates or ())
    latest_materials = {item['collection']: dict(item)
                        for item in body['latest_valid_materials']}
    for update in pending_updates:
        if update.collection in {'research_artifacts', 'evidence', 'executions'}:
            latest_materials[update.collection] = dict(
                collection=update.collection, key=str(update.key), sha256=update.value.sha256)
    body['latest_valid_materials'] = [latest_materials[name]
                                      for name in ('research_artifacts', 'evidence', 'executions')
                                      if name in latest_materials]

    selected = None
    latest_turn = None
    for update in pending_updates:
        if update.collection == 'turn_decisions':
            latest_turn = view.read_object(update.value)
    if latest_turn is None:
        latest_turn = body.get('latest_research_decision')
    selected = None if latest_turn is None else latest_turn.get('selected_action')
    if selected is not None:
        body['latest_research_decision'] = dict(latest_turn)
        body['capability'] = selected.get('capability_id')
        body['stage'] = selected.get('action_type')

    unresolved = set(body.get('unresolved_calls', ()))
    for update in pending_updates:
        if update.collection != 'model_calls':
            continue
        call = view.read_object(update.value)
        if call.get('phase') in {'prepared', 'dispatched', 'uncertain'}:
            unresolved.add(str(update.key))
        else:
            unresolved.discard(str(update.key))
    from .evaluation_closure import excluded_calls
    from .review_handoff import excluded_calls as closed_reviews
    body['unresolved_calls'] = sorted(unresolved - excluded_calls(view) - closed_reviews(view))

    progress = dict(body['progress'])
    for collection, field in (
            ('control_events', 'event_write'),
            ('connection_recovery', 'engineering_recovery'),
            ('model_recovery', 'engineering_recovery'),
            ('research_artifacts', 'valid_material_update'),
            ('evidence', 'valid_material_update')):
        progress[field] += sum(1 for update in pending_updates if update.collection == collection)
    progress['research_decision'] += sum(
        1 for update in pending_updates
        if update.collection == 'turn_decisions'
        and view.read_object(update.value).get('selected_action', {}).get('action_type')
        != 'context_management')
    progress['problem_solved'] = 1 if status == 'completed' else 0
    body['progress'] = progress
    body['problem_solved'] = status == 'completed'
    body['waiting_reason'] = reason_code if status == 'paused' else None
    body['next_condition'] = None if status == 'completed' else ('resume after ' + str(reason_code))
    accounting = _ReportBudget(view)
    body['budget'] = {'usage': accounting.usage(), 'remaining': remaining_budget(view, _budget=accounting)}
    # A pause diagnostic is produced from the exact PreparedAgentTurn used by
    # NativeResearchLoop.  Preserve that candidate snapshot in the summary;
    # projecting only the previous selected action makes the summary disagree
    # with the durable no_legal_action diagnostic after a control commit.
    control = view.get('run_control', 'current')
    diagnostic = None if control is None else control.get('diagnostic')
    if isinstance(diagnostic, dict) and diagnostic.get('error_type') == 'no_legal_action_diagnostic':
        try:
            parsed = json.loads(diagnostic.get('message', ''))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and parsed.get('schema_version') == 'edara.agent-action-diagnosis/v1':
            body['candidate_actions'] = parsed
    body['dispute'] = {
        'current_round': int(body['dispute'].get('current_round', 0))
            + sum(1 for update in pending_updates if update.collection == 'turn_decisions'),
        'remaining_budget': body['budget']['remaining'],
    }
    body['source_state_ref'] = view.state_ref.as_dict()
    body['target_state_sequence'] = view.state_ref.sequence + 1
    body['version'] = int(previous_summary['version']) + 1
    body['created_at'] = created_at or previous_summary['created_at']
    body.pop('summary_id', None)
    body['summary_id'] = 'summary-' + digest(body)
    return validate_run_summary(body)


def build_run_summary(view, *, status=None, reason_code=None, created_at=None,
                      lightweight=False, pending_updates=()):
    """Project existing durable state into one auditable W11 summary."""
    previous_summary = view.get('run_summaries', 'current')
    view = _summary_preview(view, pending_updates)
    if lightweight and previous_summary is not None:
        return _lightweight_summary(view, previous_summary, status=status or 'running',
                                    reason_code=reason_code or 'running', created_at=created_at,
                                    pending_updates=pending_updates)
    root = read_task_root(view)
    control = view.get('run_control', 'current')
    status = status or (control['status'] if control is not None else 'uninitialized')
    reason_code = reason_code or (control['reason_code'] if control is not None else 'uninitialized')
    created_at = created_at or (control['created_at'] if control is not None else '2026-01-01T00:00:00Z')
    turns = [view.read_object(ref) for _, ref in view.references('turn_decisions')]
    turn_rows = [
        (view.version_ref('turn_decisions', key), item)
        for key, ref in view.references('turn_decisions')
        for item in (view.read_object(ref),)
    ]
    turn_rows = [(ref, item) for ref, item in turn_rows if ref is not None]
    latest_turn = max(turn_rows, key=lambda row: row[0].sequence)[1] if turn_rows else None
    selected = None if latest_turn is None else latest_turn.get('selected_action')
    directions = []
    try:
        from .task_control import validate_direction
        directions = [validate_direction(view.read_object(ref)) for _, ref in view.references('directions')]
    except Exception:
        directions = []
    active = [item for item in directions if item.get('status') == 'active']
    unresolved = []
    from .model_recovery import active_calls
    for key, call in active_calls(view):
        if call.get('phase') in {'prepared', 'dispatched', 'uncertain'}:
            unresolved.append(str(key))
    actions = []
    if selected is not None:
        actions.append(dict(selected))
    blockers = []
    try:
        from .task_control import diagnose_actions, execution_safety_blockers
        blockers = execution_safety_blockers(view, actions=actions)
        diagnostics = diagnose_actions(actions, blockers=blockers, route_exhausted=not actions)
    except Exception:
        diagnostics = dict(schema_version='edara.agent-action-diagnosis/v1', candidates=[],
                           route_exhausted=False, safety_blockers=['state_integrity'],
                           safe_to_offer_direction_control=False, pause_required=True)
    control_diagnostic = None if control is None else control.get('diagnostic')
    if isinstance(control_diagnostic, dict) and control_diagnostic.get('error_type') == 'no_legal_action_diagnostic':
        try:
            parsed = json.loads(control_diagnostic.get('message', ''))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and parsed.get('schema_version') == 'edara.agent-action-diagnosis/v1':
            diagnostics = parsed
    material_refs = []
    for collection in ('research_artifacts', 'evidence', 'executions'):
        rows = list(view.references(collection))
        if rows:
            versioned = [
                (view.version_ref(collection, key), key, ref)
                for key, ref in rows
            ]
            versioned = [row for row in versioned if row[0] is not None]
            _, key, ref = max(versioned, key=lambda row: row[0].sequence)
            material_refs.append(dict(collection=collection, key=str(key), sha256=ref.sha256))
    progress = {
        'event_write': len(view.references('control_events')),
        'engineering_recovery': len(view.references('connection_recovery')) + len(view.references('model_recovery')),
        'valid_material_update': len(view.references('research_artifacts')) + len(view.references('evidence')),
        'research_decision': sum(
            1 for item in turns
            if item.get('selected_action', {}).get('action_type') != 'context_management'
        ),
        'problem_solved': 1 if status == 'completed' else 0,
    }
    accounting = _ReportBudget(view)
    budget = {'usage': accounting.usage(), 'remaining': remaining_budget(view, _budget=accounting)}
    body = dict(schema_version=SUMMARY_SCHEMA, source_state_ref=view.state_ref.as_dict(),
        target_state_sequence=view.state_ref.sequence + 1,
        version=len(view.references('run_summaries')) + 1, created_at=created_at,
        task={'task_id': root['task_id'], 'objective': root['objective']},
        direction=None if not active else dict(active[0]),
        capability=None if selected is None else selected.get('capability_id'),
        stage=None if selected is None else selected.get('action_type'),
        waiting_reason=reason_code if status == 'paused' else None,
        next_condition=None if status == 'completed' else ('resume after ' + str(reason_code)),
        latest_valid_materials=material_refs,
        latest_research_decision=None if latest_turn is None else dict(latest_turn),
        problem_solved=status == 'completed',
        dispute={'current_round': len(turns), 'remaining_budget': budget['remaining']},
        unresolved_calls=sorted(unresolved), candidate_actions=diagnostics, budget=budget,
        progress=progress)
    body['summary_id'] = 'summary-' + digest(body)
    return validate_run_summary(body)


def summary_updates(store, *, status=None, reason_code=None, created_at=None,
                    lightweight=False, pending_updates=()):
    # Small fixture stores and historical read-only runtimes may not register
    # the W11 summary codec.  They must remain readable without silently
    # changing their schema; the production runtime registers it explicitly.
    if ('run_summary', SUMMARY_SCHEMA) not in getattr(store, '_codecs', {}):
        return ()
    summary = build_run_summary(store.view(), status=status, reason_code=reason_code,
                                created_at=created_at, lightweight=lightweight,
                                pending_updates=pending_updates)
    ref = store.put_object('run_summary', summary)
    return (StateUpdate('run_summaries', 'current', ref), StateUpdate('run_summaries', summary['summary_id'], ref))


class CompletionMaterialsUnavailable(StateStoreError):
    """The evidence prefix has not yet produced the required completion inputs."""


def completion_materials(view):
    """Select the current terminal W11 graph, never an arbitrary caller subset."""
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    nodes = {n['node_id']: n for n in read_plan(view)['nodes']}
    results = {}
    for _, ref in view.references('action_attempts'):
        attempt = view.read_object(ref)
        node = nodes[attempt['plan_node_id']]
        capability = attempt['action_type']
        if capability not in {EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY}:
            continue
        gap_coverage = (
            capability == EVIDENCE_COVERAGE_CAPABILITY
            and attempt['result']['state'] == 'rejected'
            and attempt['result']['reason_code']
            == 'evidence_coverage_gap_requires_plan_revision'
        )
        if node['state'] != 'verified' and not (
            gap_coverage and node['state'] == 'invalidated'
        ):
            continue
        if attempt['result']['state'] != 'completed' and not gap_coverage:
            continue
        execution = view.read_object(ObjectRef.parse(attempt['source_execution']))
        outputs = execution['skill_result']['outputs']
        field = 'evidence_graph_sha256' if capability == EVIDENCE_GRAPH_CAPABILITY else 'coverage_sha256'
        sha = outputs[field]
        candidates = [ObjectRef.parse(r) for r in attempt['output_artifacts'] if r['sha256'] == sha]
        if len(candidates) != 1:
            raise StateStoreError("Completion output lacks its committed artifact.")
        results.setdefault(capability, []).append(
            (
                StateRef.parse(attempt['source_state_ref']).sequence,
                candidates[0],
            )
        )
    if not results.get(EVIDENCE_GRAPH_CAPABILITY):
        raise CompletionMaterialsUnavailable("Completion requires one active graph.")
    if len(results[EVIDENCE_GRAPH_CAPABILITY]) != 1:
        raise StateStoreError("Completion requires one active graph.")
    if not results.get(EVIDENCE_COVERAGE_CAPABILITY):
        raise CompletionMaterialsUnavailable("Completion requires active EvidenceCoverage.")
    graph = results[EVIDENCE_GRAPH_CAPABILITY][0][1]
    matching = [(sequence, ref) for sequence, ref in results[EVIDENCE_COVERAGE_CAPABILITY]
                if view.read_object(ref)['graph_sha256'] == graph.sha256]
    if not matching:
        raise CompletionMaterialsUnavailable('Completion requires EvidenceCoverage for the active graph.')
    coverage = max(matching, key=lambda item: item[0])[1]
    return graph, coverage


def derive_completion(view):
    from .evidence_state import read_evidence
    graph, coverage = completion_materials(view)
    evaluator = read_task_root(view)['reviewer_identity']
    verdict = evaluate_evidence_state(view, graph_ref=graph.as_dict(), coverage_ref=coverage.as_dict(), evaluator_identity=evaluator)
    evidence = read_evidence(view)
    refs = [view.reference('evidence', item['evidence_id']).as_dict() for item in evidence]
    return {'schema_version': COMPLETION_SCHEMA, 'source_state_ref': view.state_ref.as_dict(),
            'graph_ref': graph.as_dict(), 'coverage_ref': coverage.as_dict(), 'evidence_refs': refs,
            'evaluator_identity': evaluator, 'verdict': verdict}


def control_batch(store, *, status, reason_code, created_at, turn_id=None, completion=None, diagnostic=None):
    view = store.view()
    previous = view.reference('run_control', 'current')
    completion_ref = None if completion is None else store.put_object('completion', completion)
    body = dict(schema_version=CONTROL_SCHEMA, source_state_ref=view.state_ref.as_dict(),
                previous_ref=None if previous is None else previous.as_dict(), created_at=created_at,
                status=status, reason_code=reason_code, turn_id=turn_id,
                completion_ref=None if completion_ref is None else completion_ref.as_dict(), diagnostic=diagnostic)
    record = validate_control(body | {'control_id': 'control-' + digest(body)})
    ref = store.put_object('run_control', record)
    updates = [StateUpdate('run_control', 'current', ref), StateUpdate('control_events', record['control_id'], ref)]
    if turn_id is not None:
        updates.append(StateUpdate('turn_outcomes', turn_id, ref))
    if completion_ref is not None:
        updates.append(StateUpdate('completions', completion_ref.sha256, completion_ref))
        if status == 'running':
            from .native_proposal_state import evidence_gate_nodes
            from .plan_state import prepare_plan_updates
            updates.extend(prepare_plan_updates(store, expected_head=view.state_ref,
                plan_id=read_plan(view)['plan_id'],
                nodes=evidence_gate_nodes(view, completion_ref, completion=completion),
                created_at=created_at))
    updates.extend(summary_updates(store, status=status, reason_code=reason_code, created_at=created_at,
                                   pending_updates=updates))
    return CommitBatch(tuple(updates), reason=reason_code)


def validate_model_call_cost(view, call, *, _cost=None):
    """Reuse the frozen monetary preparation gate without creating a call."""
    if call['phase'] in {'prepared', 'committed'}:
        from .model_budget_state import ModelBudgetExceeded, read_model_authorization
        from edara.llm.budget import _priced_microusd
        root = read_task_root(view)
        total_cost = run_model_cost(view) if _cost is None else _cost()
        if call['phase'] == 'prepared':
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            context = view.read_object(ObjectRef.parse(request['context_ref']))
            limits = authorized_models(read_model_authorization(view, root))[context['role']]
            if limits['billing_mode'] == 'priced':
                frozen = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
                price = next(p for p in frozen['billing_policy']['pricing']
                             if p['model'] == request['model_identity']['model_id'] and p['base_url'] == limits['base_url'])
                decision = request.get('capacity_decision')
                input_bound = (limits['request_input_token_bound'] if decision is None
                               else decision['billing_input_token_upper_bound'])
                total_cost += _priced_microusd(input_bound, price['input_microusd_per_million_tokens'])
                total_cost += _priced_microusd(output_reservation(request), price['output_microusd_per_million_tokens'])
        if total_cost > root['hard_budget']['max_cost_microusd']:
            raise ModelBudgetExceeded('Task model monetary budget is exhausted.')


def validate_control_transition(view, batch):
    from .turn_state import pending_turn
    if view.get('task', 'root') is None:
        return  # The task validator owns the single immutable initialization.
    from .effective_budget import validate_transition as validate_effective_budget
    validate_effective_budget(view, batch)
    from .stage_boundary import validate_transition as validate_stage_boundary
    validate_stage_boundary(view, batch)
    config = control_config(view)
    cached_cost = None
    def cost():
        nonlocal cached_cost
        if cached_cost is None:
            cached_cost = run_model_cost(view)
        return cached_cost
    old = view.get('run_control', 'current')
    controls = [u for u in batch.updates if u.collection == 'run_control']
    events = [u for u in batch.updates if u.collection == 'control_events']
    completions = [u for u in batch.updates if u.collection == 'completions']
    revision = any(u.collection == 'revision_requests' for u in batch.updates)
    direction_controls = [u for u in batch.updates if u.collection == 'direction_controls']
    directions = [u for u in batch.updates if u.collection == 'directions']
    if old is not None and old['status'] == 'completed' and not revision:
        raise StateStoreError('Completed research only accepts an explicit revision request.')
    if controls:
        if len(controls) != 1 or controls[0].key != 'current' or controls[0].value.kind != 'run_control':
            raise StateStoreError("Control update has an invalid collection binding.")
        record = validate_control(view.read_object(controls[0].value))
        if direction_controls and record['turn_id'] is None:
            raise StateStoreError('Direction control must consume a selected task-control turn.')
        previous = view.reference('run_control', 'current')
        if (record['source_state_ref'] != view.state_ref.as_dict()
                or record['previous_ref'] != (None if previous is None else previous.as_dict())
                or len(events) != 1 or events[0].value != controls[0].value or events[0].key != record['control_id']
                or view.reference('control_events', record['control_id']) is not None):
            raise StateStoreError("Control does not extend its current source and event chain.")
        if old is None:
            if record['status'] != 'running' or record['reason_code'] != 'initialized' or record['turn_id'] is not None:
                raise StateStoreError("Initial control must start the frozen task.")
        elif record['status'] == 'running':
            gate = (old['status'] == 'running' and config['target'] in {
                        'proposal-prefix',
                        'exploratory-experiment',
                    }
                    and record['completion_ref'] is not None and record['reason_code'] == 'evidence_gate_passed')
            from .connection_recovery import connection_status
            interrupted = (old['status']=='running' and record['reason_code']=='resumed'
                and record['turn_id'] is None and record['completion_ref'] is None and bool(connection_status(view)))
            direction_resume = bool(direction_controls and directions and record['turn_id'] is not None)
            proposal_adjudication = bool(record['turn_id'] is not None
                and view.get('turn_decisions', record['turn_id']) is not None
                and view.get('turn_decisions', record['turn_id'])['selected_action']['action_type'] == 'proposal_adjudicate')
            research_request = bool(record['turn_id'] is not None
                and view.get('turn_decisions', record['turn_id']) is not None
                and view.get('turn_decisions', record['turn_id'])['selected_action']['action_type'] == 'research_request')
            if (not gate and not interrupted and not direction_resume
                    and not proposal_adjudication and not research_request
                    and (old['status'] != 'paused' or record['reason_code'] != 'resumed' or record['turn_id'] is not None)):
                raise StateStoreError("Resume requires a paused run or an interrupted unsent connection.")
        elif (old['status'] == 'paused' and record['status'] == 'paused'
                and record['reason_code'] == 'engineering_repair_restored'):
            from .engineering_repair import (CONTINUATION, CONTINUATION_PROGRESS,
                CONTINUATION_HELD, CONTINUATION_WIRE, CONTINUATION_RESPONSE)
            repairs = [json.loads(view.read_blob(u.value)) for u in batch.updates
                       if u.collection == 'checkpoint_continuations']
            if len(repairs) != 1 or repairs[0].get('schema_version') not in {CONTINUATION, CONTINUATION_PROGRESS, CONTINUATION_HELD, CONTINUATION_WIRE, CONTINUATION_RESPONSE} or record['turn_id'] is not None:
                raise StateStoreError('Engineering repair pause requires its explicit continuation.')
        elif revision and record['status'] == 'paused' and record['reason_code'] == 'revision_requested':
            if old['status'] not in {'paused', 'completed'}:
                raise StateStoreError('Revision requires a durable pause or completion.')
        elif old['status'] != 'running':
            raise StateStoreError("Only a running task can pause or finish.")
        turn = pending_turn(view)
        if record['turn_id'] is not None:
            bindings = [u for u in batch.updates if u.collection == 'turn_outcomes']
            if (turn is None or turn['turn_id'] != record['turn_id'] or len(bindings) != 1
                    or bindings[0].key != record['turn_id'] or bindings[0].value != controls[0].value):
                raise StateStoreError("Control outcome does not consume its pending decision.")
            action = turn['selected_action']['action_type']
            if action not in {'pause', 'propose_finish', 'task_control', 'research_request', 'proposal_adjudicate'}:
                raise StateStoreError("A Skill turn cannot be consumed as a control outcome.")
            if action == 'pause' and (record['status'] != 'paused' or completions):
                raise StateStoreError("Pause cannot claim scientific completion.")
            if action == 'task_control':
                from .kernel_contracts import PLANNING_CAPABILITY_ID
                from .task_control import (
                    DIRECTION_CONTROL_SCHEMA,
                    DIRECTION_CONTROL_V1_SCHEMA,
                    SUCCESSOR_CONTROL_KINDS,
                    validate_direction,
                    validate_direction_control,
                    validate_research_request,
                )
                if len(direction_controls) != 1 or len(directions) not in {1, 2}:
                    raise StateStoreError('Direction control must commit its direction and control together.')
                control = validate_direction_control(view.read_object(direction_controls[0].value))
                direction = validate_direction(view.read_object(directions[0].value))
                selected = turn['selected_action']
                parsed_directions = [validate_direction(view.read_object(item.value)) for item in directions]
                current_direction = next((item for item in parsed_directions
                                           if item['direction_id'] == control['direction_id']), None)
                replacement = [item for item in parsed_directions if item['direction_id'] != control['direction_id']]
                if (control['control_kind'] != selected.get('control_kind')
                        or direction_controls[0].key != control['control_id']
                        or directions[0].key != direction['direction_id']
                        or control['source_state_ref'] != view.state_ref.as_dict()
                        or current_direction is None
                        or (control['control_kind'] == 'switch_direction'
                            and (len(replacement) != 1 or replacement[0]['status'] != 'active'
                                 or control['new_direction_id'] != replacement[0]['direction_id']))
                        or (control['control_kind'] != 'switch_direction' and replacement)):
                    raise StateStoreError('Direction control is not bound to the selected turn.')
                if control['schema_version'] == DIRECTION_CONTROL_V1_SCHEMA:
                    raise StateStoreError('Direction control v1 is read-only.')
                if control['schema_version'] != DIRECTION_CONTROL_SCHEMA:
                    raise StateStoreError('Direction control schema is unsupported.')
                if record['status'] == 'completed' and control['control_kind'] != 'finish_exploration':
                    raise StateStoreError('Only finish_exploration may complete a task.')
                if record['status'] != 'completed' and control['control_kind'] == 'finish_exploration':
                    raise StateStoreError('finish_exploration requires an explicit task completion.')
                if control['control_kind'] in SUCCESSOR_CONTROL_KINDS:
                    requests = [u for u in batch.updates if u.collection == 'research_requests']
                    bindings = [u for u in batch.updates if u.collection == 'research_request_bindings']
                    plan_changes = [u for u in batch.updates if u.collection == 'plan_nodes']
                    if len(requests) != 1 or len(bindings) != 1 or not plan_changes:
                        raise StateStoreError(
                            'Direction control must atomically commit its request, binding and plan continuation.'
                        )
                    request = validate_research_request(view.read_object(requests[0].value))
                    expected_direction = (replacement[0]['direction_id']
                                          if control['control_kind'] == 'switch_direction'
                                          else control['direction_id'])
                    if (requests[0].key != request['request_id']
                            or control['next_control_request_ref'] != requests[0].value.as_dict()
                            or request['direction_id'] != expected_direction
                            or request['source_state_ref'] != view.state_ref.as_dict()
                            or request['parent_task_id'] != read_task_root(view)['task_id']):
                        raise StateStoreError('Direction control request does not match its successor scope.')
                    old_plan = read_plan(view)
                    if old_plan is None:
                        raise StateStoreError('Direction control requires an initialized plan.')
                    changed = {u.key: view.read_object(u.value)['node'] for u in plan_changes}
                    from .experiment_commitment import enabled
                    from .task_control import direction_retired_nodes
                    expected_superseded = direction_retired_nodes(old_plan, retire_verified=enabled(view))
                    if any(changed.get(node_id, {}).get('state') != 'superseded'
                           for node_id in expected_superseded):
                        raise StateStoreError('Direction control must supersede unexecuted plan nodes.')
                    for node in old_plan['nodes']:
                        replacement_node = changed.get(node['node_id'])
                        expected_node = dict(node, state='superseded') if node['node_id'] in expected_superseded else node
                        if replacement_node is not None and replacement_node != expected_node:
                            raise StateStoreError('Direction control can only retire its current direction projection.')
                    continuation = [
                        u for u in plan_changes
                        if view.read_object(u.value)['node']['capability_id'] == PLANNING_CAPABILITY_ID
                        and view.read_object(u.value)['node']['state'] == 'ready'
                    ]
                    if (len(continuation) != 1
                            or bindings[0].key != continuation[0].key
                            or bindings[0].value != requests[0].value):
                        raise StateStoreError('Direction control requires one bound planning continuation.')
                else:
                    results = [u for u in batch.updates if u.collection == 'task_results']
                    if len(results) != 1 or results[0].key != turn['turn_id']:
                        raise StateStoreError('finish_exploration requires one durable task result.')
                    result_record = validate_task_result_record(view.read_object(results[0].value))
                    if (result_record['task_result'] != control['task_result']
                            or result_record['direction_id'] != direction['direction_id']
                            or result_record['source_state_ref'] != view.state_ref.as_dict()):
                        raise StateStoreError('Task result differs from its finish_exploration control.')
            if action == 'proposal_adjudicate':
                adjudications = [u for u in batch.updates if u.collection == 'proposal_adjudications']
                if len(adjudications) != 1:
                    raise StateStoreError('Proposal adjudication must commit one adjudication artifact.')
                from .proposal_contracts import validate_proposal_adjudication_v2
                adjudication = validate_proposal_adjudication_v2(view.read_object(adjudications[0].value))
                if adjudications[0].key != adjudication['adjudication_id']:
                    raise StateStoreError('Proposal adjudication collection identity differs.')
                if adjudication['source_state_ref'] != view.state_ref.as_dict():
                    raise StateStoreError('Proposal adjudication source StateRef differs.')
                if record['status'] != 'running':
                    raise StateStoreError('Proposal adjudication cannot override an engineering pause.')
            if action == 'research_request':
                from .task_control import validate_research_request
                requests = [u for u in batch.updates if u.collection == 'research_requests']
                bindings = [u for u in batch.updates if u.collection == 'research_request_bindings']
                plan_nodes = [u for u in batch.updates if u.collection == 'plan_nodes']
                if len(requests) != 1 or len(bindings) != 1 or not plan_nodes:
                    raise StateStoreError('Research request must commit its request, binding and plan node together.')
                request = validate_research_request(view.read_object(requests[0].value))
                if (requests[0].key != request['request_id']
                        or request['source_state_ref'] != view.state_ref.as_dict()
                        or bindings[0].key != next(
                            (view.read_object(item.value)['node']['node_id'] for item in plan_nodes
                             if view.read_object(item.value)['node']['capability_id'] == 'literature.query.plan'),
                            None,
                        )
                        or record['status'] != 'running'):
                    raise StateStoreError('Research request is not bound to its selected planning continuation.')
                if turn['selected_action'].get('evidence_need_schema'):
                    from .task_control import derive_research_request
                    expected_request = derive_research_request(view, turn, created_at=record['created_at'])
                    if (request != expected_request or bindings[0].value != requests[0].value
                            or view.reference('research_requests', requests[0].key) is not None
                            or view.reference('research_request_bindings', bindings[0].key) is not None):
                        raise StateStoreError('Policy evidence request differs from its immutable decision.')
        if record['completion_ref'] is not None:
            from .research_revision import pending_requests
            if record['status'] == 'completed' and pending_requests(view):
                raise StateStoreError('Unresolved human revisions prevent completion.')
            ref = ObjectRef.parse(record['completion_ref'])
            if (len(completions) != 1 or completions[0].value != ref or completions[0].key != ref.sha256
                    or turn is None or turn['selected_action']['action_type'] != 'propose_finish'
                    or record['turn_id'] != turn['turn_id']):
                raise StateStoreError("Completion lacks its atomic finish decision.")
            from .native_proposal_state import target_completion, completion_status
            expected = target_completion(view)
            if view.read_object(ref) != expected:
                raise StateStoreError("Completion differs from independently verified current materials.")
            expected_status = completion_status(expected, config['target'])
            if record['status'] != expected_status:
                raise StateStoreError("Completion status differs from its independent verdict.")
            if expected_status == 'running':
                from .native_proposal_state import evidence_gate_nodes
                nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
                nodes.update({u.key:view.read_object(u.value)['node'] for u in batch.updates if u.collection == 'plan_nodes'})
                if [nodes[k] for k in sorted(nodes)] != evidence_gate_nodes(
                    view,
                    ref,
                    completion=expected,
                ):
                    raise StateStoreError('Non-terminal W11 gate has an unexpected Proposal continuation.')
        elif completions or (record['status'] == 'completed'
                             and not (record['turn_id'] is not None
                                      and pending_turn(view) is not None
                                      and pending_turn(view)['selected_action']['action_type'] == 'task_control'
                                      and pending_turn(view)['selected_action'].get('control_kind') == 'finish_exploration')):
            raise StateStoreError("Completion must be independently checked and atomically recorded.")
        if batch.terminal:
            raise StateStoreError('Scientific completion does not seal the research history.')
    elif directions and not controls and not events and not completions:
        # First direction registration is a task-owned initialization commit.
        if view.reference('directions', directions[0].key) is not None or len(directions) != 1:
            raise StateStoreError('Direction initialization cannot overwrite history.')
        from .task_control import validate_direction
        direction = validate_direction(view.read_object(directions[0].value))
        if direction['status'] != 'active' or direction['source_state_ref'] != view.state_ref.as_dict():
            raise StateStoreError('Initial direction must be active at the current StateRef.')
    elif events or completions or direction_controls or directions or batch.terminal:
        raise StateStoreError("Control events and completion cannot bypass the control transaction.")
    for update in batch.updates:
        if update.collection == 'subject_calls':
            subject_call = view.read_object(update.value)
            if subject_call['phase'] in {'prepared', 'dispatched'}:
                from .stage_boundary import assert_subject_allowed
                subject_request = view.read_object(ObjectRef.parse(subject_call['request_ref']))
                assert_subject_allowed(view, subject_request['execution_card_sha256'])
                if old is None or old['status'] != 'running':
                    raise StateStoreError('Only a running task may dispatch a Subject request.')
        if update.collection == 'subject_calls' and view.reference('subject_calls', update.key) is None:
            if old is None or old['status'] != 'running':
                raise StateStoreError('Only an initialized running task may request a subject model.')
            root = read_task_root(view)
            if not root['permission_ceiling'].get('subject_api'):
                raise StateStoreError('Subject model calls are not authorized for this task.')
            call = view.read_object(update.value)
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            reserved = subject_request_reservation(view, request)
            used = run_usage(view)
            from .model_budget_state import ModelBudgetExceeded
            for field in ('calls', 'input_tokens', 'output_tokens'):
                limit = 'max_model_calls' if field == 'calls' else 'max_' + field
                from .model_capacity import cost_only
                if not cost_only(view) and used[field] + reserved[field] > root['hard_budget'][limit]:
                    raise ModelBudgetExceeded('Task subject ' + field + ' budget is exhausted.')
            if run_model_cost(view) + reserved['cost_microusd'] > root['hard_budget']['max_cost_microusd']:
                raise ModelBudgetExceeded('Task subject monetary budget is exhausted.')
            if used['network_requests'] + 1 > config['limits']['max_network_requests']:
                from .network_state import NetworkBudgetExceeded
                raise NetworkBudgetExceeded('Subject network request budget is exhausted.')
        if update.collection == 'plan':
            if view.read_object(update.value)['revision'] > read_task_root(view)['hard_budget']['max_plan_deltas']:
                raise StateStoreError('Run plan revision budget is exhausted.')
        if update.collection in {'turn_decisions', 'executions'}:
            used = run_usage(view)
            if any(used[k] > config['limits']['max_' + k] for k in ('network_requests', 'download_bytes')):
                raise StateStoreError('Network usage exceeded the frozen run budget.')
        if update.collection == 'model_calls':
            call = view.read_object(update.value)
            if call['phase'] == 'prepared' and (old is None or old['status'] != 'running'):
                from .model_recovery import CALL_SCHEMA as RETRY_SCHEMA
                allowed = (old is not None and old['status'] == 'paused'
                    and call['schema_version'] == RETRY_SCHEMA
                    and view.reference('model_calls', update.key) is None
                    and {u.collection for u in batch.updates} == {
                        'model_calls', 'model_requests', 'model_replacement_authorizations'}
                    and len(batch.updates) == 3)
                from .evidence_pair_evaluation import permitted_call
                allowed = allowed or (old is not None and old['status'] == 'paused' and permitted_call(view, call))
                if not allowed:
                    raise StateStoreError('Only an initialized running task may request a model.')
            if call['phase'] == 'dispatched' and (old is None or old['status'] != 'running'):
                from .evidence_pair_evaluation import permitted_call
                if old is None or old['status'] != 'paused' or not permitted_call(view, call):
                    raise StateStoreError('Only a running task may dispatch a model request.')
            validate_model_call_cost(view, call, _cost=cost)
        if update.collection in {'turn_decisions', 'skill_invocations'}:
            if old is None or old['status'] != 'running':
                raise StateStoreError("Only an initialized running task may schedule work.")
            metric = 'steps' if update.collection == 'turn_decisions' else 'executor_calls'
            if run_usage(view)[metric] >= config['limits']['max_' + metric]:
                raise StateStoreError("Run " + metric + " budget is exhausted.")
