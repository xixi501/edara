"""One bounded acceptance campaign reusing the existing priced call ledger."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import ExitStack
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from typing import Mapping

from edara.artifacts import atomic_write_bytes, atomic_write_json
from edara.llm.budget import (LLMBudgetLedger, LLMBudgetError, POLICY_SCHEMA_VERSION,
    policy_sha256, pricing_extends, validate_budget_receipt)
from .store_v2 import StateStoreError, ObjectRef, _checked_path

SCHEMA = 'edara.acceptance-campaign/v1'
USD_SCHEMA = 'edara.acceptance-campaign/v2'
BUCKETS = {'research': 9000, 'judge': 1000}
LIMIT_AMENDMENT_SCHEMA = 'edara.campaign-limit-amendment/v1'
FUNDING_AMENDMENT_SCHEMA = 'edara.campaign-limit-amendment/v2'
JUDGE_MODEL_AMENDMENT_SCHEMA = 'edara.campaign-judge-model-amendment/v1'
RESEARCH_MODEL_AMENDMENT_SCHEMA = 'edara.campaign-research-model-amendment/v1'
OPERATIONAL_LIMITS = ('max_calls', 'max_total_tokens')


def _directory(path):
    path = Path(path)
    if not path.is_absolute() or (os.name == 'nt' and path.drive.lower() != 'd:'):
        raise StateStoreError('Campaign files require an explicit D-drive directory.')
    return _checked_path(path)


def _file_lock(path, *, shared=False):
    handle = _checked_path(path).open('a+b')
    try:
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            if shared:
                import ctypes
                from ctypes import wintypes
                class Overlapped(ctypes.Structure):
                    _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                                ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                                ('hEvent', wintypes.HANDLE)]
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                             wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
                kernel.LockFileEx.restype = wintypes.BOOL
                if not kernel.LockFileEx(msvcrt.get_osfhandle(handle.fileno()), 1, 0, 1, 0,
                                         ctypes.byref(Overlapped())):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        raise StateStoreError('Another process owns this campaign budget.') from error
    return handle


def _lock(root, bucket=None):
    """Keep old exclusive writers out; allow independent current bucket writers."""
    locks = ExitStack()
    try:
        locks.enter_context(_file_lock(root / '.budget.lock', shared=bucket is not None))
        for name in ([bucket] if bucket is not None else sorted(BUCKETS)):
            locks.enter_context(_file_lock(root / ('.budget.' + name + '.lock')))
        return locks
    except BaseException:
        locks.close()
        raise


def _price_row(row, fx):
    rate = lambda key: int((Decimal(str(row[key])) * 1000000 / fx).to_integral_value(rounding=ROUND_CEILING))
    return dict(base_url=row['base_url'], model=row['model'],
        response_model_aliases=row['response_model_aliases'],
        input_microusd_per_million_tokens=rate('input_cny_per_million_tokens'),
        output_microusd_per_million_tokens=rate('output_cny_per_million_tokens'),
        source_url=row['source_url'], source_checked_on=row['source_checked_on'])


def campaign_policy(manifest, bucket):
    if manifest.get('schema_version') == USD_SCHEMA:
        if set(manifest) != {'schema_version', 'policy', 'scope_limits_microusd'} or bucket != 'research':
            raise StateStoreError('USD campaign has one shared research allocation.')
        policy_sha256(manifest['policy'])
        limits = manifest['scope_limits_microusd']
        if not isinstance(limits, dict) or any(not key or type(value) is not int or not 0 < value <= manifest['policy']['max_cost_microusd'] for key, value in limits.items()):
            raise StateStoreError('Campaign scope ceilings must fit its single allocation.')
        return manifest['policy']
    if manifest.get('schema_version') != SCHEMA or manifest.get('budget_fen') != BUCKETS or bucket not in BUCKETS:
        raise StateStoreError('Campaign differs from the approved 90/10 CNY allocation.')
    fx = Decimal(manifest['conversion']['cny_per_usd'])
    if not fx.is_finite() or fx <= 0 or not manifest['conversion']['source_url']:
        raise StateStoreError('Campaign requires a frozen, sourced currency conversion.')
    priced = []
    wanted = {'deepseek-v4-pro'} if bucket == 'judge' else {'deepseek-v4-flash', 'glm-5.3-flash'}
    for row in manifest['prices']:
        if row['model'] not in wanted:
            continue
        priced.append(_price_row(row, fx))
    if {p['model'] for p in priced} != wanted or len(priced) != len(wanted):
        raise StateStoreError('Each exact campaign model needs one verified price.')
    policy = dict(schema_version=POLICY_SCHEMA_VERSION, currency='USD', pricing=priced,
        max_cost_microusd=int((Decimal(BUCKETS[bucket]) * 10000 / fx).to_integral_value(rounding=ROUND_FLOOR)),
        max_calls=1200 if bucket == 'research' else 10,
        max_total_tokens=20000000 if bucket == 'research' else 1000000)
    policy_sha256(policy)
    return policy


def create_campaign(path, *, prices, conversion):
    root = _directory(path)
    if root.exists() and any(root.iterdir()):
        raise StateStoreError('New campaign requires an empty directory; existing budgets cannot reset.')
    root.mkdir(parents=True, exist_ok=True)
    handle = _lock(root)
    try:
        manifest = dict(schema_version=SCHEMA, budget_fen=BUCKETS, prices=prices, conversion=conversion)
        for bucket in BUCKETS:
            LLMBudgetLedger(campaign_policy(manifest, bucket), root / (bucket + '.json'))
        atomic_write_json(root / 'campaign.json', manifest)
        return dict(directory=str(root), manifest_sha256=hashlib.sha256((root/'campaign.json').read_bytes()).hexdigest())
    finally:
        handle.close()


def create_usd_campaign(path, *, policy, scope_limits_microusd):
    """Freeze one USD ceiling for research, decisions, review and Subject calls."""
    manifest = dict(schema_version=USD_SCHEMA, policy=policy, scope_limits_microusd=scope_limits_microusd)
    campaign_policy(manifest, 'research')
    root = _directory(path)
    if root.exists() and any(root.iterdir()):
        raise StateStoreError('New campaign requires an empty directory; existing budgets cannot reset.')
    root.mkdir(parents=True, exist_ok=True)
    with _lock(root):
        LLMBudgetLedger(policy, root / 'research.json')
        atomic_write_json(root / 'campaign.json', manifest)
    return dict(directory=str(root), manifest_sha256=hashlib.sha256((root/'campaign.json').read_bytes()).hexdigest(), bucket='research')


def _authority_read(root, name, reader=None, *, optional=False):
    """Explicit I/O boundary shared by live validation and captured pure replay."""
    if reader is not None:
        value = reader(name)
    else:
        path = _checked_path(root / name)
        value = path.read_bytes() if path.is_file() else None
    if value is None and not optional:
        raise StateStoreError('Campaign authorization evidence is missing: ' + name)
    return value


def _effective_campaign(root, manifest, binding, receipt, *, authority_reader=None):
    """Read an explicit limits amendment; original fees and attempts remain fixed."""
    validate_budget_receipt(receipt)
    base = campaign_policy(manifest, binding['bucket'])
    policy = receipt['policy']
    if manifest.get('schema_version') == USD_SCHEMA:
        from .campaign_pricing import effective_policy
        return effective_policy(root, manifest, binding, receipt, authority_reader=authority_reader), None
    if policy == base:
        return policy, BUCKETS[binding['bucket']]
    if binding['bucket'] == 'research':
        name = 'research-model-amendments/' + receipt['policy_sha256'] + '.json'
        if _authority_read(root, name, authority_reader, optional=True) is not None:
            return _effective_research_model(root, manifest, binding, receipt, base, authority_reader=authority_reader)
    if binding['bucket'] == 'judge':
        return _effective_judge_model(root, manifest, binding, receipt, base, authority_reader=authority_reader)
    amendment = json.loads(_authority_read(root, 'limit-amendments/' + receipt['policy_sha256'] + '.json', authority_reader))
    if (amendment.get('schema_version') not in {LIMIT_AMENDMENT_SCHEMA,FUNDING_AMENDMENT_SCHEMA}
            or amendment.get('binding') != binding or amendment.get('target_policy') != policy):
        raise StateStoreError('Campaign limits lack their bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid prior campaign receipt identity.')
    raw = _authority_read(root, 'limit-amendments/' + sha + '.receipt.json', authority_reader)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise StateStoreError('Prior campaign receipt snapshot changed.')
    previous = json.loads(raw)
    previous_policy, previous_fen = _effective_campaign(root,manifest,binding,previous,authority_reader=authority_reader)
    target_fen = previous_fen
    mutable = set(OPERATIONAL_LIMITS)
    if amendment['schema_version'] == FUNDING_AMENDMENT_SCHEMA:
        additional = amendment.get('additional_budget_fen')
        target_fen = amendment.get('target_budget_fen')
        if (type(additional) is not int or additional < 0 or type(target_fen) is not int
                or amendment.get('previous_budget_fen') != previous_fen
                or target_fen != previous_fen + additional):
            raise StateStoreError('Research funding amendment differs from its explicit addition.')
        maximum = int((Decimal(target_fen)*10000/Decimal(manifest['conversion']['cny_per_usd']))
                      .to_integral_value(rounding=ROUND_FLOOR))
        if policy['max_cost_microusd'] != maximum:
            raise StateStoreError('Research monetary ceiling differs from the authorized CNY total.')
        mutable.add('max_cost_microusd')
    if (any(policy[k] != previous_policy[k] for k in base if k not in mutable)
            or any(type(policy[k]) is not int or policy[k] < previous_policy[k] for k in mutable)
            or policy == previous['policy']
            or receipt['attempts'][:len(previous['attempts'])] != previous['attempts']):
        raise StateStoreError('Campaign amendment changed prior attempts or fees.')
    return policy, target_fen


def _research_model_policy(manifest, base, price):
    """Append the current official research model without rewriting old pricing."""
    if (price.get('model') != 'deepseek-flash'
            or price.get('base_url') != 'https://api.deepseek.com'
            or price.get('response_model_aliases') != ['deepseek-flash']
            or not str(price.get('source_url', '')).startswith('https://api-docs.deepseek.com/')):
        raise StateStoreError('Research model amendment requires the authorized current model and official price source.')
    if any(row.get('model') == price['model'] and row.get('base_url') == price['base_url']
           for row in base['pricing']):
        raise StateStoreError('Research model amendment is already present.')
    policy = dict(base, pricing=[*base['pricing'], _price_row(price, Decimal(manifest['conversion']['cny_per_usd']))])
    policy_sha256(policy)
    return policy


def _effective_research_model(root, manifest, binding, receipt, base, *, authority_reader=None):
    amendment = json.loads(_authority_read(root, 'research-model-amendments/' + receipt['policy_sha256'] + '.json', authority_reader))
    if (amendment.get('schema_version') != RESEARCH_MODEL_AMENDMENT_SCHEMA
            or amendment.get('binding') != binding or not amendment.get('reason')
            or amendment.get('target_policy') != receipt['policy']):
        raise StateStoreError('Research model lacks its bound amendment.')
    previous_sha = amendment.get('previous_receipt_sha256')
    if not isinstance(previous_sha, str) or len(previous_sha) != 64 or any(c not in '0123456789abcdef' for c in previous_sha):
        raise StateStoreError('Invalid prior research receipt identity.')
    raw = _authority_read(root, 'research-model-amendments/' + previous_sha + '.receipt.json', authority_reader)
    if hashlib.sha256(raw).hexdigest() != previous_sha:
        raise StateStoreError('Prior research receipt snapshot changed.')
    previous = json.loads(raw)
    previous_policy, previous_fen = _effective_campaign(root, manifest, binding, previous, authority_reader=authority_reader)
    if amendment.get('budget_fen') != previous_fen or receipt['policy'] != _research_model_policy(
            manifest, previous_policy, amendment['price']):
        raise StateStoreError('Research model amendment changed its allocation or sourced price.')
    return receipt['policy'], previous_fen


def amend_research_model(binding, *, price, expected_receipt_sha256, reason):
    """Append an explicitly sourced current model while retaining all prior attempts."""
    if (set(binding) != {'directory', 'manifest_sha256', 'bucket'}
            or binding['bucket'] != 'research' or not isinstance(reason, str) or not reason.strip()):
        raise StateStoreError('A research model amendment requires a research binding and explicit reason.')
    root = _directory(binding['directory'])
    handle = _lock(root)
    try:
        manifest_raw = _checked_path(root / 'campaign.json').read_bytes()
        if hashlib.sha256(manifest_raw).hexdigest() != binding['manifest_sha256']:
            raise StateStoreError('Frozen campaign manifest changed.')
        manifest = json.loads(manifest_raw)
        path = _checked_path(root / 'research.json')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
            raise StateStoreError('Research receipt changed before model amendment.')
        previous = json.loads(raw)
        previous_policy, previous_fen = _effective_campaign(root, manifest, binding, previous)
        target = _research_model_policy(manifest, previous_policy, price)
        target_sha = policy_sha256(target)
        updated = dict(previous, policy=target, policy_sha256=target_sha)
        validate_budget_receipt(updated)
        archive = _checked_path(root / 'research-model-amendments')
        archive.mkdir(exist_ok=True)
        snapshot = _checked_path(archive / (expected_receipt_sha256 + '.receipt.json'))
        amendment_path = _checked_path(archive / (target_sha + '.json'))
        if snapshot.exists() or amendment_path.exists():
            raise StateStoreError('Research model amendment already staged; inspect its retained records.')
        amendment = dict(schema_version=RESEARCH_MODEL_AMENDMENT_SCHEMA, binding=dict(binding),
            reason=reason, previous_receipt_sha256=expected_receipt_sha256,
            target_policy=target, price=dict(price), budget_fen=previous_fen)
        atomic_write_bytes(snapshot, raw)
        atomic_write_json(amendment_path, amendment)
        _effective_campaign(root, manifest, binding, updated)
        atomic_write_json(path, updated)
        return amendment
    finally:
        handle.close()


def _judge_model_policy(manifest, base, price):
    """One explicit replacement for the unused evaluation model, with no new funds."""
    if (price.get('model') != 'deepseek-flash' or price.get('base_url') != 'https://api.deepseek.com'
            or price.get('response_model_aliases') != ['deepseek-flash']
            or not str(price.get('source_url', '')).startswith('https://api-docs.deepseek.com/')):
        raise StateStoreError('Judge model amendment requires the authorized exact model and official price source.')
    policy = dict(base, pricing=[_price_row(price, Decimal(manifest['conversion']['cny_per_usd']))])
    policy_sha256(policy)
    return policy


def _effective_judge_model(root, manifest, binding, receipt, base, *, authority_reader=None):
    amendment = json.loads(_authority_read(root, 'judge-model-amendments/' + receipt['policy_sha256'] + '.json', authority_reader))
    if (amendment.get('schema_version') != JUDGE_MODEL_AMENDMENT_SCHEMA
            or amendment.get('binding') != binding or not amendment.get('reason')
            or amendment.get('target_policy') != receipt['policy']
            or amendment.get('budget_fen') != BUCKETS['judge']):
        raise StateStoreError('Judge model lacks its bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid prior Judge receipt identity.')
    raw = _authority_read(root, 'judge-model-amendments/' + sha + '.receipt.json', authority_reader)
    if hashlib.sha256(raw).hexdigest() != sha:
        raise StateStoreError('Prior Judge receipt snapshot changed.')
    previous = json.loads(raw)
    validate_budget_receipt(previous)
    if previous['policy'] != base or previous['attempts']:
        raise StateStoreError('Judge model amendment requires the unused original ledger.')
    if receipt['policy'] != _judge_model_policy(manifest, base, amendment['price']):
        raise StateStoreError('Judge model amendment changed its allocation, limits or sourced price.')
    return receipt['policy'], BUCKETS['judge']


def amend_unused_judge_model(binding, *, price, expected_receipt_sha256, reason):
    """Explicit operator choice; retain the unused receipt and original manifest."""
    if (set(binding) != {'directory', 'manifest_sha256', 'bucket'} or binding['bucket'] != 'judge'
            or not isinstance(reason, str) or not reason.strip()):
        raise StateStoreError('Judge model amendment requires a Judge binding and explicit reason.')
    root = _directory(binding['directory'])
    handle = _lock(root)
    try:
        manifest_raw = _checked_path(root / 'campaign.json').read_bytes()
        if hashlib.sha256(manifest_raw).hexdigest() != binding['manifest_sha256']:
            raise StateStoreError('Frozen campaign manifest changed.')
        manifest = json.loads(manifest_raw)
        path = _checked_path(root / 'judge.json')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
            raise StateStoreError('Judge receipt changed before model amendment.')
        previous = json.loads(raw)
        policy, _ = _effective_campaign(root, manifest, binding, previous)
        if previous['attempts'] or policy != campaign_policy(manifest, 'judge'):
            raise StateStoreError('Judge model amendment requires the unused original ledger.')
        target = _judge_model_policy(manifest, policy, price)
        target_sha = policy_sha256(target)
        updated = dict(previous, policy=target, policy_sha256=target_sha)
        validate_budget_receipt(updated)
        archive = _checked_path(root / 'judge-model-amendments')
        archive.mkdir(exist_ok=True)
        snapshot = _checked_path(archive / (expected_receipt_sha256 + '.receipt.json'))
        amendment_path = _checked_path(archive / (target_sha + '.json'))
        if snapshot.exists() or amendment_path.exists():
            raise StateStoreError('Judge model amendment already staged; inspect its retained records.')
        amendment = dict(schema_version=JUDGE_MODEL_AMENDMENT_SCHEMA, binding=dict(binding), reason=reason,
            previous_receipt_sha256=expected_receipt_sha256, target_policy=target, price=dict(price),
            budget_fen=BUCKETS['judge'])
        atomic_write_bytes(snapshot, raw)
        atomic_write_json(amendment_path, amendment)
        _effective_campaign(root, manifest, binding, updated)
        atomic_write_json(path, updated)
        return amendment
    finally:
        handle.close()


def policy_extends(frozen, current):
    """Share the ledger's versioned extension rule; authority is checked separately."""
    from edara.llm.budget import policy_extends as extends
    return extends(frozen, current)


def extend_campaign_limits(binding, *, max_calls, max_total_tokens, expected_receipt_sha256, reason,
                           additional_budget_fen=0):
    """Operator maintenance after authorization, never an Agent research action."""
    if binding.get('bucket') != 'research' or not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('A research limits amendment requires its reason.')
    if type(additional_budget_fen) is not int or additional_budget_fen < 0:
        raise StateStoreError('Additional research funding requires a nonnegative integer number of fen.')
    root = _directory(binding['directory'])
    handle = _lock(root)
    try:
        manifest_raw = _checked_path(root/'campaign.json').read_bytes()
        if hashlib.sha256(manifest_raw).hexdigest() != binding['manifest_sha256']:
            raise StateStoreError('Frozen campaign manifest changed.')
        path = _checked_path(root/'research.json')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
            raise StateStoreError('Campaign receipt changed before limits amendment.')
        previous = json.loads(raw)
        manifest = json.loads(manifest_raw)
        policy, previous_fen = _effective_campaign(root, manifest, binding, previous)
        target = {**policy, 'max_calls':max_calls, 'max_total_tokens':max_total_tokens}
        target_fen = previous_fen + additional_budget_fen
        if additional_budget_fen:
            target['max_cost_microusd'] = int((Decimal(target_fen)*10000/Decimal(manifest['conversion']['cny_per_usd']))
                                             .to_integral_value(rounding=ROUND_FLOOR))
        target_sha = policy_sha256(target)
        if target == policy or any(target[k] < policy[k] for k in OPERATIONAL_LIMITS):
            raise StateStoreError('Operational limits must increase without reducing another limit.')
        if any(a['status'] == 'reserved' for a in previous['attempts']):
            raise StateStoreError('An active reservation prevents a limits amendment.')
        updated = {**previous, 'policy':target, 'policy_sha256':target_sha}
        totals = previous['totals']
        updated['status'] = 'exhausted' if (
            totals['attempted_calls'] >= max_calls or totals['charged_tokens'] >= max_total_tokens
            or totals['charged_cost_microusd'] >= target['max_cost_microusd']) else 'active'
        validate_budget_receipt(updated)
        archive = _checked_path(root/'limit-amendments')
        archive.mkdir(exist_ok=True)
        snapshot = _checked_path(archive/(expected_receipt_sha256+'.receipt.json'))
        amendment_path = _checked_path(archive/(target_sha+'.json'))
        if snapshot.exists() or amendment_path.exists():
            raise StateStoreError('Limits amendment already staged; inspect its retained records.')
        amendment = dict(schema_version=LIMIT_AMENDMENT_SCHEMA, binding=dict(binding), reason=reason,
                         previous_receipt_sha256=expected_receipt_sha256, target_policy=target)
        if additional_budget_fen or previous_fen != BUCKETS['research']:
            amendment.update(schema_version=FUNDING_AMENDMENT_SCHEMA,additional_budget_fen=additional_budget_fen,
                             previous_budget_fen=previous_fen,target_budget_fen=target_fen)
        atomic_write_bytes(snapshot, raw)
        atomic_write_json(amendment_path, amendment)
        _effective_campaign(root, manifest, binding, updated)
        atomic_write_json(path, updated)
        return amendment
    finally:
        handle.close()


def validate_repair_claims(rows):
    """Validate the same immutable owner chain live and from saved evidence."""
    from .store_v2 import StateRef, digest
    if not isinstance(rows, list):
        raise StateStoreError('Campaign repair ownership records must be a list.')
    fields = {'schema_version', 'lineage_id', 'sequence', 'previous_claim_sha256',
        'source_head', 'source_scope', 'successor_scope', 'destination', 'preview_sha256', 'created_at'}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != fields
                or row['schema_version'] != 'edara.campaign-engineering-repair/v1'
                or type(row['sequence']) is not int or row['sequence'] < 1):
            raise StateStoreError('Campaign repair ownership record is invalid.')
        StateRef.parse(row['source_head'])
        if (not row['lineage_id'].startswith('repair-lineage-')
                or not row['successor_scope'].startswith('continuation-')
                or not Path(row['destination']).is_absolute()):
            raise StateStoreError('Campaign repair owner identity is invalid.')
    ordered = sorted(rows, key=lambda r: (r['lineage_id'], r['sequence']))
    by_hash = {digest(row): row for row in ordered}
    by_successor = {row['successor_scope']: row for row in ordered}
    if (len({row['source_scope'] for row in ordered}) != len(ordered)
            or len(by_successor) != len(ordered)
            or len({(row['lineage_id'], row['sequence']) for row in ordered}) != len(ordered)):
        raise StateStoreError('Campaign repair ownership forks or repeats a lineage counter.')
    for row in ordered:
        previous = by_hash.get(row['previous_claim_sha256'])
        if row['source_scope'] == row['successor_scope']:
            raise StateStoreError('Campaign repair ownership forks or loses its predecessor.')
        if row['previous_claim_sha256'] is None:
            if row['sequence'] != 1 or row['source_scope'] in by_successor:
                raise StateStoreError('Campaign repair ownership forks or loses its predecessor.')
        elif (previous is None or row['source_scope'] != previous['successor_scope']
                or row['source_head']['run_id'] != previous['source_head']['run_id']
                or row['source_head']['sequence'] <= previous['source_head']['sequence']
                or row['sequence'] != (previous['sequence'] + 1
                    if previous['lineage_id'] == row['lineage_id'] else 1)):
            raise StateStoreError('Campaign repair ownership forks or loses its predecessor.')
    return ordered


def scope_allocation_rows(*, scope_id, ancestor_scopes, claims, limits, receipt, bindings):
    """Pure allocation accounting shared by live admission and saved Policy replay."""
    claims = validate_repair_claims(claims)
    lineage = [*ancestor_scopes, scope_id]
    if len(lineage) != len(set(lineage)):
        raise StateStoreError('Campaign allocation ancestry repeats an execution scope.')
    edges = set(zip(lineage, lineage[1:]))
    edges.update((r['source_scope'], r['successor_scope']) for r in claims)
    ancestors = {scope_id}
    while True:
        expanded = ancestors | {parent for parent, child in edges if child in ancestors}
        if expanded == ancestors:
            break
        ancestors = expanded
    attempts = {a['reservation_id']: a for a in receipt['attempts']}
    if not set(bindings) <= set(attempts):
        raise StateStoreError('Campaign request binding lacks its charged reservation.')
    unbound = sum(a['charged_cost_microusd'] for key, a in attempts.items() if key not in bindings)
    allocations = []
    for owner, ceiling in sorted(limits.items()):
        if owner not in ancestors:
            continue
        members = {owner}
        while True:
            expanded = members | {child for parent, child in edges if parent in members}
            if expanded == members:
                break
            members = expanded
        charged = unbound + sum(attempts[key]['charged_cost_microusd']
                               for key, scope in bindings.items() if scope in members)
        allocations.append(dict(owner_scope=owner, limit_microusd=ceiling,
                                charged_cost_microusd=charged, member_scopes=sorted(members)))
    return allocations


class CampaignLedger(LLMBudgetLedger):
    """A bucket writer lock lasts for the caller's run or isolated probe."""

    def __init__(self, binding, *, scope_id, response_model_exception=None, ancestor_scopes=()):
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        if response_model_exception is not None and (response_model_exception != RESPONSE_MODEL_EXCEPTION or binding.get('bucket') != 'research'):
            raise StateStoreError('Campaign response exception differs from its authorized research scope.')
        self.response_model_exception = None if response_model_exception is None else dict(response_model_exception)
        if set(binding) != {'directory', 'manifest_sha256', 'bucket'} or binding['bucket'] not in BUCKETS or not scope_id:
            raise StateStoreError('Invalid campaign binding.')
        self.binding = dict(binding)
        self.scope_id = scope_id
        self.ancestor_scopes = tuple(ancestor_scopes)
        self.root = _directory(binding['directory'])
        self._campaign_handle = _lock(self.root, binding['bucket'])
        self._request = None
        try:
            raw = _checked_path(self.root/'campaign.json').read_bytes()
            if hashlib.sha256(raw).hexdigest() != binding['manifest_sha256']:
                raise StateStoreError('Frozen campaign manifest changed.')
            self.manifest = json.loads(raw)
            # Losing either ledger is corruption, not a fresh allocation.
            buckets = ['research'] if self.manifest.get('schema_version') == USD_SCHEMA else BUCKETS
            if not all(_checked_path(self.root/(b+'.json')).is_file() for b in buckets):
                raise StateStoreError('Campaign ledger missing; cannot reset its budget.')
            receipt_path = self.root/(binding['bucket']+'.json')
            receipt = json.loads(_checked_path(receipt_path).read_bytes())
            policy, self.budget_fen = _effective_campaign(self.root, self.manifest, binding, receipt)
            super().__init__(policy, receipt_path)
            self._binding_root = _checked_path(self.root / 'bindings' / binding['bucket'])
            self._binding_root.mkdir(parents=True, exist_ok=True)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._campaign_handle is not None:
            self._campaign_handle.close()
            self._campaign_handle = None

    def _persist_locked(self):
        if self.manifest.get('schema_version') == USD_SCHEMA and self._policy != self.manifest['policy']:
            from .campaign_settlement import preserve
            previous = json.loads(_checked_path(self._receipt_path).read_bytes())
            current = self._receipt_locked()
            validate_budget_receipt(current)
            preserve(self, previous, current)
            _effective_campaign(self.root, self.manifest, self.binding, current)
        super()._persist_locked()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def permits_store(self, store):
        from .stage_checkpoints import execution_scope, ancestor_scopes
        from .task_state import read_task_root
        root = read_task_root(store.view())
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        from .evidence_pair_evaluation import permits_ledger
        if self._campaign_handle is not None and permits_ledger(store.view(), self):
            return config.get('response_model_exception') == self.response_model_exception
        return (self._campaign_handle is not None and self.binding['bucket']=='research'
            and self.scope_id==execution_scope(store.view())
            and self.ancestor_scopes==tuple(ancestor_scopes(store.view()))
            and config.get('campaign')==self.binding
            and config.get('response_model_exception')==self.response_model_exception)

    def budget_evidence(self):
        """Capture only through the already-owned writer, never during domain replay."""
        from .effective_budget import EVIDENCE_V2
        if self._campaign_handle is None:
            raise StateStoreError('Budget evidence requires the campaign writer lock.')
        bindings, scopes = {}, {}
        for path in self._binding_root.glob('*.json'):
            row = json.loads(_checked_path(path).read_bytes())
            bindings[path.stem] = (row.get('experiment_commitment') or {}).get('turn_id')
            scopes[path.stem] = row['scope_id']
        raw = _checked_path(self.root/'campaign.json').read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.binding['manifest_sha256']:
            raise StateStoreError('Frozen campaign manifest changed before capture.')
        files = {}
        def optional_reader(name):
            value = _authority_read(self.root, name, optional=True)
            files[name] = None if value is None else value.decode('utf-8')
            return value
        receipt = self.receipt()
        _effective_campaign(self.root, json.loads(raw), self.binding, receipt, authority_reader=optional_reader)
        return dict(schema_version=EVIDENCE_V2, campaign=dict(self.binding), scope_id=self.scope_id,
                    ancestor_scopes=list(self.ancestor_scopes), ownership_claims=self.repair_claims(),
                    manifest_utf8=raw.decode('utf-8'), policy_files=files,
                    receipt=receipt, allocation_bindings=bindings, scope_bindings=scopes)

    def repair_claims(self):
        """Read the append-only owner chain while holding the existing campaign lock."""
        from .store_v2 import digest
        if self._campaign_handle is None:
            raise StateStoreError('Repair ownership requires the campaign writer lock.')
        directory = _checked_path(self.root / 'engineering-repairs')
        rows = []
        for path in sorted(directory.glob('*.json')) if directory.exists() else ():
            row = json.loads(_checked_path(path).read_bytes())
            if path.stem != digest(row):
                raise StateStoreError('Campaign repair ownership record is invalid.')
            rows.append(row)
        return validate_repair_claims(rows)

    def assert_repair_owner(self, scope_id, *, directory=None):
        rows = self.repair_claims()
        if any(row['source_scope'] == scope_id for row in rows):
            raise StateStoreError('This execution scope transferred ownership to an engineering repair successor.')
        owners = [row for row in rows if row['successor_scope'] == scope_id]
        if owners and directory is not None and Path(owners[-1]['destination']).resolve() != Path(directory).resolve():
            raise StateStoreError('Engineering repair scope belongs to another run directory.')

    def claim_engineering_repair(self, *, lineage_id, source_head, source_scope,
                                 preview_sha256, destination, created_at, new_scientific_operation=False):
        """Claim one successor before copying; retries locate that exact successor."""
        from .store_v2 import StateRef, digest
        import uuid
        StateRef.parse(source_head)
        target = Path(destination)
        if not target.is_absolute() or source_scope != self.scope_id:
            raise StateStoreError('Engineering repair claim differs from its campaign owner.')
        target = _checked_path(target).resolve()
        rows = self.repair_claims()
        previous_claims = [r for r in rows if r['source_scope'] == source_scope]
        if previous_claims:
            existing = previous_claims[0]
            if (existing['lineage_id'] != lineage_id or existing['source_head'] != source_head
                    or existing['preview_sha256'] != preview_sha256):
                raise StateStoreError('The source already has a different engineering repair claim.')
            # Destination changes do not create another copy or another allowance.
            return existing
        previous = next((r for r in rows if r['successor_scope'] == source_scope), None)
        same_lineage = previous is not None and previous['lineage_id'] == lineage_id
        if previous is not None and not same_lineage and not new_scientific_operation:
            raise StateStoreError('A successor must retain its original engineering repair lineage.')
        if not same_lineage and any(r['lineage_id'] == lineage_id for r in rows):
            raise StateStoreError('Only the latest repair successor can continue its lineage.')
        if previous is not None and (source_head['run_id'] != previous['source_head']['run_id']
                or source_head['sequence'] <= previous['source_head']['sequence']):
            raise StateStoreError('Campaign repair ownership forks or loses its predecessor.')
        row = dict(schema_version='edara.campaign-engineering-repair/v1', lineage_id=lineage_id,
            sequence=previous['sequence'] + 1 if same_lineage else 1,
            previous_claim_sha256=None if previous is None else digest(previous),
            source_head=source_head, source_scope=source_scope,
            successor_scope='continuation-' + uuid.uuid4().hex, destination=str(target),
            preview_sha256=preview_sha256, created_at=created_at)
        validate_repair_claims([*rows, row])
        directory = _checked_path(self.root / 'engineering-repairs')
        directory.mkdir(exist_ok=True)
        atomic_write_json(_checked_path(directory / (digest(row) + '.json')), row)
        self.repair_claims()
        return row

    def bind_request(self, request_id, request_sha256, *, experiment_commitment=None, research_allowance=None, research_query_id=None):
        self.assert_repair_owner(self.scope_id)
        if not request_id or not isinstance(request_sha256,str) or len(request_sha256)!=64:
            raise StateStoreError('Campaign call requires its captured request identity.')
        self._request = None
        binding = dict(scope_id=self.scope_id, request_id=request_id, request_sha256=request_sha256)
        if experiment_commitment is not None:
            from .experiment_commitment import validate_bound_commitment
            from .skill_contracts import canonical_sha256
            grant = validate_bound_commitment(experiment_commitment)
            directory = _checked_path(self.root / 'experiment-commitments')
            directory.mkdir(exist_ok=True)
            path = _checked_path(directory / (canonical_sha256(grant['turn_id']) + '.json'))
            if path.exists():
                if json.loads(path.read_bytes()) != grant:
                    raise StateStoreError('A Policy experiment allocation cannot be changed in place.')
            else:
                atomic_write_json(path, grant)
            binding['experiment_commitment'] = grant
        if research_allowance is not None:
            from .policy_evidence_need import SCHEMA, SCHEMA_V2
            grant = research_allowance
            if (set(grant) != {'schema_version','request_id','request_sha256','semantic_key','cost_limit_microusd'}
                    or grant['schema_version'] not in {SCHEMA, SCHEMA_V2} or not isinstance(grant['request_id'],str) or not grant['request_id']
                    or type(grant['cost_limit_microusd']) is not int
                    or grant['cost_limit_microusd'] <= 0
                    or any(not isinstance(grant[k],str) or len(grant[k])!=64
                           or any(c not in '0123456789abcdef' for c in grant[k])
                           for k in ('request_sha256','semantic_key'))):
                raise StateStoreError('Research request allowance is invalid.')
            from .skill_contracts import canonical_sha256
            directory = _checked_path(self.root / 'research-allowances')
            directory.mkdir(exist_ok=True)
            path = _checked_path(directory / (canonical_sha256(grant['request_id']) + '.json'))
            if path.exists() and json.loads(path.read_bytes()) != grant:
                raise StateStoreError('A research request allowance cannot change in place.')
            semantic_path = _checked_path(directory / ('semantic-' + grant['semantic_key'] + '.json'))
            semantic = dict(schema_version=SCHEMA, semantic_key=grant['semantic_key'],
                            cost_limit_microusd=grant['cost_limit_microusd'])
            if grant['schema_version'] == SCHEMA and semantic_path.exists() and json.loads(semantic_path.read_bytes()) != semantic:
                raise StateStoreError('A semantic evidence allowance cannot change through a new request.')
            if research_query_id is not None and (not isinstance(research_query_id,str) or not research_query_id):
                raise StateStoreError('Research query attempt identity is invalid.')
            if grant['schema_version'] == SCHEMA and not semantic_path.exists():
                atomic_write_json(semantic_path, semantic)
            binding['research_allowance'] = grant
            if not path.exists():
                atomic_write_json(path, grant)
            if research_query_id is not None:
                binding['research_query_id'] = research_query_id
        elif research_query_id is not None:
            raise StateStoreError('A research query budget requires its semantic allowance.')
        self._request = binding


    def scope_budget_summary(self):
        """Count a continuation against every inherited allocation, without rebilling."""
        from .evidence_pair_evaluation import scope_limits
        if self._campaign_handle is None:
            raise StateStoreError('Scope budget inspection requires the campaign writer lock.')
        bindings = {path.stem: json.loads(_checked_path(path).read_bytes())['scope_id']
                    for path in self._binding_root.glob('*.json')}
        allocations = scope_allocation_rows(scope_id=self.scope_id, ancestor_scopes=self.ancestor_scopes,
            claims=self.repair_claims(), limits=scope_limits(self.root, self.manifest, self.binding),
            receipt=self.receipt(), bindings=bindings)
        return dict(scope_id=self.scope_id, allocations=allocations)

    def reserve(self, **kwargs):
        if self._campaign_handle is None or self._request is None:
            raise StateStoreError('Campaign reservation lacks an active writer or request binding.')
        self.assert_repair_owner(self.scope_id)
        for path in self._binding_root.glob('*.json'):
            previous = json.loads(_checked_path(path).read_bytes())
            if previous['scope_id']==self.scope_id and previous['request_id']==self._request['request_id']:
                raise LLMBudgetError('request_already_reserved','An existing campaign request cannot be resent.')
        self._check_research_allowance(**kwargs)
        self._check_experiment_allocation(**kwargs)
        allocations = self.scope_budget_summary()['allocations']
        if allocations:
            from edara.llm.budget import _policy_price_index, _priced_microusd
            receipt = self.receipt()
            price = _policy_price_index(receipt['policy'])[(kwargs['base_url'], kwargs['model'])]
            prospective = _priced_microusd(kwargs['input_token_upper_bound'], price['input_microusd_per_million_tokens'])
            prospective += _priced_microusd(kwargs['output_token_limit'], price['output_microusd_per_million_tokens'])
            if any(a['charged_cost_microusd'] + prospective > a['limit_microusd'] for a in allocations):
                raise LLMBudgetError('scope_budget_exhausted', 'Campaign inherited sub-allocation is exhausted.')
        if self.response_model_exception is not None and (
            kwargs['base_url']==self.response_model_exception['base_url']
            and kwargs['model']==self.response_model_exception['requested_model']
        ):
            kwargs['response_model_exception'] = self.response_model_exception
        reservation = super().reserve(**kwargs)
        # A crash here leaves a charged uncertain reservation. It cannot free
        # money or allow an external request without the persisted binding.
        atomic_write_json(self._binding_root/(reservation.reservation_id+'.json'), self._request)
        return reservation

    def _check_research_allowance(self, **kwargs):
        grant = self._request.get('research_allowance')
        if grant is None:
            return
        from .policy_evidence_need import SCHEMA_V2
        if grant['schema_version'] == SCHEMA_V2:
            # The parent campaign still reserves every request against its USD ceiling.
            return
        from edara.llm.budget import _policy_price_index, _priced_microusd
        receipt = self.receipt()
        attempts = {a['reservation_id']: a for a in receipt['attempts']}
        bound, owned = set(), set()
        for path in self._binding_root.glob('*.json'):
            saved = json.loads(_checked_path(path).read_bytes())
            bound.add(path.stem)
            if saved.get('research_allowance', {}).get('semantic_key') == grant['semantic_key']:
                if saved['research_allowance']['cost_limit_microusd'] != grant['cost_limit_microusd']:
                    raise StateStoreError('Research request contains conflicting allowances.')
                owned.add(path.stem)
        query = self._request.get('research_query_id')
        queries = {json.loads(_checked_path(self._binding_root/(key+'.json')).read_bytes()).get('research_query_id')
                   for key in owned}
        queries.discard(None)
        if query is not None and query not in queries and len(queries)>=3:
            raise LLMBudgetError('research_request_query_exhausted', 'Semantic evidence query attempts are exhausted across campaign history.')
        owned |= set(attempts) - bound
        price = _policy_price_index(receipt['policy'])[(kwargs['base_url'], kwargs['model'])]
        prospective = _priced_microusd(kwargs['input_token_upper_bound'], price['input_microusd_per_million_tokens'])
        prospective += _priced_microusd(kwargs['output_token_limit'], price['output_microusd_per_million_tokens'])
        if sum(attempts[key]['charged_cost_microusd'] for key in owned) + prospective > grant['cost_limit_microusd']:
            raise LLMBudgetError('research_request_budget_exhausted', 'Policy evidence request allowance is exhausted.')

    def _check_experiment_allocation(self, **kwargs):
        grant = self._request.get('experiment_commitment')
        if grant is None:
            return
        from edara.llm.budget import _policy_price_index, _priced_microusd
        allocation = grant['commitment']
        receipt = self.receipt()
        attempts = {a['reservation_id']: a for a in receipt['attempts']}
        bound, owned = set(), set()
        for path in self._binding_root.glob('*.json'):
            saved = json.loads(_checked_path(path).read_bytes())
            bound.add(path.stem)
            if saved.get('experiment_commitment', {}).get('turn_id') == grant['turn_id']:
                if saved['experiment_commitment'] != grant:
                    raise StateStoreError('Campaign contains conflicting experiment allocations.')
                owned.add(path.stem)
        # Reserved/failed/unknown calls and a crash before binding remain charged.
        owned |= set(attempts) - bound
        charged = sum(attempts[key]['charged_cost_microusd'] for key in owned)
        price = _policy_price_index(receipt['policy'])[(kwargs['base_url'], kwargs['model'])]
        prospective = _priced_microusd(kwargs['input_token_upper_bound'], price['input_microusd_per_million_tokens'])
        prospective += _priced_microusd(kwargs['output_token_limit'], price['output_microusd_per_million_tokens'])
        if len(owned) + 1 > allocation['collection_call_limit']:
            raise LLMBudgetError('experiment_call_limit', 'Policy experiment call allocation is exhausted.')
        if charged + prospective > allocation['collection_cost_limit_microusd']:
            raise LLMBudgetError('experiment_budget_exhausted', 'Policy experiment collection allocation is exhausted.')
        remaining = receipt['policy']['max_cost_microusd'] - receipt['totals']['charged_cost_microusd']
        if remaining - prospective < allocation['analysis_review_reserve_microusd']:
            raise LLMBudgetError('experiment_reserve_protected', 'Collection would spend the Policy analysis/review reserve.')

    def find_native_reservation(self, store, call_id):
        from .connection_recovery import validate_recovery_transition
        call=store.view().get('model_calls',call_id)
        if (not self.permits_store(store) or validate_recovery_transition not in store._validators.values()
                or call is None or call['phase']!='prepared'
                or store.view().get('connection_recovery',call_id) is None):
            raise StateStoreError('Campaign reuse requires the new native unsent request boundary.')
        expected=dict(scope_id=self.scope_id,request_id=call_id,request_sha256=call['request_ref']['sha256'])
        for field in ('research_allowance','research_query_id'):
            if self._request is not None and field in self._request:
                expected[field] = self._request[field]
        if self._request!=expected:
            raise StateStoreError('Campaign request binding differs.')
        matches=[]
        for path in self._binding_root.glob('*.json'):
            value=json.loads(_checked_path(path).read_bytes())
            if value.get('scope_id')==self.scope_id and value.get('request_id')==call_id:
                if value!=expected:raise StateStoreError('Campaign reservation belongs to different request bytes.')
                matches.append(path.stem)
        if len(matches)>1:raise StateStoreError('Campaign request has duplicate reservations.')
        if matches:
            from .campaign_settlement import authorize
            authorize(self, store, call_id, matches[0])
        return matches[0] if matches else None

    def check_request(self, attempt, *, request_id, request_sha256, saved_binding=None):
        if not isinstance(attempt, dict) or not isinstance(attempt.get('reservation_id'), str):
            raise StateStoreError('Saved response lacks its original reservation.')
        path = _checked_path(self._binding_root/(attempt['reservation_id']+'.json'))
        expected = dict(scope_id=self.scope_id, request_id=request_id, request_sha256=request_sha256)
        saved = json.loads(path.read_bytes())
        binding = self._request if saved_binding is None else saved_binding
        if saved_binding is not None:
            expected.update({k: v for k, v in saved_binding.items() if v is not None})
        if 'research_allowance' in saved:
            if binding is None or binding.get('research_allowance') != saved['research_allowance']:
                raise StateStoreError('Saved response belongs to another research request allowance.')
            expected['research_allowance'] = saved['research_allowance']
        if 'research_query_id' in saved:
            if binding is None or binding.get('research_query_id') != saved['research_query_id']:
                raise StateStoreError('Saved response belongs to another semantic query attempt.')
            expected['research_query_id'] = saved['research_query_id']
        if 'experiment_commitment' in saved:
            if binding is None or binding.get('experiment_commitment') != saved['experiment_commitment']:
                raise StateStoreError('Saved Subject response belongs to another experiment allocation.')
            expected['experiment_commitment'] = saved['experiment_commitment']
        if (saved != expected and not (saved.get('scope_id') in self.ancestor_scopes
                and saved == dict(expected, scope_id=saved.get('scope_id')))):
            raise StateStoreError('Saved response belongs to another campaign request.')

    def report(self):
        return _report(self.manifest,self.binding,self.receipt(),self.budget_fen)


def _scope_report(manifest,binding):
    from .evidence_pair_evaluation import scope_limits
    return scope_limits(_directory(binding['directory']),manifest,binding)


def _report(manifest,binding,receipt,budget_fen):
    if manifest.get('schema_version') == USD_SCHEMA:
        return dict(bucket='research', currency='USD', max_cost_microusd=receipt['policy']['max_cost_microusd'],
            charged_cost_microusd=receipt['totals']['charged_cost_microusd'],
            remaining_microusd=receipt['policy']['max_cost_microusd']-receipt['totals']['charged_cost_microusd'],
            attempted_calls=receipt['totals']['attempted_calls'], charged_tokens=receipt['totals']['charged_tokens'],
            manifest_sha256=binding['manifest_sha256'], scope_limits_microusd=_scope_report(manifest,binding),
            accounting='All reserved, failed, uncertain and confirmed calls share the frozen USD ceiling; not a provider invoice.')
    fx = Decimal(manifest['conversion']['cny_per_usd'])
    amounts = {'confirmed':0, 'reserved_or_uncertain':0}
    estimated = 0
    for attempt in receipt['attempts']:
        key = 'confirmed' if attempt['status']=='completed' else 'reserved_or_uncertain'
        amounts[key] += attempt['charged_cost_microusd']
        if attempt['status']=='estimated':
            estimated += attempt['charged_cost_microusd']
    result = dict(bucket=binding['bucket'], budget_fen=budget_fen,
        accounting='Conservative cache-miss price upper bound; not a provider invoice.',
        cny_upper_bound={k:str(Decimal(v)*fx/1000000) for k,v in amounts.items()},
        remaining_cny=str(Decimal(budget_fen)/100-sum(Decimal(v)*fx/1000000 for v in amounts.values())),
        attempted_calls=receipt['totals']['attempted_calls'], manifest_sha256=binding['manifest_sha256'])
    result['operational_limits'] = {k:receipt['policy'][k] for k in OPERATIONAL_LIMITS}
    result['charged_tokens'] = receipt['totals']['charged_tokens']
    if estimated:
        result['authorized_model_estimate_cny'] = str(Decimal(estimated)*fx/1000000)
        result['accounting'] = 'Includes user-authorized estimates at frozen request rates; not a verified upper bound for the unconfirmed response model or a provider invoice. Estimates are included in reserved_or_uncertain, not added twice.'
    return result


def read_campaign_report(binding):
    """Read an atomic receipt without opening a writer or changing unknown calls."""
    root=_directory(binding['directory'])
    raw=_checked_path(root/'campaign.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=binding['manifest_sha256']:
        raise StateStoreError('Frozen campaign manifest changed.')
    manifest=json.loads(raw)
    receipt=json.loads(_checked_path(root/(binding['bucket']+'.json')).read_bytes())
    _,budget_fen = _effective_campaign(root,manifest,binding,receipt)
    return _report(manifest,binding,receipt,budget_fen)
