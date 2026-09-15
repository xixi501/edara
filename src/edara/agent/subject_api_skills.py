"""A bounded Skill for model-under-test calls, separate from research roles."""
from __future__ import annotations

import json
from typing import Mapping

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .experiment_cycle import (
    EXPERIMENT_ATTEMPT_SCHEMA,
    EXPERIMENT_RESULT_SCHEMA,
)
from .skill_contracts import build_skill_spec, build_skill_result, validate_skill_invocation
from .subject_api import (
    RESPONSE_SCHEMA,
    SubjectCallFailure,
    SubjectModelPort,
    build_request,
    state_ref_is_ancestor,
    validate_request,
    validate_response,
)
from .skill_contracts import canonical_sha256
from .store_v2 import StateRef

CAPABILITY = 'experiment.subject_api.run'


class SubjectAPIExperimentSkill:
    adapter_mode = 'live_subject_api'

    def __init__(self, workspace, port: SubjectModelPort):
        self.workspace, self.port = workspace, port
        self._spec = build_skill_spec(
            skill_id='skill.experiment.subject-api', skill_version='v1', capability_id=CAPABILITY,
            input_schema={'request_sha256': 'sha256'},
            output_schema={'response_sha256': 'sha256'},
            required_permissions=['subject_api', 'filesystem_read', 'filesystem_write'],
            evidence_requirement='independent_evaluator',
            failure_classes=['environment_failure', 'budget_exhausted', 'harness_failure', 'interrupted'],
            idempotency='content_hash', compensation_action=None)

    @property
    def skill_spec(self):
        return dict(self._spec)

    def execute(self, invocation: Mapping[str, object]):
        call = validate_skill_invocation(invocation, skill_spec=self._spec)
        request = validate_request(self.workspace.read_json(call['inputs']['request_sha256']))
        if not state_ref_is_ancestor(self.workspace.store, request['source_state_ref'], call['source_state_ref']):
            raise ArtifactValidationError('Subject API request is not bound to the current fixed state lineage.')
        identity_for = getattr(self.port, 'identity_for', None)
        expected_identity = (
            identity_for(request['port'])
            if identity_for is not None and request.get('port') is not None
            else getattr(self.port, 'identity', {})
        )
        if request['model'] != expected_identity.get('model_id'):
            raise ArtifactValidationError('Subject API request model differs from the injected port identity.')
        raw = None
        status, error = 'completed', None
        try:
            provider_call = dict(
                request_id=request['request_id'],
                model=request['model'],
                messages=request['messages'],
                parameters=request['parameters'],
            )
            if request.get('port') is not None:
                provider_call['port_name'] = request['port']
            raw, usage, receipt = self.port.invoke(**provider_call)
            if not isinstance(raw, bytes) or not raw:
                raise ArtifactValidationError('Subject API returned no raw response bytes.')
            if not isinstance(usage, Mapping) or set(usage) != {'input_tokens', 'output_tokens', 'cost_microusd', 'model_calls'}:
                raise ArtifactValidationError('Subject API port usage fields differ.')
            usage = {key: int(usage[key]) for key in usage}
            if any(value < 0 for value in usage.values()) or usage['model_calls'] != 1:
                raise ArtifactValidationError('Subject API port usage is invalid.')
            if not isinstance(receipt, Mapping):
                raise ArtifactValidationError('Subject API port receipt is invalid.')
        except SubjectCallFailure as exc:
            status, error = exc.status, str(exc)
            raw, usage, receipt = exc.raw_response, exc.usage, exc.receipt
        if raw is not None and (not isinstance(raw, bytes) or not raw):
            raise ArtifactValidationError('Subject API raw response must be nonempty bytes when present.')
        raw_ref = None if raw is None else self.workspace.write_bytes(raw, suffix='txt')
        response_body = dict(schema_version=RESPONSE_SCHEMA, source_state_ref=call['source_state_ref'],
            request_sha256=call['inputs']['request_sha256'],
            model_identity=dict(expected_identity), raw_response_sha256=None if raw_ref is None else raw_ref['sha256'], usage=usage,
            receipt=dict(receipt), status=status, error=error)
        response_body['response_id'] = 'subject-response-' + canonical_sha256(response_body)
        response = validate_response(response_body)
        response_ref = self.workspace.write_json(response)
        # The Skill execution itself completed and the receipt is durable even
        # when the provider outcome is failed/uncertain.  Keep the response
        # artifact available for recovery; the embedded response status, not a
        # fabricated scientific result, carries that distinction.
        return build_skill_result(skill_spec=self._spec, invocation=call, status='completed',
            outcome='not_assessed' if status == 'completed' else 'inconclusive', failure_class=None,
            reason_code='subject_response_saved' if status == 'completed' else f'subject_response_{status}',
            outputs={'response_sha256': response_ref['sha256']},
            output_artifact_sha256=[response_ref['sha256'], *([] if raw_ref is None else [raw_ref['sha256']])],
            usage={'cost_microusd': usage['cost_microusd'], 'executor_calls': 1,
                   'model_calls': usage['model_calls'], 'network_requests': 1}, created_at=call['created_at'])


class SubjectAPIBatchExperimentSkill:
    """Execute one frozen subject-API execution card as the Harness.

    Credentials remain in the injected port. This Skill writes every raw
    response and parsed response as an artifact and returns the existing
    experiment-result contract so the ordinary independent result review can
    consume it.
    """

    adapter_mode = 'live_subject_api_batch'

    def __init__(self, workspace, port: SubjectModelPort):
        self.workspace, self.port = workspace, port
        self._spec = build_skill_spec(
            skill_id='skill.experiment.subject-api-batch',
            skill_version='v1',
            capability_id=CAPABILITY,
            input_schema={'execution_card_sha256': 'sha256'},
            output_schema={'experiment_result_sha256': 'sha256'},
            required_permissions=['subject_api', 'filesystem_read', 'filesystem_write'],
            evidence_requirement='independent_evaluator',
            failure_classes=['budget_exhausted', 'harness_failure', 'interrupted'],
            idempotency='content_hash',
            compensation_action=None,
        )

    @property
    def skill_spec(self):
        return dict(self._spec)

    def _identity(self, port_name):
        if hasattr(self.port, 'identity_for'):
            return self.port.identity_for(port_name), True
        identity = dict(getattr(self.port, 'identity', {}))
        if port_name != 'default':
            raise ArtifactValidationError('Legacy subject port requires port=default.')
        return identity, False

    def execute(self, invocation: Mapping[str, object]):
        call = validate_skill_invocation(invocation, skill_spec=self._spec)
        from .proposal_contracts import validate_complete_execution_card

        card_sha = str(call['inputs']['execution_card_sha256'])
        card = validate_complete_execution_card(self.workspace.read_json(card_sha))
        if card.get('execution_target') != 'subject_api':
            raise ArtifactValidationError('Subject API batch requires a subject_api execution card.')
        section = card['subject_api']
        identity, dispatches_port = self._identity(section['port'])
        source = StateRef.parse(call['source_state_ref']).as_dict()
        condition_records = []
        measurements = []
        missing = []
        response_refs = []
        output_files = []
        total_cost = 0
        total_input = 0
        total_output = 0
        total_calls = 0
        completed = True

        for condition in section['conditions']:
            for replicate in range(section['repetitions']):
                request = build_request(
                    source_state_ref=source,
                    port=section['port'],
                    model=identity['model_id'],
                    messages=[
                        {'role': 'system', 'content': section['prompt_template']},
                        {'role': 'user', 'content': canonical_json_bytes({
                            'materials': section['materials'],
                            'condition': condition,
                            'replicate': replicate,
                            'random_parameters': section['random_parameters'],
                        }).decode().strip()},
                    ],
                    parameters=section['random_parameters'],
                    purpose='frozen subject experiment: ' + card_sha,
                    execution_card_sha256=card_sha,
                    condition_id=condition['condition_id'],
                    replicate=replicate,
                )
                request_ref = self.workspace.write_json(request)
                raw = None
                status = 'completed'
                error = None
                usage = {'input_tokens': 0, 'output_tokens': 0, 'cost_microusd': 0, 'model_calls': 1}
                receipt = {}
                try:
                    kwargs = {
                        'request_id': request['request_id'],
                        'model': request['model'],
                        'messages': request['messages'],
                        'parameters': request['parameters'],
                    }
                    if dispatches_port:
                        kwargs['port_name'] = section['port']
                    raw, usage, receipt = self.port.invoke(**kwargs)
                except SubjectCallFailure as exc:
                    status = exc.status
                    error = str(exc)
                    raw = exc.raw_response
                    usage = dict(exc.usage)
                    receipt = dict(exc.receipt)
                raw_ref = None if raw is None else self.workspace.write_bytes(raw, suffix='txt')
                response_body = {
                    'schema_version': RESPONSE_SCHEMA,
                    'source_state_ref': call['source_state_ref'],
                    'request_sha256': request_ref['sha256'],
                    'model_identity': identity,
                    'raw_response_sha256': None if raw_ref is None else raw_ref['sha256'],
                    'usage': dict(usage),
                    'receipt': dict(receipt),
                    'status': status,
                    'error': error,
                }
                response = validate_response({
                    **response_body,
                    'response_id': 'subject-response-' + canonical_sha256(response_body),
                })
                response_ref = self.workspace.write_json(response)
                response_refs.extend([request_ref, response_ref])
                if raw_ref is not None:
                    response_refs.append(raw_ref)
                output_files.extend([
                    {'path': f'subject-api/{condition["condition_id"]}/{replicate}/request.json',
                     'sha256': request_ref['sha256'], 'size_bytes': request_ref['size_bytes']},
                    {'path': f'subject-api/{condition["condition_id"]}/{replicate}/response.json',
                     'sha256': response_ref['sha256'], 'size_bytes': response_ref['size_bytes']},
                ])
                if raw_ref is not None:
                    output_files.append({
                        'path': f'subject-api/{condition["condition_id"]}/{replicate}/raw.txt',
                        'sha256': raw_ref['sha256'],
                        'size_bytes': raw_ref['size_bytes'],
                    })
                total_cost += int(usage.get('cost_microusd', 0))
                total_input += int(usage.get('input_tokens', 0))
                total_output += int(usage.get('output_tokens', 0))
                total_calls += int(usage.get('model_calls', 0))
                if status != 'completed':
                    completed = False
                    missing.append(
                        f'subject-api/{condition["condition_id"]}/{replicate}:{status}'
                    )
                if raw is not None:
                    try:
                        payload = json.loads(raw.decode('utf-8'))
                    except (UnicodeDecodeError, ValueError):
                        payload = None
                    if isinstance(payload, Mapping):
                        for metric in section['metrics']:
                            value = payload.get(metric)
                            if isinstance(value, (int, float)) and not isinstance(value, bool):
                                measurements.append({
                                    'metric': metric,
                                    'value': value,
                                    'unit': 'response',
                                    'source_file': (
                                        f'subject-api/{condition["condition_id"]}/{replicate}/raw.txt'
                                    ),
                                })
                condition_records.append({
                    'condition_id': condition['condition_id'],
                    'replicate': replicate,
                    'request_sha256': request_ref['sha256'],
                    'response_sha256': response_ref['sha256'],
                    'status': status,
                })

        stdout = canonical_json_bytes({
            'status': 'completed' if completed else 'incomplete',
            'condition_records': condition_records,
        })
        stderr = b'no subprocess stderr; subject API calls are recorded as response artifacts\n'
        stdout_ref = self.workspace.write_bytes(stdout, suffix='txt')
        stderr_ref = self.workspace.write_bytes(stderr, suffix='txt')
        attempt_body = {
            'schema_version': EXPERIMENT_ATTEMPT_SCHEMA,
            'source_state_ref': call['source_state_ref'],
            'implementation_sha256': card_sha,
            'implementation_review_sha256': card_sha,
            'execution_card_sha256': card_sha,
            'command': ['subject-api', section['port'], card_sha],
            'started_at': call['created_at'],
            'finished_at': call['created_at'],
            'exit_code': 0 if completed else 1,
            'status': 'succeeded' if completed else 'failed',
            'stdout_sha256': stdout_ref['sha256'],
            'stderr_sha256': stderr_ref['sha256'],
            'output_files': output_files,
            'peak_memory_bytes': None,
        }
        attempt = {
            **attempt_body,
            'attempt_id': 'experiment-attempt-' + canonical_sha256(attempt_body),
        }
        attempt_ref = self.workspace.write_json(attempt)
        result_body = {
            'schema_version': EXPERIMENT_RESULT_SCHEMA,
            'source_state_ref': call['source_state_ref'],
            'attempt_sha256': attempt_ref['sha256'],
            'execution_card_sha256': card_sha,
            'status': 'complete' if completed else 'incomplete',
            'measurements': measurements,
            'missing_artifacts': sorted(set(missing)),
            'created_at': call['created_at'],
        }
        result = {
            **result_body,
            'result_id': 'experiment-result-' + canonical_sha256(result_body),
        }
        result_ref = self.workspace.write_json(result)
        artifacts = [result_ref['sha256'], attempt_ref['sha256'], stdout_ref['sha256'],
                     stderr_ref['sha256'], *[ref['sha256'] for ref in response_refs]]
        return build_skill_result(
            skill_spec=self._spec,
            invocation=call,
            status='completed',
            outcome='positive' if completed and measurements else 'inconclusive',
            failure_class=None,
            reason_code='subject_api_experiment_recorded',
            outputs={'experiment_result_sha256': result_ref['sha256']},
            output_artifact_sha256=sorted(set(artifacts)),
            usage={
                'cost_microusd': total_cost,
                'executor_calls': 1,
                'model_calls': total_calls,
                'network_requests': total_calls,
            },
            created_at=call['created_at'],
        )
