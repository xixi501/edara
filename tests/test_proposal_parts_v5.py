"""V5 owned authoring, bounded replacements and exact source views."""
from copy import deepcopy
import json

import pytest

from edara.agent.proposal_part_contract import (
    VERSION_V3, PartContractError, materialize_part, describe_authoring,
    authoring_projection, field_repair_plan, apply_field_replacements)
from edara.agent.proposal_parts_v5 import encode_inputs, decode_inputs
from edara.agent.proposal_composition import CompositeOutputExhausted
from edara.agent.skill_contracts import canonical_sha256 as digest
from edara.agent.api_analysis import PLAN_SCHEMA_V2, MEAN_PARAMETERS
from edara.errors import ArtifactValidationError
from test_generic_experiment_contracts import parts_v2
from test_agent_proposal_composition import PartsModel


def pointer(value, path):
    for key in path[1:].split('/'):
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def owned_fixture(*, fault=None):
    artifacts, experiment, old, port, args = parts_v2()
    experiment['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2,
        oracle_registry_id='mean-judgment-v1', oracle_parameters=deepcopy(MEAN_PARAMETERS),
        external_validation_cases=None)
    adapt = old.fault
    class OwnedModel(PartsModel):
        def call_proposal_part(self, *, system, prompt, max_tokens):
            physical = json.loads(prompt)
            logical = decode_inputs(physical['inputs'])
            request = dict(physical, inputs=logical)
            # The fake produces complete raw authoring/patch JSON. Native tests
            # wrap this response in their actual provider delivery envelope.
            return super().call_proposal_part(system=system,
                prompt=json.dumps(request, ensure_ascii=False), max_tokens=max_tokens)
    def respond(node, request, payload):
        outcome = adapt(node, request, payload) if adapt else None
        authored = authoring_projection(node, payload)
        payload.clear(); payload.update(authored)
        repair = request['inputs'].get('field_repair')
        if repair:
            desired = deepcopy(payload)
            replacements = []
            for path in repair['allowed_paths']:
                try:
                    value = pointer(desired, path)
                except (KeyError, IndexError):
                    continue
                replacements.append(dict(path=path, value=deepcopy(value)))
            payload.clear()
            payload.update(base_candidate_sha256=repair['base_candidate_sha256'],
                replacements=replacements, remove_paths=list(repair['allowed_removals']),
                confirmed_frozen_dependencies=True)
        return fault(node, request, payload) if fault else outcome
    model = OwnedModel(experiment, fault=respond)
    model.drafts = []
    model.save_proposal_draft = lambda record, receipt=None: (
        model.drafts.append((deepcopy(record), deepcopy(receipt))) or digest(record))
    port.model, port.parts_version = model, 'v5'
    return artifacts, experiment, model, port, args


def test_owned_parts_materialize_frozen_fields_without_echo():
    _, original, model, port, args = owned_fixture()
    result = port.design_experiment_parts(**args)
    assert result.composition['implementation'] == 'proposal-parts/v5'
    assert len(model.requests) == 6
    assert all(record['status'] == 'validated' for record, _ in model.drafts)
    analysis = next(record for record,_ in model.drafts if record['node_id'] == 'analysis')
    assert 'unit_of_analysis' not in analysis['raw_output']['analysis_plan']
    assert 'schema_version' not in analysis['raw_output']['analysis_plan']
    assert all('definition' not in row for row in analysis['raw_output']['measurements'])
    assert analysis['candidate']['analysis_plan']['unit_of_analysis'] == original['analysis_plan']['unit_of_analysis']
    assert result.payload['measurements'] == original['measurements']
    procedures = next(record for record,_ in model.drafts if record['node_id'].startswith('procedures/'))
    assert not {'operation','depends_on','outputs'} & procedures['raw_output']['procedures'][0].keys()
    assert result.payload['procedures'] == original['procedures']


@pytest.mark.parametrize('question', ['幼苗光照的作用是什么？', 'Does cache admission reduce latency?'])
def test_source_view_preserves_complete_unicode_and_duplicate_objects(question):
    upstream = dict(candidate=dict(question=question, rationale=question * 80),
        method=dict(formalism='x ≤ y; naïve λ' * 100))
    logical = dict(original_inputs=upstream, dependencies=dict(upstream=deepcopy(upstream)),
        composition=dict(node_id='analysis'))
    encoded = encode_inputs(logical)
    assert encoded['source_objects']
    assert decode_inputs(encoded) == logical
    assert digest(decode_inputs(encoded)) == digest(logical)
    tampered = deepcopy(encoded)
    key = next(iter(tampered['source_objects']))
    tampered['source_objects'][key] = {'changed': True}
    with pytest.raises(ArtifactValidationError):
        decode_inputs(tampered)


def test_field_repair_only_removes_explicit_extra_field():
    def fault(node, request, payload):
        if node == 'core' and request['inputs']['composition']['attempt'] == 1:
            payload['unrequested_metadata'] = 'not a scientific field'
    _, _, model, port, args = owned_fixture(fault=fault)
    result = port.design_experiment_parts(**args)
    assert result.composition['extra_attempts'] == 1
    repair = model.requests[1]['inputs']['field_repair']
    assert repair['allowed_removals'] == ['/unrequested_metadata']
    assert repair['allowed_paths'] == []
    assert repair['base_candidate']['unrequested_metadata'] == 'not a scientific field'
    draft = model.drafts[1][0]
    assert draft['raw_output']['remove_paths'] == ['/unrequested_metadata']
    assert 'unrequested_metadata' not in draft['candidate']


def test_rejected_patch_never_becomes_the_next_baseline_or_resets_limits():
    def fault(node, request, payload):
        if node == 'core':
            if request['inputs']['composition']['attempt'] == 1:
                payload['unrequested_metadata'] = 'extra'
            else:
                payload['replacements'] = [dict(path='/claim', value='Unauthorised new claim')]
    _, _, model, port, args = owned_fixture(fault=fault)
    with pytest.raises(CompositeOutputExhausted, match='three cumulative') as caught:
        port.design_experiment_parts(**args)
    assert len(model.requests) == 3
    assert [r['attempt'] for r in caught.value.composition['attempts']] == [1,2,3]
    assert model.requests[1]['inputs']['field_repair'] == model.requests[2]['inputs']['field_repair']
    assert model.requests[2]['inputs']['previous_error']['rejected_repair_response']['replacements']


def test_repair_rejects_base_hash_frozen_identity_and_duplicate_paths():
    candidate = dict(analysis_plan=dict(question='Original question'), measurements=[
        dict(metric='m', inputs=['x'], aggregation='Mean', interpretation='Lower is better')])
    issues = [dict(path='/analysis_plan/question', owner='analysis', kind='structural',
        code='type', message='Expected text')]
    plan = field_repair_plan('analysis', candidate, issues, source_call_id='call-1', dependencies={})
    response = dict(base_candidate_sha256=plan['base_candidate_sha256'],
        replacements=[dict(path='/analysis_plan/question', value='Clarified question')],
        remove_paths=[], confirmed_frozen_dependencies=True)
    assert apply_field_replacements('analysis', response, plan)['analysis_plan']['question'] == 'Clarified question'
    for altered in (dict(response, base_candidate_sha256='0'*64),
            dict(response, replacements=response['replacements']*2),
            dict(response, replacements=[dict(path='/measurements/0/metric',value='other')]),
            dict(response, confirmed_frozen_dependencies=False)):
        with pytest.raises(ArtifactValidationError):
            apply_field_replacements('analysis', altered, plan)


def test_parsed_authored_candidate_cannot_silently_supply_inherited_unit():
    _, _, model, port, args = owned_fixture()
    port.design_experiment_parts(**args)
    record = next(r for r,_ in model.drafts if r['node_id']=='analysis')
    request = next(r for r in model.requests if r['operation']=='proposal.composition.analysis')
    bad = deepcopy(record['raw_output'])
    bad['analysis_plan']['unit_of_analysis'] = 'Different scientific unit'
    with pytest.raises(PartContractError) as caught:
        materialize_part('analysis', bad, request['inputs']['dependencies'])
    assert any(i['path']=='/analysis_plan/unit_of_analysis' and i['code']=='extra_field' for i in caught.value.issues)


def test_inherited_analysis_requires_an_explicit_new_response_before_assembly():
    _, _, model, port, args = owned_fixture()
    port.design_experiment_parts(**args)
    request = next(r for r in model.requests if r['operation']=='proposal.composition.analysis')
    accepted = next(r for r,_ in model.drafts if r['node_id']=='analysis')['candidate']
    invalid = deepcopy(accepted)
    invalid['analysis_plan']['unit_of_analysis'] = 'Invalid changed unit'
    invalid['measurements'][0]['definition'] = 'Invalid changed definition'
    issues = [dict(path=p, code='frozen_binding', message='Frozen dependency differs.',
        owner='analysis',kind='structural') for p in ('/analysis_plan/unit_of_analysis','/measurements')]
    plan = field_repair_plan('analysis', invalid, issues, source_call_id='old-analysis-call',
        dependencies=request['inputs']['dependencies'], inherited_confirmation=True)
    assert plan['base_candidate'] == invalid
    assert '/analysis_plan/unit_of_analysis' not in plan['allowed_paths']
    response = dict(base_candidate_sha256=digest(invalid), replacements=[], remove_paths=[],
        confirmed_frozen_dependencies=True)
    authored = apply_field_replacements('analysis', response, plan)
    materialized = materialize_part('analysis', authored, request['inputs']['dependencies'])
    assert materialized == accepted
    assert invalid['analysis_plan']['unit_of_analysis'] == 'Invalid changed unit'


def test_source_view_escapes_reference_shaped_scientific_objects():
    value = dict(composition=dict(node_id='analysis'), oracle_parameters={
        'first': {'source_object_sha256': 'literal scientific value'},
        'second': {'literal_source_object': [['not', 'a reference']]}})
    assert decode_inputs(encode_inputs(value)) == value


def test_v5_composition_rejects_reset_new_ordinal():
    _, _, _, port, args = owned_fixture()
    record = deepcopy(port.design_experiment_parts(**args).composition)
    record['attempts'][1]['model_ordinal'] = 0
    from edara.agent.proposal_composition import validate_composition
    with pytest.raises(ArtifactValidationError, match='new call ordinal'):
        validate_composition(record)


def test_v5_linked_revision_binds_actual_upstream_to_owned_experiment_parts():
    from test_proposal_linked_drafts_native import pure_linked
    old, port, inputs = pure_linked(parts_version='v4')
    old.experiment['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2,
        oracle_registry_id='mean-judgment-v1', oracle_parameters=deepcopy(MEAN_PARAMETERS),
        external_validation_cases=None)
    generate = old.call_proposal_part
    adapt = old.fault
    def authoring(node, request, payload):
        outcome = adapt(node, request, payload) if adapt else None
        value = authoring_projection(node, payload)
        payload.clear(); payload.update(value)
        return outcome
    old.fault = authoring
    def wrapped(*, system, prompt, max_tokens):
        request = json.loads(prompt)
        request['inputs'] = decode_inputs(request['inputs'])
        return generate(system=system, prompt=json.dumps(request,ensure_ascii=False),max_tokens=max_tokens)
    old.call_proposal_part = wrapped
    port.parts_version = 'v5'
    result = port.revise_linked_parts(**inputs)
    from edara.agent.exploration_design import revise_linked_design
    _, revised = revise_linked_design(candidate=inputs['candidate'],method=inputs['method'],
        experiment=inputs['experiment'],payload=result.payload,issues=inputs['issues'])
    for request in old.requests:
        if request['operation'].split('.')[-1] in {'core','analysis','protocol','items','execution','procedures'}:
            assert request['inputs']['dependencies']['upstream'] == dict(
                candidate=revised['hypothesis'],method=revised['method'])
    assert result.payload['experiment']['analysis_plan']['schema_version'] == PLAN_SCHEMA_V2


def test_authoring_and_repair_keep_scientific_constraints_and_one_output_schema():
    def fault(node, request, payload):
        if node == 'analysis' and request['inputs']['composition']['attempt'] == 1:
            payload['analysis_plan']['question'] = []
    _, _, model, port, args = owned_fixture(fault=fault)
    port.design_experiment_parts(**args)
    for request in model.requests:
        contract = request['output_contract']
        assert contract['authoring_contract']['schema_version'] == VERSION_V3
        if request['operation'] == 'proposal.composition.analysis':
            instruction = contract['scientific_instructions']['analysis_plan']
            assert 'every conclusion-supporting quantity and interval endpoint' in instruction
            assert 'Do not produce expected answers' in instruction
            assert 'Do not reduce the scientific question' in instruction
            assert 'Exactly {schema_version' not in instruction
        if request['operation'] == 'proposal.composition.protocol':
            instruction = contract['scientific_instructions']['protocol']
            assert 'literal system text' in instruction
            assert 'analysis-only' in instruction
            assert 'schema_version=' not in instruction
    repairs = [r for r in model.requests if r['inputs'].get('field_repair')]
    assert len(repairs) == 1
    assert repairs[0]['output_contract']['response_contract']['schema_version'].endswith('field-repair/v1')


def test_assembly_repair_cannot_change_an_accepted_scientific_manifest():
    base = dict(scientific_manifest=dict(conditions=[dict(condition_id='a', definition='Original')]))
    issues = [dict(path='/scientific_manifest/conditions/0/definition', owner='core',
        kind='structural', code='type', message='Test accepted-scope conflict')]
    plan = field_repair_plan('core', base, issues, source_call_id='source',
        dependencies={}, materialized_base=True)
    response = dict(base_candidate_sha256=digest(base), replacements=[dict(
        path=issues[0]['path'], value='Different comparison arm')], remove_paths=[],
        confirmed_frozen_dependencies=True)
    with pytest.raises(ArtifactValidationError, match='scientific revision'):
        apply_field_replacements('core', response, plan)


def test_explicit_scientific_escalation_preserves_source_without_structural_retries():
    from edara.agent.proposal_composition import CompositeScientificRevisionRequired
    def fault(node, request, payload):
        if node == 'analysis':
            payload.clear()
            payload['scientific_revision_required'] = 'The frozen sampling unit cannot identify the contrast.'
    _, _, model, port, args = owned_fixture(fault=fault)
    with pytest.raises(CompositeScientificRevisionRequired) as caught:
        port.design_experiment_parts(**args)
    error = caught.value
    assert len(model.requests) == 2
    assert error.node_id == 'analysis'
    assert error.draft_sha256 == digest(model.drafts[-1][0])
    assert error.composition['attempts'][-1]['status'] == 'invalid'
    assert len(error.receipts) == len(error.usages) == 2
    assert error.diagnostics[0]['kind'] == 'scientific_revision'
    assert model.drafts[-1][0]['raw_output']['scientific_revision_required'] == error.diagnostics[0]['message']


@pytest.mark.parametrize('reason', ['', {}, ['change scope']])
def test_malformed_scientific_request_is_an_engineering_error(reason):
    from edara.agent.proposal_parts_v5 import materialize_response
    with pytest.raises(PartContractError) as caught:
        materialize_response('analysis', {'scientific_revision_required':reason}, {})
    assert caught.value.issues[0]['kind'] == 'structural'
    assert caught.value.issues[0]['code'] == 'invalid_scientific_revision_request'


def test_dependency_invalidation_continuation_regenerates_only_stale_parts_without_reset(monkeypatch):
    from edara.agent.proposal_parts_v5 import OwnedRunner
    from edara.agent.proposal_composition import _experiment
    from edara.agent.proposal_repair_seed import SCHEMA, validate_adaptation
    from edara.agent.store_v2 import ObjectRef, StateStoreError
    def fault(node, request, payload):
        if node == 'analysis' and request['inputs']['composition']['attempt'] == 2:
            payload['replacements'][0]['value'] = 'Clarify the same frozen comparison using the recorded observation unit.'
    _, _, model, port, args = owned_fixture(fault=fault)
    runner = OwnedRunner(port, 'design_experiment', args)
    _experiment(runner, args)
    issue = dict(path='/analysis_plan/question', code='consumer', message='Clarify comparison wording.',
        owner='analysis', kind='structural')
    runner.reopen([issue])
    invalidate = runner._invalidate
    def interrupt(node, cached, issues):
        invalidate(node, cached, issues)
        if node == 'protocol':
            raise InterruptedError('after stale dependency is persisted, before regeneration')
    monkeypatch.setattr(runner, '_invalidate', interrupt)
    with pytest.raises(InterruptedError):
        _experiment(runner, args)
    assert len(model.requests) == 7
    def ref(kind, value):
        return ObjectRef('synthetic-seed',kind,'fixture/v1',digest(value),1).as_dict()
    entries = []
    for record, receipt in model.drafts:
        if record['status'] == 'invalidated':
            continue
        latest = next((r for r,_ in reversed(model.drafts) if r['call_id'] == record['call_id']), record)
        inputs = model.requests[record['model_ordinal']]['inputs']
        entries.append(dict(draft_ref=ref('proposal_draft',latest), request_ref=ref('model_request',inputs),
            response_ref=ref('model_response',record['raw_output']), row=record['attempt_row'], receipt=receipt,
            dependencies=inputs['dependencies'],work=inputs.get('work'),candidate=latest['candidate'],
            reusable=latest['status']=='validated',source_contract_version=VERSION_V3,
            diagnostics=latest['diagnostics'],error_history=latest['error_history'],
            field_repair=inputs.get('field_repair')))
    seed = validate_adaptation(dict(schema_version=SCHEMA,source_invocation_id='synthetic-source',
        source_invocation_ref=ref('skill_invocation',args),source_skill_version='v11',target_skill_version='v11',
        operation='design_experiment',original_inputs_sha256=digest(args),source_root_sha256=runner.root,
        entries=entries,counts=deepcopy(runner.counts),extra_attempts=runner.extra))
    stale = next(e for e in entries if e['row']['node_id']=='protocol')
    assert not stale['reusable'] and stale['diagnostics'][0]['kind']=='dependency'
    _, _, restored, restored_port, _ = owned_fixture()
    restored.requests = deepcopy(model.requests)  # Keep the fake call-ID allocator unique across branches.
    restored.proposal_repair_seed = lambda: deepcopy(seed)
    continuation = OwnedRunner(restored_port,'design_experiment',args)
    result = continuation.result(_experiment(continuation,args))
    new_requests = restored.requests[7:]
    assert [r['inputs']['composition']['node_id'] for r in new_requests] == ['protocol','items/0','execution','procedures/0']
    assert all(r['inputs']['composition']['attempt']==2 for r in new_requests)
    assert all('field_repair' not in r['inputs'] for r in new_requests)
    assert continuation.counts['core']==1 and continuation.counts['analysis']==2
    assert result.composition['extra_attempts']==5
    assert len(result.receipts)==11 and sum(u['cost_microusd'] for u in result.usages)==4
    assert all(u['model_calls']==0 for u in result.usages[:7])
    bad = deepcopy(seed)
    next(e for e in bad['entries'] if e['row']['node_id']=='protocol')['diagnostics'][0]['new_dependencies_sha256']='0'*64
    restored.proposal_repair_seed = lambda: bad
    rejected = OwnedRunner(restored_port,'design_experiment',args)
    before = len(restored.requests)
    with pytest.raises(StateStoreError,match='recorded new binding'):
        _experiment(rejected,args)
    assert len(restored.requests)==before


def test_whole_linked_scientific_failure_preserves_complete_assembly_without_claiming_model_refusal():
    from edara.agent.proposal_composition import CompositeScientificRevisionRequired, EXECUTION
    from test_proposal_linked_drafts_native import pure_linked
    model, port, inputs = pure_linked(parts_version='v4')
    from edara.agent.subject_api import SUBJECT_EXPERIMENT_SCHEMA_V2
    from edara.agent.proposal_contracts import build_complete_experiment_plan, build_experiment_plan, EXPERIMENT_PLAN_SCHEMA
    body = {k:deepcopy(v) for k,v in inputs['experiment'].items() if k not in {'schema_version','plan_id'}}
    body['subject_api'].update(schema_version=SUBJECT_EXPERIMENT_SCHEMA_V2,response_fields=['judgment'])
    for condition in body['subject_api']['conditions']:
        condition['agent_ids'] = [row['agent_id'] for row in body['subject_api']['agents']]
    builder = build_experiment_plan if inputs['experiment']['schema_version']==EXPERIMENT_PLAN_SCHEMA else build_complete_experiment_plan
    inputs['experiment'] = builder(**body)
    model.experiment = deepcopy(inputs['experiment'])
    model.manifest = dict(changed_fields=dict(hypothesis=[],method=[],experiment=sorted(EXECUTION)),
        responses=[dict(issue_id=i['issue_id'],response='Reconsider the execution description.') for i in inputs['issues']],
        reason='Assess the declared issue using these unchanged execution values.')
    generate = model.call_proposal_part
    def wrapped(*,system,prompt,max_tokens):
        request=json.loads(prompt)
        request['inputs']=decode_inputs(request['inputs'])
        raw,receipt,usage=generate(system=system,prompt=json.dumps(request,ensure_ascii=False),max_tokens=max_tokens)
        return raw,receipt,usage
    def authoring(node,request,payload):
        projected=authoring_projection(node,payload)
        payload.clear();payload.update(projected)
    model.fault=authoring
    model.call_proposal_part=wrapped
    port.parts_version='v5'
    with pytest.raises(CompositeScientificRevisionRequired) as caught:
        port.revise_linked_parts(**inputs)
    error=caught.value
    assert error.source_kind=='assembly_diagnostic' and error.node_id is None and error.draft_sha256 is None
    assert 'no scientific changes' in error.diagnostics[0]['message']
    assert len(model.requests)==3 and all(r['status']=='completed' for r in error.composition['attempts'])
    assert error.composition['payload_sha256']==digest(error.assembly['candidate'])
    assert set(error.assembly['candidate'])=={'hypothesis','method','experiment'}
    assert error.assembly['candidate']['experiment']['analysis_plan']==inputs['experiment']['analysis_plan']
    assert error.assembly['assembly_inputs']['payload']['experiment']['procedures']==inputs['experiment']['procedures']
    assert [r['node_id'] for r in error.assembly['components']]==['revision_manifest','execution','procedures/0']


def test_unknown_whole_assembly_structural_error_does_not_claim_scientific_refusal():
    from edara.agent.proposal_parts_v5 import OwnedRunner
    _,_,_,port,args=owned_fixture()
    runner=OwnedRunner(port,'design_experiment',args)
    with pytest.raises(CompositeOutputExhausted):
        runner.reopen([dict(path='/',code='unknown_contract',message='Unknown structural consumer error.',
            owner=None,kind='structural')],candidate={'unvalidated':'complete'},
            assembly_kind='experiment',assembly_inputs={})


def test_analysis_request_describes_explicit_probability_capabilities():
    observed = []
    def inspect(node, request, payload):
        if node == 'analysis':
            contract = request['output_contract']
            observed.append(contract['scientific_instructions']['analysis_plan'])
    _, _, _, port, args = owned_fixture(fault=inspect)
    port.design_experiment_parts(**args)
    assert len(observed) == 1
    assert 'When available_capabilities supplies a probability_registry' in observed[0]
    assert 'model_content.probability must be produced by collection' in observed[0]
    assert 'outputs must match critical_quantities' in observed[0]
    assert 'Currently mean-judgment-v1 supports only' not in observed[0]
