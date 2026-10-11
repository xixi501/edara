from copy import deepcopy
import hashlib
import json
import pytest
from edara.agent import prepared_subject_data as data
from edara.agent.store_v2 import StateStoreError


def fixture_data():
    return dict(schema_version=data.SCHEMA, materials=['Estimate from the visible covariates.'],
        items=[dict(item_id='x', prompt='age=20'), dict(item_id='y', prompt='age=70')],
        truth_kind='observed_binary_outcome', truths=[dict(item_id=item, outcome=label,
            generative_probability=None, source=dict(input_path='source.csv', format='csv', row_index=i,
                outcome_column='label', outcome_mapping=[dict(value='no', outcome=0), dict(value='yes', outcome=1)],
                probability_column=None)) for i, (item, label) in enumerate([('x', 0), ('y', 1)])])


def source_fixture():
    value = fixture_data()
    raw = b'age,label\n20,no\n70,yes\n'
    spec = dict(requirement=dict(inputs=[dict(path='source.csv', sha256=hashlib.sha256(raw).hexdigest(),
        size_bytes=len(raw))], acceptance=[dict(path='data.json', kind='json_equals', pointer=['schema_version'], expected=data.SCHEMA)]))
    return value, raw, spec


@pytest.mark.parametrize('fault', [None, 'label', 'row', 'bytes', 'missing', 'probability', 'duplicate'])
def test_source_rows_are_independently_checked(fault):
    value, raw, spec = source_fixture()
    if fault == 'label': value['truths'][0]['outcome'] = 1
    if fault == 'row': value['truths'][0]['source']['row_index'] = 10
    if fault == 'missing': value['truths'][0]['source']['input_path'] = 'missing.csv'
    if fault == 'probability': value['truths'][0]['generative_probability'] = .1
    if fault == 'duplicate': value['truths'][1]['source']['row_index'] = 0
    checks = data.check_sources(spec, {'data.json': json.dumps(value).encode()}, lambda sha: raw + b'!' if fault == 'bytes' else raw)
    assert checks[0]['passed'] is (fault is None)


def test_truth_and_subject_projections_do_not_share_fields():
    value = data.validate(fixture_data())
    assert data.items(value) == [dict(item, ground_truth=dict(outcome=t['outcome'], generative_probability=None))
        for item, t in zip(value['items'], value['truths'])]
    assert all(set(row) == {'item_id', 'outcome', 'generative_probability'} for row in data.population(value))
    from test_subject_schedule import scheduled_plan
    from edara.agent.subject_schedule import enumerate_calls, messages
    plan = scheduled_plan()
    plan['schema_version'] = data.SUBJECT_SCHEMA
    plan['items'] = data.items(value)
    plan['materials'] = value['materials']
    # Only the scheduling projection enters requests; neither source locations nor truths appear.
    for row in enumerate_calls(plan):
        if row['visible'] or row['dependencies']:
            continue
        sent = json.dumps(messages(plan, row, {}, lambda response: response))
        assert 'ground_truth' not in sent
        assert 'outcome_mapping' not in sent


def test_known_probability_must_match_actual_source_column():
    value, raw, spec = source_fixture()
    raw = b'age,label,p\n20,no,0.1\n70,yes,0.8\n'
    spec['requirement']['inputs'][0].update(sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw))
    value['truth_kind'] = 'known_generative_probability'
    for row, p in zip(value['truths'], [.1, .8]):
        row['generative_probability'] = p
        row['source']['probability_column'] = 'p'
    check = lambda: data.check_sources(spec, {'data.json': json.dumps(value)}, lambda sha: raw)[0]['passed']
    assert check()
    value['truths'][0]['generative_probability'] = .2
    assert not check()


@pytest.mark.parametrize('field', ['binding', 'item', 'materials', 'population', 'truth_kind'])
def test_all_collection_consumers_reject_a_changed_prepared_binding(monkeypatch, field):
    frozen=fixture_data()
    context=dict(binding={'receipt_sha256':'a'*64},data=frozen)
    monkeypatch.setattr(data,'available',lambda *args:deepcopy(context))
    from types import SimpleNamespace
    view=SimpleNamespace(state_ref=SimpleNamespace(as_dict=lambda:{}))
    from edara.agent.probability_analysis_v2 import REGISTRY_ID
    card=dict(experiment_plan_sha256='b'*64,subject_api=dict(schema_version=data.SUBJECT_SCHEMA,
        data_binding=deepcopy(context['binding']),items=data.items(frozen),materials=frozen['materials']),
        analysis_plan=dict(oracle_registry_id=REGISTRY_ID,oracle_parameters=dict(
            population=data.population(frozen),truth_kind=frozen['truth_kind'])))
    data.admit_card(view,card)
    if field=='binding':card['subject_api']['data_binding']['receipt_sha256']='c'*64
    if field=='item':card['subject_api']['items'][0]['prompt']='Different input.'
    if field=='materials':card['subject_api']['materials']=['Different material.']
    if field=='population':card['analysis_plan']['oracle_parameters']['population'][0]['outcome']=1
    if field=='truth_kind':card['analysis_plan']['oracle_parameters']['truth_kind']='known_generative_probability'
    with pytest.raises(StateStoreError):data.admit_card(view,card)


def test_prepared_config_and_method_are_explicit():
    from edara.errors import ArtifactValidationError
    from edara.agent.runtime_config import template
    from test_preparation_execution import spec
    with pytest.raises(StateStoreError): template(prepared_subject_data=True)
    config = template(proposal_rubrics=True, preparation_workspace=True, resource_discovery=True, prepared_subject_data=True)
    from edara.agent.first_result_boundary import CONFIG
    assert config['research_cycle'] == CONFIG
    requirement = deepcopy(spec()['requirement'])
    requirement.update(required_before='experiment_design', visibility='authors_only',
        outputs=[dict(path='data.json', format='json', max_bytes=1048576)],
        acceptance=[dict(rule_id='schema', path='data.json', kind='json_equals', pointer=['schema_version'], expected=data.SCHEMA)])
    method = dict(preparation_requirements=[requirement])
    assert data.validate_method(method) == method
    requirement['visibility'] = 'subject_visible'
    with pytest.raises(ArtifactValidationError): data.validate_method(method)
    with pytest.raises(ArtifactValidationError): data.validate_method(dict(preparation_requirements=[]))


def test_bound_parts_copy_data_without_author_item_transcription():
    from test_full_input_design import full_parts
    from test_probability_analysis_v2 import plan as probability_plan
    from test_proposal_rubrics import conditional_sources, rows
    from edara.agent import proposal_rubrics as rubrics
    from edara.agent.proposal_evidence_v5 import build
    from edara.agent.work_successor import PROFILE
    from edara.agent.proposal_parts_v5 import decode_inputs
    from edara.agent.proposal_composition import validate_composition
    experiment, model, port, args, calls = full_parts()
    frozen = fixture_data()
    binding = dict(schema_version=data.BINDING, source_design_ref=dict(run_id='fixture', kind='research_artifact',
        object_schema='edara.method-design/v3', sha256='a'*64, size_bytes=1), requirement_id='prepared',
        receipt_sha256='b'*64, output_path='data.json', artifact_sha256='c'*64)
    # Use a real ObjectRef encoding; provenance is separately exercised by native preparation tests.
    from edara.agent.store_v2 import ObjectRef
    binding['source_design_ref'] = ObjectRef('fixture', 'research_artifact', 'edara.method-design/v3', 'a'*64, 1).as_dict()
    model.prepared_subject_data = lambda: dict(binding=binding, data=frozen)
    model.prepared_subject_config = lambda: data.configuration()
    model.authoring_capabilities = lambda: dict(schema_version='edara.design-authoring-capabilities/v1',
        collection_contract='Fixture explicit ordered turns.', probability_contract={})
    model.delivery_profile = lambda: PROFILE
    port.parts_version, port.rubrics = 'v11', rubrics.configuration()
    experiment['analysis_plan'] = probability_plan()
    experiment['subject_api']['items'] = data.items(frozen)
    model.experiment = deepcopy(experiment)
    original = model.call_proposal_part
    def respond(**kwargs):
        body = json.loads(kwargs['prompt'])
        logical = decode_inputs(body['inputs'])
        node = logical['composition']['node_id']
        payload, receipt, usage = original(**kwargs)
        if node == 'analysis':
            payload['analysis_plan']['oracle_parameters'].pop('population')
            payload['analysis_plan']['oracle_parameters'].pop('truth_kind')
        if node == 'protocol':
            payload.pop('item_manifest')
            protocol = payload['protocol']
            protocol.pop('materials')
            protocol['response_fields'] = ['probability']
            for condition in protocol['conditions']:
                condition['repetitions'] = experiment['repetitions']
                condition['turns'] = [dict(agent_id=protocol['agents'][0]['agent_id'], round=0,
                    instruction='Estimate probability.', visible=[], dependencies=[], share_with=None,
                    seeds=[None]*experiment['repetitions'], parameters=protocol['random_parameters'])]
        alignment = rows()
        path = {'core':'/research_question','analysis':'/analysis_plan','protocol':'/protocol',
            'execution':'/resource_requirements','procedures':'/procedures/0'}[node.split('/')[0]]
        for row in alignment: row['paths'] = [path]
        return dict(payload=payload, alignment=alignment), receipt, usage
    model.call_proposal_part = respond
    result = port.design_experiment_parts(**args, evidence_view=build(*conditional_sources()))
    validate_composition(result.composition)
    assert result.payload['subject_api']['schema_version'] == data.SUBJECT_SCHEMA
    assert result.payload['subject_api']['items'] == data.items(frozen)
    assert result.payload['subject_api']['data_binding'] == binding
    assert result.payload['analysis_plan']['oracle_parameters']['population'] == data.population(frozen)
    assert not any(record['node_id'].startswith('items/') for record, _ in model.drafts)
