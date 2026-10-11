"""Current scientific material has a versioned route; old requests stay exact."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent import research_revision as revision
from edara.agent.scientific_authority import specs
from edara.agent.scientific_skills import ScientificSkill, messages, model_input
from edara.agent.store_v2 import ObjectRef


def reference(kind, schema, char):
    return ObjectRef('fixture-run', kind, schema, char*64, 10)


@pytest.mark.parametrize('version', ['v1','v2','v3','v4'])
def test_saved_science_version_selects_current_or_exact_legacy_system(monkeypatch, version):
    old = dict(schema_version=revision.SOURCE_SCIENTIFIC_SCHEMA, request_id='old-revision',
        target_ref=reference('research_artifact','edara.hypothesis-candidate/v1','a').as_dict(),
        execution_ref=reference('skill_execution','edara.agent-skill-execution/v2','b').as_dict(),
        instructions='Fix the old located finding.')
    context = dict(record={'obsolete_parameter':17}, sources={'method':{'old':'source'}}, related_materials=[])
    prepared = dict(invocation={'capability_id':'science.define'},skill_spec={'skill_version':version})
    view = SimpleNamespace(get=lambda *_:prepared, references=lambda *_:[])
    monkeypatch.setattr(revision,'invocation_request',lambda *_:old)
    monkeypatch.setattr(revision,'read_skill_execution',lambda *_:{'skill_invocation':{'capability_id':'proposal.hypothesis.compose'}})
    monkeypatch.setattr(revision,'revision_context',lambda *_:context)
    actual = revision.revision_system(view,'call','SYSTEM',role='proposer')
    if version in {'v3','v4'}:
        assert actual == 'SYSTEM'
    else:
        body = {k:old[k] for k in ('request_id','target_ref','instructions')}
        body['scientific_revision_context'] = context
        assert actual == 'SYSTEM\n\nEarly scientific feasibility findings (does not override source validity or scientific review):\n' + json.dumps(body,ensure_ascii=True,sort_keys=True)


@pytest.mark.parametrize('capability,role', [('science.define','proposer'),('science.review','scientific_reviewer')])
def test_direct_scientific_obligation_keeps_references_without_old_material(monkeypatch, capability, role):
    target = reference('research_artifact','edara.scientific-definition/v1','a').as_dict()
    old = dict(schema_version=revision.SOURCE_SCIENTIFIC_SCHEMA,request_id='direct-scientific-revision',
        target_ref=target,execution_ref=reference('skill_execution','edara.agent-skill-execution/v2','b').as_dict(),
        instructions='Resolve the actual remaining identified source condition.',
        origin=dict(kind='scientific_feasibility',record_ref=target,sources={'method':target}))
    view = SimpleNamespace(get=lambda *_:dict(invocation={'capability_id':capability},skill_spec={'skill_version':'v3'}))
    monkeypatch.setattr(revision,'invocation_request',lambda *_:old)
    monkeypatch.setattr(revision,'read_skill_execution',lambda *_:{'skill_invocation':{'capability_id':capability}})
    monkeypatch.setattr(revision,'revision_context',lambda *_:pytest.fail('Old source documents must not be expanded.'))
    output = revision.revision_system(view,'call','SYSTEM',role=role)
    body = json.loads(output.split(':\n',1)[1])
    assert body == dict(request_id=old['request_id'],target_ref=target,instructions=old['instructions'],
                        finding_ref=target,original_source_refs=old['origin']['sources'])


def test_current_science_input_preserves_exact_sources_rubrics_and_output_repair(monkeypatch):
    from test_proposal_rubrics_science import fixture
    from edara.agent import output_feedback
    workspace, data, values = fixture()
    key = workspace.write_json(data)['sha256']
    input_ref = reference('research_artifact',data['schema_version'],'e')
    prepared = dict(skill_spec=specs(rubrics=True,current_sources=True)[0],invocation=dict(
        capability_id='science.define',invocation_id='current',plan_node_id='node',
        inputs=dict(input_sha256=key,definition_sha256='0'*64)))
    request_ref = reference('model_request','edara.agent-model-request/v1','f')
    def get(collection, identifier):
        if collection == 'skill_invocations':return prepared
        if collection == 'model_calls':return {'request_ref':request_ref.as_dict()}
        if collection == 'repair_requests':return {'retained':'repair'}
    def read(ref):
        if ref == input_ref:return data
        if ref == request_ref:return {'operation_id':'current:model:proposer:0'}
        return workspace.read_json(ref.sha256)
    view = SimpleNamespace(get=get,read_object=read,reference=lambda *_:input_ref)
    monkeypatch.setattr(output_feedback,'repair_feedback',lambda *_:None)
    refs, body = model_input(view,role='proposer',invocation_id='current')
    expected = messages('science.define',data,values,current_sources=True)
    assert body == expected and len(refs) == 5
    parsed = json.loads(body['prompt'])
    for field, value in [('sources',values),('experiment_commitment',data['experiment_commitment']),
                         ('proposal_rubrics',data['proposal_rubrics']),('author_alignments',data['author_alignments'])]:
        assert parsed[field] == value
    assert 'ExperimentPlan has no experiment_commitment field' in parsed['instruction']
    feedback = {'call_ids':['failed-exact-call']}
    monkeypatch.setattr(output_feedback,'repair_feedback',lambda *_:feedback)
    monkeypatch.setattr(output_feedback,'previous_output',lambda *_:{'retained':'failed-output'})
    def repair(prompt, actual, request, role, *, previous):
        assert prompt == expected['prompt'] and actual == feedback
        assert request == {'retained':'repair'} and role == 'proposer' and previous == {'retained':'failed-output'}
        return prompt + '\nEXACT CURRENT OUTPUT REPAIR'
    monkeypatch.setattr(output_feedback,'corrected_output_prompt',repair)
    assert model_input(view,role='proposer',invocation_id='current')[1]['prompt'].endswith('EXACT CURRENT OUTPUT REPAIR')
    # A saved v2 input reconstructs its old prompt despite the current v3 consumer.
    prepared['skill_spec'] = specs(rubrics=True)[0]
    monkeypatch.setattr(output_feedback,'repair_feedback',lambda *_:None)
    assert model_input(view,role='proposer',invocation_id='current')[1] == messages('science.define',data,values)


@pytest.mark.parametrize('version', ['v2','v3'])
def test_saved_consumer_executes_original_prompt_without_stage_instructions(version):
    from test_proposal_rubrics_science import fixture
    from test_scientific_feasibility import definition
    from proposal_fixture import PROPOSER_IDENTITY, _model_receipt, _execute
    from edara.agent.scientific_skills import DEFINITION_CONTRACT
    from edara.agent.resume_state import prepared_consumer
    workspace, data, values = fixture()
    seen=[]
    class Model:
        def call(self, **request):
            seen.append(request)
            return ({k:definition()[k] for k in DEFINITION_CONTRACT},
                _model_receipt(PROPOSER_IDENTITY,role='research_proposer',label='legacy-science'),
                dict(cost_microusd=0,model_calls=1,executor_calls=1,network_requests=0))
    skill=ScientificSkill(workspace,'science.define',model=Model(),identity=PROPOSER_IDENTITY,rubrics={})
    assert skill.skill_spec['skill_version']=='v4'
    old=specs(rubrics=True,current_sources=version=='v3')[0]
    bound=prepared_consumer(skill,dict(skill_spec=old,invocation={'granted_permissions':old['required_permissions']}))
    before=deepcopy(values)
    _execute(bound,dict(input_sha256=workspace.write_json(data)['sha256'],definition_sha256='0'*64))
    assert seen==[messages('science.define',data,values,current_sources=version=='v3')] and values==before


def test_native_current_science_stops_after_independent_review_and_replays(tmp_path,monkeypatch,request):
    import test_agent_native_proposal as native
    from test_proposal_rubrics_native import run_native_rubrics
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.output_context import scientific_prompt
    original=native.advance_to
    class Finished(Exception):pass
    def advance(loop,policy,capability,*args,**kwargs):
        if capability!='proposal.design.review':return original(loop,policy,capability,*args,**kwargs)
        original(loop,policy,'science.review')
        from api_research_fixture import NOW
        loop.step(created_at=NOW,policy_model=policy)
        view=loop.store.view()
        executions=[e for e in read_skill_executions(view) if e['skill_invocation']['capability_id'] in {'science.define','science.review'}]
        assert len(executions)==2
        assert all(e['skill_spec']['skill_version']=='v4' and e['skill_result']['outputs']['passed'] for e in executions)
        calls=[]
        for e in executions:
            prefix=e['skill_invocation']['invocation_id']+':model:'
            for _,ref in view.references('model_calls'):
                call=view.read_object(ref);saved=view.read_object(ObjectRef.parse(call['request_ref']))
                if saved['operation_id'].startswith(prefix):
                    body=json.loads(scientific_prompt(view,saved))
                    assert 'ExperimentPlan has no experiment_commitment field' in body['instruction']
                    assert body['stage_contract']['stage']=='design_feasibility_before_preparation_and_complete_experiment'
                    assert body['proposal_rubrics'] and body['author_alignments']
                    calls.append(ref)
        assert len(calls)==2 and not view.references('subject_calls')
        assert loop.store.verify()['verdict']=='passed'
        raise Finished()
    monkeypatch.setattr(native,'advance_to',advance)
    with pytest.raises(Finished):run_native_rubrics(tmp_path,monkeypatch,request)
