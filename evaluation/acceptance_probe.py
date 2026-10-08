"""Priced, research-free capability probes with the shared campaign ledger."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

from edara.agent.campaign_budget import CampaignLedger, _directory
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import _provider_usage, provider_response_content
from edara.agent.store_v2 import StateStoreError
from edara.artifacts import atomic_write_json
from edara.llm.budget import BudgetReservation
from edara.llm.client import LLMClient, decode_chat_response
from edara.network_policy import NetworkPolicy, load_network_policy

SCHEMA = 'edara.model-capability-probe/v3'
DIAGNOSTIC_SCHEMA = 'edara.model-capability-probe/v4'
MESSAGES = [{'role':'system','content':'Return a JSON object with exactly one field: probe, whose value is ok.'},
            {'role':'user','content':'Check JSON response capability. Reply with {"probe":"ok"}.'}]


def probe(*, directory, campaign, model, base_url, api_key_env, parameters):
    def validate(content):
        if json.loads(content)!={'probe':'ok'}:
            raise StateStoreError('Probe did not return the required JSON object.')
    return _probe(directory=directory,campaign=campaign,model=model,base_url=base_url,
        api_key_env=api_key_env,parameters=parameters,messages=MESSAGES,
        schema=SCHEMA,validate_content=validate)


def diagnostic_probe(*, directory, campaign, model, base_url, api_key_env, parameters,
                     messages=None, validate_content=None, validator_id=None,
                     observation_id=None, input_bound=4096, timeout=180):
    """One priced diagnostic; no research-state writes and no implicit retry.

    Custom messages require an explicit validator and stable validator_id. A
    successful small probe establishes delivery only, never scientific quality.
    """
    if messages is None:
        messages = MESSAGES
        if validate_content is None:
            def validate_content(content):
                value = json.loads(content)
                if value != {'probe': 'ok'}:
                    raise StateStoreError('Probe did not return the required JSON object.')
                return value
            validator_id = 'exact-probe-ok/v1'
    if not callable(validate_content) or not isinstance(validator_id, str) or not validator_id.strip():
        raise StateStoreError('Diagnostic probe requires its explicit output validator identity.')
    if (type(timeout) not in (int, float) or not 0 < timeout <= 3600
            or type(input_bound) is not int or input_bound < 1
            or type(parameters.get('json_mode')) is not bool):
        raise StateStoreError('Diagnostic probe bounds or JSON-mode setting are invalid.')
    return _probe(directory=directory, campaign=campaign, model=model, base_url=base_url,
        api_key_env=api_key_env, parameters=parameters, messages=messages,
        schema=DIAGNOSTIC_SCHEMA, validate_content=validate_content,
        observation_id=observation_id, input_bound=input_bound, timeout=timeout,
        diagnostic=True, validator_id=validator_id)


def _probe(*, directory, campaign, model, base_url, api_key_env, parameters,
           messages, schema, validate_content, observation_id=None, input_bound=4096,
           expected_bucket=None, timeout=180, diagnostic=False, validator_id=None):
    root = _directory(directory)
    root.mkdir(parents=True,exist_ok=True)
    bucket = expected_bucket or ('judge' if model=='deepseek-v4-pro' else 'research')
    if campaign['bucket'] != bucket:
        raise StateStoreError('Probe role differs from its campaign allocation.')

    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False

    policy = load_network_policy({'network':{'mode':'strict','proxy':{'mode':'direct'}}})
    client = LLMClient(base_url,'',model=model,api_key_env=api_key_env,max_retries=0,timeout=timeout,
        network_policy=RawPolicy(**policy.__dict__),billing_mode='priced',
        request_options=parameters['request_options'],response_format_json=parameters['response_format_json'],
        billing_prompt_token_upper_bound=input_bound,billing_completion_token_upper_bound=parameters['max_tokens'])
    json_mode = parameters['json_mode'] if diagnostic else True
    payload = client._build_payload(messages,max_tokens=parameters['max_tokens'],
        temperature=parameters['temperature'],json_mode=json_mode)
    request = dict(base_url=base_url,api_key_env=api_key_env,payload=payload,campaign=campaign)
    if observation_id is not None:
        request.update(observation_id=observation_id,input_token_bound=input_bound,probe_schema=schema)
    if diagnostic:
        request.update(probe_schema=schema, timeout_seconds=timeout, input_token_bound=input_bound,
            json_mode=json_mode, validator_id=validator_id, max_actual_sends=1)
    request_sha = hashlib.sha256(canonical_json_bytes(request)).hexdigest()
    if (root/'request.json').exists():
        if json.loads((root/'request.json').read_bytes()) != request:
            raise StateStoreError('Probe cannot replace its frozen request.')
    else:
        atomic_write_json(root/'request.json',request)
    result = dict(schema_version=schema,request_sha256=request_sha,configured_model=model,
        parameters=parameters,status='failed',reason_code=None,response_sha256=None,usage=None,
        response_model=None,campaign_manifest_sha256=campaign['manifest_sha256'])
    transfer_path = root/'transfer.json'
    def read_transfer(raw):
        value = json.loads(transfer_path.read_bytes())
        if (value.get('probe_request_sha256') != request_sha
                or value.get('request_sha256') != hashlib.sha256(json.dumps(payload).encode('utf-8')).hexdigest()
                or value.get('received_bytes') != len(raw)
                or value.get('received_sha256') != hashlib.sha256(raw).hexdigest()):
            raise StateStoreError('Probe transfer bytes or request binding differ.')
        return value
    delivery = None
    with CampaignLedger(campaign,scope_id='probe-'+request_sha) as ledger:
        LLMClient.configure_budget(ledger)
        try:
            if not (root/'delivery.json').exists():
                client._require_api_key()
                ledger.bind_request('capability',request_sha)
                def save(raw,attempt):
                    # Preserve bytes before parsing or monetary settlement.
                    with (root/'response.bin').open('xb') as handle:
                        import os
                        handle.write(raw);handle.flush();os.fsync(handle.fileno())
                    atomic_write_json(root/'delivery.json',dict(response_sha256=hashlib.sha256(raw).hexdigest(),attempt=attempt))
                def capture_transfer(value, partial):
                    import base64
                    record = dict(value, probe_request_sha256=request_sha,
                        partial_response_base64=None if partial is None else base64.b64encode(partial).decode('ascii'))
                    if transfer_path.exists():
                        raise StateStoreError('Probe cannot replace an observed transfer.')
                    atomic_write_json(transfer_path, record)
                try:
                    client.chat(messages,max_tokens=parameters['max_tokens'],temperature=parameters['temperature'],
                        json_mode=json_mode,response_observer=save,
                        **({'transfer_observer':capture_transfer} if diagnostic else {}))
                except Exception as error:
                    if not diagnostic or not (root/'delivery.json').exists():
                        raise
                    # Parsing or settlement may fail after original bytes are durable.
                    # Diagnose those bytes in this same invocation; never send again.
                    result['client_error'] = getattr(error,'code',type(error).__name__)
                    atomic_write_json(root/'client-error.json',dict(reason_code=result['client_error']))
            delivery=json.loads((root/'delivery.json').read_bytes())
            raw=(root/'response.bin').read_bytes()
            result['response_sha256']=hashlib.sha256(raw).hexdigest()
            if result['response_sha256']!=delivery['response_sha256']:
                raise StateStoreError('Captured probe response changed.')
            ledger.check_request(delivery['attempt'],request_id='capability',request_sha256=request_sha)
            if diagnostic:
                from edara.llm.response_diagnostics import diagnose_response
                transfer = read_transfer(raw)
                result['delivery_diagnostic'], response = diagnose_response(raw,
                    streaming=bool(parameters['request_options'].get('stream')),transfer=transfer)
                if response is None:
                    raise StateStoreError('Probe provider response cannot establish its model identity.')
            else:
                response=decode_chat_response(raw,streaming=bool(parameters['request_options'].get('stream')))
            usage=_provider_usage(canonical_json_bytes(response))
            result.update(response_model=response.get('model'),usage=usage)
            from edara.llm.budget import _accepted_response_models
            accepted = _accepted_response_models(ledger._pricing(base_url,model)) if diagnostic else {model}
            if response.get('model') not in accepted or usage is None:
                raise StateStoreError('Probe identity or usage differs from the requested capability.')
            reservation=BudgetReservation(delivery['attempt']['reservation_id'])
            attempt=ledger.attempt_record(reservation)
            if attempt['status']!='completed':
                ledger.reconcile(reservation,response_model=response['model'],prompt_tokens=usage['input_tokens'],
                    completion_tokens=usage['output_tokens'],total_tokens=usage['total_tokens'])
            elif [attempt[k] for k in ('prompt_tokens','completion_tokens','total_tokens')] != list(usage.values()):
                raise StateStoreError('Probe accounting differs from its captured response.')
            if diagnostic:
                result['settled_attempt'] = ledger.attempt_record(reservation)
                if not result['delivery_diagnostic']['completed_answer_candidate']:
                    result['reason_code'] = result['delivery_diagnostic']['output_category']
                    if result['reason_code'] == 'answer_present':
                        result['reason_code'] = 'generation_not_completed'
                    raise ProbeDeliveryIncomplete(result['reason_code'])
            try:
                validated=validate_content(provider_response_content(response))
            except Exception:
                if diagnostic:
                    result['delivery_diagnostic']['task_validation'] = 'invalid'
                raise
            if diagnostic:
                result['delivery_diagnostic']['task_validation'] = 'passed'
                result['validated_output'] = validated
            if observation_id is not None:
                result['decision']=validated
            result['status']='passed'
        except Exception as error:
            # Never serialize credentials, request headers or arbitrary error text.
            result['reason_code']=getattr(error,'code',type(error).__name__)
            diagnostics=getattr(error,'provider_error_diagnostics',())
            if diagnostics:
                atomic_write_json(root/'provider-error.json',list(diagnostics))
            if diagnostic:
                attempts = getattr(error,'audit_attempts',())
                if attempts:
                    atomic_write_json(root/'attempt.json',dict(request_sha256=request_sha,attempt=attempts[-1]))
        finally:
            LLMClient.clear_budget()
        if diagnostic:
            if 'delivery_diagnostic' not in result and transfer_path.exists():
                import base64
                from edara.llm.response_diagnostics import diagnose_response
                transfer = json.loads(transfer_path.read_bytes())
                partial = base64.b64decode(transfer.get('partial_response_base64') or '',validate=True)
                if transfer.get('status') == 'complete':
                    # A local capture failure cannot turn absent bytes into an empty model answer.
                    partial = (root/'response.bin').read_bytes() if (root/'response.bin').exists() else None
                if partial is not None:
                    transfer = read_transfer(partial)
                    result['delivery_diagnostic'], _ = diagnose_response(partial,
                    streaming=bool(parameters['request_options'].get('stream')),transfer=transfer)
            if ('delivery_diagnostic' in result
                    and not result['delivery_diagnostic']['completed_answer_candidate']):
                result['delivery_diagnostic']['task_validation'] = 'not_available'
            attempt = delivery.get('attempt') if delivery else None
            if attempt is None and (root/'attempt.json').exists():
                saved_attempt = json.loads((root/'attempt.json').read_bytes())
                if saved_attempt['request_sha256'] != request_sha:
                    raise StateStoreError('Probe attempt belongs to another request.')
                attempt = saved_attempt['attempt']
            if attempt:
                ledger.check_request(attempt,request_id='capability',request_sha256=request_sha)
                result['settled_attempt'] = ledger.attempt_record(BudgetReservation(attempt['reservation_id']))
            if (root/'client-error.json').exists():
                result['client_error'] = json.loads((root/'client-error.json').read_bytes())['reason_code']
        result['budget']=ledger.report()
        atomic_write_json(root/'result.json',result)
    return result


class ProbeDeliveryIncomplete(StateStoreError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
