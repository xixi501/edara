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
from edara.llm.budget import LLMBudgetLedger, LLMBudgetError, POLICY_SCHEMA_VERSION, policy_sha256, validate_budget_receipt
from .store_v2 import StateStoreError, ObjectRef, _checked_path

SCHEMA = 'edara.acceptance-campaign/v1'
BUCKETS = {'research': 9000, 'judge': 1000}
LIMIT_AMENDMENT_SCHEMA = 'edara.campaign-limit-amendment/v1'
FUNDING_AMENDMENT_SCHEMA = 'edara.campaign-limit-amendment/v2'
JUDGE_MODEL_AMENDMENT_SCHEMA = 'edara.campaign-judge-model-amendment/v1'
OPERATIONAL_LIMITS = ('max_calls', 'max_total_tokens')
def _review_count(key, compute):
    """Recompute from the current fixed inputs; never cache a mutable projection."""
    del key
    return compute()


def _current_experiment_round(completed):
    """Prior accepted reviews do not pay for checks after a new research action."""
    from .store_v2 import StateRef
    feedback = [e for e in completed if e['skill_invocation']['capability_id'].startswith('experiment.feedback.')]
    if not feedback:
        return completed
    boundary = max(StateRef.parse(e['skill_invocation']['source_state_ref']).sequence for e in feedback)
    return [e for e in completed if StateRef.parse(e['skill_invocation']['source_state_ref']).sequence > boundary]



def _implementation_review_calls(view, plan, completed, active, operation_id):
    """Protect all required review parts once the actual code and checker exist."""
    from .experiment_review_context import implementation_review_inputs, implementation_review_parts
    capability = 'experiment.implementation.review'
    def read(digest):
        ref = view.reference('research_artifacts', digest)
        if ref is None:
            raise StateStoreError('Review budget input is outside the current artifact scope.')
        return view.read_object(ref)
    def count(call):
        return _review_count(('implementation',*sorted(call['inputs'].items())),
            lambda:len(implementation_review_parts(implementation_review_inputs(call,read,view.read_blob))))
    if active is not None and active['invocation']['capability_id'] == capability:
        if active['skill_spec']['skill_version'] != 'v3':
            return 0
        ordinal = int(operation_id.rsplit(':', 1)[1])
        return max(0, count(active['invocation']) - ordinal - 1)
    history = {e['skill_invocation']['plan_node_id']: e for e in completed}
    counts = []
    for node in plan.values():
        if node['capability_id'] != capability or node['state'] not in {'ready', 'pending'}:
            continue
        def dependency_outputs(key):
            frontier, seen = set(node['dependencies']), set()
            while frontier:
                found = {history[n]['skill_result']['outputs'][key] for n in frontier
                         if n in history and key in history[n]['skill_result']['outputs']}
                if found:
                    return sorted(found)
                seen.update(frontier)
                frontier = {parent for n in frontier if n in plan for parent in plan[n]['dependencies']} - seen
            return []
        codes = dependency_outputs('implementation_sha256')
        checkers = dependency_outputs('checker_sha256')
        if len(codes) == len(checkers) == 1:
            implementation = read(codes[0])
            call = dict(inputs={k: implementation[k] for k in
                ('execution_card_sha256', 'experiment_plan_sha256', 'method_sha256')})
            call['inputs'].update(implementation_sha256=codes[0], checker_sha256=checkers[0])
            counts.append(count(call))
    # Until both implementations are available, retain the existing one-call
    # floor. It is recalculated before every subsequent paid request.
    return sum(counts) if counts else 1



def _result_review_calls(view, completed, active, operation_id):
    """Recompute interpretation protection from actual results or frozen output groups."""
    from .experiment_review_context import (result_review_inputs, result_review_parts,
                                            result_review_call_bound)
    capability = 'experiment.result.review'
    def read(digest):
        ref = view.reference('research_artifacts', digest)
        if ref is None:
            raise StateStoreError('Result budget input is outside the current artifact scope.')
        return view.read_object(ref)
    def blob(digest):
        ref = view.reference('research_artifacts', digest)
        if ref is None:
            raise StateStoreError('Result budget log is outside the current artifact scope.')
        return view.read_blob(ref)
    def count(call):
        def compute():
            parts=result_review_parts(result_review_inputs(call,read,blob))
            return len(parts)+int(len(parts)>1)
        return _review_count(('result',*sorted(call['inputs'].items())),compute)
    if active is not None and active['invocation']['capability_id'] == capability:
        if active['skill_spec']['skill_version'] != 'v2':
            return 0
        ordinal = int(operation_id.rsplit(':', 1)[1])
        return max(0, count(active['invocation']) - ordinal - 1)
    # Only the current experiment round's verified executions are supplied.
    # The newest saved result supersedes its unverified predecessor for sizing.
    for execution in reversed(completed):
        outputs = execution['skill_result']['outputs']
        digest = outputs.get('experiment_result_sha256')
        if digest is not None:
            result = read(digest)
            return count(dict(inputs=dict(execution_card_sha256=result['execution_card_sha256'],
                                           experiment_result_sha256=digest)))
    # Before outputs exist, use the declared groups, never a fabricated result
    # or an extra reservation. Actual inputs replace this estimate later.
    for execution in reversed(completed):
        outputs = execution['skill_result']['outputs']
        digest = outputs.get('measurement_plan_sha256')
        if digest is None:
            continue
        measurement = read(digest)
        return _review_count(('result_bound',digest,measurement['execution_card_sha256']),
            lambda:result_review_call_bound(measurement,read(measurement['execution_card_sha256'])))
    return 1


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


def _effective_campaign(root, manifest, binding, receipt):
    """Read an explicit limits amendment; original fees and attempts remain fixed."""
    validate_budget_receipt(receipt)
    base = campaign_policy(manifest, binding['bucket'])
    policy = receipt['policy']
    if policy == base:
        return policy, BUCKETS[binding['bucket']]
    if binding['bucket'] == 'judge':
        return _effective_judge_model(root, manifest, binding, receipt, base)
    archive = _checked_path(root/'limit-amendments')
    amendment = json.loads(_checked_path(archive/(receipt['policy_sha256']+'.json')).read_bytes())
    if (amendment.get('schema_version') not in {LIMIT_AMENDMENT_SCHEMA,FUNDING_AMENDMENT_SCHEMA}
            or amendment.get('binding') != binding or amendment.get('target_policy') != policy):
        raise StateStoreError('Campaign limits lack their bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid prior campaign receipt identity.')
    raw = _checked_path(archive/(sha+'.receipt.json')).read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise StateStoreError('Prior campaign receipt snapshot changed.')
    previous = json.loads(raw)
    previous_policy, previous_fen = _effective_campaign(root,manifest,binding,previous)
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


def _judge_model_policy(manifest, base, price):
    """One explicit replacement for the unused evaluation model, with no new funds."""
    if (price.get('model') != 'deepseek-flash' or price.get('base_url') != 'https://api.deepseek.com'
            or price.get('response_model_aliases') != ['deepseek-flash']
            or not str(price.get('source_url', '')).startswith('https://api-docs.deepseek.com/')):
        raise StateStoreError('Judge model amendment requires the authorized exact model and official price source.')
    policy = dict(base, pricing=[_price_row(price, Decimal(manifest['conversion']['cny_per_usd']))])
    policy_sha256(policy)
    return policy


def _effective_judge_model(root, manifest, binding, receipt, base):
    archive = _checked_path(root / 'judge-model-amendments')
    amendment = json.loads(_checked_path(archive / (receipt['policy_sha256'] + '.json')).read_bytes())
    if (amendment.get('schema_version') != JUDGE_MODEL_AMENDMENT_SCHEMA
            or amendment.get('binding') != binding or not amendment.get('reason')
            or amendment.get('target_policy') != receipt['policy']
            or amendment.get('budget_fen') != BUCKETS['judge']):
        raise StateStoreError('Judge model lacks its bound amendment.')
    sha = amendment['previous_receipt_sha256']
    if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise StateStoreError('Invalid prior Judge receipt identity.')
    raw = _checked_path(archive / (sha + '.receipt.json')).read_bytes()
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
    """Allow only monotonic campaign limits on the same pricing identities."""
    if frozen == current:
        return True
    if (
        not isinstance(frozen, Mapping)
        or not isinstance(current, Mapping)
        or frozen.get('schema_version') != current.get('schema_version')
        or frozen.get('currency') != current.get('currency')
    ):
        return False
    if any(
        int(current.get(field, 0)) < int(frozen.get(field, 0))
        for field in ('max_calls', 'max_cost_microusd', 'max_total_tokens')
    ):
        return False
    return frozen.get('pricing') == current.get('pricing')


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


class CampaignLedger(LLMBudgetLedger):
    """A bucket writer lock lasts for the caller's run or isolated probe."""

    def __init__(self, binding, *, scope_id, response_model_exception=None):
        from edara.llm.budget import RESPONSE_MODEL_EXCEPTION
        if response_model_exception is not None and (response_model_exception != RESPONSE_MODEL_EXCEPTION or binding.get('bucket') != 'research'):
            raise StateStoreError('Campaign response exception differs from its authorized research scope.')
        self.response_model_exception = None if response_model_exception is None else dict(response_model_exception)
        if set(binding) != {'directory', 'manifest_sha256', 'bucket'} or binding['bucket'] not in BUCKETS or not scope_id:
            raise StateStoreError('Invalid campaign binding.')
        self.binding = dict(binding)
        self.scope_id = scope_id
        self.root = _directory(binding['directory'])
        self._campaign_handle = _lock(self.root, binding['bucket'])
        self._request = None
        self._future_call_minimum = 0
        try:
            raw = _checked_path(self.root/'campaign.json').read_bytes()
            if hashlib.sha256(raw).hexdigest() != binding['manifest_sha256']:
                raise StateStoreError('Frozen campaign manifest changed.')
            self.manifest = json.loads(raw)
            # Losing either ledger is corruption, not a fresh allocation.
            if not all(_checked_path(self.root/(b+'.json')).is_file() for b in BUCKETS):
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

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def permits_store(self, store):
        from .task_state import read_task_root
        root = read_task_root(store.view())
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        return (self._campaign_handle is not None and self.binding['bucket']=='research'
            and self.scope_id==store.head().run_id and config.get('campaign')==self.binding
            and config.get('response_model_exception')==self.response_model_exception)

    def bind_request(self, request_id, request_sha256):
        if not request_id or not isinstance(request_sha256,str) or len(request_sha256)!=64:
            raise StateStoreError('Campaign call requires its captured request identity.')
        self._request = dict(scope_id=self.scope_id, request_id=request_id, request_sha256=request_sha256)
        self._future_call_minimum = 0

    def protect_native_followup(self, store, request):
        """An availability floor, not another reservation or charged call."""
        from .task_state import read_task_root
        from .plan_state import read_plan
        from .execution_state import read_skill_executions
        from edara.llm.budget import _priced_microusd
        view = store.view()
        config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
        if config.get('schema_version') not in {'edara.agent-runtime-config/v6','edara.agent-runtime-config/v7','edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10'}:
            return
        if not self.permits_store(store):
            raise StateStoreError('Follow-up protection lacks its campaign binding.')
        plan = {n['node_id']:n for n in read_plan(view)['nodes']}
        completed = [e for e in read_skill_executions(view) if e['skill_result']['status']=='completed'
                     and plan[e['skill_invocation']['plan_node_id']]['state']=='verified']
        completed = _current_experiment_round(completed)
        active = view.get('skill_invocations',request['operation_id'].split(':model:',1)[0])
        capability = None if active is None else active['invocation']['capability_id']
        implementation_reviewed = any(e['skill_invocation']['capability_id']=='experiment.implementation.review'
            and e['skill_result']['outputs'].get('accepted') is True for e in completed)
        result_reviewed = any(e['skill_invocation']['capability_id']=='experiment.result.review' for e in completed)
        pending = []
        if not implementation_reviewed and capability != 'experiment.result.review':
            calls = (_implementation_review_calls(view, plan, completed, active, request['operation_id'])
                     if config['schema_version'] == 'edara.agent-runtime-config/v9'
                     else int(capability != 'experiment.implementation.review'))
            pending.extend(['scientific_reviewer'] * calls)
        if not result_reviewed:
            calls = (_result_review_calls(view, completed, active, request['operation_id'])
                     if config['schema_version'] in {'edara.agent-runtime-config/v9','edara.agent-runtime-config/v10'}
                     else int(capability != 'experiment.result.review'))
            pending.extend(['scientific_reviewer'] * calls)
        if config['schema_version'] in {'edara.agent-runtime-config/v8','edara.agent-runtime-config/v9','edara.agent-runtime-config/v10'}:
            for needed,role,success_key in (
                ('experiment.measurement.plan','proposer',None),
                ('experiment.measurement.review','scientific_reviewer','accepted'),
                ('experiment.checker.generate','proposer','checks_passed')):
                done=any(e['skill_invocation']['capability_id']==needed and
                    (success_key is None or e['skill_result']['outputs'].get(success_key) is True) for e in completed)
                if not done and capability!=needed:
                    pending.append(role)
            if config['schema_version']=='edara.agent-runtime-config/v10':
                for needed in ('experiment.measurement.definition.review','experiment.checker.review'):
                    if any(e['skill_invocation']['capability_id']==needed and e['skill_result']['outputs'].get('accepted') for e in completed):
                        continue
                    calls=int(capability!=needed)
                    if needed=='experiment.checker.review':
                        prepared=active if capability==needed else None
                        if prepared is not None:
                            from .experiment_qualification import checker_review_inputs,checker_review_parts
                            inputs=prepared['invocation']['inputs']
                            def compute():
                                def read(sha):return view.read_object(view.reference('research_artifacts',sha))
                                return len(checker_review_parts(checker_review_inputs(prepared['invocation'],read,view.read_blob)))
                            count=_review_count(('checker_review',*sorted(inputs.items())),compute)
                            calls=max(0,count-int(request['operation_id'].rsplit(':',1)[1])-1)
                    pending.extend(['scientific_reviewer']*calls)
        elif not (request['operation_id'].startswith('policy:') and result_reviewed):
            pending.append('policy')
        minimum = 0
        for role in pending:
            setting = config['roles'][role]
            price = self._pricing(setting['base_url'],setting['identity']['model_id'])
            minimum += _priced_microusd(setting['limits']['request_input_token_bound'],price['input_microusd_per_million_tokens'])
            minimum += _priced_microusd(setting['limits']['request_output_token_bound'],price['output_microusd_per_million_tokens'])
        self._future_call_minimum = minimum

    def reserve(self, **kwargs):
        if self._campaign_handle is None or self._request is None:
            raise StateStoreError('Campaign reservation lacks an active writer or request binding.')
        if self._future_call_minimum:
            from edara.llm.budget import _priced_microusd
            price = self._pricing(kwargs['base_url'],kwargs['model'])
            cost = (_priced_microusd(kwargs['input_token_upper_bound'],price['input_microusd_per_million_tokens'])
                    + _priced_microusd(kwargs['output_token_limit'],price['output_microusd_per_million_tokens']))
            receipt = self.receipt()
            if receipt['totals']['charged_cost_microusd'] + cost + self._future_call_minimum > receipt['policy']['max_cost_microusd']:
                raise LLMBudgetError('budget_exhausted','This call would consume the protected implementation review, result review or feedback budget.')
        for path in self._binding_root.glob('*.json'):
            previous = json.loads(_checked_path(path).read_bytes())
            if previous['scope_id']==self.scope_id and previous['request_id']==self._request['request_id']:
                raise LLMBudgetError('request_already_reserved','An existing campaign request cannot be resent.')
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

    def find_native_reservation(self, store, call_id):
        from .connection_recovery import validate_recovery_transition
        call=store.view().get('model_calls',call_id)
        if (not self.permits_store(store) or validate_recovery_transition not in store._validators.values()
                or call is None or call['phase']!='prepared'
                or store.view().get('connection_recovery',call_id) is None):
            raise StateStoreError('Campaign reuse requires the new native unsent request boundary.')
        expected=dict(scope_id=self.scope_id,request_id=call_id,request_sha256=call['request_ref']['sha256'])
        if self._request!=expected:
            raise StateStoreError('Campaign request binding differs.')
        matches=[]
        for path in self._binding_root.glob('*.json'):
            value=json.loads(_checked_path(path).read_bytes())
            if value.get('scope_id')==self.scope_id and value.get('request_id')==call_id:
                if value!=expected:raise StateStoreError('Campaign reservation belongs to different request bytes.')
                matches.append(path.stem)
        if len(matches)>1:raise StateStoreError('Campaign request has duplicate reservations.')
        return matches[0] if matches else None

    def check_request(self, attempt, *, request_id, request_sha256):
        path = _checked_path(self._binding_root/(attempt['reservation_id']+'.json'))
        expected = dict(scope_id=self.scope_id, request_id=request_id, request_sha256=request_sha256)
        if json.loads(path.read_bytes()) != expected:
            raise StateStoreError('Saved response belongs to another campaign request.')

    def report(self):
        return _report(self.manifest,self.binding,self.receipt(),self.budget_fen)


def _report(manifest,binding,receipt,budget_fen):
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
