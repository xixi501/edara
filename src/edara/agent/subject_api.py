"""Contracts for controlled model-under-test calls.

The port is deliberately supplied by the Harness. Research Policy and Codex
never receive its credentials or a general network client.
"""
from __future__ import annotations

from typing import Callable, Mapping, Protocol, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256

SUBJECT_API_CAPABILITY = 'experiment.subject_api.run'
SUBJECT_RUNTIME_SCHEMA = 'edara.subject-api-runtime/v1'
SUBJECT_CATALOG_SCHEMA = 'edara.subject-api-catalog/v1'
SUBJECT_EXPERIMENT_SCHEMA = 'edara.subject-api-experiment/v1'
SUBJECT_EXPERIMENT_SCHEMA_V2 = 'edara.subject-api-experiment/v2'
COLLECTION_REQUEST_SCHEMA = 'edara.subject-request/v1'
COLLECTION_RESPONSE_SCHEMA = 'edara.subject-response/v1'
COLLECTION_SCHEMA = 'edara.subject-collection/v1'
SUBJECT_CALL_SCHEMA = 'edara.subject-call/v1'
SUBJECT_PROTOCOLS = frozenset({'independent', 'synchronous', 'sequential'})


@dataclass(frozen=True)
class SubjectCallResult:
    provider_raw: bytes
    model_content: str
    usage: Mapping[str, int]
    receipt: Mapping[str, object]

    def __post_init__(self):
        if not isinstance(self.provider_raw, bytes) or not self.provider_raw:
            raise ArtifactValidationError('Subject result requires original provider bytes.')
        if not isinstance(self.model_content, str):
            raise ArtifactValidationError('Subject model content must be text.')
        _subject_usage(self.usage)
        if self.usage['model_calls'] != 1 or not isinstance(self.receipt, Mapping):
            raise ArtifactValidationError('Subject result usage or receipt is invalid.')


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
               parameters: Mapping[str, object], response_observer: Callable | None = None) -> SubjectCallResult: ...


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


def subject_api_ports(value):
    """Return the explicitly named, frozen model-under-test ports."""
    checked = validate_subject_catalog(value)
    return [(name, checked['ports'][name]) for name in sorted(checked['ports'])]


def validate_subject_experiment(value, *, proposal_contract_version=None):
    """Validate a Subject section, preserving the historical default reader."""
    if proposal_contract_version is not None:
        from .proposal_part_contract import validate_subject_payload
        return validate_subject_payload(value, contract_version=proposal_contract_version)
    return validate_collection_plan(value)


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

    def invoke(self, *, request_id, model, messages, parameters, port_name=None,
               response_observer=None):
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
            response_observer=response_observer,
        )

    def recover(self, *, port_name, **kwargs):
        return self.ports[port_name].recover(**kwargs)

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
        self._request_binding = None

    def bind_request(self, request_id, request_sha256, *, experiment_commitment=None):
        from .campaign_budget import CampaignLedger
        if isinstance(self.ledger, CampaignLedger):
            self.ledger.bind_request(request_id, request_sha256, experiment_commitment=experiment_commitment)
            self._request_binding = (request_id, request_sha256)
        elif experiment_commitment is not None:
            raise ArtifactValidationError('Policy experiment collection requires its original campaign ledger.')

    @staticmethod
    def _usage(response, attempts):
        usage = getattr(response, 'prompt_tokens', 0), getattr(response, 'completion_tokens', 0)
        cost = 0
        for attempt in attempts or ():
            if isinstance(attempt, Mapping):
                cost += int(attempt.get('charged_cost_microusd', 0) or 0)
        return dict(input_tokens=max(0, int(usage[0])), output_tokens=max(0, int(usage[1])),
                    cost_microusd=max(0, cost), model_calls=1)

    def invoke(self, *, request_id, model, messages, parameters, response_observer=None):
        if model != self.identity['model_id']:
            raise ArtifactValidationError('Subject request model differs from the injected client.')
        raw_holder = {}
        previous = None
        def observe(raw, attempt):
            raw_holder['raw'] = raw
            if response_observer is not None:
                try:
                    response_observer(raw, attempt)
                except Exception:
                    raw_holder['observer_failed'] = True
                    raise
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
                response_observer=observe,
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
            return SubjectCallResult(raw, response.content, usage, receipt)
        except SubjectCallFailure:
            raise
        except Exception as error:
            if raw_holder.get('observer_failed'):
                raise
            from edara.llm.budget import LLMBudgetError
            from .experiment_commitment import BUDGET_STOP_CODES
            if isinstance(error, LLMBudgetError) and error.code in BUDGET_STOP_CODES:
                raise SubjectCallFailure(str(error), status='failed',
                    usage=dict(input_tokens=0, output_tokens=0, cost_microusd=0, model_calls=0),
                    receipt=dict(status='failed', request_id=request_id, attempts=[], budget_stop=error.code)) from error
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

    def recover(self, *, request_id, provider_raw, attempt, parameters):
        """Decode a captured response and reconcile its original reservation only."""
        from edara.llm.client import decode_chat_response
        from edara.llm.budget import BudgetReservation
        result = decode_chat_response(provider_raw,
            streaming=parameters.get('request_options', {}).get('stream') is True)
        usage = result.get('usage', {})
        attempts = []
        if self.ledger is not None:
            from .campaign_budget import CampaignLedger
            if isinstance(self.ledger, CampaignLedger):
                if self._request_binding is None or self._request_binding[0] != request_id:
                    raise ArtifactValidationError('Subject recovery lacks its frozen request binding.')
                self.ledger.check_request(attempt, request_id=request_id, request_sha256=self._request_binding[1])
            if not isinstance(attempt, Mapping) or not attempt.get('reservation_id'):
                raise ArtifactValidationError('Captured subject response lacks its billing reservation.')
            reservation = BudgetReservation(attempt['reservation_id'])
            current = self.ledger.attempt_record(reservation)
            if current['status'] in {'reserved', 'billing_uncertain'}:
                self.ledger.reconcile(reservation, response_model=result['model'],
                    prompt_tokens=usage['prompt_tokens'], completion_tokens=usage['completion_tokens'],
                    total_tokens=usage['total_tokens'])
                current = self.ledger.attempt_record(reservation)
            if current['status'] not in {'completed', 'estimated'}:
                raise ArtifactValidationError('Captured subject response billing is not reconciled.')
            attempts = [current]
        content = result['choices'][0]['message']['content']
        if not isinstance(content, str):
            raise ArtifactValidationError('Subject model content must be text.')
        return SubjectCallResult(provider_raw, content, {
            'input_tokens': usage.get('prompt_tokens', 0),
            'output_tokens': usage.get('completion_tokens', 0),
            'cost_microusd': sum(row['charged_cost_microusd'] for row in attempts),
            'model_calls': 1,
        }, {'status': 'completed', 'request_id': request_id, 'attempts': attempts})


def _identity(value, label):
    if not isinstance(value, Mapping) or set(value) != {'adapter_id', 'model_id', 'provider_endpoint_id'}:
        raise ArtifactValidationError(f'{label} identity is invalid.')
    if any(not isinstance(value[k], str) or not value[k].strip() for k in value):
        raise ArtifactValidationError(f'{label} identity is invalid.')
    return dict(value)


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


def _exact_fields(value, fields, label):
    if not isinstance(value, Mapping) or set(value) != set(fields):
        raise ArtifactValidationError(f'{label} fields differ.')
    return dict(value)


def _sha(value):
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ArtifactValidationError('Subject artifact hash is invalid.')
    return value


def _name(value):
    if (not isinstance(value, str) or not value or len(value) > 128
            or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_-' for c in value)):
        raise ArtifactValidationError('Subject sample identifier is invalid.')
    return value


def _text(value, *, empty=False):
    if not isinstance(value, str) or not empty and not value.strip() or len(value) > 200_000:
        raise ArtifactValidationError('Subject text is invalid.')
    return value


def _integer(value, minimum=0, maximum=65536):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ArtifactValidationError('Subject integer is invalid.')
    return value


def _unique_rows(value, key, label, maximum):
    if not isinstance(value, list) or not value or len(value) > maximum:
        raise ArtifactValidationError(f'Subject {label} are invalid.')
    names = [_name(row.get(key)) for row in value if isinstance(row, Mapping)]
    if len(names) != len(value) or len(set(names)) != len(names):
        raise ArtifactValidationError(f'Subject {label} identities are duplicated or invalid.')


def validate_collection_plan(value):
    from .prepared_subject_data import SUBJECT_SCHEMA, validate_subject_plan
    if isinstance(value, Mapping) and value.get('schema_version') == SUBJECT_SCHEMA:
        return validate_subject_plan(value)
    from .subject_schedule import SCHEMA, validate
    if isinstance(value, Mapping) and value.get('schema_version') == SCHEMA:
        return validate(value)
    fields = {'schema_version', 'protocol', 'prompt_template', 'materials', 'items',
              'conditions', 'agents', 'rounds', 'shared_initial_judgments',
              'random_parameters', 'repetitions', 'metrics', 'stop_conditions'}
    version_two = isinstance(value, Mapping) and value.get('schema_version') == SUBJECT_EXPERIMENT_SCHEMA_V2
    if version_two:
        fields |= {'response_fields'}
    value = _exact_fields(value, fields, 'Subject collection plan')
    if value['schema_version'] not in {SUBJECT_EXPERIMENT_SCHEMA, SUBJECT_EXPERIMENT_SCHEMA_V2} or value['protocol'] not in SUBJECT_PROTOCOLS:
        raise ArtifactValidationError('Subject collection protocol is invalid.')
    _text(value['prompt_template'])
    _integer(value['rounds'], 1, 16)
    _integer(value['repetitions'], 1, 64)
    if type(value['shared_initial_judgments']) is not bool:
        raise ArtifactValidationError('Shared initial judgments must be explicitly selected.')
    for field in ('materials', 'metrics', 'stop_conditions'):
        if not isinstance(value[field], list) or not value[field] or len(value[field]) > 256:
            raise ArtifactValidationError(f'Subject {field} are invalid.')
        for text in value[field]:
            _text(text)
    _unique_rows(value['items'], 'item_id', 'items', 256)
    for item in value['items']:
        _exact_fields(item, {'item_id', 'prompt', 'ground_truth'}, 'Subject item')
        _text(item['prompt'])
        canonical_sha256(item['ground_truth'])
    _unique_rows(value['agents'], 'agent_id', 'agents', 16)
    for agent in value['agents']:
        _exact_fields(agent, {'agent_id', 'port', 'role_prompt'}, 'Subject agent')
        _name(agent['port'])
        _text(agent['role_prompt'])
    _unique_rows(value['conditions'], 'condition_id', 'conditions', 64)
    known_agents = {agent['agent_id'] for agent in value['agents']}
    if version_two:
        response_fields = value['response_fields']
        if (not isinstance(response_fields, list) or not response_fields
                or any(not isinstance(name, str) for name in response_fields)
                or len(set(response_fields)) != len(response_fields)):
            raise ArtifactValidationError('Subject response_fields must be unique nonempty field names.')
        for name in response_fields:
            _name(name)
    for condition in value['conditions']:
        required = {'condition_id', 'instruction'} | ({'agent_ids'} if version_two else set())
        allowed = required | {'protocol', 'rounds'}
        if not required <= set(condition) or set(condition) - allowed:
            raise ArtifactValidationError('Subject condition fields differ.')
        if version_two:
            members = condition['agent_ids']
            if (not isinstance(members, list) or not members
                    or any(not isinstance(name, str) for name in members)
                    or len(set(members)) != len(members) or not set(members) <= known_agents):
                raise ArtifactValidationError(
                    f"Subject condition {condition['condition_id']}.agent_ids must be a unique nonempty subset of {sorted(known_agents)}.")
        _text(condition['instruction'])
        protocol = condition.get('protocol', value['protocol'])
        rounds = condition.get('rounds', value['rounds'])
        if protocol not in SUBJECT_PROTOCOLS or protocol == 'independent' and rounds != 1:
            raise ArtifactValidationError('Independent subjects require exactly one round.')
        _integer(rounds, 1, 16)
    parameters = _exact_fields(value['random_parameters'],
        {'temperature', 'max_tokens', 'json_mode', 'request_options'}, 'Subject parameters')
    if (type(parameters['temperature']) not in {int, float} or not 0 <= parameters['temperature'] <= 2
            or type(parameters['json_mode']) is not bool or not isinstance(parameters['request_options'], Mapping)):
        raise ArtifactValidationError('Subject parameters are invalid.')
    _integer(parameters['max_tokens'], 1, 131072)
    if set(parameters['request_options']) & {'model', 'messages', 'api_key', 'authorization', 'headers', 'base_url'}:
        raise ArtifactValidationError('Subject request options cannot override identity or credentials.')
    canonical_sha256(parameters)
    return value


def validate_collection_request(value):
    fields = {'schema_version', 'request_id', 'source_state_ref', 'execution_card_sha256',
              'item_id', 'condition_id', 'replicate', 'agent_id', 'round', 'port',
              'model_identity', 'messages', 'parameters'}
    value = _exact_fields(value, fields, 'Subject collection request')
    from .store_v2 import StateRef
    if value['schema_version'] != COLLECTION_REQUEST_SCHEMA:
        raise ArtifactValidationError('Subject collection request schema differs.')
    StateRef.parse(value['source_state_ref'])
    _sha(value['execution_card_sha256'])
    for field in ('item_id', 'condition_id', 'agent_id', 'port'):
        _name(value[field])
    _integer(value['replicate'], 0, 63)
    _integer(value['round'], 0, 15)
    _identity(value['model_identity'], 'Subject request')
    if not isinstance(value['messages'], list) or not value['messages']:
        raise ArtifactValidationError('Subject request messages are missing.')
    for message in value['messages']:
        _exact_fields(message, {'role', 'content'}, 'Subject message')
        if message['role'] not in {'system', 'user', 'assistant'}:
            raise ArtifactValidationError('Subject message role is invalid.')
        _text(message['content'])
    if not isinstance(value['parameters'], Mapping):
        raise ArtifactValidationError('Subject request parameters are invalid.')
    identity = {key: item for key, item in value.items() if key not in {'request_id', 'source_state_ref'}}
    if value['request_id'] != 'subject-request-' + canonical_sha256(identity):
        raise ArtifactValidationError('Subject request differs from its stable sample identity.')
    return value


def build_collection_request(**fields):
    body = dict(schema_version=COLLECTION_REQUEST_SCHEMA, **fields)
    identity = {key: value for key, value in body.items() if key != 'source_state_ref'}
    return validate_collection_request(dict(body, request_id='subject-request-' + canonical_sha256(identity)))


def _subject_usage(value):
    value = _exact_fields(value, {'input_tokens', 'output_tokens', 'cost_microusd', 'model_calls'}, 'Subject usage')
    for amount in value.values():
        _integer(amount, 0, 10**18)
    if value['model_calls'] not in {0, 1}:
        raise ArtifactValidationError('Subject response represents more than one call.')
    return value


def validate_collection_response(value):
    fields = {'schema_version', 'response_id', 'request_sha256', 'provider_raw_sha256',
              'model_content_sha256', 'status', 'error', 'usage', 'receipt'}
    value = _exact_fields(value, fields, 'Subject collection response')
    if value['schema_version'] != COLLECTION_RESPONSE_SCHEMA or value['status'] not in {'completed', 'failed', 'uncertain'}:
        raise ArtifactValidationError('Subject response schema or status differs.')
    _sha(value['request_sha256'])
    for field in ('provider_raw_sha256', 'model_content_sha256'):
        if value[field] is not None:
            _sha(value[field])
    if value['status'] == 'completed':
        if any(value[field] is None for field in ('provider_raw_sha256', 'model_content_sha256', 'usage')) or value['error'] is not None:
            raise ArtifactValidationError('Completed subject response lacks content or usage.')
    elif not isinstance(value['error'], str) or not value['error']:
        raise ArtifactValidationError('Subject failure requires a recorded reason.')
    if value['usage'] is not None:
        _subject_usage(value['usage'])
    if not isinstance(value['receipt'], Mapping):
        raise ArtifactValidationError('Subject receipt is invalid.')
    body = {key: item for key, item in value.items() if key != 'response_id'}
    if value['response_id'] != 'subject-response-' + canonical_sha256(body):
        raise ArtifactValidationError('Subject response content identity differs.')
    return value


def validate_subject_collection(value):
    from .store_v2 import StateRef
    fields = {'schema_version', 'collection_id', 'source_state_ref', 'execution_card_sha256',
              'protocol', 'items', 'conditions', 'agents', 'rounds', 'repetitions',
              'shared_initial_judgments', 'responses', 'coverage_sha256', 'status', 'usage', 'created_at'}
    value = _exact_fields(value, fields, 'Subject collection')
    if value['schema_version'] != COLLECTION_SCHEMA or value['status'] not in {'complete', 'incomplete'}:
        raise ArtifactValidationError('Subject collection schema or status differs.')
    StateRef.parse(value['source_state_ref'])
    _sha(value['execution_card_sha256'])
    _sha(value['coverage_sha256'])
    if value['protocol'] not in SUBJECT_PROTOCOLS or type(value['shared_initial_judgments']) is not bool:
        raise ArtifactValidationError('Subject collection protocol is invalid.')
    _integer(value['rounds'], 1, 16)
    _integer(value['repetitions'], 1, 64)
    _unique_rows(value['items'], 'item_id', 'items', 256)
    _unique_rows(value['conditions'], 'condition_id', 'conditions', 64)
    _unique_rows(value['agents'], 'agent_id', 'agents', 16)
    if not isinstance(value['responses'], list):
        raise ArtifactValidationError('Subject collection responses are invalid.')
    row_fields = {'item_id', 'condition_id', 'replicate', 'agent_id', 'round', 'port',
                  'request_sha256', 'response_sha256', 'provider_raw_sha256', 'model_content_sha256', 'status'}
    for row in value['responses']:
        _exact_fields(row, row_fields, 'Subject collected response')
        for field in ('item_id', 'condition_id', 'agent_id', 'port'):
            _name(row[field])
        _integer(row['replicate'], 0, 63)
        _integer(row['round'], 0, 15)
        if row['status'] not in {'completed', 'failed', 'uncertain', 'blocked'}:
            raise ArtifactValidationError('Subject collected status is invalid.')
        for field in ('request_sha256', 'response_sha256', 'provider_raw_sha256', 'model_content_sha256'):
            if row[field] is not None:
                _sha(row[field])
        if row['status'] == 'completed' and any(row[field] is None for field in (
                'request_sha256', 'response_sha256', 'provider_raw_sha256', 'model_content_sha256')):
            raise ArtifactValidationError('Completed collection row lacks saved response content.')
        if row['status'] == 'blocked' and any(row[field] is not None for field in (
                'request_sha256', 'response_sha256', 'provider_raw_sha256', 'model_content_sha256')):
            raise ArtifactValidationError('Blocked collection row cannot contain a response.')
    from .subject_api_analysis import check_collection_coverage
    for condition in value['conditions']:
        if condition.get('protocol') not in SUBJECT_PROTOCOLS:
            raise ArtifactValidationError('Subject collection condition protocol is invalid.')
        _integer(condition.get('rounds'), 1, 16)
        if 'agent_ids' in condition:
            members = condition['agent_ids']
            known = {row['agent_id'] for row in value['agents']}
            if (not isinstance(members, list) or not members
                    or any(not isinstance(name, str) for name in members)
                    or len(set(members)) != len(members) or not set(members) <= known):
                raise ArtifactValidationError('Subject collection condition agent_ids are invalid.')
    coverage = check_collection_coverage(value['responses'],
        items=[row['item_id'] for row in value['items']], conditions=value['conditions'],
        agents=[row['agent_id'] for row in value['agents']], repetitions=value['repetitions'])
    if (value['status'] == 'complete') != coverage['complete']:
        raise ArtifactValidationError('Subject collection status differs from its sample coverage.')
    if value['coverage_sha256'] != canonical_sha256(coverage):
        raise ArtifactValidationError('Subject collection coverage report differs from its samples.')
    usage = _exact_fields(value['usage'], {'input_tokens', 'output_tokens', 'cost_microusd',
                                         'model_calls', 'unknown_usage_calls'}, 'Subject collection usage')
    for amount in usage.values():
        _integer(amount, 0, 10**18)
    _text(value['created_at'])
    body = {key: item for key, item in value.items() if key != 'collection_id'}
    if value['collection_id'] != 'subject-collection-' + canonical_sha256(body):
        raise ArtifactValidationError('Subject collection identity differs.')
    return value


def validate_subject_call(value):
    from .store_v2 import ObjectRef, StateRef
    fields = {'schema_version', 'request_id', 'prepared_state_ref', 'request_ref', 'phase',
              'provider_raw_ref', 'reservation', 'response_ref'}
    value = _exact_fields(value, fields, 'Subject call')
    if value['schema_version'] != SUBJECT_CALL_SCHEMA or value['phase'] not in {'prepared', 'dispatched', 'captured', 'received'}:
        raise ArtifactValidationError('Subject call phase is invalid.')
    StateRef.parse(value['prepared_state_ref'])
    request_ref = ObjectRef.parse(value['request_ref'])
    if request_ref.object_schema != COLLECTION_REQUEST_SCHEMA:
        raise ArtifactValidationError('Subject call request reference differs.')
    if value['provider_raw_ref'] is not None:
        raw_ref = ObjectRef.parse(value['provider_raw_ref'])
        if raw_ref.kind != 'experiment_file':
            raise ArtifactValidationError('Subject provider bytes reference differs.')
    if value['phase'] == 'captured' and value['provider_raw_ref'] is None:
        raise ArtifactValidationError('Captured subject response requires raw bytes.')
    if value['phase'] in {'prepared', 'dispatched'} and (value['provider_raw_ref'] is not None or value['reservation'] is not None):
        raise ArtifactValidationError('Undelivered subject call cannot contain a response.')
    if (value['phase'] == 'received') != (value['response_ref'] is not None):
        raise ArtifactValidationError('Subject response reference differs from its phase.')
    if value['response_ref'] is not None and ObjectRef.parse(value['response_ref']).object_schema != COLLECTION_RESPONSE_SCHEMA:
        raise ArtifactValidationError('Subject response reference schema differs.')
    if value['reservation'] is not None and not isinstance(value['reservation'], Mapping):
        raise ArtifactValidationError('Subject reservation is invalid.')
    return value


def validate_subject_call_transition(view, batch):
    from .store_v2 import ObjectRef, StateStoreError
    updates = [row for row in batch.updates if row.collection == 'subject_calls']
    if not updates:
        if any(row.collection in {'subject_requests', 'subject_responses'} for row in batch.updates):
            raise StateStoreError('Subject request and response bindings require their lifecycle event.')
        return
    if len(updates) != 1:
        raise StateStoreError('Subject call transition must save exactly one lifecycle event.')
    update = updates[0]
    new = validate_subject_call(view.read_object(update.value))
    request = validate_collection_request(view.read_object(ObjectRef.parse(new['request_ref'])))
    old = view.get('subject_calls', update.key)
    expected = {('subject_calls', update.key): update.value}
    for field, collection in (('request_ref', 'subject_requests'), ('response_ref', 'subject_responses')):
        if new[field] is None:
            continue
        reference = ObjectRef.parse(new[field])
        existing = view.reference(collection, update.key)
        if existing is None:
            expected[(collection, update.key)] = reference
        elif existing != reference:
            raise StateStoreError('Subject request or response cannot replace its fixed binding.')
    if {(row.collection, row.key): row.value for row in batch.updates} != expected:
        raise StateStoreError('Subject lifecycle event has unexpected request or response bindings.')
    if update.key != request['request_id'] or new['request_id'] != update.key:
        raise StateStoreError('Subject call is not bound to its stable request identity.')
    if old is None:
        if new['phase'] != 'prepared' or new['prepared_state_ref'] != view.state_ref.as_dict():
            raise StateStoreError('Subject call must first bind its preparation state.')
    else:
        if any(old[field] != new[field] for field in ('request_id', 'prepared_state_ref', 'request_ref')):
            raise StateStoreError('Prepared subject request cannot change.')
        allowed = {'prepared': {'dispatched'}, 'dispatched': {'captured', 'received'},
                   'captured': {'received'}, 'received': set()}
        if new['phase'] not in allowed[old['phase']]:
            raise StateStoreError('Subject call cannot repeat or reverse a lifecycle boundary.')
        if old['phase'] == 'captured' and (new['provider_raw_ref'] != old['provider_raw_ref'] or new['reservation'] != old['reservation']):
            raise StateStoreError('Captured subject bytes and reservation are immutable.')
    if new['provider_raw_ref'] is not None:
        view.read_blob(ObjectRef.parse(new['provider_raw_ref']))
    if new['phase'] == 'received':
        response = validate_collection_response(view.read_object(ObjectRef.parse(new['response_ref'])))
        if response['request_sha256'] != ObjectRef.parse(new['request_ref']).sha256:
            raise StateStoreError('Subject response belongs to another request.')
        raw_sha = None if new['provider_raw_ref'] is None else ObjectRef.parse(new['provider_raw_ref']).sha256
        if response['provider_raw_sha256'] != raw_sha:
            raise StateStoreError('Subject response raw bytes differ from its captured bytes.')
        if response['model_content_sha256'] is not None:
            content_refs = [ref for ref in batch.audit_refs if ref.sha256 == response['model_content_sha256']]
            if len(content_refs) != 1:
                raise StateStoreError('Subject response lacks its saved model content.')
            view.read_blob(content_refs[0]).decode('utf-8')


class SubjectCallJournal:
    """Per-sample delivery state in the same append-only StateStore as the run."""

    def __init__(self, workspace):
        from .store_v2 import StateStoreError
        self.workspace, self.store = workspace, workspace.store
        if validate_subject_call_transition not in self.store._validators.values():
            raise StateStoreError('The run lacks its subject-call transition validator.')

    def _save(self, value, refs=()):
        from .store_v2 import CommitBatch, ObjectRef, StateUpdate
        ref = self.store.put_object('research_artifact', value)
        refs = tuple(dict.fromkeys((*refs, *(ObjectRef.parse(value[field])
            for field in ('request_ref', 'provider_raw_ref', 'response_ref') if value[field] is not None))))
        updates = [StateUpdate('subject_calls', value['request_id'], ref)]
        for field, collection in (('request_ref', 'subject_requests'), ('response_ref', 'subject_responses')):
            if value[field] is not None and self.store.view().reference(collection, value['request_id']) is None:
                updates.append(StateUpdate(collection, value['request_id'], ObjectRef.parse(value[field])))
        self.store.commit(self.store.head(), CommitBatch(
            tuple(updates), refs,
            reason='subject_call_' + value['phase']))
        return value

    def prepare(self, request):
        from .store_v2 import ObjectRef, StateStoreError
        request = validate_collection_request(request)
        if not state_ref_is_ancestor(self.store, request['source_state_ref'], self.store.head().as_dict()):
            raise StateStoreError('Subject request source is outside the current run lineage.')
        old = self.store.view().get('subject_calls', request['request_id'])
        if old is not None:
            previous = self.store.read_object(ObjectRef.parse(old['request_ref']))
            if any(previous[key] != request[key] for key in request if key != 'source_state_ref'):
                raise StateStoreError('Stable subject sample was rebound to different inputs.')
            return old
        ref = self.store.put_object('research_artifact', request)
        return self._save(dict(schema_version=SUBJECT_CALL_SCHEMA, request_id=request['request_id'],
            prepared_state_ref=self.store.head().as_dict(), request_ref=ref.as_dict(),
            phase='prepared', provider_raw_ref=None, reservation=None, response_ref=None), (ref,))

    def dispatch(self, record):
        from .cooperative_pause import check_pause
        check_pause()
        from .call_journal import CallOutcomeUnknown
        if record['phase'] != 'prepared':
            raise CallOutcomeUnknown('Subject delivery is uncertain; do not resend the sample.')
        return self._save(dict(record, phase='dispatched'))

    def capture(self, record, raw, reservation):
        from .store_v2 import ObjectRef, StateStoreError
        current = self.store.view().get('subject_calls', record['request_id'])
        if current['phase'] == 'captured':
            if self.store.read_blob(ObjectRef.parse(current['provider_raw_ref'])) != raw or current['reservation'] != reservation:
                raise StateStoreError('Captured subject response cannot be replaced.')
            return current
        ref = self.workspace.write_bytes(raw, suffix='experiment')
        return self._save(dict(current, phase='captured', provider_raw_ref=ref,
                               reservation=reservation), (ObjectRef.parse(ref),))

    def receive(self, record, *, result=None, failure=None):
        from .store_v2 import ObjectRef, StateStoreError
        current = self.store.view().get('subject_calls', record['request_id'])
        if current['phase'] == 'received':
            return current
        raw = result.provider_raw if result is not None else getattr(failure, 'raw_response', None)
        if raw is not None and current['phase'] == 'captured' and raw != self.store.read_blob(
                ObjectRef.parse(current['provider_raw_ref'])):
            raise StateStoreError('Received subject bytes differ from the captured response.')
        if raw is not None and current['phase'] == 'dispatched':
            current = self.capture(current, raw, None)
        content_ref = (None if result is None else self.workspace.write_bytes(
            result.model_content.encode('utf-8'), suffix='experiment'))
        body = dict(schema_version=COLLECTION_RESPONSE_SCHEMA,
            request_sha256=current['request_ref']['sha256'],
            provider_raw_sha256=None if current['provider_raw_ref'] is None else current['provider_raw_ref']['sha256'],
            model_content_sha256=None if content_ref is None else content_ref['sha256'],
            status='completed' if result is not None else getattr(failure, 'status', 'uncertain'),
            error=None if result is not None else str(failure),
            usage=dict(result.usage) if result is not None else (None if failure is None or not getattr(failure, 'usage', None) else dict(failure.usage)),
            receipt=dict(result.receipt) if result is not None else dict(getattr(failure, 'receipt', {})))
        response = dict(body, response_id='subject-response-' + canonical_sha256(body))
        ref = self.store.put_object('research_artifact', response)
        refs = (ref,) if content_ref is None else (ref, ObjectRef.parse(content_ref))
        return self._save(dict(current, phase='received', response_ref=ref.as_dict()), refs)


from .store_v2 import ObjectCodec
from .subject_api_analysis import COLLECTION_COVERAGE_SCHEMA, validate_collection_coverage

SUBJECT_CODECS = tuple(ObjectCodec('research_artifact', schema, validate, 'artifact_json')
    for schema, validate in (
        (COLLECTION_REQUEST_SCHEMA, validate_collection_request),
        (COLLECTION_RESPONSE_SCHEMA, validate_collection_response),
        (COLLECTION_SCHEMA, validate_subject_collection),
        (SUBJECT_CALL_SCHEMA, validate_subject_call),
        (COLLECTION_COVERAGE_SCHEMA, validate_collection_coverage),
    ))
