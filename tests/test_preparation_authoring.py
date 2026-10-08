from copy import deepcopy
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.preparation import requirements
from edara.agent.store_v2 import StateStoreError
from edara.agent.proposal_contracts import build_experiment_plan,validate_experiment_plan
from edara.agent.proposal_part_contract import materialize_part,describe_authoring
from test_preparation_execution import spec
from test_proposal_parts_v5 import owned_fixture


def test_preparation_execution_declaration_and_assembly_are_source_bound():
    def add(node,request,payload):
        if node=='execution':payload['preparation_requirements']=[]
    artifacts,experiment,model,port,args=owned_fixture(fault=add)
    model.preparation_resources=lambda:{'schema_version':'edara.resource-view/v2'}
    result=port.design_experiment_parts(**args)
    assert result.payload['preparation_requirements']==[]
    body=dict(result.payload,experiment_scope='exploratory',scope_reason='Fixture',
        source_state_ref=dict(schema_version='edara.agent-state-ref/v2',run_id='r',sequence=1,sha256='a'*64),
        scope_state_ref_sha256='a'*64,policy_view_sha256='b'*64)
    body.update(candidate_sha256='c'*64,method_sha256='d'*64)
    artifact=build_experiment_plan(**body)
    assert artifact['schema_version']=='edara.experiment-plan/v2'
    assert validate_experiment_plan(artifact)==artifact
    missing=dict(artifact);missing.pop('preparation_requirements')
    with pytest.raises(ArtifactValidationError):validate_experiment_plan(missing)
    legacy=build_experiment_plan(**{k:v for k,v in body.items() if k!='preparation_requirements'})
    assert legacy['schema_version']=='edara.experiment-plan/v1'


def test_experiment_cannot_defer_inputs_needed_for_its_own_design():
    declared=spec()['requirement']
    with pytest.raises(StateStoreError,match='before its own design'):
        requirements([declared],experiment=True)
    declared=deepcopy(declared);declared['required_before']='collection'
    assert requirements([declared],experiment=True)==[declared]


def test_linked_method_patch_preserves_preparation_contract():
    from test_preparation_native import method
    from edara.agent.proposal_part_contract import apply_revision_patch
    artifacts,experiment,model,port,args=owned_fixture()
    candidate=args['candidate']
    original=method([spec()['requirement']])
    from edara.agent.proposal_contracts import build_method_design
    from edara.agent.skill_contracts import canonical_sha256
    original=build_method_design(schema_version='edara.method-design/v3',**dict({k:v for k,v in original.items() if k not in {'method_id','schema_version'}},candidate_sha256=canonical_sha256(candidate)))
    dependencies=dict(originals=dict(candidate=candidate,method=original,experiment=experiment),
        manifest=dict(changed_fields=dict(hypothesis=[],method=['preparation_requirements'],experiment=[])),effective=dict(candidate=candidate))
    revised=apply_revision_patch('revision_method',dict(preparation_requirements=[]),dependencies)
    assert revised['schema_version']=='edara.method-design/v3' and revised['preparation_requirements']==[]
    bad=deepcopy(spec()['requirement']);bad.pop('scientific_rules')
    with pytest.raises(ArtifactValidationError):apply_revision_patch('revision_method',dict(preparation_requirements=[bad]),dependencies)


def test_preparation_materials_reach_every_staged_question():
    import json
    from test_readable_review import inputs
    from test_staged_review import all_units
    from edara.agent import proposal_review_staged as staged
    frozen=inputs()
    frozen['preparation_materials']=[dict(source_sha256='a'*64,files=[dict(path='fixture.json',content_utf8='{"value":7}')])]
    frozen['resource_summary']=dict(schema_version='edara.resource-view/v2',resources=[],requests=[])
    units=all_units(frozen)
    for phase in [*units,'final']:
        packet=json.loads(staged.messages(frozen,phase,units if phase=='final' else None)['prompt'])
        assert packet['inputs']['materials']==frozen
        assert packet['inputs']['materials']['preparation_materials'][0]['files'][0]['content_utf8']=='{"value":7}'


def test_minimum_experiment_preparation_keeps_old_contract_and_native_codec():
    from edara.agent.proposal_contracts import build_complete_experiment_plan,validate_complete_experiment_plan
    from edara.agent.native_proposal_state import PROPOSAL_VALIDATORS
    from edara.agent.preparation_planning import blockers
    from test_preparation_native import View
    artifacts,experiment,model,port,args=owned_fixture()
    payload=port.design_experiment_parts(**args).payload
    fields=dict({k:v for k,v in payload.items() if k not in {'experiment_scope','scope_reason','upgrade_conditions'}},candidate_sha256='c'*64,method_sha256='d'*64)
    old=build_complete_experiment_plan(**fields)
    assert old['schema_version']=='edara.minimum-experiment-plan/v2'
    assert validate_complete_experiment_plan(old)==old
    prepared=build_complete_experiment_plan(**fields,preparation_requirements=[])
    assert prepared['schema_version']=='edara.minimum-experiment-plan/v3'
    assert PROPOSAL_VALIDATORS[prepared['schema_version']](prepared)==prepared
    assert validate_experiment_plan(prepared)==prepared
    missing=dict(prepared);missing.pop('preparation_requirements')
    with pytest.raises(ArtifactValidationError):validate_experiment_plan(missing)
    with pytest.raises(ArtifactValidationError):validate_complete_experiment_plan(dict(old,preparation_requirements=[]))
    assert build_complete_experiment_plan(**fields)==old
    # The new contract satisfies preparation admission only when every declared
    # prerequisite is verified; the historical v2 object remains missing it.
    for artifact,expected in [(old,True),(prepared,False)]:
        source=View(artifact);original=source.read_object
        from edara.agent.store_v2 import ObjectRef
        source.reference=lambda collection,key: ObjectRef('r','research_artifact','edara.method-design/v3','d'*64,1) if key=='d'*64 else source.ref
        def read(ref):
            if ref.sha256=='d'*64:
                from test_preparation_native import method
                return method([])
            return original(ref)
        source.read_object=read
        assert bool(blockers(source,'proposal.design.review',{'experiment_plan_sha256':source.ref.sha256}))==expected


@pytest.mark.parametrize('defect', ['deterministic_seeds','empty_seeded','invalid_acceptance'])
def test_method_preparation_fields_use_bounded_output_feedback(defect):
    from types import SimpleNamespace
    from edara.agent.output_feedback import validate_generated, ModelOutputError
    from test_preparation_native import method
    declared=deepcopy(spec()['requirement'])
    if defect=='deterministic_seeds':declared['randomness']['seeds']=[1001,1002,1003]
    elif defect=='empty_seeded':declared['randomness']['mode']='seeded'
    else:declared['acceptance'][0]['kind']='unregistered_check'
    retained=deepcopy(declared)
    with pytest.raises(ArtifactValidationError) as direct:
        method([declared])
    assert not isinstance(direct.value,StateStoreError)
    with pytest.raises(ModelOutputError) as generated:
        validate_generated(SimpleNamespace(call_ids=['saved-author-response']),lambda:method([declared]))
    assert str(generated.value)==str(direct.value)
    assert declared==retained
    if defect=='deterministic_seeds':
        assert 'seeds=[] and repetitions=1' in str(generated.value)
    assert method([spec()['requirement']])['preparation_requirements']==[spec()['requirement']]


def test_preparation_repair_reports_all_acceptance_errors_without_mutation():
    import json
    from edara.agent.output_feedback import corrected_output_prompt
    from edara.agent.preparation import acceptance_diagnostics
    declared=deepcopy(spec()['requirement'])
    declared['randomness']['seeds']=[1001]
    declared['acceptance']=[
        dict(rule_id='a',path='values.json',kind='sha256',pointer=[],expected='assign after execution'),
        dict(rule_id='b',path='values.json',kind='sha256',pointer=[],expected='not yet known'),
        dict(rule_id='c',path='values.json',kind='json_unique',pointer=['rows','*','id'],expected=True)]
    previous=dict(preparation_requirements=[declared],mechanism='Saved full method.')
    before=deepcopy(previous)
    feedback=dict(feedback_id='f',errors={'response':'Deterministic preparation requires seeds=[] and repetitions=1.'},
        field=None,capability_id='proposal.method.design')
    retained=deepcopy(feedback)
    prompt=corrected_output_prompt('{}',feedback,dict(research_intent={}), 'proposer',previous=previous)
    correction=json.loads(prompt.split('<output_correction>')[1].split('</output_correction>')[0])
    diagnostics=correction['preparation_acceptance_diagnostics']
    assert [e['path'] for e in diagnostics['errors']]==[
        'preparation_requirements[0].acceptance[0]','preparation_requirements[0].acceptance[1]']
    assert all('SHA256' in e['message'] for e in diagnostics['errors'])
    assert len(diagnostics['notes'])==1 and 'literal' in diagnostics['notes'][0]['message']
    assert correction['previous_output']==previous==before and feedback==retained
    assert correction['errors']==feedback['errors']
    assert correction['method_field_constraints']['text_max_characters']['mechanism']==65536
    assert 'recorded automatically' in correction['preparation_contract']['items']['acceptance'][0]['expected']
    # Diagnostic enrichment cannot make an invalid candidate pass validation.
    with pytest.raises(StateStoreError,match='seeds='):
        requirements([declared])
    assert acceptance_diagnostics([spec()['requirement']])==dict(errors=[],notes=[])


def test_literal_star_object_key_is_not_reinterpreted_as_array_wildcard(tmp_path):
    from edara.agent.preparation import build_spec,acceptance_diagnostics
    from edara.agent.preparation_execution import check_outputs
    from edara.agent.store_v2 import ObjectRef
    from test_preparation_execution import operation
    frozen=spec();declared=deepcopy(frozen['requirement'])
    declared['acceptance']=[dict(rule_id='literal',path='values.json',kind='json_equals',pointer=['*'],expected=7)]
    frozen=build_spec(ObjectRef.parse(frozen['source_ref']),declared,{},created_at=frozen['created_at'])
    assert not acceptance_diagnostics([declared])['errors']
    output=tmp_path/'outputs';output.mkdir();file=output/'values.json'
    file.write_text('{"*":7}',encoding='utf8')
    assert check_outputs(frozen,output,operation(output))['passed']
    file.write_text('[7]',encoding='utf8')
    assert not check_outputs(frozen,output,operation(output))['passed']

@pytest.mark.parametrize('capability,role', [
    ('preparation.generate', 'proposer'),
    ('preparation.review', 'scientific_reviewer'),
])
@pytest.mark.parametrize('with_revision', [False, True])
def test_preparation_bound_input_keeps_revision_and_rejects_tampering(monkeypatch, capability, role, with_revision):
    from edara.agent import research_revision
    from edara.agent.preparation_skills import messages
    from edara.agent.research_context import bound_model_input, validate_bound_model_input
    from edara.agent.store_v2 import ObjectRef

    frozen = spec()
    previous = dict(phase='environment', passed=True, details=dict(files=[]))
    spec_ref = ObjectRef('r', 'research_artifact', frozen['schema_version'], 'b'*64, 1)
    previous_ref = ObjectRef('r', 'research_artifact', 'edara.preparation-stage/v1', 'c'*64, 1)
    target_ref = ObjectRef.parse(frozen['source_ref'])
    target = dict(scientific_rules='Keep the independent reference.', preparation_requirements=[frozen['requirement']])
    objects = {spec_ref.sha256: frozen, previous_ref.sha256: previous, target_ref.sha256: target}
    refs = {spec_ref.sha256: spec_ref, previous_ref.sha256: previous_ref}
    invocation = dict(invocation_id='fixture', capability_id=capability, plan_node_id='prepare',
                      inputs=dict(spec_sha256=spec_ref.sha256, previous_sha256=previous_ref.sha256))

    class View:
        def get(self, collection, key):
            return dict(invocation=invocation) if collection == 'skill_invocations' and key == 'fixture' else None
        def reference(self, collection, key):
            return refs.get(key) if collection == 'research_artifacts' else None
        def references(self, collection):
            return []
        def read_object(self, ref):
            return objects[ref.sha256]

    revision = dict(schema_version=research_revision.PREPARATION_SCHEMA, request_id='revision-fixture',
                    target_ref=target_ref.as_dict(), instructions='Complete the declared preparation.',
                    origin=dict(kind='preparation_contract'))
    monkeypatch.setattr(research_revision, 'invocation_request',
                        lambda view, invocation_id: revision if with_revision else None)
    view = View()
    original = deepcopy(objects)
    raw = messages(capability, frozen, previous)
    sent = dict(raw, system=research_revision.revision_system(view, 'fixture', raw['system'], role=role))
    binding = bound_model_input(view, role=role, invocation_id='fixture')
    assert binding[0] == (spec_ref, previous_ref)
    validate_bound_model_input(binding, **sent)
    if with_revision and role == 'proposer':
        assert sent['system'] != raw['system']
        with pytest.raises(StateStoreError, match='source-bound'):
            validate_bound_model_input(binding, **raw)
    else:
        assert sent == raw
    for field in ('system', 'prompt'):
        with pytest.raises(StateStoreError, match='source-bound'):
            validate_bound_model_input(binding, **dict(sent, **{field: sent[field] + ' altered'}))
    assert objects == original


@pytest.mark.parametrize('wire', [None, 'utf8-structured/v1', 'utf8-json/v1'])
def test_source_bound_capsule_preserves_json_data(monkeypatch, wire):
    import json
    from edara.agent import research_context
    from edara.agent.research_memory import MemoryQuery, MemoryResult, build_context_capsule
    from edara.agent.store_v2 import StateRef

    prompt = json.dumps(dict(text='科学约束', values=[True, 1, 1.0], nested=dict(seed=1001))) + '\n'
    binding = ((), dict(system='Keep all scientific rules.', prompt=prompt))
    monkeypatch.setattr(research_context, 'bound_model_input', lambda *args, **kwargs: binding)
    monkeypatch.setattr(research_context, 'context_sources', lambda *args, **kwargs: (set(), set()))
    result = MemoryResult(MemoryQuery(StateRef('fixture', 1, 'a'*64), 'proposer', 'scope', 'goal'),
                          'b'*64, (), 'lexical_baseline')
    def capsule(system=binding[1]['system'], text=prompt):
        return build_context_capsule(result, instructions=system, model_identity={'model':'fixture'},
            count_tokens=research_context.request_token_upper_bound,
            tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
            token_limit=100000, request_token_limit=100000, request_prompt=text,
            compact_request=True, capture_sources=True, wire_encoding=wire)
    research_context.validate_source_coverage(None, capsule(), invocation='fixture')
    # Harmless representation changes are accepted only by the saved-context check.
    alternate = json.dumps(json.loads(prompt), ensure_ascii=False, indent=2)
    if wire:
        research_context.validate_source_coverage(None, capsule(text=alternate), invocation='fixture')
    else:
        with pytest.raises(StateStoreError, match='source-bound'):
            research_context.validate_source_coverage(None, capsule(text=alternate), invocation='fixture')
    with pytest.raises(StateStoreError, match='source-bound'):
        research_context.validate_bound_model_input(binding, system=binding[1]['system'], prompt=alternate)
    for values in ([1, 1, 1.0], [True, 1.0, 1.0], [True, 1.0, 1]):
        changed = json.loads(prompt); changed['values'] = values
        with pytest.raises(StateStoreError, match='source-bound'):
            research_context.validate_source_coverage(None, capsule(text=json.dumps(changed)), invocation='fixture')
    for field, value in (('text', 'Changed rule'), ('nested', dict(seed=1002))):
        changed = json.loads(prompt); changed[field] = value
        with pytest.raises(StateStoreError, match='source-bound'):
            research_context.validate_source_coverage(None, capsule(text=json.dumps(changed)), invocation='fixture')
    with pytest.raises(StateStoreError, match='source-bound'):
        research_context.validate_source_coverage(None, capsule(system='Changed instructions.'), invocation='fixture')
