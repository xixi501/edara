"""Two scientific fixtures on the latest native design and review contracts."""
from copy import deepcopy
import json
import api_research_fixture as base
from test_proposal_parts_v5 import owned_fixture
from test_proposal_review_v3 import response as review_response
from test_experiment_commitment import commitment
from edara.agent.research_work_policy import POLICY, FULL_POLICY
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    DESIGN_REVIEW_CAPABILITY, MinimumExperimentDesignSkill, ProposalDesignReviseSkill, ProposalDesignReviewSkill)
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.agent.contracts import canonical_json_bytes
from edara.agent.api_analysis import PLAN_SCHEMA_V2, MEAN_PARAMETERS


def setup(store, compiler, monkeypatch, *, topic='correction', revise=False, target='proposal-prefix', full=False, joint=False, initialize_task=True):
    initialize = base.initialize_task
    def configured(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['work_policy'] = FULL_POLICY if full else POLICY
        if joint:
            config['proposal_consumer'] = 'proposal-evidence-routing/v2'
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    with monkeypatch.context() as local:
        local.setattr(base, 'initialize_task', configured)
        loop, policy, subject, transports = base.setup(store, compiler, topic=topic, revise=revise,
            gap_mode='supplement' if revise else 'admit', target=target, initialize=initialize_task, role_limits={role:dict(
                request_input_token_bound=120000, request_output_token_bound=32768,
                max_input_tokens=20000000,max_output_tokens=2400000,max_calls=576,
                model_context_window=1048576,output_reserve=32768,safety_margin=512)
                for role in ('proposer','scientific_reviewer')})
    from edara.agent.api_analysis_skills import AnalysisGenerateSkill
    for capability,role in [('analysis.primary.generate','primary'),('analysis.independent.generate','independent')]:
        old = loop.registry.resolve(capability)
        loop.registry._skills[capability] = AnalysisGenerateSkill(old.workspace,
            old._model(), old._bound_model_identity, role=role, version="v3")
    previous_transform = policy.transport.decision_transform
    def decision(view, action, value):
        value = previous_transform(view, action, value) if previous_transform else value
        if action.get('experiment_commitment_schema'):
            value['experiment_commitment'] = commitment(collection_call_limit=50)
        return value
    policy.transport.decision_transform = decision
    old_review = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
    reviewer = old_review.reviewer
    reviewer.review_version = 'v5' if full else 'v4'; reviewer.model.parameters['max_tokens'] = 32768
    loop.registry._skills[DESIGN_REVIEW_CAPABILITY] = ProposalDesignReviewSkill(old_review.workspace,
        reviewer, old_review.proposer_identity, batched=True)
    from edara.agent.execution_preflight import frozen_subject_config
    from edara.agent.subject_api import subject_api_ports
    catalog = [dict(port=name,identity=value['identity'],limits=value['limits'])
        for name,value in subject_api_ports(frozen_subject_config(store.view()))]
    for capability, cls in ((EXPERIMENT_DESIGN_CAPABILITY,MinimumExperimentDesignSkill),
                           (DESIGN_REVISE_CAPABILITY,ProposalDesignReviseSkill)):
        old = loop.registry.resolve(capability)
        old.proposer.parts_version = 'v9' if full else 'v8'; old.proposer.model.parameters['max_tokens'] = 32768
        extra = dict(subject_api_catalog=catalog) if capability == EXPERIMENT_DESIGN_CAPABILITY else {}
        loop.registry._skills[capability] = cls(old.workspace,old.proposer,composite='v9' if full else 'v8',dependency_reviewer=reviewer,**extra)
    desired = transports[0].delegate.design_experiment()[0]
    desired.setdefault('upgrade_conditions', [])
    desired['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2, oracle_parameters=deepcopy(MEAN_PARAMETERS))
    desired['analysis_plan']['external_validation_cases'] = [
        {k:v for k,v in case.items() if k != 'expected'} for case in desired['analysis_plan']['external_validation_cases']]
    owned = owned_fixture()[2]
    owned.experiment = desired
    for index, transport in enumerate(transports):
        original = transport.response
        def response(prompt, *, index=index, original=original):
            request = json.loads(prompt.split('\n<output_correction>', 1)[0])
            operation = request['operation']
            if operation.startswith('proposal.composition.'):
                logical = decode_inputs(request['inputs'])
                if operation.endswith('dependency_declaration'):
                    return dict(bindings=[dict(source_id=r['source_id'],scope='global',step_ids=[],requires=[])
                        for r in logical['source_packet']])
                if operation.endswith('dependency_coverage'):
                    return dict(checked_ids=[r['source_id'] for r in logical['source_packet']],issues=[])
                if operation.endswith('revision_manifest'):
                    # Revise the committed design, including defaults added by
                    # deterministic assembly; unselected fields stay frozen.
                    owned.experiment = deepcopy(logical['original_inputs']['experiment'])
                    issues = logical['original_inputs']['issues']
                    owned.experiment['inconclusive_interpretation'] = 'Two synthetic observations permit no population inference.'
                    owned.manifest = dict(changed_fields=dict(hypothesis=[],method=[],experiment=['analysis_plan','assets','expected_artifacts','inconclusive_interpretation',
                            'measurements','procedures','resource_requirements','subject_api']),
                        responses=[dict(issue_id=i['issue_id'],response='Bounded the descriptive interpretation.') for i in issues],
                        reason='Make the original scientific limitation explicit.')
                    transports[1].delegate.design_findings = []
                result = owned.call_proposal_part(system='fixture',prompt=prompt,max_tokens=32768)[0]
                if joint and operation.endswith('.protocol') and 'protocol' in result:
                    result = deepcopy(result)
                    protocol = result['protocol']
                    protocol['shared_initial_judgments'] = False
                    for condition in protocol['conditions']:
                        condition['repetitions'] = desired['repetitions']
                        condition['turns'] = [dict(agent_id=agent,round=round_number,
                            instruction='Return the registered judgment for this synthetic item.',
                            visible=[],dependencies=[],parameters=deepcopy(protocol['random_parameters']),
                            seeds=[None]*condition['repetitions'],share_with=None)
                            for round_number in range(condition['rounds']) for agent in condition['agent_ids']]
                return result
            if operation.startswith('proposal.review.'):
                findings = transports[1].delegate.design_findings
                review_request = deepcopy(request)
                if full and operation.endswith('.final'):
                    review_request['inputs'].setdefault('cross_checks', [])
                value = review_response(review_request, resolve=not findings)
                if full and operation.endswith('.final') and findings:
                    value['issues'] = deepcopy(findings)
                if operation.endswith('.read') and findings:
                    for source, record in zip(request['inputs']['sources'],value['records']):
                        if source['path'] == '/experiment/inconclusive_interpretation':
                            record['findings'] = deepcopy(findings)
                if operation.endswith('.final'):
                    transports[1].delegate.design_calls += 1
                return value
            return original(prompt)
        monkeypatch.setattr(transport,'response',response)
    return loop,policy,subject,transports
