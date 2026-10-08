"""Decisions transport reusing the native journal, write gate and price ledger."""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

from edara.llm.budget import BudgetReservation, _policy_price_index, _priced_microusd
from edara.llm.client import LLMClient
from .decisions import (SERVICE, CAPSULE_SCHEMA, DELIVERY_SCHEMA, DecisionFailure,
    validate_service, token_bound, provider_usage, read_delivery, request_hash, response_hash, scores, plan_reservation)
from .model_budget_state import read_model_authorization, model_budget_usage, ModelBudgetExceeded
from .store_v2 import ObjectRef, StateStoreError, canonical_bytes, digest


class NativeDecisionModel:
    role = SERVICE

    def __init__(self, journal, *, client, ledger, setting):
        self.journal, self.client, self.ledger = journal, client, ledger
        self.setting = validate_service(setting)
        self.identity = self.setting['identity']
        self.bind_execution(None)

    def bind_execution(self, invocation_id):
        self.invocation_id = invocation_id
        self.call_ids, self.receipts, self.usages = [], [], []
        self.compositions, self.reuses = [], []

    def _operation(self, index):
        return self.invocation_id + ':model:' + SERVICE + ':' + str(index)

    def _authorize(self):
        from .campaign_budget import CampaignLedger
        from edara.llm.budget import policy_extends, policy_sha256
        from .task_state import read_task_root
        view = self.journal.store.view()
        auth = read_model_authorization(view)
        client = self.client
        if (auth.get('services', {}).get(SERVICE) != self.setting
                or client.base_url != self.setting['base_url'] or client.model != self.identity['model_id']
                or client.api_key_env != 'JEV' or client.max_retries != 0 or client.runtime_instruction
                or client.request_options or client.billing_mode != 'priced'
                or not client._policy_enforced or client.network_policy.cache_read or client.network_policy.cache_write):
            raise StateStoreError('Decision transport differs from its frozen explicit authorization.')
        if self.ledger is None or LLMClient._budget_ledger is not self.ledger:
            raise StateStoreError('Decisions requires the shared native price ledger.')
        shared = isinstance(self.ledger, CampaignLedger) and self.ledger.permits_store(self.journal.store)
        if not shared and not self.ledger.receipt_path.absolute().is_relative_to(self.journal.store.run_dir):
            raise StateStoreError('Decisions ledger is outside its authorized run.')
        config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
        frozen = config['billing_policy']
        if policy_sha256(frozen) != auth['billing_policy_sha256'] or not policy_extends(frozen, self.ledger.receipt()['policy']):
            raise StateStoreError('Decision ledger differs from the captured billing policy.')
        return auth

    def check_plan(self, plan):
        from .task_state import read_task_root
        from .run_control import subject_budget_usage
        auth = self._authorize()
        if plan['invocation_id'] != self.invocation_id:
            raise StateStoreError('Decision plan belongs to another invocation.')
        view = self.journal.store.view()
        limits = self.setting['limits']
        fresh = sum(self.journal.find_operation(self._operation(i)) is None for i in range(len(plan['batches'])))
        totals = model_budget_usage(view, auth)
        root = read_task_root(view)
        subject = subject_budget_usage(view)
        extra = dict(calls=fresh, input_tokens=fresh*limits['request_input_token_bound'],
                     output_tokens=fresh*limits['request_output_token_bound'])
        from .model_capacity import cost_only
        from edara.llm.budget import limit_reached
        for key, amount in extra.items():
            bound = 'max_model_calls' if key == 'calls' else 'max_' + key
            if (not cost_only(view) and (totals[SERVICE][key] + amount > limits['max_' + key]
                    or sum(row[key] for row in totals.values()) + subject[key] + amount > root['hard_budget'][bound])):
                raise ModelBudgetExceeded('The complete Decisions plan cannot fit the frozen task budget.')
        receipt = self.ledger.receipt()
        policy, used = receipt['policy'], receipt['totals']
        price = _policy_price_index(policy)[(self.setting['base_url'], self.identity['model_id'])]
        cost = fresh * (_priced_microusd(limits['request_input_token_bound'], price['input_microusd_per_million_tokens'])
            + _priced_microusd(limits['request_output_token_bound'], price['output_microusd_per_million_tokens']))
        if (used['charged_cost_microusd'] + cost > policy['max_cost_microusd']
                or limit_reached(policy, 'max_calls', used['attempted_calls'] + fresh)
                or limit_reached(policy, 'max_total_tokens', used['charged_tokens'] + extra['input_tokens'] + extra['output_tokens'])):
            raise ModelBudgetExceeded('The complete Decisions plan cannot fit the remaining price ledger.')

    def call(self, plan, index):
        self._authorize()
        operation = self._operation(index)
        call = self.journal.find_operation(operation)
        if call is None:
            capsule = dict(schema_version=CAPSULE_SCHEMA, role=SERVICE, state_ref=self.journal.store.head().as_dict(),
                model_identity=self.identity, invocation_id=self.invocation_id, plan_sha256=digest(plan),
                plan=plan, reservation_bounds=plan_reservation(plan, self.setting, self.ledger.receipt()['policy']),
                batch_index=index, payload=plan['batches'][index]['payload'],
                token_count=token_bound(plan['batches'][index]['payload']))
            capsule['capsule_sha256'] = digest(capsule)
            key = self.journal.prepare(operation, capsule,
                parameters=dict(output_token_bound=self.setting['limits']['request_output_token_bound']))
        else:
            key = call['call_id']
        call = self.journal.latest(key)
        key = call['call_id']
        request = self.journal.store.read_object(ObjectRef.parse(call['request_ref']))
        capsule = self.journal.store.read_object(ObjectRef.parse(request['context_ref']))
        if capsule['plan_sha256'] != digest(plan) or request['payload'] != plan['batches'][index]['payload']:
            raise StateStoreError('Saved Decisions request cannot be rebound to new candidates.')
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger, CampaignLedger):
            from .policy_evidence_need import allowance_at_call
            self.ledger.bind_request(key, call['request_ref']['sha256'],
                research_allowance=allowance_at_call(self.journal.store, call))
        if call['phase'] == 'dispatched':
            from .call_journal import CallOutcomeUnknown
            raise CallOutcomeUnknown('Decisions result is unknown; explicit recovery is required.')
        if call['phase'] == 'prepared':
            from .model_recovery import wait_for_call
            wait_for_call(call)
            self._send(key, request)
        saved, usage = self.journal.saved_response(key)
        response, attempt = read_delivery(saved, request=request, usage=usage, setting=self.setting)
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger, CampaignLedger):
            self.ledger.check_request(attempt, request_id=key, request_sha256=call['request_ref']['sha256'])
        # The same reconciler is used for native chat and native Decisions.
        from .model_transport import JournalModelTransport
        JournalModelTransport._settle(self, attempt, response['model'], usage)
        current = self.ledger.attempt_record(BudgetReservation(attempt['reservation_id']))
        from .research_contracts import build_research_model_call
        receipt = build_research_model_call(role=SERVICE, endpoint_id=self.identity['provider_endpoint_id'],
            configured_model=self.identity['model_id'], response_model=response['model'],
            request_sha256=request_hash(request), response_sha256=response_hash(response),
            input_tokens=usage['input_tokens'], output_tokens=usage['output_tokens'], cost_status='priced',
            cost_microusd=current['charged_cost_microusd'],
            pricing_source='budget-policy-' + self.ledger.receipt()['policy_sha256'], status='completed')
        self.journal.store.put_object('research_artifact', receipt)
        self.call_ids.append(key)
        self.receipts.append(receipt)
        view = self.journal.store.view()
        connections = sum(view.read_object(ref)['invocation_id'] == key for _, ref in view.references('network_operations'))
        self.usages.append(dict(model_calls=1, network_requests=connections, executor_calls=1,
                               cost_microusd=current['charged_cost_microusd']))
        return scores(response, request['payload'])

    def _send(self, key, request):
        gate = getattr(self.client, 'request_gate', None)
        if gate is None:
            return self._send_in_slot(key, request)
        with gate.acquire():
            return self._send_in_slot(key, request)

    def _send_in_slot(self, key, request):
        from edara.network_policy import NetworkOperation
        from edara.llm.https_connection import ConnectionTrace
        from edara.llm.transfer_diagnostics import read_response
        from .connection_recovery import ConnectionRecovery
        from .campaign_budget import CampaignLedger
        from edara.artifacts import atomic_write_json
        self.client.network_policy.require_live(NetworkOperation.LLM_COMPLETION)
        secret = self.client._require_api_key()
        recovery = ConnectionRecovery(self.journal.store, key)
        record = self.journal.record(key)
        reservation = recovery.reserve(self.ledger, base_url=self.setting['base_url'], model=self.identity['model_id'],
            input_token_upper_bound=self.setting['limits']['request_input_token_bound'],
            output_token_limit=request['output_token_bound'])
        url = self.setting['base_url'] + '/alpha/decisions'
        wire = urllib.request.Request(url, data=json.dumps(request['payload']).encode(),
            headers={'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json'}, method='POST')
        trace = ConnectionTrace(recovery=recovery, before_write=lambda: self.journal.dispatch(key))
        started = time.perf_counter()

        def diagnostic(value, partial):
            entry = dict(value, call_id=key, request_ref=record['request_ref'],
                partial_response_base64=None if partial is None else base64.b64encode(partial).decode())
            path = self.journal.store.run_dir / 'control' / 'model_transfers' / (key + '-connection-' + str(recovery.row()['attempts']) + '.json')
            if path.exists():
                raise StateStoreError('Transfer diagnostic cannot be overwritten.')
            atomic_write_json(path, entry)
            if value['status'] == 'interrupted':
                from .model_recovery import record_interruption
                record_interruption(self.journal.store, entry)

        try:
            raw = read_response(lambda: self.client._open_live(wire, url, trace), wire,
                timeout=self.client.timeout, observer=diagnostic, connection_trace=trace)
        except urllib.error.HTTPError as error:
            gate = getattr(self.client, 'request_gate', None)
            if gate is not None and error.code in (429, 503):
                gate.retry_after(error.headers.get('Retry-After') if error.headers is not None else None)
            # HTTP rejection is still a received response; retain its bytes and cost uncertainty.
            raw = error.read()
        except BaseException:
            self.ledger.retain_uncertain(reservation, 'decisions_transport_interrupted')
            raise
        envelope = dict(schema_version=DELIVERY_SCHEMA, provider_response_base64=base64.b64encode(raw).decode(),
            budget_attempt=self.ledger.attempt_record(reservation), elapsed_seconds=time.perf_counter()-started)
        self.journal.save_response(key, canonical_bytes(envelope), usage=provider_usage(raw))
