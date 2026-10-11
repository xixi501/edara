"""Explicit USD campaign amendments preserving prices and historical charges."""
from __future__ import annotations

import copy
import hashlib
import json

from edara.artifacts import atomic_write_bytes, atomic_write_json
from edara.llm.budget import policy_sha256, validate_budget_receipt
from .store_v2 import StateStoreError, _checked_path

SCHEMA = 'edara.campaign-pricing-amendment/v1'
ALIAS_SCHEMA = 'edara.campaign-response-alias-amendment/v1'
QUOTA_SCHEMA = 'edara.campaign-quota-amendment/v1'
FUNDING_SCHEMA = 'edara.campaign-usd-funding-amendment/v1'


def _append(policy, price):
    target = dict(policy, pricing=[*policy['pricing'], price])
    policy_sha256(target)  # Includes duplicate endpoint/model and price validation.
    return target


def _append_alias(policy, alias):
    if not isinstance(alias, dict) or set(alias) != {'base_url', 'model', 'response_model'}:
        raise StateStoreError('Response alias requires an exact endpoint, request and response model.')
    rows = [dict(row) for row in policy['pricing']]
    matches = [row for row in rows if (row['base_url'], row['model']) == (alias['base_url'], alias['model'])]
    if len(matches) != 1 or alias['response_model'] in matches[0]['response_model_aliases']:
        raise StateStoreError('Response alias requires an existing price and a new explicit identity.')
    matches[0]['response_model_aliases'] = [*matches[0]['response_model_aliases'], alias['response_model']]
    target = dict(policy, pricing=rows)
    policy_sha256(target)
    return target


def _cost_policy(policy, change):
    from edara.llm.budget import POLICY_SCHEMA_VERSION, COST_ONLY_POLICY_SCHEMA_VERSION
    if change != {'quota_policy': 'shared_cost_only/v1'} or policy['schema_version'] != POLICY_SCHEMA_VERSION:
        raise StateStoreError('Cost-only amendment requires an explicit, one-way policy transition.')
    target = dict(policy, schema_version=COST_ONLY_POLICY_SCHEMA_VERSION, max_calls=None, max_total_tokens=None)
    policy_sha256(target)
    return target


def _add_funding(policy, change):
    if (not isinstance(change, dict) or set(change) != {'additional_microusd'}
            or type(change['additional_microusd']) is not int or change['additional_microusd'] <= 0):
        raise StateStoreError('USD funding requires an explicit positive integer increase.')
    target = dict(policy, max_cost_microusd=policy['max_cost_microusd'] + change['additional_microusd'])
    policy_sha256(target)
    return target


def _change_kind(is_alias, is_quota, is_funding=False):
    if is_funding:
        return 'funding', _add_funding, FUNDING_SCHEMA
    if is_quota:
        return 'quota', _cost_policy, QUOTA_SCHEMA
    return ('alias', _append_alias, ALIAS_SCHEMA) if is_alias else ('price', _append, SCHEMA)


def _size(policy):
    return (policy['schema_version'] == 'edara.llm-budget-policy/v4',
            len(policy['pricing']) + sum(len(row.get('response_model_aliases', [])) for row in policy['pricing']),
            policy['max_cost_microusd'])


def _with_policy(previous, target, *, is_alias):
    updated = dict(previous, policy=target, policy_sha256=policy_sha256(target))
    if previous['attempts'] and (is_alias or 'pricing_epochs' in previous):
        from edara.llm.budget import REPRICED_RECEIPT_SCHEMA_VERSION
        count = len(previous['attempts'])
        if 'pricing_epochs' in previous:
            epochs = copy.deepcopy(previous['pricing_epochs'])
            if epochs[-1]['first_attempt'] > count:
                raise StateStoreError('The current policy epoch must have a call before another amendment.')
            epochs[-1]['last_attempt'] = count
        else:
            epochs = [dict(first_attempt=1, last_attempt=count, policy=previous['policy'],
                           policy_sha256=previous['policy_sha256'])]
        epochs.append(dict(first_attempt=count+1, last_attempt=None, policy=target,
                           policy_sha256=updated['policy_sha256']))
        updated.update(schema_version=REPRICED_RECEIPT_SCHEMA_VERSION, pricing_epochs=epochs)
    # Recompute status with the new policy, preserving all attempt rows.
    totals = updated['totals']
    from edara.llm.budget import limit_reached
    updated['status'] = 'exhausted' if any(limit_reached(target, field, totals[key], inclusive=True)
        for field, key in [('max_calls','attempted_calls'), ('max_total_tokens','charged_tokens'),
                           ('max_cost_microusd','charged_cost_microusd')]) else 'active'
    return updated


def effective_policy(root, manifest, binding, receipt, *, authority_reader=None):
    """Verify the price-addition chain and its immutable historical receipts."""
    base = manifest['policy']
    policy = receipt['policy']
    if policy == base:
        return policy
    from .campaign_budget import _authority_read
    amendment = json.loads(_authority_read(root, 'pricing-amendments/' + receipt['policy_sha256'] + '.json', authority_reader))
    is_alias = amendment.get('schema_version') == ALIAS_SCHEMA
    is_quota = amendment.get('schema_version') == QUOTA_SCHEMA
    is_funding = amendment.get('schema_version') == FUNDING_SCHEMA
    field, extend, schema = _change_kind(is_alias, is_quota, is_funding)
    if (set(amendment) != {'schema_version', 'binding', 'reason', 'previous_receipt_sha256', 'target_policy', field}
            or amendment['schema_version'] not in {SCHEMA, ALIAS_SCHEMA, QUOTA_SCHEMA, FUNDING_SCHEMA} or amendment['binding'] != binding
            or not isinstance(amendment['reason'], str) or not amendment['reason'].strip()
            or amendment['target_policy'] != policy):
        raise StateStoreError('USD pricing change lacks its explicit bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid previous USD receipt hash.')
    raw = _authority_read(root, 'pricing-amendments/' + sha + '.receipt.json', authority_reader)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise StateStoreError('Previous USD receipt changed.')
    previous = json.loads(raw)
    validate_budget_receipt(previous)
    # Check strict growth before following the chain, so it cannot cycle.
    if (_size(policy) <= _size(previous['policy'])
            or policy != extend(previous['policy'], amendment[field])
            or len(receipt['attempts']) < len(previous['attempts'])):
        raise StateStoreError('USD pricing amendment changed limits, prices or previous attempts.')
    for old, current in zip(previous['attempts'], receipt['attempts']):
        if old != current:
            from .campaign_settlement import verify
            verify(root, binding, old, current, authority_reader=authority_reader)
    expected = _with_policy(previous, policy, is_alias=is_alias)
    if (receipt['schema_version'] != expected['schema_version']
            or receipt.get('pricing_epochs') != expected.get('pricing_epochs')):
        raise StateStoreError('USD amendment changed historical policy epochs.')
    effective_policy(root, manifest, binding, previous, authority_reader=authority_reader)
    return policy


def amend_usd_campaign_pricing(binding, *, price, expected_receipt_sha256, reason):
    """Append one authorized price while preserving the manifest and all charges."""
    return _amend(binding, change=price, expected_receipt_sha256=expected_receipt_sha256,
                  reason=reason, is_alias=False)


def amend_usd_response_alias(binding, *, alias, expected_receipt_sha256, reason):
    """Append one observed response identity; retain historical failures and costs."""
    return _amend(binding, change=alias, expected_receipt_sha256=expected_receipt_sha256,
                  reason=reason, is_alias=True)


def amend_usd_quota_policy(binding, *, expected_receipt_sha256, reason):
    """Bind shared monetary enforcement without changing a price, attempt or dollar."""
    return _amend(binding, change={'quota_policy': 'shared_cost_only/v1'},
        expected_receipt_sha256=expected_receipt_sha256, reason=reason, is_alias=False, is_quota=True)


def amend_usd_campaign_funding(binding, *, additional_microusd, expected_receipt_sha256, reason):
    """Append operator-authorized funding without resetting unknown or settled costs."""
    return _amend(binding, change={'additional_microusd': additional_microusd},
        expected_receipt_sha256=expected_receipt_sha256, reason=reason, is_alias=False, is_funding=True)


def _amend(binding, *, change, expected_receipt_sha256, reason, is_alias, is_quota=False, is_funding=False):
    from .campaign_budget import USD_SCHEMA, _directory, _lock, _effective_campaign
    field, extend, schema = _change_kind(is_alias, is_quota, is_funding)
    if (set(binding) != {'directory', 'manifest_sha256', 'bucket'} or binding['bucket'] != 'research'
            or not isinstance(reason, str) or not reason.strip()):
        raise StateStoreError('Pricing addition needs an explicit research binding and reason.')
    root = _directory(binding['directory'])
    with _lock(root):
        manifest_raw = _checked_path(root / 'campaign.json').read_bytes()
        if hashlib.sha256(manifest_raw).hexdigest() != binding['manifest_sha256']:
            raise StateStoreError('Frozen campaign manifest changed.')
        manifest = json.loads(manifest_raw)
        if manifest.get('schema_version') != USD_SCHEMA:
            raise StateStoreError('Price additions require the USD campaign contract.')
        path = _checked_path(root / 'research.json')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
            raise StateStoreError('USD receipt changed before the pricing addition.')
        previous = json.loads(raw)
        policy, _ = _effective_campaign(root, manifest, binding, previous)
        if any(row['status'] == 'reserved' for row in previous['attempts']):
            raise StateStoreError('Resolve or retain interrupted reservations before adding a price.')
        target = extend(policy, change)
        updated = _with_policy(previous, target, is_alias=is_alias)
        validate_budget_receipt(updated)
        amendment = dict(schema_version=schema, binding=dict(binding), reason=reason,
            previous_receipt_sha256=expected_receipt_sha256, target_policy=target, **{field:dict(change)})
        archive = _checked_path(root / 'pricing-amendments')
        archive.mkdir(exist_ok=True)
        snapshot = _checked_path(archive / (expected_receipt_sha256 + '.receipt.json'))
        amendment_path = _checked_path(archive / (updated['policy_sha256'] + '.json'))
        # Restart after a pre-commit interruption may reuse only identical records.
        if snapshot.exists():
            if snapshot.read_bytes() != raw:
                raise StateStoreError('Staged USD receipt differs.')
        else:
            atomic_write_bytes(snapshot, raw)
        if amendment_path.exists():
            if json.loads(amendment_path.read_bytes()) != amendment:
                raise StateStoreError('Staged pricing addition differs.')
        else:
            atomic_write_json(amendment_path, amendment)
        effective_policy(root, manifest, binding, updated)
        atomic_write_json(path, updated)
        return amendment
