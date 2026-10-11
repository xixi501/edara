"""Authored typed references use existing science and preparation validators."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent.store_v2 import ObjectRef, StateStoreError


def test_authored_parameter_reference_is_checked_in_definition_and_preparation(tmp_path):
    from test_scientific_feasibility import definition, sources
    from test_preparation_execution import spec, operation
    from edara.agent.preparation import build_spec
    from edara.agent.preparation_execution import check_outputs
    from edara.agent.scientific_definition import diagnostics
    d, s = definition(), sources()
    preparation = spec()
    requirement = preparation['requirement']
    # Synthetic author-owned values, never derived from prose by the runtime.
    parameters = {'replicates': 7, 'threshold': 0.2}
    requirement['acceptance'][0].update(pointer=['parameters'], expected=parameters)
    s['method']['preparation_requirements'] = [requirement]
    d['parameters'] = {name: dict(value=value, bindings=[dict(source='method',
        path='/preparation_requirements/0/acceptance/0/expected/' + name)]) for name, value in parameters.items()}
    d['acceptance_basis'] = [dict(requirement_id=requirement['requirement_id'], output='values.json',
        basis='independent_reference', reference='Synthetic author specification',
        independence='Specified before the preparation program; this checks preservation only.')]
    original = deepcopy((d, s))
    assert diagnostics(d, s) == []
    assert (d, s) == original
    preparation = build_spec(ObjectRef.parse(preparation['source_ref']), requirement, {}, created_at=preparation['created_at'])
    root = tmp_path/'outputs'; root.mkdir()
    path = root/'values.json'; path.write_text(json.dumps({'parameters': parameters}))
    assert check_outputs(preparation, root, operation(root))['passed']
    path.write_text(json.dumps({'parameters': dict(parameters, threshold=0.4)}))
    assert not check_outputs(preparation, root, operation(root))['passed']
    d['parameters']['threshold']['value'] = 0.4
    assert diagnostics(d, s)[0]['code'] == 'scientific_parameter_conflict'
    d['parameters']['threshold']['value'] = 0.2
    s['method']['formalism'] = 'threshold=0.2'
    d['parameters']['threshold']['bindings'][0]['path'] = '/formalism'
    assert diagnostics(d, s)[0]['code'] == 'scientific_parameter_conflict'
    d['parameters']['threshold']['bindings'] = [dict(source='experiment', path='/experiment_commitment/threshold')]
    s['experiment'] = {'repetitions': 7}
    with pytest.raises(StateStoreError, match='does not resolve'):
        diagnostics(d, s)


def test_pending_old_method_retains_its_saved_author_contract():
    from edara.agent import prepared_subject_data, proposal_rubrics
    from edara.agent.proposal_model_ports import ProposalModelProposer
    from edara.agent.proposal_skills import MethodDesignSkill
    from edara.agent.resume_state import prepared_consumer
    from edara.agent.proposal_evidence_v5 import build
    from test_proposal_rubrics import conditional_sources
    from proposal_fixture import PROPOSER_IDENTITY
    port = ProposalModelProposer(SimpleNamespace(prepared_subject_config=prepared_subject_data.configuration),
        PROPOSER_IDENTITY, rubrics=proposal_rubrics.configuration(), explicit_rubric_paths=True)
    skill = MethodDesignSkill(None, port)
    saved = deepcopy(skill.skill_spec); saved['skill_version'] = 'v4'
    old = prepared_consumer(skill, dict(skill_spec=saved,
        invocation=dict(granted_permissions=saved['required_permissions'])))
    args = dict(system='fixture', operation='design_method', contract={}, inputs=dict(candidate={},
        evidence_view=build(*conditional_sources())), instruction='Author.', include_context=False)
    assert 'method_parameter_binding_contract' in json.loads(port.prepare_call(**args)['prompt'])
    prior = json.loads(old.proposer.prepare_call(**args)['prompt'])
    assert 'method_parameter_binding_contract' not in prior
    assert prior['prepared_subject_data_contract']['limits']['max_bytes'] == 1048576
    assert skill.skill_spec['skill_version'] == 'v5' and port.typed_method_parameters


def test_v5_does_not_reopen_an_already_used_v4_limits_recovery(monkeypatch):
    from edara.agent.prepared_subject_data import explicit_limits_recovery, SCHEMA
    cap = 'proposal.method.design'
    prepared = dict(skill_spec={'skill_version':'v3'}, invocation={'inputs':{'candidate_sha256':'b'*64}})
    ref = ObjectRef('run-test','prepared_skill','edara.agent-prepared-skill/v2','a'*64,1)
    feedback = dict(capability_id=cap, prepared_ref=ref.as_dict(),
        errors={'response':'Prepared Subject data must be bounded JSON, authors_only, required before experiment_design.'})
    value = dict(payload=dict(preparation_requirements=[dict(required_before='experiment_design', visibility='authors_only',
        outputs=[dict(path='data.json', format='json', max_bytes=4194304)],
        acceptance=[dict(path='data.json', kind='json_equals', pointer=['schema_version'], expected=SCHEMA)])]))
    monkeypatch.setattr('edara.agent.stage_checkpoints.effective_skill_specs',lambda _: [dict(capability_id=cap, skill_version='v5')])
    monkeypatch.setattr('edara.agent.output_feedback.previous_output',lambda *_:value)
    executed = []
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions',lambda _:executed)
    view = SimpleNamespace(read_object=lambda _:prepared)
    assert explicit_limits_recovery(view, feedback)
    executed.append(dict(skill_spec={'skill_version':'v4'}, skill_invocation=dict(capability_id=cap, inputs=prepared['invocation']['inputs'])))
    assert not explicit_limits_recovery(view, feedback)
