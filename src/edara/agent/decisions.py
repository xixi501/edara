"""Native typed Decisions contracts; auxiliary services have no memory role."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import time
import urllib.request

from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, canonical_bytes, digest

SERVICE = 'jev_passage_selector'
PROTOCOL = 'openrouter_decisions'
CAPSULE_SCHEMA = 'edara.decisions-context-capsule/v1'
REQUEST_SCHEMA = 'edara.agent-model-request/v3'
DELIVERY_SCHEMA = 'edara.decisions-provider-delivery/v1'
SELECTION_SCHEMA = 'edara.passage-decision/v1'
MODEL = 'typesafe/jev-1.13'
BASE_URL = 'https://openrouter.ai/api'
CAPABILITY = 'literature.passage.rank'


class DecisionFailure(StateStoreError):
    """The saved decision requires correction; never a chat repair or fallback."""


def service_config():
    return dict(protocol=PROTOCOL, identity=dict(adapter_id='openrouter-decisions-v1',
        model_id=MODEL, provider_endpoint_id='openrouter-typesafe'), base_url=BASE_URL,
        api_key_env='JEV', allowed_capabilities=[CAPABILITY],
        response_models=[MODEL, 'typesafe/jev-1.13-20260917'],
        limits=dict(max_calls=576, max_input_tokens=7200000, max_output_tokens=2400000,
            request_input_token_bound=24000, request_output_token_bound=4000,
            model_context_window=32000, output_reserve=4000, safety_margin=4000),
        max_questions=16, timeout_seconds=120)


def validate_service(value):
    expected = service_config()
    if not isinstance(value, dict) or set(value) != set(expected):
        raise StateStoreError('Decision service configuration is incomplete.')
    for field in ('protocol', 'identity', 'base_url', 'api_key_env', 'allowed_capabilities'):
        if value[field] != expected[field]:
            raise StateStoreError('Decision service identity or authority differs.')
    if (not isinstance(value['response_models'], list) or not value['response_models']
            or len(set(value['response_models'])) != len(value['response_models'])
            or any(not isinstance(m, str) or not m.startswith('typesafe/jev-1.13') for m in value['response_models'])):
        raise StateStoreError('Explicit Jev response identities are required.')
    if (type(value['max_questions']) is not int or not 1 <= value['max_questions'] <= 16
            or type(value['timeout_seconds']) is not int or not 1 <= value['timeout_seconds'] <= 300
            or not isinstance(value['limits'], dict) or set(value['limits']) != set(expected['limits'])):
        raise StateStoreError('Decision service limits are invalid.')
    for key, limit in value['limits'].items():
        if type(limit) is not int or not 0 < limit <= expected['limits'][key]:
            raise StateStoreError('Decision service exceeds its bounded profile.')
    limits = value['limits']
    if (limits['request_input_token_bound'] + limits['output_reserve'] + limits['safety_margin'] > limits['model_context_window']
            or limits['output_reserve'] < limits['request_output_token_bound']):
        raise StateStoreError('Decision service exceeds its model window.')
    return value


LEGACY_ENCODING = 'json-ascii-bytes-plus-framing/v1'
UTF8_ENCODING = 'json-utf8-bytes-plus-framing/v2'


def request_bytes(payload, *, encoding=LEGACY_ENCODING):
    """The encoding is part of new request identity; old native requests keep v1."""
    if encoding == LEGACY_ENCODING:
        return json.dumps(payload, ensure_ascii=True).encode('utf-8')
    if encoding == UTF8_ENCODING:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    raise StateStoreError('Unknown Decisions request encoding.')


def token_bound(payload, *, encoding=LEGACY_ENCODING):
    # Conservative bytes of the actual representation, not an exact tokenizer.
    return len(request_bytes(payload, encoding=encoding)) + 1024


def plan_reservation(plan, setting, policy):
    from edara.llm.budget import _policy_price_index, _priced_microusd
    price = _policy_price_index(policy)[(setting['base_url'], setting['identity']['model_id'])]
    limits, count = setting['limits'], len(plan['batches'])
    cost = _priced_microusd(limits['request_input_token_bound'], price['input_microusd_per_million_tokens'])
    cost += _priced_microusd(limits['request_output_token_bound'], price['output_microusd_per_million_tokens'])
    return dict(calls=count, input_tokens=count*limits['request_input_token_bound'],
                output_tokens=count*limits['request_output_token_bound'], cost_microusd=count*cost)


def validate_capsule(value):
    fields = {'schema_version', 'role', 'state_ref', 'model_identity', 'invocation_id',
              'plan', 'reservation_bounds', 'plan_sha256', 'batch_index', 'payload', 'token_count', 'capsule_sha256'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != CAPSULE_SCHEMA:
        raise StateStoreError('Decisions capsule fields differ.')
    StateRef.parse(value['state_ref'])
    if (value['role'] != SERVICE or value['model_identity'] != service_config()['identity']
            or not isinstance(value['invocation_id'], str) or type(value['batch_index']) is not int
            or value['batch_index'] < 0 or not isinstance(value['plan_sha256'], str)
            or len(value['plan_sha256']) != 64):
        raise StateStoreError('Decisions capsule identity differs.')
    payload = value['payload']
    if (not isinstance(payload, dict) or set(payload) != {'model', 'state', 'questions'}
            or payload['model'] != MODEL or not isinstance(payload['state'], dict)
            or not isinstance(payload['questions'], dict) or not payload['questions']):
        raise StateStoreError('Native Decisions payload is invalid.')
    if value['token_count'] != token_bound(payload):
        raise StateStoreError('Decisions input accounting differs from the payload.')
    if digest(value['plan']) != value['plan_sha256']:
        raise StateStoreError('Decisions capsule does not freeze its complete candidate plan.')
    if digest({k: v for k, v in value.items() if k != 'capsule_sha256'}) != value['capsule_sha256']:
        raise StateStoreError('Decisions capsule hash differs.')
    return value


def validate_request(value):
    fields = {'schema_version', 'protocol', 'operation_id', 'context_ref', 'model_identity', 'payload', 'output_token_bound'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != REQUEST_SCHEMA or value['protocol'] != PROTOCOL:
        raise StateStoreError('Decisions request fields differ.')
    ref = ObjectRef.parse(value['context_ref'])
    if ref.kind != 'context_capsule' or ref.object_schema != CAPSULE_SCHEMA:
        raise StateStoreError('Decisions request requires its native capsule.')
    if type(value['output_token_bound']) is not int or not 0 < value['output_token_bound'] <= 4000:
        raise StateStoreError('Decisions output accounting bound is invalid.')
    return value


def validate_bound_context(view, capsule):
    if capsule.get('plan', {}).get('purpose') == 'evidence.pair.rank':
        from .evidence_pair_evaluation import validate_bound
        return validate_bound(view, capsule)
    from .model_budget_state import read_model_authorization
    from .research_workspace_v2 import ResearchArtifactReadView
    from .passage_decisions import build_plan
    auth = read_model_authorization(view)
    setting = auth.get('services', {}).get(SERVICE)
    if setting is None or setting['identity'] != capsule['model_identity']:
        raise StateStoreError('This task has no matching decision service authorization.')
    prepared = view.get('skill_invocations', capsule['invocation_id'])
    if prepared is None or prepared['invocation']['capability_id'] != CAPABILITY:
        raise StateStoreError('Decisions invocation is outside the authorized Skill.')
    plan = build_plan(ResearchArtifactReadView(view), prepared['invocation'], setting)
    from .task_state import read_task_root
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    if capsule['plan'] != plan or capsule['reservation_bounds'] != plan_reservation(plan, setting, config['billing_policy']):
        raise StateStoreError('Decisions capsule plan or total reservation differs from frozen sources and prices.')
    index = capsule['batch_index']
    if (capsule['plan_sha256'] != digest(plan) or index >= len(plan['batches'])
            or capsule['payload'] != plan['batches'][index]['payload']):
        raise StateStoreError('Decisions input differs from the complete bound source plan.')


def provider_usage(raw):
    try:
        usage = json.loads(raw)['usage']
        a, b = usage['input_tokens'], usage['output_tokens']
        if type(a) is not int or type(b) is not int or a < 0 or b < 0:
            return None
        return dict(input_tokens=a, output_tokens=b, total_tokens=a+b)
    except (ValueError, KeyError, TypeError, UnicodeError):
        return None


def read_delivery(saved, *, request, usage, setting):
    try:
        envelope = json.loads(saved)
        if set(envelope) != {'schema_version', 'provider_response_base64', 'budget_attempt', 'elapsed_seconds'} or envelope['schema_version'] != DELIVERY_SCHEMA:
            raise ValueError('delivery fields')
        raw = base64.b64decode(envelope['provider_response_base64'], validate=True)
        response = json.loads(raw)
    except (ValueError, TypeError, KeyError, UnicodeError) as error:
        raise DecisionFailure('Saved Decisions response is malformed.') from error
    if not isinstance(response, dict) or response.get('model') not in setting['response_models']:
        raise DecisionFailure('Decisions response model identity differs.')
    if usage is None or provider_usage(raw) != usage:
        raise DecisionFailure('Decisions usage is unavailable or inconsistent; retain its reservation.')
    return response, envelope['budget_attempt']


def _rounded_score_consistent(probabilities, score):
    """Check a feasible distribution at the provider's observed 0.01 precision.

    OpenRouter documents score as the weighted mean. The retained 2026-09-29
    response independently rounds that mean and each probability to two decimal
    places. Test interval feasibility; never renormalize or replace its score.
    """
    half = 0.005
    lower = [max(0, probabilities[str(i)]-half) for i in range(5)]
    upper = [min(1, probabilities[str(i)]+half) for i in range(5)]
    if sum(lower) > 1+1e-9 or sum(upper) < 1-1e-9:
        return False
    def extreme(order):
        remaining = 1-sum(lower)
        mean = sum(i*p for i,p in enumerate(lower))
        for i in order:
            added = min(remaining, upper[i]-lower[i])
            mean += i*added
            remaining -= added
        return mean
    return extreme(range(5))-half-1e-9 <= score <= extreme(range(4,-1,-1))+half+1e-9


def scores(response, payload):
    answers = response.get('answers')
    if not isinstance(answers, dict) or set(answers) != set(payload['questions']):
        raise DecisionFailure('Decisions answers do not cover exactly the frozen questions.')
    result = {}
    for key, answer in answers.items():
        if not isinstance(answer, dict) or answer.get('type') != 'score':
            raise DecisionFailure('A passage answer is not a typed score.')
        score = answer.get('score')
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 4:
            raise DecisionFailure('A passage score is outside the declared five levels.')
        probabilities, confidence = answer.get('probabilities'), answer.get('confidence')
        legend = {str(i): text for i, text in enumerate(payload['questions'][key]['criteria'])}
        if (answer.get('legend') != legend or not isinstance(probabilities, dict) or set(probabilities) != set(legend)
                or any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in probabilities.values())
                or type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1
                or not _rounded_score_consistent(probabilities, score)):
            raise DecisionFailure('A passage score distribution or legend is inconsistent.')
        result[key] = score
    return result


def request_hash(request):
    return digest(dict(protocol=PROTOCOL, operation_id=request['operation_id'],
                       identity=request['model_identity'], payload=request['payload']))


def response_hash(response):
    return digest(response.get('answers'))


def validate_selection(value):
    fields = {'schema_version', 'invocation_id', 'source_state_ref', 'plan', 'plan_sha256',
              'call_ids', 'receipt_sha256s', 'scores', 'selections', 'policy_version'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != SELECTION_SCHEMA:
        raise StateStoreError('Passage decision fields differ.')
    StateRef.parse(value['source_state_ref'])
    if digest(value['plan']) != value['plan_sha256'] or value['policy_version'] != 'relevance-five-levels-top6/v1':
        raise StateStoreError('Passage decision plan or policy differs.')
    return value


CAPSULE_CODEC = ObjectCodec('context_capsule', CAPSULE_SCHEMA, validate_capsule)
REQUEST_CODEC = ObjectCodec('model_request', REQUEST_SCHEMA, validate_request)
SELECTION_CODEC = ObjectCodec('research_artifact', SELECTION_SCHEMA, validate_selection, 'artifact_json')
