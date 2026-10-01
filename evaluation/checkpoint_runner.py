"""Versioned checkpoint evaluation on the existing pilot transport and ledger."""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path

from edara.agent.decisions import SERVICE, UTF8_ENCODING, token_bound
from edara.agent.store_v2 import ObjectRef, StateStoreError, digest
from edara.llm.budget import LLMBudgetError, _policy_price_index, _priced_microusd
from edara.llm.client import LLMClient
from evaluation import checkpoint_view as views
from evaluation.direction_checkpoint import BLIND_INSTRUCTION, PREFIX, CheckpointLedger
from evaluation.passage_pilot import PilotCalls, freeze, retained_delivery, chat_body_text

REPORT_SCHEMA = 'edara.direction-checkpoint-report/v2'


def preview(snapshot, *, config, policy, evaluation_view=None):
    """Pure preparation and worst-case pricing; no ledger lock or provider access."""
    limits = config['decision_services'][SERVICE]['limits']
    bound = min(views.INPUT_LIMIT, limits['request_input_token_bound'],
                limits['model_context_window'] - limits['output_reserve'] - limits['safety_margin'])
    questions = config['decision_services'][SERVICE]['max_questions']
    view = views.prepare(snapshot, input_limit=bound, max_questions=questions) if evaluation_view is None else views.validate_view(snapshot, evaluation_view)
    if view['input_limit'] != bound or view['max_questions'] != questions:
        raise StateStoreError('Evaluation view differs from the frozen service capacity.')
    setting = config['roles']['scientific_reviewer']
    parameters = setting['parameters']
    client = LLMClient(setting['base_url'], '', model=setting['identity']['model_id'],
        api_key_env=setting['api_key_env'], request_options=parameters['request_options'],
        response_format_json=parameters['response_format_json'])
    prices = _policy_price_index(policy)
    plans = []
    for batch in view['batches']:
        native = batch['payload']
        body = dict(state=native['state'], questions=native['questions'])
        messages = [dict(role='system', content=BLIND_INSTRUCTION),
                    dict(role='user', content=chat_body_text(body, canonical=True))]
        chat_payload = client._build_payload(messages, max_tokens=parameters['max_tokens'],
                                            temperature=parameters['temperature'], json_mode=True)
        name = PREFIX + 'v2-' + snapshot['checkpoint_id'] + '-' + batch['batch_id']
        for suffix, service, input_bound, output_bound in (
                ('-jev', config['decision_services'][SERVICE], bound, min(4000, limits['request_output_token_bound'])),
                ('-blind', setting, token_bound(chat_payload), parameters['max_tokens'])):
            price = prices[(service['base_url'], service['identity']['model_id'])]
            cost = _priced_microusd(input_bound, price['input_microusd_per_million_tokens'])
            cost += _priced_microusd(output_bound, price['output_microusd_per_million_tokens'])
            plans.append(dict(name=name + suffix, batch_id=batch['batch_id'], role=suffix[1:],
                input_token_upper_bound=input_bound, output_token_limit=output_bound, cost_microusd=cost))
    return dict(evaluation_view=view, calls=plans, complete_reservation_microusd=sum(p['cost_microusd'] for p in plans))


def _local_spent(ledger):
    attempts = {a['reservation_id']: a for a in ledger.receipt()['attempts']}
    assigned, owned = set(), set()
    for path in ledger._binding_root.glob('*.json'):
        row = json.loads(path.read_bytes())
        assigned.add(path.stem)
        if row['scope_id'] == 'local-comparison':
            owned.add(path.stem)
    owned |= set(attempts) - assigned
    return sum(attempts[key]['charged_cost_microusd'] for key in owned)


def _budget(ledger, plans, root):
    from evaluation.direction_checkpoint import PILOT_LIMIT_MICROUSD
    pending = [p for p in plans if retained_delivery(root/'calls'/p['name']) is None]
    cost = sum(p['cost_microusd'] for p in pending)
    receipt = ledger.receipt()
    totals, policy = receipt['totals'], receipt['policy']
    local_used = _local_spent(ledger)
    local_limit = ledger.manifest['scope_limits_microusd']['local-comparison']
    reasons = []
    if ledger.pilot_spent() + cost > PILOT_LIMIT_MICROUSD:
        reasons.append('checkpoint_pilot_limit')
    if local_used + cost > local_limit:
        reasons.append('local_comparison_limit')
    if totals['charged_cost_microusd'] + cost > policy['max_cost_microusd']:
        reasons.append('campaign_cost_limit')
    if totals['attempted_calls'] + len(pending) > policy['max_calls']:
        reasons.append('campaign_call_limit')
    if totals['charged_tokens'] + sum(p['input_token_upper_bound'] + p['output_token_limit'] for p in pending) > policy['max_total_tokens']:
        reasons.append('campaign_token_limit')
    return dict(pending_reservation_microusd=cost, pilot_spent_microusd=ledger.pilot_spent(),
        local_comparison_spent_microusd=local_used, local_comparison_limit_microusd=local_limit,
        campaign_spent_microusd=totals['charged_cost_microusd'], reasons=reasons)


def _recover_saved(view, root, config, ledger):
    """Settle verified saved provider bytes before reserving unfinished work."""
    calls = PilotCalls(root, config, ledger, native_encoding=UTF8_ENCODING, canonical_chat=True,
        native_input_bound=view['input_limit'],
        native_output_bound=min(4000, config['decision_services'][SERVICE]['limits']['request_output_token_bound']),
        replay_only=True)
    diagnostics = []
    previous = LLMClient._budget_ledger
    try:
        LLMClient.configure_budget(ledger)
        for batch in view['batches']:
            native = batch['payload']
            name = PREFIX + 'v2-' + view['checkpoint_id'] + '-' + batch['batch_id']
            for role in ('jev', 'blind'):
                if retained_delivery(root/'calls'/(name+'-'+role)) is None:
                    continue
                try:
                    if role == 'jev':
                        calls.call(name+'-jev', config['decision_services'][SERVICE], native=native)
                    else:
                        calls.chat(name+'-blind', 'scientific_reviewer', BLIND_INSTRUCTION,
                                   dict(state=native['state'], questions=native['questions']))
                except Exception as error:
                    diagnostics.append(dict(status='no_valid_response', batch_id=batch['batch_id'],
                        role=role, error_type=type(error).__name__, reason=str(error), code=getattr(error, 'code', None)))
    finally:
        LLMClient._budget_ledger = previous
    return calls.observations, diagnostics


def _blind(value, questions):
    if (not isinstance(value, dict) or set(value) != {'items'} or not isinstance(value['items'], list)
            or len(value['items']) != len(questions)):
        raise StateStoreError('Blind response does not cover its exact evaluation questions.')
    result = {}
    for row in value['items']:
        if (not isinstance(row, dict) or set(row) != {'question_id', 'score', 'confidence', 'rationale'}
                or row['question_id'] not in questions or row['question_id'] in result
                or any(type(row[k]) not in (int, float) or not math.isfinite(row[k]) for k in ('score', 'confidence'))
                or not 0 <= row['score'] <= 4 or not 0 <= row['confidence'] <= 1
                or not isinstance(row['rationale'], str) or not row['rationale'].strip()):
            raise StateStoreError('Blind response has an invalid score, identity or rationale.')
        result[row['question_id']] = row
    return result


def run(snapshot, *, source_view, root, config, ledger, policy_choice=None, evaluation_view=None):
    """Read-only production snapshot; caller holds the existing comparison ledger."""
    from edara.agent.task_state import read_task_root
    root = Path(root)
    frozen_config = json.loads(source_view.read_blob(ObjectRef.parse(read_task_root(source_view)['config_capsule'])))
    if any(config.get(key) != frozen_config.get(key) for key in ('campaign', 'roles', 'decision_services', 'network', 'billing_policy')):
        raise StateStoreError('Checkpoint settings differ from the source run frozen campaign and models.')
    if not isinstance(ledger, CheckpointLedger) or ledger.binding != config['campaign']:
        raise StateStoreError('Checkpoint evaluation requires its original bounded campaign.')
    if source_view.state_ref.as_dict() != snapshot['source_state_ref']:
        raise StateStoreError('Checkpoint source StateRef differs.')
    expected = views.capture(source_view, checkpoint_kind=snapshot['checkpoint_kind'], candidates=list(snapshot['provenance'].values()))
    if snapshot != expected:
        raise StateStoreError('Checkpoint content differs from its committed contemporary sources.')
    preparation = preview(snapshot, config=config, policy=ledger.receipt()['policy'], evaluation_view=evaluation_view)
    view = preparation['evaluation_view']
    root.mkdir(parents=True, exist_ok=True)
    freeze(root/'snapshot.json', snapshot)
    freeze(root/'evaluation-view.json', view)
    freeze(root/'policy-contrast.json', dict(policy_choice=policy_choice))
    recovered, recovery_diagnostics = _recover_saved(view, root, config, ledger)
    budget = _budget(ledger, preparation['calls'], root)
    report = dict(schema_version=REPORT_SCHEMA, checkpoint_id=snapshot['checkpoint_id'], view_id=view['view_id'],
        status='completed', unavailable=[dict(question_id=u['question_id'], status=u['status'], missing=u['missing'],
            input_token_upper_bound=u['input_token_upper_bound']) for u in view['units'] if u['status'] != 'ready'],
        evaluations=[], observations=recovered, diagnostics=recovery_diagnostics, budget=budget, low_confidence_threshold=0.5, limits=view['limits'])
    if recovery_diagnostics:
        report['status'] = 'no_valid_response'
    elif budget['reasons']:
        report['status'] = 'budget_insufficient'
        report['diagnostics'] = [dict(status='budget_insufficient', reasons=budget['reasons'])]
    elif not view['batches']:
        report['status'] = 'not_evaluable'
    else:
        directory = ledger.root/'direction-checkpoint-inputs'
        directory.mkdir(exist_ok=True)
        path = directory/(snapshot['checkpoint_id']+'.json')
        if not path.exists() and len(list(directory.glob('*.json'))) >= 3:
            raise StateStoreError('The pilot already contains three real checkpoints.')
        freeze(path, snapshot)
        calls = PilotCalls(root, config, ledger, native_encoding=UTF8_ENCODING, canonical_chat=True,
                           native_input_bound=view['input_limit'],
                           native_output_bound=min(4000, config['decision_services'][SERVICE]['limits']['request_output_token_bound']))
        previous = LLMClient._budget_ledger
        try:
            LLMClient.configure_budget(ledger)
            for batch in view['batches']:
                native = batch['payload']
                name = PREFIX + 'v2-' + snapshot['checkpoint_id'] + '-' + batch['batch_id']
                role = 'jev'
                try:
                    calls.call(name+'-jev', config['decision_services'][SERVICE], native=native)
                    role = 'blind'
                    blind = _blind(calls.chat(name+'-blind', 'scientific_reviewer', BLIND_INSTRUCTION,
                        dict(state=native['state'], questions=native['questions'])), native['questions'])
                    delivery = retained_delivery(root/'calls'/(name+'-jev'))
                    answers = json.loads(base64.b64decode(json.loads((delivery/'delivery.json').read_bytes())['provider_response_base64']))['answers']
                    for key in batch['question_ids']:
                        status = 'low_confidence' if min(answers[key]['confidence'], blind[key]['confidence']) < 0.5 else 'evaluated'
                        report['evaluations'].append(dict(question_id=key, status=status, jev=answers[key], blind=blind[key],
                            score_difference=answers[key]['score']-blind[key]['score']))
                except Exception as error:
                    report['status'] = 'budget_insufficient' if isinstance(error, LLMBudgetError) else 'no_valid_response'
                    report['diagnostics'].append(dict(status=report['status'], batch_id=batch['batch_id'],
                        role=role, error_type=type(error).__name__, reason=str(error), code=getattr(error, 'code', None)))
                    break
        finally:
            LLMClient._budget_ledger = previous
        report['observations'] = calls.observations
    report['cumulative_pilot_cost_microusd'] = ledger.pilot_spent()
    if report['status'] in {'completed', 'not_evaluable'}:
        path = root/'report.json'
        if path.exists():
            original = json.loads(path.read_bytes())
            if any(original[k] != report[k] for k in ('checkpoint_id', 'view_id', 'status', 'unavailable', 'evaluations', 'limits')):
                raise StateStoreError('Replayed checkpoint judgment differs from its frozen report.')
            return original
    else:
        # A retained incomplete attempt does not prevent a later invocation
        # from consuming the exact saved responses without another dispatch.
        path = root/('attempt-report-'+digest(report)+'.json')
    freeze(path, report)
    return report
