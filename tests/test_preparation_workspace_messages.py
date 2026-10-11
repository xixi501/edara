import hashlib
import json

import pytest

from edara.agent import preparation as contract,preparation_workspace as workspace
from edara.agent.contracts import canonical_json_bytes
from edara.agent.preparation_skills import messages
from edara.agent.store_v2 import ObjectRef
from test_preparation_execution import spec


def interface_case(environment=None):
    original=spec();requirement=original['requirement'];data=canonical_json_bytes({'values':[2,4,6]})
    if environment is not None:requirement['environment'].update(environment)
    requirement['inputs']=[dict(path='samples/data.json',resource_id='data',
                               sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data))]
    requirement['scientific_rules']='Sum the input values and multiply by the fixed configuration factor three.'
    requirement['outputs']=[dict(path='stats.json',format='json',max_bytes=1024)]
    requirement['acceptance']=[dict(rule_id='total',path='stats.json',kind='json_equals',pointer=[],expected={'total':36})]
    frozen=contract.build_spec(ObjectRef.parse(original['source_ref']),requirement,{},created_at=original['created_at'],
                               workspace=workspace.configuration())
    previous=dict(phase='environment',passed=True,details=dict(files=[]))
    program=dict(schema_version=workspace.PROGRAM,revision=0,files={'prepare.py':'pass'})
    author=json.loads(messages('preparation.generate',frozen,previous)['prompt'])
    reviewer=json.loads(messages('preparation.review',frozen,program)['prompt'])
    return frozen,data,author,reviewer


def test_v2_author_and_reviewer_share_actual_execution_contract():
    frozen,_,author,reviewer=interface_case();actual=author['execution_contract']
    assert actual==reviewer['execution_contract']
    assert actual['command']==['python','-I','/code/prepare.py','--input','/inputs/manifest.json','--output','/outputs/result.json']
    assert actual['working_directory']=='/outputs'
    assert actual['source_and_configuration_directory']=='/code'
    assert actual['input_manifest']['contents']=={key:frozen['requirement'][key] for key in ('inputs','randomness')}
    assert actual['input_manifest']['data_files']==[dict(manifest_path='samples/data.json',container_path='/inputs/data/samples/data.json')]
    assert 'not the scientific dataset' in actual['input_manifest']['meaning']
    assert actual['required_output_files']==['/outputs/stats.json']
    assert 'does not replace' in actual['output_rule']


def test_preparation_envelope_replays_both_saved_renderings():
    from edara.agent.output_correction_context import PREPARATION_ENVELOPE,replay_version
    frozen,_,author,_=interface_case()
    current=messages('preparation.generate',frozen,author['previous'])
    assert PREPARATION_ENVELOPE in author['instruction']
    legacy=dict(author,instruction=author['instruction'].replace(PREPARATION_ENVELOPE,''))
    old_prompt=canonical_json_bytes(legacy).decode()
    with replay_version(old_prompt):
        assert messages('preparation.generate',frozen,author['previous'])['prompt']==old_prompt
    with replay_version(current['prompt']):
        assert messages('preparation.generate',frozen,author['previous'])==current
    assert messages('preparation.generate',frozen,author['previous'])==current


@pytest.mark.parametrize('capability,expected',[
    ('preparation.generate','389d0c83c548bc7b3b5f649a8ea08cb53de2996e761e0d5db17ddf63846a647a'),
    ('preparation.review','d63de941de2eddcb1518cec620937a93c589c4c466b74f53ba8807e41f2e9cde'),
])
def test_v1_message_bytes_match_pre_fix_snapshot(capability,expected):
    previous=dict(phase='environment',passed=True,details=dict(files=[]))
    assert hashlib.sha256(canonical_json_bytes(messages(capability,spec(),previous))).hexdigest()==expected


@pytest.mark.parametrize('capability,role',[
    ('preparation.generate','proposer'),('preparation.review','scientific_reviewer'),
])
def test_v2_bound_input_reconstructs_same_execution_contract(capability,role):
    from types import SimpleNamespace
    from edara.agent.preparation_selection import model_input
    frozen,_,author,reviewer=interface_case()
    previous=(author if capability.endswith('generate') else reviewer)['previous']
    objects={contract.artifact_sha256(value):value for value in (frozen,previous)}
    refs={sha:ObjectRef('r','research_artifact',value.get('schema_version',contract.STAGE_RECORD),sha,
                        len(canonical_json_bytes(value))) for sha,value in objects.items()}
    spec_sha=contract.artifact_sha256(frozen);previous_sha=contract.artifact_sha256(previous)
    call=dict(capability_id=capability,plan_node_id='preparation',inputs=dict(spec_sha256=spec_sha,previous_sha256=previous_sha))
    view=SimpleNamespace(get=lambda collection,key:dict(invocation=call) if collection=='skill_invocations' else None,
        reference=lambda collection,key:refs.get(key),read_object=lambda ref:objects[ref.sha256])
    bound,rebuilt=model_input(view,role=role,invocation_id='fixture')
    assert bound==(refs[spec_sha],refs[previous_sha])
    assert rebuilt==messages(capability,frozen,previous)
    assert json.loads(rebuilt['prompt'])['execution_contract']==author['execution_contract']
