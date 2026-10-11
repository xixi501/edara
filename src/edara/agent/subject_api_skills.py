"""A bounded Skill for model-under-test calls, separate from research roles."""
from __future__ import annotations

from typing import Mapping

from edara.errors import ArtifactValidationError
from .api_analysis import validate_plan as validate_analysis_plan
from .contracts import canonical_json_bytes
from .skill_contracts import build_skill_spec, build_skill_result, validate_skill_invocation
from .subject_api import (
    COLLECTION_SCHEMA, SubjectCallJournal, SubjectCallResult,
    build_collection_request, validate_collection_plan,
    SubjectCallFailure,
    SubjectModelPort,
)
from .skill_contracts import canonical_sha256
from .store_v2 import ObjectRef, StateStoreError
from .subject_api_analysis import check_collection_coverage

CAPABILITY = 'experiment.subject_api.run'


def subject_execution_usage(view, invocation, collection, *, execution_card):
    """Bind charges to the original invocation, including delivery recovered later."""
    if (collection['source_state_ref'] != invocation['source_state_ref']
            or collection['execution_card_sha256'] != invocation['inputs']['execution_card_sha256']):
        raise StateStoreError('Subject collection differs from its execution inputs.')
    from .proposal_contracts import validate_complete_execution_card
    card = validate_complete_execution_card(execution_card)
    from .prepared_subject_data import admit_card
    admit_card(view, card)
    if canonical_sha256(card) != invocation['inputs']['execution_card_sha256']:
        raise StateStoreError('Subject audit lacks its exact frozen execution card.')
    from .subject_api import validate_collection_plan as validate_frozen_collection
    plan = validate_frozen_collection(card['subject_api'])
    from .subject_schedule import SCHEMAS as SCHEDULE_SCHEMAS
    scheduled = plan['schema_version'] in SCHEDULE_SCHEMAS
    conditions = [dict(row, protocol=row.get('protocol', plan['protocol']),
                       rounds=row.get('rounds', plan['rounds'])) for row in plan['conditions']]
    for field in ('protocol', 'items', 'conditions', 'agents', 'rounds', 'repetitions', 'shared_initial_judgments'):
        expected = conditions if field == 'conditions' else plan[field]
        if collection[field] != expected:
            raise StateStoreError('Subject collection differs from its frozen execution card: ' + field)
    journal = {}
    owned = set()
    observed = {row['request_sha256'] for row in collection['responses'] if row['status'] != 'blocked'}
    for _, ref in view.references('subject_calls'):
        record = view.read_object(ref)
        digest = record['request_ref']['sha256']
        if (digest not in observed and record['prepared_state_ref']['sequence']
                < invocation['source_state_ref']['sequence']):
            continue
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        if request['execution_card_sha256'] != collection['execution_card_sha256']:
            continue
        journal[digest] = (record, request)
        if request['source_state_ref'] == invocation['source_state_ref']:
            owned.add(digest)
    responses = {}
    for row in collection['responses']:
        if row['status'] == 'blocked':
            continue
        digest = row['request_sha256']
        if digest not in journal:
            raise StateStoreError('Subject observation lacks its durable call journal.')
        record, request = journal[digest]
        if (not scheduled and request['parameters'] != plan['random_parameters']
                or request['messages'][0] != {'role': 'system', 'content': plan['prompt_template']}):
            raise StateStoreError('Subject request parameters differ from the frozen execution card.')
        if record['phase'] != 'received' or record['response_ref']['sha256'] != row['response_sha256']:
            raise StateStoreError('Subject observation differs from its received response.')
        response = view.read_object(ObjectRef.parse(record['response_ref']))
        if (response['request_sha256'] != digest
                or any(response[field] != row[field] for field in (
                    'status', 'provider_raw_sha256', 'model_content_sha256'))
                or any(request[field] != row[field] for field in (
                    'item_id', 'replicate', 'agent_id', 'round', 'port'))
                or (not scheduled and request['condition_id'] != ('shared-initial' if collection['shared_initial_judgments']
                    and row['round'] == 0 else row['condition_id']))):
            raise StateStoreError('Subject observation differs from its saved sample identity.')
        responses[digest] = response
    if owned - responses.keys():
        raise StateStoreError('Subject execution omits a call prepared for this invocation.')
    if scheduled:
        from .subject_schedule import audit_requests
        audit_requests(view,plan,collection,journal)
    totals = {field: sum((response['usage'] or {}).get(field, 0) for response in responses.values())
              for field in ('input_tokens', 'output_tokens', 'cost_microusd', 'model_calls')}
    totals['unknown_usage_calls'] = sum(response['usage'] is None for response in responses.values())
    if collection['usage'] != totals:
        raise StateStoreError('Subject collection usage differs from its saved responses.')
    coverage = check_collection_coverage(collection['responses'],
        items=[row['item_id'] for row in plan['items']], conditions=conditions,
        agents=[row['agent_id'] for row in plan['agents']], repetitions=plan['repetitions'])
    if (collection['coverage_sha256'] != canonical_sha256(coverage)
            or (collection['status'] == 'complete') != coverage['complete']):
        raise StateStoreError('Subject coverage differs from its frozen execution card.')
    return dict(executor_calls=1, network_requests=len(owned),
        model_calls=sum((responses[digest]['usage'] or {}).get('model_calls', 1) for digest in owned),
        cost_microusd=sum((responses[digest]['usage'] or {}).get('cost_microusd', 0) for digest in owned))


class SubjectAPIBatchExperimentSkill:
    """Collect observations; formal measurements belong to the analysis Skills."""

    adapter_mode = 'live_subject_api_collection'

    def __init__(self, workspace, port: SubjectModelPort, *, require_structured_plan=False):
        self.workspace, self.port = workspace, port
        self.require_structured_plan = require_structured_plan
        self._spec = build_skill_spec(
            skill_id='skill.experiment.subject-api-batch',
            skill_version='v2' if require_structured_plan else 'v1', capability_id=CAPABILITY,
            input_schema={'execution_card_sha256': 'sha256'},
            output_schema={'execution_card_sha256': 'sha256', 'collection_sha256': 'sha256',
                           'analysis_plan_sha256': 'sha256'},
            required_permissions=['subject_api', 'filesystem_read', 'filesystem_write'],
            evidence_requirement='independent_evaluator',
            failure_classes=['budget_exhausted', 'harness_failure', 'interrupted'],
            idempotency='content_hash', compensation_action=None)

    @property
    def skill_spec(self):
        return dict(self._spec)

    def _identity(self, port_name):
        if hasattr(self.port, 'identity_for'):
            return self.port.identity_for(port_name)
        if port_name != 'default':
            raise ArtifactValidationError('Single subject port requires port=default.')
        return dict(self.port.identity)

    def _invoke(self, journal, request):
        record = journal.prepare(request)
        port = self.port.ports[request['port']] if hasattr(self.port, 'ports') else self.port
        if hasattr(port, 'bind_request'):
            port.bind_request(request['request_id'], record['request_ref']['sha256'],
                **({'experiment_commitment': self._experiment_commitment} if self._experiment_commitment else {}))
        elif self._experiment_commitment is not None:
            raise ArtifactValidationError('Collection port cannot enforce its Policy experiment allocation.')
        kwargs = dict(request_id=request['request_id'], model=request['model_identity']['model_id'],
                      messages=request['messages'], parameters=request['parameters'])
        if hasattr(self.port, 'identity_for'):
            kwargs['port_name'] = request['port']
        if record['phase'] == 'prepared':
            record = journal.dispatch(record)
            try:
                result = self.port.invoke(**kwargs,
                    response_observer=lambda raw, reservation: journal.capture(record, raw, reservation))
                if not isinstance(result, SubjectCallResult):
                    raise ArtifactValidationError('Subject port must return provider bytes and model content explicitly.')
                record = journal.receive(record, result=result)
            except SubjectCallFailure as failure:
                record = journal.receive(record, failure=failure)
        elif record['phase'] == 'captured':
            recovery = dict(request_id=request['request_id'],
                provider_raw=self.workspace.store.read_blob(ObjectRef.parse(record['provider_raw_ref'])),
                attempt=record['reservation'], parameters=request['parameters'])
            if hasattr(self.port, 'identity_for'):
                recovery['port_name'] = request['port']
            result = self.port.recover(**recovery)
            record = journal.receive(record, result=result)
        elif record['phase'] == 'dispatched':
            failure = SubjectCallFailure('Interrupted subject delivery has no saved response; automatic resend is disabled.',
                status='uncertain', usage={}, receipt={'request_id': request['request_id'], 'status': 'uncertain'})
            record = journal.receive(record, failure=failure)
        response = self.workspace.store.read_object(ObjectRef.parse(record['response_ref']))
        from .experiment_commitment import BUDGET_STOP_CODES
        stopped = response['receipt'].get('budget_stop')
        if stopped in BUDGET_STOP_CODES:
            from edara.llm.budget import LLMBudgetError
            raise LLMBudgetError(stopped, response['error'])
        return record, response

    def execute(self, invocation: Mapping[str, object]):
        call = validate_skill_invocation(invocation, skill_spec=self._spec)
        from .proposal_contracts import validate_complete_execution_card

        card_sha = call['inputs']['execution_card_sha256']
        card = validate_complete_execution_card(self.workspace.read_json(card_sha))
        from .experiment_commitment import commitment_for_inputs
        self._experiment_commitment = commitment_for_inputs(self.workspace.store.view(), card)
        if card.get('subject_api', {}).get('schema_version') in {'edara.subject-api-experiment/v2','edara.subject-api-experiment/v3','edara.subject-api-experiment/v4'}:
            from .execution_preflight import execution_preflight, frozen_subject_config
            preview = execution_preflight(card,
                subject_config=frozen_subject_config(self.workspace.store.view()),
                experiment_commitment=self._experiment_commitment)
            if any(issue['blocks'] == 'design' for issue in preview['issues']):
                raise ArtifactValidationError('Subject preflight requires design revision: ' + str(preview['issues']))
        if card.get('execution_target') != 'subject_api':
            raise ArtifactValidationError('Subject collection requires a frozen subject_api execution card.')
        from .prepared_subject_data import admit_card
        admit_card(self.workspace.store.view(), card)
        from .api_analysis import oracle_capability, fixed_oracle_registry, OracleUnavailable, PLAN_SCHEMA_V2
        analysis_plan = validate_analysis_plan(card['analysis_plan'])
        if self.require_structured_plan and analysis_plan['schema_version'] != PLAN_SCHEMA_V2:
            raise OracleUnavailable('New collection requires an analysis plan v2 with structured metric definitions.')
        capability = oracle_capability(analysis_plan)
        if not capability['supported']:
            raise OracleUnavailable('Analysis capability unavailable before collection: ' + str(capability['reason']))
        # This also validates the harness-owned cases before any Subject call.
        fixed_oracle_registry(analysis_plan)
        if self._experiment_commitment is not None and 'effective_budget' in self._experiment_commitment:
            # Saved provider bytes can settle before a fresh funding admission;
            # no new Subject dispatch is allowed by this recovery-only pass.
            journal = SubjectCallJournal(self.workspace)
            for _, ref in self.workspace.store.view().references('subject_calls'):
                saved = self.workspace.store.read_object(ref)
                request = self.workspace.store.read_object(ObjectRef.parse(saved['request_ref']))
                if request['execution_card_sha256'] == card_sha and saved['phase'] in {'captured', 'dispatched'}:
                    self._invoke(journal, request)
            from .effective_budget import admit_collection
            admit_collection(self.workspace.store, self.port, card, self._experiment_commitment, call)
        analysis_plan_ref = self.workspace.write_json(analysis_plan)
        plan = validate_collection_plan(card['subject_api'])
        plan = dict(plan, conditions=[dict(condition,
            protocol=condition.get('protocol', plan['protocol']),
            rounds=condition.get('rounds', plan['rounds'])) for condition in plan['conditions']])
        journal = SubjectCallJournal(self.workspace)
        identities = {agent['port']: self._identity(agent['port']) for agent in plan['agents']}
        from .first_result_boundary import bind_collection
        bind_collection(self.workspace.store, card_sha)
        records, artifact_hashes, responses_by_request = [], set(), {}
        from .subject_schedule import SCHEMAS as SCHEDULE_SCHEMAS, collect
        if plan['schema_version'] in SCHEDULE_SCHEMAS:
            records,artifact_hashes,responses_by_request = collect(self,plan,call,card_sha,journal,identities)
        else:
            for item in plan['items']:
                for replicate in range(plan['repetitions']):
                    for condition in plan['conditions']:
                        transcript, previous_failed = [], False
                        for round_number in range(condition['rounds']):
                            snapshot = list(transcript)
                            round_failed = False
                            from .subject_grid import condition_agents
                            for agent in condition_agents(condition, plan['agents']):
                                row = dict(item_id=item['item_id'], condition_id=condition['condition_id'],
                                    replicate=replicate, agent_id=agent['agent_id'], round=round_number,
                                    port=agent['port'])
                                independent_initial = plan['shared_initial_judgments'] and round_number == 0
                                blocked = previous_failed or (condition['protocol'] == 'sequential'
                                    and round_failed and not independent_initial)
                                if blocked:
                                    records.append(dict(row, request_sha256=None, response_sha256=None,
                                        provider_raw_sha256=None, model_content_sha256=None, status='blocked'))
                                    round_failed = True
                                    continue
                                visible = ([] if independent_initial or condition['protocol'] == 'independent'
                                           else snapshot if condition['protocol'] == 'synchronous' else transcript)
                                # Ground truth is retained for analysis, never disclosed to the subject.
                                prompt = dict(item={'item_id': item['item_id'], 'prompt': item['prompt']},
                                    materials=plan['materials'], replicate=replicate, round=round_number,
                                    agent=agent, transcript=visible,
                                    condition=(None if independent_initial else condition))
                                request = build_collection_request(source_state_ref=call['source_state_ref'],
                                    execution_card_sha256=card_sha, item_id=item['item_id'],
                                    condition_id='shared-initial' if independent_initial else condition['condition_id'],
                                    replicate=replicate, agent_id=agent['agent_id'], round=round_number,
                                    port=agent['port'], model_identity=identities[agent['port']],
                                    messages=[{'role': 'system', 'content': plan['prompt_template']},
                                              {'role': 'user', 'content': canonical_json_bytes(prompt).decode().strip()}],
                                    parameters=plan['random_parameters'])
                                saved, response = self._invoke(journal, request)
                                request_sha = saved['request_ref']['sha256']
                                response_sha = saved['response_ref']['sha256']
                                records.append(dict(row, request_sha256=request_sha, response_sha256=response_sha,
                                    provider_raw_sha256=response['provider_raw_sha256'],
                                    model_content_sha256=response['model_content_sha256'], status=response['status']))
                                artifact_hashes.update((request_sha, response_sha))
                                for field in ('provider_raw_sha256', 'model_content_sha256'):
                                    if response[field] is not None:
                                        artifact_hashes.add(response[field])
                                responses_by_request[request_sha] = response
                                if response['status'] == 'completed':
                                    content = self.workspace.read_bytes(response['model_content_sha256'], suffix='experiment').decode('utf-8')
                                    transcript.append(dict(agent_id=agent['agent_id'], round=round_number, response=content))
                                else:
                                    round_failed = True
                            previous_failed = round_failed
        coverage = check_collection_coverage(records, items=[item['item_id'] for item in plan['items']],
            conditions=plan['conditions'], agents=[agent['agent_id'] for agent in plan['agents']],
            repetitions=plan['repetitions'])
        coverage_ref = self.workspace.write_json(coverage)
        usage = {field: sum((row['usage'] or {}).get(field, 0) for row in responses_by_request.values())
                 for field in ('input_tokens', 'output_tokens', 'cost_microusd', 'model_calls')}
        usage['unknown_usage_calls'] = sum(row['usage'] is None for row in responses_by_request.values())
        body = dict(schema_version=COLLECTION_SCHEMA, source_state_ref=call['source_state_ref'],
            execution_card_sha256=card_sha, protocol=plan['protocol'], items=plan['items'],
            conditions=plan['conditions'], agents=plan['agents'], rounds=plan['rounds'],
            repetitions=plan['repetitions'], shared_initial_judgments=plan['shared_initial_judgments'],
            responses=records, coverage_sha256=coverage_ref['sha256'],
            status='complete' if coverage['complete'] else 'incomplete', usage=usage,
            created_at=call['created_at'])
        collection_ref = self.workspace.write_json(dict(body,
            collection_id='subject-collection-' + canonical_sha256(body)))
        execution_view = self.workspace.store.view(staged_refs=tuple(
            self.workspace.store.object_ref(sha) for sha in artifact_hashes))
        execution_usage = subject_execution_usage(execution_view, call, body, execution_card=card)
        artifact_hashes.update((collection_ref['sha256'], coverage_ref['sha256'],
                               card_sha, analysis_plan_ref['sha256']))
        return build_skill_result(skill_spec=self._spec, invocation=call, status='completed',
            outcome='not_assessed' if coverage['complete'] else 'inconclusive', failure_class=None,
            reason_code='subject_collection_saved', outputs={
                'execution_card_sha256': card_sha, 'collection_sha256': collection_ref['sha256'],
                'analysis_plan_sha256': analysis_plan_ref['sha256']},
            output_artifact_sha256=sorted(artifact_hashes), usage=execution_usage, created_at=call['created_at'])
