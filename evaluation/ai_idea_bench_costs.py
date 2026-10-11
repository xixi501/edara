"""Saved campaign costs, attributed only through exact native request bindings."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from edara.agent.store_v2 import ObjectRef, StateStoreError, digest

SCHEMA = 'edara.ai-idea-bench-costs/v1'


def native_calls(views):
    """Index current and ancestor journals without replaying or reading responses."""
    result = {}
    for view in views:
        invocations = {key: view.read_object(ref)['invocation']['capability_id']
                       for key, ref in view.references('skill_invocations')}
        contexts = {ref.sha256: view.read_object(ref) for _, ref in view.references('context_plans')}
        for call_id, ref in view.references('model_calls'):
            call = view.read_object(ref)
            request_ref = ObjectRef.parse(call['request_ref'])
            request = view.read_object(request_ref)
            capsule = view.read_object(ObjectRef.parse(request['context_ref']))
            operation = request['operation_id']
            role = capsule['role']
            matches = [cap for key, cap in invocations.items()
                       if operation == key or operation.startswith(key + ':')]
            context = next((plan for sha, plan in contexts.items()
                            if any(operation.startswith(prefix + sha + ':')
                                   for prefix in ('context:', 'context-coverage:', 'context4:'))), None)
            if context is not None:
                stage, capability = 'context_management', context['capability_id']
            elif role == 'policy':
                stage, capability = 'policy', None
            elif len(matches) == 1:
                stage, capability = 'capability', matches[0]
            else:
                stage, capability = 'unattributed', None
            row = dict(call_id=call_id, request_sha256=request_ref.sha256,
                role=role, stage=stage, capability_id=capability, operation_id=operation)
            key = (call_id, request_ref.sha256)
            if key in result and result[key] != row:
                # A retained request may lack its invocation in a checkpoint view.
                if result[key]['stage'] == 'unattributed':
                    result[key] = row
                elif row['stage'] != 'unattributed':
                    raise StateStoreError('Native journals disagree about cost attribution.')
            else:
                result[key] = row
    return result


def summarize_costs(receipt, bindings, *, views=(), scope_summary=None, campaign_report=None):
    """Every reservation appears once; absent usage and attribution stay unknown."""
    index = native_calls(views)
    rows, groups = [], {}
    for attempt in receipt['attempts']:
        reservation = attempt['reservation_id']
        binding = bindings.get(reservation)
        matched = None if binding is None else index.get((binding['request_id'], binding['request_sha256']))
        stage = 'unattributed' if matched is None else matched['stage']
        reason = ('missing_reservation_binding' if binding is None else
                  'no_exact_native_request' if matched is None else
                  'no_exact_stage_binding' if stage == 'unattributed' else None)
        row = dict(reservation_id=reservation, scope_id=None if binding is None else binding['scope_id'],
            request_id=None if binding is None else binding['request_id'],
            request_sha256=None if binding is None else binding['request_sha256'],
            operation_id=None if matched is None else matched['operation_id'],
            stage=stage, role=None if matched is None else matched['role'],
            capability_id=None if matched is None else matched['capability_id'], attribution_reason=reason,
            model=attempt['model'], response_model=attempt.get('response_model'),
            billing_status=attempt['status'], charged_cost_microusd=attempt['charged_cost_microusd'],
            reserved_cost_microusd=attempt['reserved_cost_microusd'],
            input_token_upper_bound=attempt['input_token_upper_bound'], output_token_limit=attempt['output_token_limit'],
            prompt_tokens=attempt['prompt_tokens'], completion_tokens=attempt['completion_tokens'],
            total_tokens=attempt['total_tokens'])
        rows.append(row)
        key = (row['scope_id'], stage, row['role'], row['capability_id'])
        group = groups.setdefault(key, dict(scope_id=key[0], stage=stage, role=key[2], capability_id=key[3],
            attempted_calls=0, charged_cost_microusd=0, billing_status_counts=Counter()))
        group['attempted_calls'] += 1
        group['charged_cost_microusd'] += row['charged_cost_microusd']
        group['billing_status_counts'][row['billing_status']] += 1
    if (len({r['reservation_id'] for r in rows}) != len(rows)
            or len(rows) != receipt['totals']['attempted_calls']
            or sum(r['charged_cost_microusd'] for r in rows) != receipt['totals']['charged_cost_microusd']):
        raise StateStoreError('Stage costs do not reconcile to the complete campaign receipt.')
    return dict(schema_version=SCHEMA, receipt_sha256=digest(receipt), source_states=[v.state_ref.as_dict() for v in views],
        totals=deepcopy(receipt['totals']), scope_budget=deepcopy(scope_summary), campaign_budget=deepcopy(campaign_report),
        stages=list(groups.values()), attempts=rows,
        unattributed_calls=sum(r['stage']=='unattributed' for r in rows),
        unattributed_cost_microusd=sum(r['charged_cost_microusd'] for r in rows if r['stage']=='unattributed'),
        boundary='Cumulative campaign reservations, including ancestors, failures and uncertain charges; '
                 'no inferred allocation of unknown costs, no provider-invoice reconciliation.')


def _bindings(root, bucket):
    return {p.stem: json.loads(p.read_bytes()) for p in (root/'bindings'/bucket).glob('*.json')}


def ledger_costs(ledger, *, views=()):
    return summarize_costs(ledger.receipt(), _bindings(ledger.root, ledger.binding['bucket']), views=views,
        scope_summary=ledger.scope_budget_summary(), campaign_report=ledger.report())


def capture_costs(binding, *, views):
    """Read a stopped campaign; never settle leftover reserved requests by opening it."""
    from edara.agent.campaign_budget import CampaignLedger, read_campaign_report
    from edara.agent.stage_checkpoints import execution_scope, ancestor_scopes
    from edara.llm.budget import validate_budget_receipt
    if not views:
        raise StateStoreError('Cost reporting requires the current native run view.')
    root = Path(binding['directory'])
    path = root/(binding['bucket'] + '.json')
    raw = path.read_bytes()
    receipt = json.loads(raw)
    validate_budget_receipt(receipt)
    report = read_campaign_report(binding)
    if any(a['status'] == 'reserved' for a in receipt['attempts']):
        summary = dict(scope_id=execution_scope(views[0]), allocations=None,
                       status='not_assessed_pending_reservations')
        result = summarize_costs(receipt, _bindings(root, binding['bucket']), views=views,
            scope_summary=summary, campaign_report=report)
    else:
        with CampaignLedger(binding, scope_id=execution_scope(views[0]), ancestor_scopes=ancestor_scopes(views[0])) as ledger:
            result = ledger_costs(ledger, views=views)
    if path.read_bytes() != raw:
        raise StateStoreError('Campaign receipt changed during cost reporting; no stable report was captured.')
    result['receipt_bytes_sha256'] = hashlib.sha256(raw).hexdigest()
    return result
