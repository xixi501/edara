"""Captured shared-budget authority; replay never reads a live ledger."""
from __future__ import annotations

import hashlib
import json

from edara.llm.budget import validate_budget_receipt, LLMBudgetError
from .store_v2 import CommitBatch, ObjectRef, StateRef, StateStoreError, StateUpdate, canonical_bytes, digest

SCHEMA = 'edara.effective-budget/v1'
SCHEMA_V2 = 'edara.effective-budget/v2'
TRACKED = {'input_tokens', 'output_tokens', 'model_calls'}
EVIDENCE = 'edara.effective-budget-evidence/v1'
EVIDENCE_V2 = 'edara.effective-budget-evidence/v2'
ADMISSION = 'edara.collection-budget-admission/v1'
FIELDS = {'cost_microusd', 'input_tokens', 'output_tokens', 'model_calls', 'steps'}
STOP = 'experiment_plan_unaffordable'


def _nonnegative(value):
    return type(value) is int and value >= 0


def _valid_remaining(values, *, tracked=False, campaign=False):
    nullable = {'model_calls', 'total_tokens'} if campaign else TRACKED
    return all(_nonnegative(v) or tracked and k in nullable and v is None for k, v in values.items())


def _minimum(a, b):
    return b if a is None else a if b is None else min(a, b)


def _remaining(limit, used):
    return None if limit is None else max(0, limit - used)


def calculate(task, receipt, *, scope_remaining=None):
    """All campaign attempts, including discarded suffixes and unknowns, count."""
    from edara.llm.budget import cost_only
    tracked = cost_only(receipt['policy'])
    if set(task) != FIELDS or not _valid_remaining(task, tracked=tracked):
        raise StateStoreError('Effective budget requires the captured task limits.')
    validate_budget_receipt(receipt)
    policy, totals = receipt['policy'], receipt['totals']
    campaign = dict(cost_microusd=max(0, policy['max_cost_microusd'] - totals['charged_cost_microusd']),
        model_calls=_remaining(policy['max_calls'], totals['attempted_calls']),
        total_tokens=_remaining(policy['max_total_tokens'], totals['charged_tokens']))
    remaining = dict(task)
    for field in ('cost_microusd', 'model_calls'):
        remaining[field] = _minimum(task[field], campaign[field])
    if scope_remaining is not None:
        if not _nonnegative(scope_remaining):
            raise StateStoreError('Campaign scope remaining must be nonnegative.')
        remaining['cost_microusd'] = min(remaining['cost_microusd'], scope_remaining)
    for field in ('input_tokens', 'output_tokens'):
        remaining[field] = _minimum(task[field], campaign['total_tokens'])
    return remaining, campaign


def scope_remaining(evidence):
    """The same scope/unknown charges as the existing per-request ledger gate."""
    manifest = json.loads(evidence['manifest_utf8'])
    if evidence.get('schema_version') == EVIDENCE_V2:
        from .campaign_budget import scope_allocation_rows
        allocations = scope_allocation_rows(scope_id=evidence['scope_id'],
            ancestor_scopes=evidence['ancestor_scopes'], claims=evidence['ownership_claims'],
            limits=manifest.get('scope_limits_microusd', {}), receipt=evidence['receipt'],
            bindings=evidence['scope_bindings'])
        remaining = [max(0, row['limit_microusd'] - row['charged_cost_microusd']) for row in allocations]
        return min(remaining) if remaining else None
    ceiling = manifest.get('scope_limits_microusd', {}).get(evidence['scope_id'])
    if ceiling is None:
        return None
    scopes = evidence['scope_bindings']
    charged = sum(a['charged_cost_microusd'] for a in evidence['receipt']['attempts']
                  if scopes.get(a['reservation_id'], evidence['scope_id']) == evidence['scope_id'])
    return max(0, ceiling - charged)


def _config(view):
    from .task_state import read_task_root
    root = read_task_root(view)
    return root, json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))


def capture(store, ledger):
    """Explicit live boundary. The caller already owns the original campaign lock."""
    from .campaign_budget import CampaignLedger
    from .run_control import remaining_budget
    from .task_state import CAPSULE_SCHEMA
    if not isinstance(ledger, CampaignLedger):
        return None
    if not ledger.permits_store(store):
        raise StateStoreError('Budget capture requires this branch original campaign writer.')
    view = store.view()
    task = {k: v for k, v in remaining_budget(view).items() if k in FIELDS}
    evidence = ledger.budget_evidence()
    remaining, campaign = calculate(task, evidence['receipt'], scope_remaining=scope_remaining(evidence))
    evidence_ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(evidence))
    root, _ = _config(view)
    schema = SCHEMA_V2 if any(v is None for v in (*task.values(), *campaign.values())) else SCHEMA
    body = dict(schema_version=schema, source_state_ref=view.state_ref.as_dict(),
        config_ref=root['config_capsule'], evidence_ref=evidence_ref.as_dict(), task_remaining=task,
        remaining_budget=remaining, campaign_remaining=campaign)
    body['snapshot_id'] = 'budget-' + digest(body)
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
    store.commit(view.state_ref, CommitBatch((
        StateUpdate('budget_evidence', evidence_ref.sha256, evidence_ref),
        StateUpdate('effective_budgets', body['snapshot_id'], ref)), reason='effective_budget_captured'))
    return dict(schema_version=schema, snapshot_ref=ref.as_dict(), remaining_budget=remaining,
                campaign_remaining=campaign)


def validate_projection(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'snapshot_ref', 'remaining_budget', 'campaign_remaining'}
            or value['schema_version'] not in {SCHEMA, SCHEMA_V2} or set(value['remaining_budget']) != FIELDS
            or not _valid_remaining(value['remaining_budget'], tracked=value['schema_version'] == SCHEMA_V2)
            or set(value['campaign_remaining']) != {'cost_microusd', 'model_calls', 'total_tokens'}
            or not _valid_remaining(value['campaign_remaining'], tracked=value['schema_version'] == SCHEMA_V2, campaign=True)
            or ObjectRef.parse(value['snapshot_ref']).kind != 'run_capsule'):
        raise StateStoreError('Effective budget projection differs.')
    return value


def snapshot(view, projection):
    validate_projection(projection)
    ref = ObjectRef.parse(projection['snapshot_ref'])
    row = json.loads(view.read_blob(ref))
    if (view.reference('effective_budgets', row['snapshot_id']) != ref
            or projection['schema_version'] != row['schema_version']
            or projection['remaining_budget'] != row['remaining_budget']
            or projection['campaign_remaining'] != row['campaign_remaining']):
        raise StateStoreError('Budget projection differs from its immutable capture.')
    return row


def validate_policy_binding(view, policy_view):
    projection = policy_view.get('effective_budget')
    if projection is None:
        return
    row = snapshot(view, projection)
    if (policy_view['remaining_budget'] != row['remaining_budget']
            or view.version_ref('effective_budgets', row['snapshot_id']).as_dict() != policy_view['source_state_ref']):
        raise StateStoreError('Policy budget must use its original captured authority.')


def captured_status(view):
    rows = [(view.version_sequence('effective_budgets', key), key, ref)
            for key, ref in view.references('effective_budgets')]
    if not rows:
        return None
    _, key, ref = max(rows, key=lambda row: row[0])
    row = json.loads(view.read_blob(ref))
    return dict(as_of_state_ref=view.version_ref('effective_budgets', key).as_dict(),
        snapshot_ref=ref.as_dict(), task_remaining=row['task_remaining'],
        effective_remaining=row['remaining_budget'], campaign_remaining=row['campaign_remaining'],
        live_ledger_read=False)


def budget_arguments(view, experiment, *, at_state_ref=None):
    """Use the latest authority visible when this scientific operation was prepared."""
    from .experiment_commitment import commitment_for_inputs
    commitment = commitment_for_inputs(view, experiment)
    if commitment is None or 'effective_budget' not in commitment:
        return {}
    sequence = view.state_ref.sequence if at_state_ref is None else StateRef.parse(at_state_ref).sequence
    rows = [(view.version_sequence('effective_budgets', key), ref) for key, ref in view.references('effective_budgets')
            if view.version_sequence('effective_budgets', key) <= sequence]
    if not rows:
        raise StateStoreError('New experiment lacks its saved budget authority.')
    _, ref = max(rows, key=lambda row: row[0])
    row = json.loads(view.read_blob(ref))
    projection = dict(schema_version=row['schema_version'], snapshot_ref=ref.as_dict(), remaining_budget=row['remaining_budget'],
                      campaign_remaining=row['campaign_remaining'])
    evidence = json.loads(view.read_blob(ObjectRef.parse(row['evidence_ref'])))
    return dict(effective_budget=projection, allocation_spent=allocation_usage(evidence, commitment))


def allocation_usage(evidence, commitment):
    attempts = {a['reservation_id']: a for a in evidence['receipt']['attempts']}
    bindings = evidence['allocation_bindings']
    owned = {key for key, turn in bindings.items() if turn == commitment['turn_id']}
    owned |= set(attempts) - set(bindings)
    return dict(model_calls=len(owned), cost_microusd=sum(attempts[key]['charged_cost_microusd'] for key in owned))


def admission_issues(preflight, projection, commitment, spent):
    """Whole remaining grid, then per-request enforcement at actual dispatch."""
    issues = []
    remaining = projection['remaining_budget']
    campaign = projection['campaign_remaining']
    grant = None if commitment is None else commitment['commitment']
    count = preflight['new_request_count']
    cost = preflight['estimated_new_cost_microusd']
    rows = preflight['ports']
    known_tokens = all(row['input_token_assumption'] is not None for row in rows)
    inputs = sum(row['new_request_count'] * row['input_token_assumption'] for row in rows) if known_tokens else None
    outputs = sum(row['new_request_count'] * row['output_token_limit'] for row in rows)
    if cost is None or inputs is None:
        issues.append('unpriced_remaining_plan')
    else:
        reserve = 0 if grant is None else grant['analysis_review_reserve_microusd']
        if cost + reserve > remaining['cost_microusd']:
            issues.append('remaining_plan_and_review_reserve_exceed_effective_budget')
        if any(limit is not None and amount > limit for amount, limit in [
            (inputs, remaining['input_tokens']), (outputs, remaining['output_tokens']),
            (inputs + outputs, campaign['total_tokens'])]):
            issues.append('remaining_plan_exceeds_token_budget')
        if grant is not None and cost + spent['cost_microusd'] > grant['collection_cost_limit_microusd']:
            issues.append('remaining_plan_exceeds_experiment_allocation')
    if remaining['model_calls'] is not None and count > remaining['model_calls']:
        issues.append('remaining_plan_exceeds_call_budget')
    if grant is not None and count + spent['model_calls'] > grant['collection_call_limit']:
        issues.append('remaining_plan_exceeds_experiment_call_limit')
    return issues


def collection_authority(view, card, projection):
    """Prepared unsent requests already reserve task funds, but not campaign funds."""
    from .run_control import subject_request_reservation
    credit = dict.fromkeys(FIELDS, 0)
    for _, ref in view.references('subject_calls'):
        call = view.read_object(ref)
        if call['phase'] != 'prepared':
            continue
        request = view.read_object(ObjectRef.parse(call['request_ref']))
        if request['execution_card_sha256'] != canonical_card(card):
            continue
        reserved = subject_request_reservation(view, request)
        for field in ('cost_microusd', 'input_tokens', 'output_tokens'):
            credit[field] += reserved[field]
        credit['model_calls'] += reserved['calls']
    row = snapshot(view, projection)
    evidence = json.loads(view.read_blob(ObjectRef.parse(row['evidence_ref'])))
    task = {key: None if value is None else value + credit[key] for key, value in row['task_remaining'].items()}
    remaining, _ = calculate(task, evidence['receipt'], scope_remaining=scope_remaining(evidence))
    return credit, remaining


def admit_collection(store, port, card, commitment, invocation):
    from .campaign_budget import CampaignLedger
    from .execution_preflight import execution_preflight, frozen_subject_config, retained_request_keys
    from .task_state import CAPSULE_SCHEMA
    ports = list(port.ports.values()) if hasattr(port, 'ports') else [port]
    ledgers = {id(p.ledger): p.ledger for p in ports if isinstance(getattr(p, 'ledger', None), CampaignLedger)}
    if not ledgers:
        raise StateStoreError('Captured experiment authority requires its original shared Subject ledger.')
    if len(ledgers) != 1 or any(getattr(p, 'ledger', None) is not next(iter(ledgers.values())) for p in ports):
        raise StateStoreError('Whole-plan admission requires one original shared Subject ledger.')
    ledger = next(iter(ledgers.values()))
    projection = capture(store, ledger)
    view = store.view()
    reused, retained_issues = retained_request_keys(view, card)
    preflight = execution_preflight(card, subject_config=frozen_subject_config(view),
        reusable_request_keys=reused, experiment_commitment=commitment)
    row = snapshot(view, projection)
    evidence = json.loads(view.read_blob(ObjectRef.parse(row['evidence_ref'])))
    spent = dict(model_calls=0, cost_microusd=0) if commitment is None else allocation_usage(evidence, commitment)
    credit, remaining = collection_authority(view, card, projection)
    issues = admission_issues(preflight, dict(projection, remaining_budget=remaining), commitment, spent)
    issues += [issue['kind'] for issue in retained_issues]
    body = dict(schema_version=ADMISSION, source_state_ref=view.state_ref.as_dict(),
        invocation_id=invocation['invocation_id'], execution_card_sha256=canonical_card(card),
        effective_budget=projection, task_reservation_credit=credit, remaining_budget_for_plan=remaining,
        preflight=preflight, spent=spent, issues=issues)
    body['admission_id'] = 'admission-' + digest(body)
    ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
    store.commit(view.state_ref, CommitBatch((StateUpdate('collection_admissions', body['admission_id'], ref),),
        reason='collection_budget_admission'))
    if issues:
        raise LLMBudgetError(STOP, 'Whole remaining experiment cannot be funded before collection: ' + ', '.join(issues))
    return body


def canonical_card(card):
    from .skill_contracts import canonical_sha256
    return canonical_sha256(card)


def validate_authority(evidence, config):
    """Verify captured limits and prices from the frozen manifest without file I/O."""
    from .campaign_budget import _effective_campaign, policy_extends
    if (evidence['campaign'] != config.get('campaign') or not isinstance(evidence['manifest_utf8'], str)
            or hashlib.sha256(evidence['manifest_utf8'].encode('utf-8')).hexdigest() != evidence['campaign']['manifest_sha256']):
        raise StateStoreError('Captured campaign manifest differs from the frozen authorization.')
    files, used = evidence['policy_files'], set()
    if not isinstance(files, dict) or any(not isinstance(k, str) or (v is not None and not isinstance(v, str)) for k, v in files.items()):
        raise StateStoreError('Captured campaign policy evidence differs.')
    def reader(name):
        if name not in files:
            raise StateStoreError('Captured policy lacks its bound amendment evidence.')
        used.add(name)
        return None if files[name] is None else files[name].encode('utf-8')
    policy, _ = _effective_campaign(None, json.loads(evidence['manifest_utf8']), evidence['campaign'],
                                   evidence['receipt'], authority_reader=reader)
    if used != set(files) or ('billing_policy' in config and not policy_extends(config['billing_policy'], policy)):
        raise StateStoreError('Captured policy differs from the frozen billing policy and authorization.')


def validate_transition(view, batch):
    from .run_control import remaining_budget
    from .stage_checkpoints import execution_scope
    snapshots = [u for u in batch.updates if u.collection == 'effective_budgets']
    evidences = [u for u in batch.updates if u.collection == 'budget_evidence']
    if snapshots or evidences:
        if len(snapshots) != 1 or len(evidences) != 1 or len(batch.updates) != 2:
            raise StateStoreError('Budget capture must atomically bind one snapshot and receipt.')
        item, proof = snapshots[0], evidences[0]
        row = json.loads(view.read_blob(item.value))
        evidence = json.loads(view.read_blob(proof.value))
        fields = {'schema_version', 'source_state_ref', 'config_ref', 'evidence_ref', 'task_remaining',
                  'remaining_budget', 'campaign_remaining', 'snapshot_id'}
        root, config = _config(view)
        task = {k: v for k, v in remaining_budget(view).items() if k in FIELDS}
        from edara.llm.budget import cost_only
        expected_schema = SCHEMA_V2 if cost_only(evidence['receipt']['policy']) else SCHEMA
        if (set(row) != fields or row['schema_version'] != expected_schema
                or row['source_state_ref'] != view.state_ref.as_dict() or row['config_ref'] != root['config_capsule']
                or row['evidence_ref'] != proof.value.as_dict() or row['task_remaining'] != task
                or item.key != 'budget-' + digest({k: v for k, v in row.items() if k != 'snapshot_id'})
                or item.key != row['snapshot_id'] or proof.key != proof.value.sha256
                or view.reference('effective_budgets', item.key) is not None):
            raise StateStoreError('Effective budget capture changed its state or task authority.')
        evidence_fields = {'schema_version', 'campaign', 'scope_id', 'manifest_utf8', 'policy_files',
                           'receipt', 'allocation_bindings', 'scope_bindings'}
        if evidence.get('schema_version') == EVIDENCE_V2:
            evidence_fields.update({'ancestor_scopes', 'ownership_claims'})
            from .stage_checkpoints import ancestor_scopes, latest_continuation
            if evidence.get('ancestor_scopes') != ancestor_scopes(view):
                raise StateStoreError('Captured budget ancestry differs from the execution lineage.')
            from .campaign_budget import validate_repair_claims
            claims = validate_repair_claims(evidence.get('ownership_claims'))
            continuation = latest_continuation(view)
            if (continuation and continuation['schema_version'] == 'edara.checkpoint-continuation/v8'
                    and continuation['ownership_claim'] not in claims):
                raise StateStoreError('Captured budget lost the continuation ownership claim.')
            if (continuation and continuation['schema_version'] == 'edara.checkpoint-continuation/v9'
                    and continuation['campaign_claim'] not in claims):
                raise StateStoreError('Captured budget lost the response continuation ownership claim.')
        else:
            from .stage_checkpoints import latest_continuation
            continuation = latest_continuation(view)
            if continuation and continuation['schema_version'] in {
                    'edara.checkpoint-continuation/v8', 'edara.checkpoint-continuation/v9'}:
                raise StateStoreError('Proposal continuation requires inherited budget evidence.')
        if (set(evidence) != evidence_fields
                or evidence['schema_version'] not in {EVIDENCE, EVIDENCE_V2} or evidence['campaign'] != config.get('campaign')
                or evidence['scope_id'] != execution_scope(view)):
            raise StateStoreError('Captured ledger does not bind the original campaign and branch.')
        validate_authority(evidence, config)
        bindings = evidence['allocation_bindings']
        ids = {a['reservation_id'] for a in evidence['receipt']['attempts']}
        scopes = evidence['scope_bindings']
        if (not isinstance(bindings, dict) or not set(bindings) <= ids
                or any(v is not None and not isinstance(v, str) for v in bindings.values())
                or not isinstance(scopes, dict) or set(scopes) != set(bindings)
                or any(not isinstance(v, str) or not v for v in scopes.values())):
            raise StateStoreError('Captured campaign allocation bindings differ.')
        remaining, campaign = calculate(task, evidence['receipt'], scope_remaining=scope_remaining(evidence))
        if row['remaining_budget'] != remaining or row['campaign_remaining'] != campaign:
            raise StateStoreError('Effective budget does not equal the captured authority minimum.')
    admissions = [u for u in batch.updates if u.collection == 'collection_admissions']
    for item in admissions:
        if len(batch.updates) != 1:
            raise StateStoreError('Collection admission cannot change research state.')
        row = json.loads(view.read_blob(item.value))
        if (set(row) != {'schema_version', 'source_state_ref', 'invocation_id', 'execution_card_sha256',
                         'effective_budget', 'task_reservation_credit', 'remaining_budget_for_plan',
                         'preflight', 'spent', 'issues', 'admission_id'}
                or row['schema_version'] != ADMISSION or row['source_state_ref'] != view.state_ref.as_dict()
                or item.key != row['admission_id'] or item.key != 'admission-' + digest({k:v for k,v in row.items() if k != 'admission_id'})
                or view.reference('collection_admissions', item.key) is not None):
            raise StateStoreError('Collection admission identity or source differs.')
        prepared = view.get('skill_invocations', row['invocation_id'])
        if prepared is None or prepared['invocation']['capability_id'] != 'experiment.subject_api.run' or prepared['invocation']['inputs']['execution_card_sha256'] != row['execution_card_sha256']:
            raise StateStoreError('Collection admission lacks its prepared experiment.')
        card = view.read_object(view.reference('research_artifacts', row['execution_card_sha256']))
        from .execution_preflight import execution_preflight, frozen_subject_config, retained_request_keys
        from .experiment_commitment import commitment_for_inputs
        commitment = commitment_for_inputs(view, card)
        reused, retained_issues = retained_request_keys(view, card)
        expected = execution_preflight(card, subject_config=frozen_subject_config(view),
            reusable_request_keys=reused, experiment_commitment=commitment)
        budget = snapshot(view, row['effective_budget'])
        if view.version_ref('effective_budgets', budget['snapshot_id']) != view.state_ref:
            raise StateStoreError('Collection admission must use a fresh budget capture.')
        evidence = json.loads(view.read_blob(ObjectRef.parse(budget['evidence_ref'])))
        spent = dict(model_calls=0, cost_microusd=0) if commitment is None else allocation_usage(evidence, commitment)
        credit, remaining = collection_authority(view, card, row['effective_budget'])
        issues = admission_issues(expected, dict(row['effective_budget'], remaining_budget=remaining), commitment, spent) + [r['kind'] for r in retained_issues]
        if (row['preflight'] != expected or row['spent'] != spent or row['issues'] != issues
                or row['task_reservation_credit'] != credit or row['remaining_budget_for_plan'] != remaining):
            raise StateStoreError('Collection admission differs from the remaining grid and captured budget.')
