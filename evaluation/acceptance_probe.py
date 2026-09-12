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
MESSAGES = [{'role':'system','content':'Return a JSON object with exactly one field: probe, whose value is ok.'},
            {'role':'user','content':'Check JSON response capability. Reply with {"probe":"ok"}.'}]


def probe(*, directory, campaign, model, base_url, api_key_env, parameters):
    def validate(content):
        if json.loads(content)!={'probe':'ok'}:
            raise StateStoreError('Probe did not return the required JSON object.')
    return _probe(directory=directory,campaign=campaign,model=model,base_url=base_url,
        api_key_env=api_key_env,parameters=parameters,messages=MESSAGES,
        schema=SCHEMA,validate_content=validate)


def _probe(*, directory, campaign, model, base_url, api_key_env, parameters,
           messages, schema, validate_content, observation_id=None, input_bound=4096,
           expected_bucket=None, timeout=180):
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
    payload = client._build_payload(messages,max_tokens=parameters['max_tokens'],
        temperature=parameters['temperature'],json_mode=True)
    request = dict(base_url=base_url,api_key_env=api_key_env,payload=payload,campaign=campaign)
    if observation_id is not None:
        request.update(observation_id=observation_id,input_token_bound=input_bound,probe_schema=schema)
    request_sha = hashlib.sha256(canonical_json_bytes(request)).hexdigest()
    if (root/'request.json').exists():
        if json.loads((root/'request.json').read_bytes()) != request:
            raise StateStoreError('Probe cannot replace its frozen request.')
    else:
        atomic_write_json(root/'request.json',request)
    result = dict(schema_version=schema,request_sha256=request_sha,configured_model=model,
        parameters=parameters,status='failed',reason_code=None,response_sha256=None,usage=None,
        response_model=None,campaign_manifest_sha256=campaign['manifest_sha256'])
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
                client.chat(messages,max_tokens=parameters['max_tokens'],temperature=parameters['temperature'],
                    json_mode=True,response_observer=save)
            delivery=json.loads((root/'delivery.json').read_bytes())
            raw=(root/'response.bin').read_bytes()
            result['response_sha256']=hashlib.sha256(raw).hexdigest()
            if result['response_sha256']!=delivery['response_sha256']:
                raise StateStoreError('Captured probe response changed.')
            ledger.check_request(delivery['attempt'],request_id='capability',request_sha256=request_sha)
            response=decode_chat_response(raw,streaming=bool(parameters['request_options'].get('stream')))
            usage=_provider_usage(canonical_json_bytes(response))
            result.update(response_model=response.get('model'),usage=usage)
            if response.get('model')!=model or usage is None:
                raise StateStoreError('Probe identity or usage differs from the requested capability.')
            reservation=BudgetReservation(delivery['attempt']['reservation_id'])
            attempt=ledger.attempt_record(reservation)
            if attempt['status']!='completed':
                ledger.reconcile(reservation,response_model=model,prompt_tokens=usage['input_tokens'],
                    completion_tokens=usage['output_tokens'],total_tokens=usage['total_tokens'])
            elif [attempt[k] for k in ('prompt_tokens','completion_tokens','total_tokens')] != list(usage.values()):
                raise StateStoreError('Probe accounting differs from its captured response.')
            validated=validate_content(provider_response_content(response))
            if observation_id is not None:
                result['decision']=validated
            result['status']='passed'
        except Exception as error:
            # Never serialize credentials, request headers or arbitrary error text.
            result['reason_code']=getattr(error,'code',type(error).__name__)
            diagnostics=getattr(error,'provider_error_diagnostics',())
            if diagnostics:
                atomic_write_json(root/'provider-error.json',list(diagnostics))
        finally:
            LLMClient.clear_budget()
        result['budget']=ledger.report()
        atomic_write_json(root/'result.json',result)
    return result
