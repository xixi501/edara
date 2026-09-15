"""A bounded Skill for model-under-test calls, separate from research roles."""
from __future__ import annotations

from typing import Mapping

from edara.errors import ArtifactValidationError
from .skill_contracts import build_skill_spec, build_skill_result, validate_skill_invocation
from .subject_api import RESPONSE_SCHEMA, SubjectCallFailure, SubjectModelPort, state_ref_is_ancestor, validate_request, validate_response
from .skill_contracts import canonical_sha256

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
