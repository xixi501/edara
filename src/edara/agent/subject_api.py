"""Contracts for controlled model-under-test calls.

The port is deliberately supplied by the Harness. Research Policy and Codex
never receive its credentials or a general network client.
"""
from __future__ import annotations

from typing import Mapping, Protocol, Sequence
from pathlib import Path
from urllib.parse import urlsplit

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256

REQUEST_SCHEMA = 'edara.subject-api-request/v1'
REQUEST_SCHEMA_V2 = 'edara.subject-api-request/v2'
REQUEST_SCHEMA_V3 = 'edara.subject-api-request/v3'
REQUEST_SCHEMA_V4 = 'edara.subject-api-request/v4'
RESPONSE_SCHEMA = 'edara.subject-api-response/v1'
SUBJECT_API_CAPABILITY = 'experiment.subject_api.run'
SUBJECT_RUNTIME_SCHEMA = 'edara.subject-api-runtime/v1'
SUBJECT_CATALOG_SCHEMA = 'edara.subject-api-catalog/v1'
SUBJECT_EXPERIMENT_SCHEMA = 'edara.subject-api-experiment/v1'
SUBJECT_PROTOCOL_INDEPENDENT = 'independent'
SUBJECT_PROTOCOL_ROUND_ROBIN = 'round_robin'


def extend_subject_api_ledger(
    ledger_path,
    *,
    max_calls: int,
    max_cost_microusd: int,
    max_total_tokens: int,
    expected_receipt_sha256: str,
    reason: str,
) -> dict[str, object]:
    """Operator-only, audited increase of an existing Subject API ledger."""
    import hashlib
    import json
    from edara.artifacts import atomic_write_bytes, atomic_write_json
    from edara.llm.budget import policy_sha256, reprice_budget_receipt
    from .store_v2 import StateStoreError

    path = Path(ledger_path)
    if not path.is_file():
        raise StateStoreError('Subject API ledger is unavailable.')
    if not isinstance(reason, str) or not reason.strip():
        raise StateStoreError('Subject API budget amendment requires a reason.')
    for name, value in (
        ('max_calls', max_calls),
        ('max_cost_microusd', max_cost_microusd),
        ('max_total_tokens', max_total_tokens),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise StateStoreError(f'Subject API budget {name} is invalid.')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
        raise StateStoreError('Subject API ledger changed before amendment.')
    receipt = json.loads(raw)
    target = dict(receipt['policy'])
    target.update(
        max_calls=max_calls,
        max_cost_microusd=max_cost_microusd,
        max_total_tokens=max_total_tokens,
    )
    if receipt.get('attempts'):
        updated = reprice_budget_receipt(receipt, target)
    else:
        updated = {
            **receipt,
            'policy': target,
            'policy_sha256': policy_sha256(target),
            'status': 'active',
        }
        from edara.llm.budget import validate_budget_receipt

        validate_budget_receipt(updated)
    archive = path.parent / 'subject-api-amendments'
    archive.mkdir(parents=True, exist_ok=True)
    snapshot = archive / (expected_receipt_sha256 + '.receipt.json')
    amendment_path = archive / (policy_sha256(target) + '.json')
    if snapshot.exists() or amendment_path.exists():
        raise StateStoreError('Subject API budget amendment is already recorded.')
    amendment = {
        'schema_version': 'edara.subject-api-budget-amendment/v1',
        'ledger_path': str(path),
        'previous_receipt_sha256': expected_receipt_sha256,
        'target_policy': target,
        'reason': reason,
    }
    atomic_write_bytes(snapshot, raw)
    atomic_write_json(amendment_path, amendment)
    atomic_write_json(path, updated)
    return amendment


class SubjectModelPort(Protocol):
    identity: Mapping[str, object]

    def invoke(self, *, request_id: str, model: str, messages: Sequence[Mapping[str, str]],
               parameters: Mapping[str, object]) -> tuple[bytes, Mapping[str, object], Mapping[str, object]]: ...


class SubjectCallFailure(Exception):
    """A classified, already-journaled provider outcome supplied by the Harness."""

    def __init__(self, message, *, status, usage, receipt, raw_response=None):
        if status not in {'failed', 'uncertain'}:
            raise ValueError('Subject failure status must be failed or uncertain.')
        super().__init__(message)
        self.status, self.usage, self.receipt = status, usage, receipt
        self.raw_response = raw_response


def validate_subject_runtime_config(value):
    """Validate the explicit Harness-owned configuration for the model under test."""
    fields = {'schema_version', 'identity', 'base_url', 'api_key_env', 'ledger_path',
              'billing_policy', 'limits', 'parameters'}
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != SUBJECT_RUNTIME_SCHEMA:
        raise ArtifactValidationError('Subject API runtime configuration fields differ.')
    _identity(value['identity'], 'Subject API runtime')
    base_url = value['base_url']
    parsed = urlsplit(base_url) if isinstance(base_url, str) else None
    if parsed is None or parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password:
        raise ArtifactValidationError('Subject API runtime endpoint must be a credential-free HTTPS URL.')
    key_env = value['api_key_env']
    if (not isinstance(key_env, str) or not key_env.strip()
            or any(ch not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_' for ch in key_env)):
        raise ArtifactValidationError('Subject API runtime credential name is invalid.')
    ledger_path = value['ledger_path']
    if not isinstance(ledger_path, str) or not Path(ledger_path).is_absolute() or Path(ledger_path).drive.casefold() != 'd:':
        raise ArtifactValidationError('Subject API ledger must be an absolute D-drive path.')
    from edara.llm.budget import validate_budget_policy
    validate_budget_policy(value['billing_policy'])
    if value['billing_policy']['max_cost_microusd'] <= 0:
        raise ArtifactValidationError('Subject API budget must have a positive cost ceiling.')
    limits = value['limits']
    if (not isinstance(limits, Mapping) or set(limits) != {'request_input_token_bound', 'request_output_token_bound'}
            or any(type(limits[key]) is not int or limits[key] <= 0 for key in limits)):
        raise ArtifactValidationError('Subject API token limits are invalid.')
    parameters = value['parameters']
    if (not isinstance(parameters, Mapping)
            or set(parameters) != {'max_tokens', 'temperature', 'json_mode', 'request_options', 'response_format_json'}
            or type(parameters['max_tokens']) is not int
            or parameters['max_tokens'] <= 0
            or parameters['max_tokens'] > limits['request_output_token_bound']
            or not isinstance(parameters['temperature'], (int, float))
            or isinstance(parameters['temperature'], bool)
            or not 0 <= parameters['temperature'] <= 2
            or parameters['json_mode'] is not True
            or not isinstance(parameters['response_format_json'], bool)
            or not isinstance(parameters['request_options'], Mapping)):
        raise ArtifactValidationError('Subject API runtime parameters are invalid.')
    return dict(value)


def validate_subject_catalog(value):
    """Validate named, independently budgeted model-under-test ports."""
    if (
        not isinstance(value, Mapping)
        or set(value) != {'schema_version', 'ports'}
        or value['schema_version'] != SUBJECT_CATALOG_SCHEMA
        or not isinstance(value['ports'], Mapping)
        or not value['ports']
    ):
        raise ArtifactValidationError('Subject API catalog fields differ.')
    ports = {}
    ledgers = set()
    for name, setting in value['ports'].items():
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 64
            or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in name)
        ):
            raise ArtifactValidationError('Subject API catalog port name is invalid.')
        checked = validate_subject_runtime_config(setting)
        ledger = checked['ledger_path'].casefold()
        if ledger in ledgers:
            raise ArtifactValidationError('Subject API catalog ports require independent ledgers.')
        ledgers.add(ledger)
        ports[name] = checked
    return {'schema_version': SUBJECT_CATALOG_SCHEMA, 'ports': ports}


def validate_subject_api_config(value):
    if isinstance(value, Mapping) and value.get('schema_version') == SUBJECT_CATALOG_SCHEMA:
        return validate_subject_catalog(value)
    return validate_subject_runtime_config(value)


def subject_api_ports(value):
    """Return ordered (name, setting) pairs for legacy or catalog configs."""
    checked = validate_subject_api_config(value)
    if checked['schema_version'] == SUBJECT_CATALOG_SCHEMA:
        return [(name, checked['ports'][name]) for name in sorted(checked['ports'])]
    return [('default', checked)]


def validate_subject_experiment(value):
    """Validate the frozen model-under-test section of an execution card."""
    common_fields = {
        'schema_version', 'prompt_template', 'materials', 'conditions',
        'random_parameters', 'repetitions', 'metrics', 'stop_conditions',
    }
    allowed_fields = common_fields | {
        'port', 'analysis_plan', 'protocol', 'agents', 'rounds',
    }
    if (
        not isinstance(value, Mapping)
        or not common_fields.issubset(value)
        or not set(value).issubset(allowed_fields)
        or value['schema_version'] != SUBJECT_EXPERIMENT_SCHEMA
    ):
        raise ArtifactValidationError('Subject API experiment fields differ.')
    protocol = value.get('protocol', SUBJECT_PROTOCOL_INDEPENDENT)
    if protocol not in {SUBJECT_PROTOCOL_INDEPENDENT, SUBJECT_PROTOCOL_ROUND_ROBIN}:
        raise ArtifactValidationError('Subject API experiment protocol is invalid.')
    if protocol == SUBJECT_PROTOCOL_INDEPENDENT:
        if 'port' not in value or set(value) & {'agents', 'rounds'}:
            raise ArtifactValidationError('Independent subject API experiment fields differ.')
        port = value['port']
        if (
            not isinstance(port, str)
            or not port
            or len(port) > 64
            or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in port)
        ):
            raise ArtifactValidationError('Subject API experiment port is invalid.')
        normalized_agents = None
        rounds = None
    else:
        if 'port' in value or 'agents' not in value or 'rounds' not in value:
            raise ArtifactValidationError('Round-robin subject API experiment fields differ.')
        port = None
        agents = value['agents']
        if not isinstance(agents, list) or not agents or len(agents) > 16:
            raise ArtifactValidationError('Subject API experiment agents are invalid.')
        normalized_agents = []
        seen_agents = set()
        for agent in agents:
            if (
                not isinstance(agent, Mapping)
                or set(agent) != {'agent_id', 'port', 'role_prompt'}
            ):
                raise ArtifactValidationError('Subject API experiment agent fields differ.')
            agent_id = agent['agent_id']
            agent_port = agent['port']
            role_prompt = agent['role_prompt']
            if (
                not isinstance(agent_id, str)
                or not agent_id
                or len(agent_id) > 64
                or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in agent_id)
                or agent_id in seen_agents
                or not isinstance(agent_port, str)
                or not agent_port
                or len(agent_port) > 64
                or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in agent_port)
                or not isinstance(role_prompt, str)
                or not role_prompt.strip()
                or len(role_prompt) > 200_000
            ):
                raise ArtifactValidationError('Subject API experiment agent is invalid.')
            seen_agents.add(agent_id)
            normalized_agents.append({
                'agent_id': agent_id,
                'port': agent_port,
                'role_prompt': role_prompt,
            })
        rounds = value['rounds']
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= 16:
            raise ArtifactValidationError('Subject API experiment rounds are invalid.')
    prompt = value['prompt_template']
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 200_000:
        raise ArtifactValidationError('Subject API experiment prompt is invalid.')
    materials = value['materials']
    if (
        not isinstance(materials, list)
        or not materials
        or len(materials) > 256
        or any(not isinstance(item, str) or not item.strip() or len(item) > 200_000 for item in materials)
    ):
        raise ArtifactValidationError('Subject API experiment materials are invalid.')
    conditions = value['conditions']
    if not isinstance(conditions, list) or not conditions or len(conditions) > 64:
        raise ArtifactValidationError('Subject API experiment conditions are invalid.')
    normalized_conditions = []
    seen_conditions = set()
    for item in conditions:
        if (
            not isinstance(item, Mapping)
            or set(item) != {'condition_id', 'instruction'}
        ):
            raise ArtifactValidationError('Subject API experiment condition fields differ.')
        condition_id = item['condition_id']
        instruction = item['instruction']
        if (
            not isinstance(condition_id, str)
            or not condition_id
            or len(condition_id) > 128
            or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in condition_id)
            or condition_id in seen_conditions
            or not isinstance(instruction, str)
            or not instruction.strip()
            or len(instruction) > 200_000
        ):
            raise ArtifactValidationError('Subject API experiment condition is invalid.')
        seen_conditions.add(condition_id)
        normalized_conditions.append({
            'condition_id': condition_id,
            'instruction': instruction,
        })
    parameters = value['random_parameters']
    if (
        not isinstance(parameters, Mapping)
        or set(parameters) != {'temperature', 'max_tokens', 'json_mode', 'request_options'}
        or isinstance(parameters['temperature'], bool)
        or not isinstance(parameters['temperature'], (int, float))
        or not 0 <= parameters['temperature'] <= 2
        or isinstance(parameters['max_tokens'], bool)
        or not isinstance(parameters['max_tokens'], int)
        or not 0 < parameters['max_tokens'] <= 131072
        or parameters['json_mode'] is not True
        or not isinstance(parameters['request_options'], Mapping)
    ):
        raise ArtifactValidationError('Subject API experiment random parameters are invalid.')
    repetitions = value['repetitions']
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or not 1 <= repetitions <= 64:
        raise ArtifactValidationError('Subject API experiment repetitions are invalid.')
    analysis_plan = value.get('analysis_plan', [])
    if not isinstance(analysis_plan, list) or len(analysis_plan) > 64:
        raise ArtifactValidationError('Subject API analysis plan is invalid.')
    normalized_analysis = []
    seen_analysis = set()
    for item in analysis_plan:
        if (not isinstance(item, Mapping)
                or set(item) != {'metric', 'json_field', 'reduction', 'unit'}
                or any(not isinstance(item[k], str) or not item[k].strip() for k in item)
                or item['reduction'] not in {'mean', 'count'}
                or item['metric'] in seen_analysis):
            raise ArtifactValidationError('Subject API analysis definition is invalid.')
        seen_analysis.add(item['metric'])
        normalized_analysis.append(dict(item))
    for name in ('metrics', 'stop_conditions'):
        items = value[name]
        if (
            not isinstance(items, list)
            or not items
            or len(items) > 64
            or any(not isinstance(item, str) or not item.strip() or len(item) > 1024 for item in items)
            or len(items) != len(set(items))
        ):
            raise ArtifactValidationError(f'Subject API experiment {name} are invalid.')
    return {
        'schema_version': SUBJECT_EXPERIMENT_SCHEMA,
        **( {'port': port} if port is not None else {} ),
        **( {'protocol': protocol} if 'protocol' in value else {} ),
        **( {'agents': normalized_agents, 'rounds': rounds}
            if protocol == SUBJECT_PROTOCOL_ROUND_ROBIN else {} ),
        'prompt_template': prompt,
        'materials': list(materials),
        'conditions': normalized_conditions,
        'random_parameters': {
            'temperature': parameters['temperature'],
            'max_tokens': parameters['max_tokens'],
            'json_mode': True,
            'request_options': dict(parameters['request_options']),
        },
        'repetitions': repetitions,
        'metrics': list(value['metrics']),
        'stop_conditions': list(value['stop_conditions']),
        **({'analysis_plan': normalized_analysis} if 'analysis_plan' in value else {}),
    }


class SubjectModelCatalog:
    """Dispatch Harness-owned calls to one explicitly selected subject port."""

    def __init__(self, ports: Mapping[str, SubjectModelPort]):
        if not isinstance(ports, Mapping) or not ports:
            raise ArtifactValidationError('Subject model catalog requires ports.')
        self.ports = dict(ports)
        identities = {}
        for name, port in self.ports.items():
            identity = _identity(getattr(port, 'identity', None), 'Subject catalog port')
            identities[name] = identity
        self.identities = identities
        self.identity = {
            'adapter_id': 'subject-model-catalog-v1',
            'model_id': 'subject-model-catalog',
            'provider_endpoint_id': 'local-catalog',
        }

    def identity_for(self, port_name):
        if port_name not in self.ports:
            raise ArtifactValidationError('Subject request names an unknown catalog port.')
        return dict(self.identities[port_name])

    def invoke(self, *, request_id, model, messages, parameters, port_name=None):
        if port_name is None:
            matches = [name for name, identity in self.identities.items()
                       if identity['model_id'] == model]
            if len(matches) != 1:
                raise ArtifactValidationError(
                    'Subject request must name a catalog port when model identity is ambiguous.'
                )
            port_name = matches[0]
        identity = self.identity_for(port_name)
        if identity['model_id'] != model:
            raise ArtifactValidationError('Subject request model differs from its selected port.')
        return self.ports[port_name].invoke(
            request_id=request_id,
            model=model,
            messages=messages,
            parameters=parameters,
        )

    def close(self):
        seen = set()
        for port in self.ports.values():
            ledger = getattr(port, 'ledger', None)
            if ledger is None or id(ledger) in seen:
                continue
            seen.add(id(ledger))
            close = getattr(ledger, 'close', None)
            if close is not None:
                close()


class LLMSubjectModelPort:
    """OpenAI-compatible adapter for a Harness-owned subject client.

    The caller constructs the client and, optionally, an independent ledger.
    No environment lookup, research-role fallback, or retry policy is hidden in
    this adapter.  Raw provider bytes are captured through the client's
    response observer and returned to the Skill for durable storage.
    """

    def __init__(self, client, *, identity, ledger=None):
        self.client = client
        self.identity = _identity(identity, 'Subject client')
        self.ledger = ledger

    @staticmethod
    def _usage(response, attempts):
        usage = getattr(response, 'prompt_tokens', 0), getattr(response, 'completion_tokens', 0)
        cost = 0
        for attempt in attempts or ():
            if isinstance(attempt, Mapping):
                cost += int(attempt.get('charged_cost_microusd', 0) or 0)
        return dict(input_tokens=max(0, int(usage[0])), output_tokens=max(0, int(usage[1])),
                    cost_microusd=max(0, cost), model_calls=1)

    def invoke(self, *, request_id, model, messages, parameters):
        if model != self.identity['model_id']:
            raise ArtifactValidationError('Subject request model differs from the injected client.')
        raw_holder = {}
        previous = None
        try:
            from edara.llm.client import LLMClient
            previous = LLMClient._budget_ledger
            if self.ledger is not None:
                LLMClient.configure_budget(self.ledger)
            response = self.client.chat(
                [dict(message) for message in messages],
                temperature=parameters.get('temperature'),
                max_tokens=parameters.get('max_tokens'),
                json_mode=bool(parameters.get('json_mode', False)),
                request_options_override=parameters.get('request_options', {}),
                response_observer=lambda raw, _attempt: raw_holder.setdefault('raw', raw),
            )
            raw = raw_holder.get('raw')
            if not isinstance(raw, bytes) or not raw:
                raise SubjectCallFailure('Subject provider did not expose raw response bytes.',
                    status='uncertain', usage=self._usage(response, getattr(response, 'audit_attempts', ())),
                    receipt={'status': 'uncertain', 'request_id': request_id})
            usage = self._usage(response, getattr(response, 'audit_attempts', ()))
            receipt = {'status': 'completed', 'request_id': request_id,
                       'attempts': list(getattr(response, 'audit_attempts', ())),
                       'elapsed_sec': float(getattr(response, 'elapsed_sec', 0.0))}
            return raw, usage, receipt
        except SubjectCallFailure:
            raise
        except Exception as error:
            attempts = getattr(error, 'audit_attempts', ())
            category = str(getattr(error, 'category', '') or '')
            status = 'uncertain' if category in {'timeout', 'provider_error', 'provider_5xx', 'rate_limited'} else 'failed'
            usage = dict(input_tokens=0, output_tokens=0, cost_microusd=sum(
                int(item.get('charged_cost_microusd', 0) or 0) for item in attempts if isinstance(item, Mapping)),
                model_calls=1 if attempts else 0)
            raise SubjectCallFailure(str(error), status=status, usage=usage,
                receipt={'status': status, 'request_id': request_id, 'attempts': list(attempts)},
                raw_response=raw_holder.get('raw')) from error
        finally:
            if self.ledger is not None:
                from edara.llm.client import LLMClient
                LLMClient._budget_ledger = previous


def _identity(value, label):
    if not isinstance(value, Mapping) or set(value) != {'adapter_id', 'model_id', 'provider_endpoint_id'}:
        raise ArtifactValidationError(f'{label} identity is invalid.')
    if any(not isinstance(value[k], str) or not value[k].strip() for k in value):
        raise ArtifactValidationError(f'{label} identity is invalid.')
    return dict(value)


def validate_request(value):
    fields = {'schema_version', 'request_id', 'source_state_ref', 'model', 'messages', 'parameters', 'purpose'}
    if isinstance(value, Mapping) and value.get('schema_version') == REQUEST_SCHEMA_V2:
        fields.add('port')
    if isinstance(value, Mapping) and value.get('schema_version') == REQUEST_SCHEMA_V3:
        fields |= {'port', 'execution_card_sha256', 'condition_id', 'replicate'}
    if isinstance(value, Mapping) and value.get('schema_version') == REQUEST_SCHEMA_V4:
        fields |= {'port', 'execution_card_sha256', 'condition_id', 'replicate',
                   'agent_id', 'round'}
    if (
        not isinstance(value, Mapping)
        or set(value) != fields
        or value['schema_version'] not in {
            REQUEST_SCHEMA, REQUEST_SCHEMA_V2, REQUEST_SCHEMA_V3, REQUEST_SCHEMA_V4}
    ):
        raise ArtifactValidationError('Subject API request fields differ.')
    from .store_v2 import StateRef
    StateRef.parse(value['source_state_ref'])
    if not isinstance(value['request_id'], str) or not value['request_id'].startswith('subject-request-'):
        raise ArtifactValidationError('Subject API request identity is invalid.')
    if not isinstance(value['model'], str) or not value['model'].strip() or len(value['model']) > 128:
        raise ArtifactValidationError('Subject API model is invalid.')
    if value['schema_version'] in {REQUEST_SCHEMA_V2, REQUEST_SCHEMA_V3, REQUEST_SCHEMA_V4} and (
        not isinstance(value['port'], str)
        or not value['port'].strip()
        or len(value['port']) > 64
        or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in value['port'])
    ):
        raise ArtifactValidationError('Subject API catalog port is invalid.')
    if value['schema_version'] in {REQUEST_SCHEMA_V3, REQUEST_SCHEMA_V4}:
        if (
            not isinstance(value['execution_card_sha256'], str)
            or len(value['execution_card_sha256']) != 64
            or any(ch not in '0123456789abcdef' for ch in value['execution_card_sha256'])
            or not isinstance(value['condition_id'], str)
            or not value['condition_id']
            or len(value['condition_id']) > 128
            or isinstance(value['replicate'], bool)
            or not isinstance(value['replicate'], int)
            or value['replicate'] < 0
        ):
            raise ArtifactValidationError('Subject API experiment request binding is invalid.')
    if value['schema_version'] == REQUEST_SCHEMA_V4:
        agent_id = value['agent_id']
        if (
            not isinstance(agent_id, str)
            or not agent_id
            or len(agent_id) > 64
            or any(ch not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for ch in agent_id)
            or isinstance(value['round'], bool)
            or not isinstance(value['round'], int)
            or value['round'] < 0
        ):
            raise ArtifactValidationError('Subject API round-robin request binding is invalid.')
    messages = value['messages']
    if not isinstance(messages, list) or not messages or len(messages) > 64:
        raise ArtifactValidationError('Subject API messages are invalid.')
    for message in messages:
        if (not isinstance(message, Mapping) or set(message) != {'role', 'content'}
                or message['role'] not in {'system', 'user', 'assistant'}
                or not isinstance(message['content'], str) or not message['content'].strip()
                or len(message['content']) > 200_000):
            raise ArtifactValidationError('Subject API message is invalid.')
    if not isinstance(value['parameters'], Mapping) or any(not isinstance(k, str) for k in value['parameters']):
        raise ArtifactValidationError('Subject API parameters are invalid.')
    if not isinstance(value['purpose'], str) or not value['purpose'].strip() or len(value['purpose']) > 1000:
        raise ArtifactValidationError('Subject API purpose is invalid.')
    body = {k: value[k] for k in fields if k != 'request_id'}
    expected = 'subject-request-' + canonical_sha256(body)
    if value['request_id'] != expected:
        raise ArtifactValidationError('Subject API request identity differs from its content.')
    return dict(value)


def build_request(*, source_state_ref, model, messages, parameters, purpose, port=None,
                  execution_card_sha256=None, condition_id=None, replicate=None,
                  agent_id=None, round=None):
    bound = (execution_card_sha256, condition_id, replicate)
    if any(item is not None for item in bound) and not all(item is not None for item in bound):
        raise ArtifactValidationError('Subject API experiment request binding must be complete.')
    round_bound = (agent_id, round)
    if any(item is not None for item in round_bound) and not all(item is not None for item in round_bound):
        raise ArtifactValidationError('Subject API round-robin request binding must be complete.')
    if any(item is not None for item in round_bound) and not all(item is not None for item in bound):
        raise ArtifactValidationError('Subject API round-robin request requires experiment binding.')
    schema = REQUEST_SCHEMA_V4 if any(item is not None for item in round_bound) else (
        REQUEST_SCHEMA_V3 if all(item is not None for item in bound) else (
        REQUEST_SCHEMA_V2 if port is not None else REQUEST_SCHEMA
    ))
    body = dict(
        schema_version=schema,
        source_state_ref=source_state_ref,
        model=model,
        messages=[dict(m) for m in messages],
        parameters=dict(parameters),
        purpose=purpose,
        **({} if port is None else {'port': port}),
        **({} if execution_card_sha256 is None else {
            'execution_card_sha256': execution_card_sha256,
            'condition_id': condition_id,
            'replicate': replicate,
        }),
        **({} if agent_id is None else {
            'agent_id': agent_id,
            'round': round,
        }),
    )
    return validate_request({**body, 'request_id': 'subject-request-' + canonical_sha256(body)})


def bind_request(store, request, *, node_id, reason='subject_api_request_bound'):
    """Persist one Harness-created request for a ready Subject API node.

    This is the only supported bridge from an external Harness into the native
    plan.  It binds the request to the current StateRef and keeps the request
    bytes in the ordinary research artifact collection; credentials remain in
    the injected port.
    """
    from .plan_state import read_plan
    from .store_v2 import CommitBatch, StateUpdate

    request = validate_request(request)
    if request['source_state_ref'] != store.head().as_dict():
        raise ArtifactValidationError('Subject API request must bind the current state.')
    plan = read_plan(store.view())
    node = next((item for item in (plan or {}).get('nodes', []) if item['node_id'] == node_id), None)
    if (node is None or node['capability_id'] != SUBJECT_API_CAPABILITY
            or node['state'] not in {'ready', 'pending'}):
        raise ArtifactValidationError('Subject API request must bind a pending or ready Subject API node.')
    ref = store.put_object('research_artifact', request)
    store.commit(store.head(), CommitBatch((
        StateUpdate('research_artifacts', ref.sha256, ref),
        StateUpdate('subject_api_requests', node_id, ref),
    ), (ref,), reason=reason))
    return ref


def state_ref_is_ancestor(store, source_state_ref, current_state_ref):
    """Return whether a request's fixed source state precedes the current view."""
    from .store_v2 import StateRef

    source = StateRef.parse(source_state_ref)
    current = StateRef.parse(current_state_ref)
    if source.run_id != current.run_id or source.sequence > current.sequence:
        return False
    candidate = current
    while candidate.sequence >= source.sequence:
        if candidate == source:
            return True
        if candidate.sequence == 0:
            break
        event = store._event(candidate.sequence)[1]
        previous = event['previous']
        if previous is None:
            break
        candidate = StateRef.parse(previous)
    return False


def validate_response(value):
    fields = {'schema_version', 'response_id', 'source_state_ref', 'request_sha256',
              'model_identity', 'raw_response_sha256', 'usage', 'receipt', 'status', 'error'}
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != RESPONSE_SCHEMA:
        raise ArtifactValidationError('Subject API response fields differ.')
    from .store_v2 import StateRef
    StateRef.parse(value['source_state_ref'])
    if not isinstance(value['response_id'], str) or not value['response_id'].startswith('subject-response-'):
        raise ArtifactValidationError('Subject API response identity is invalid.')
    def digest(item):
        return isinstance(item, str) and len(item) == 64 and all(c in '0123456789abcdef' for c in item)
    if (not digest(value['request_sha256']) or value['raw_response_sha256'] is not None
            and not digest(value['raw_response_sha256'])):
        raise ArtifactValidationError('Subject API response references are invalid.')
    _identity(value['model_identity'], 'Subject API model')
    if value['status'] not in {'completed', 'failed', 'uncertain'}:
        raise ArtifactValidationError('Subject API response status is invalid.')
    if value['status'] == 'completed' and (value['raw_response_sha256'] is None or value['error'] is not None):
        raise ArtifactValidationError('Completed subject response requires raw bytes and no failure.')
    usage = value['usage']
    if not isinstance(usage, Mapping) or set(usage) != {'input_tokens', 'output_tokens', 'cost_microusd', 'model_calls'}:
        raise ArtifactValidationError('Subject API usage fields differ.')
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in usage.values()):
        raise ArtifactValidationError('Subject API usage is invalid.')
    if usage['model_calls'] not in {0, 1} or value['status'] in {'completed', 'uncertain'} and usage['model_calls'] != 1:
        raise ArtifactValidationError('Subject API usage call count is invalid.')
    if not isinstance(value['receipt'], Mapping) or not isinstance(value['error'], (str, type(None))):
        raise ArtifactValidationError('Subject API receipt or error is invalid.')
    body = {k: value[k] for k in fields if k != 'response_id'}
    if value['response_id'] != 'subject-response-' + canonical_sha256(body):
        raise ArtifactValidationError('Subject API response identity differs from its content.')
    return dict(value)
