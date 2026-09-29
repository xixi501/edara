"""Explicit additions to a USD campaign; never replace prices or renew funds."""
from __future__ import annotations

import hashlib
import json

from edara.artifacts import atomic_write_bytes, atomic_write_json
from edara.llm.budget import policy_sha256, validate_budget_receipt
from .store_v2 import StateStoreError, _checked_path

SCHEMA = 'edara.campaign-pricing-amendment/v1'


def _append(policy, price):
    target = dict(policy, pricing=[*policy['pricing'], price])
    policy_sha256(target)  # Includes duplicate endpoint/model and price validation.
    return target


def effective_policy(root, manifest, binding, receipt):
    """Verify the price-addition chain and its immutable historical receipts."""
    base = manifest['policy']
    policy = receipt['policy']
    if policy == base:
        return policy
    archive = _checked_path(root / 'pricing-amendments')
    amendment = json.loads(_checked_path(archive / (receipt['policy_sha256'] + '.json')).read_bytes())
    if (set(amendment) != {'schema_version', 'binding', 'reason', 'previous_receipt_sha256', 'target_policy', 'price'}
            or amendment['schema_version'] != SCHEMA or amendment['binding'] != binding
            or not isinstance(amendment['reason'], str) or not amendment['reason'].strip()
            or amendment['target_policy'] != policy):
        raise StateStoreError('USD pricing change lacks its explicit bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid previous USD receipt hash.')
    raw = _checked_path(archive / (sha + '.receipt.json')).read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise StateStoreError('Previous USD receipt changed.')
    previous = json.loads(raw)
    validate_budget_receipt(previous)
    # Check strict growth before following the chain, so it cannot cycle.
    if (len(policy['pricing']) != len(previous['policy']['pricing']) + 1
            or policy != _append(previous['policy'], amendment['price'])
            or receipt['attempts'][:len(previous['attempts'])] != previous['attempts']):
        raise StateStoreError('USD pricing amendment changed limits, prices or previous attempts.')
    effective_policy(root, manifest, binding, previous)
    return policy


def amend_usd_campaign_pricing(binding, *, price, expected_receipt_sha256, reason):
    """Append one authorized price while preserving the manifest and all charges."""
    from .campaign_budget import USD_SCHEMA, _directory, _lock, _effective_campaign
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
        target = _append(policy, price)
        updated = dict(previous, policy=target, policy_sha256=policy_sha256(target))
        validate_budget_receipt(updated)
        amendment = dict(schema_version=SCHEMA, binding=dict(binding), reason=reason,
            previous_receipt_sha256=expected_receipt_sha256, target_policy=target, price=dict(price))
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
