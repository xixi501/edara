"""Real part assembly with fake answers and exact local-to-final coverage."""
from copy import deepcopy
import json
import pytest
from edara.agent import proposal_rubrics as r
from edara.agent.store_v2 import StateStoreError
from edara.agent.proposal_parts_v11 import mapped_path


def test_full_input_parts_keep_raw_alignment_and_final_locations():
    from test_full_input_design import full_parts
    from test_proposal_rubrics import conditional_sources, rows
    from edara.agent.proposal_evidence_v5 import build
    from edara.agent.proposal_composition import validate_composition
    from edara.agent.work_successor import PROFILE
    experiment, model, port, args, calls = full_parts()
    port.parts_version, port.rubrics = 'v11', r.configuration()
    model.delivery_profile = lambda: PROFILE
    original = model.call_proposal_part
    requests = []
    def call(**kwargs):
        body = json.loads(kwargs['prompt'])
        requests.append(body)
        payload, receipt, usage = original(**kwargs)
        alignment = rows()
        kind = body['inputs']['composition']['node_id'].split('/')[0]
        path = {'core': '/research_question', 'analysis': '/analysis_plan',
                'execution': '/resource_requirements', 'protocol': '/protocol',
                'items': '/items/0', 'procedures': '/procedures/0'}[kind]
        for row in alignment: row['paths'] = [path]
        return dict(payload=payload, alignment=alignment), receipt, usage
    model.call_proposal_part = call
    result = port.design_experiment_parts(**args, evidence_view=build(*conditional_sources()))
    validate_composition(result.composition)
    assert result.payload['procedures'] == experiment['procedures']
    assert result.composition['schema_version'] == 'edara.proposal-composition/v8'
    assert result.composition['author_parts']
    assert not calls
    for request in requests:
        assert request['proposal_rubrics']['rubrics_sha256'] == r.V1_SHA256
        assert set(request['output_contract']) == {'payload', 'alignment'}
    for record, _ in model.drafts:
        assert set(record['raw_output']) == {'payload','alignment'}
        assert record['authored_candidate'] == record['raw_output']['payload']
        assert record['contract_version'] == 'edara.proposal-part-contract/v9'


def test_batch_mapping_uses_final_identity_and_rejects_changed_content():
    authored = dict(procedures=[dict(step_id='b', procedure='Second step')])
    final = dict(procedures=[dict(step_id='a', procedure='First step'),
                             dict(step_id='b', procedure='Second step', outputs=['result'])])
    assert mapped_path('procedures/4/1', '/procedures/0/procedure', authored, final, linked=False) == '/procedures/1/procedure'
    revised = dict(experiment=deepcopy(final))
    assert mapped_path('procedures/4/1', '/procedures/0', authored, revised, linked=True) == '/experiment/procedures/1'
    final['procedures'][1]['procedure'] = 'Changed science'
    with pytest.raises(StateStoreError, match='final scientific content'):
        mapped_path('procedures/4/1', '/procedures/0', authored, final, linked=False)


def test_linked_revision_updates_science_and_maps_all_author_fields():
    from test_proposal_linked_drafts_native import pure_linked
    from test_proposal_rubrics import conditional_sources, rows
    from edara.agent.proposal_evidence_v5 import build
    from edara.agent.proposal_part_contract import authoring_projection
    from edara.agent.proposal_parts_v5 import decode_inputs
    from edara.agent.api_analysis import PLAN_SCHEMA_V2, MEAN_PARAMETERS
    from edara.agent.research_work_policy import FULL_POLICY
    from edara.agent.work_successor import PROFILE
    from edara.agent.exploration_design import revise_linked_design
    model, port, inputs = pure_linked(parts_version='v4')
    model.experiment['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2,
        oracle_registry_id='mean-judgment-v1', oracle_parameters=deepcopy(MEAN_PARAMETERS), external_validation_cases=None)
    generate, adapt = model.call_proposal_part, model.fault
    def authoring(node, request, payload):
        result = adapt(node, request, payload) if adapt else None
        owned = authoring_projection(node, payload)
        payload.clear(); payload.update(owned)
        return result
    model.fault = authoring
    model.context_fits = lambda **kw: True
    model.research_work_policy = lambda: deepcopy(FULL_POLICY)
    model.delivery_profile = lambda: PROFILE
    model.drafts = []
    model.save_proposal_draft = lambda record, **kw: model.drafts.append(deepcopy(record))
    def call(*, system, prompt, max_tokens):
        body = json.loads(prompt)
        body['inputs'] = decode_inputs(body['inputs'])
        payload, receipt, usage = generate(system=system, prompt=json.dumps(body), max_tokens=max_tokens)
        alignment = rows()
        kind = body['inputs']['composition']['node_id'].split('/')[0]
        paths = {'revision_manifest':'/reason','revision_hypothesis':'/mechanism','revision_method':'/formalism',
            'core':'/research_question','analysis':'/analysis_plan','execution':'/resource_requirements',
            'protocol':'/protocol','items':'/items/0','procedures':'/procedures/0'}
        for row in alignment: row['paths'] = [paths[kind]]
        return dict(payload=payload, alignment=alignment), receipt, usage
    model.call_proposal_part = call
    port.parts_version, port.rubrics = 'v11', r.configuration()
    result = port.revise_linked_parts(**inputs, evidence_view=build(*conditional_sources()))
    _, revised = revise_linked_design(candidate=inputs['candidate'], method=inputs['method'],
        experiment=inputs['experiment'], payload=result.payload, issues=inputs['issues'])
    assert revised['hypothesis']['mechanism'] != inputs['candidate']['mechanism']
    assert revised['method']['formalism'] != inputs['method']['formalism']
    from edara.agent.preparation import artifact_sha256
    assert revised['experiment']['method_sha256'] == artifact_sha256(revised['method'])
    mapped = {p for part in result.composition['author_parts'] for p in part['final_paths'].values()}
    assert {'/hypothesis/mechanism','/method/formalism','/experiment/analysis_plan'} <= mapped
