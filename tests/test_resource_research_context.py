"""Resource authors receive the actual experiment contract, without credentials."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from edara.agent.contracts import canonical_json_bytes
from edara.agent.prepared_subject_data import configuration as data_configuration
from edara.agent.resource_discovery import configuration, specs
from edara.agent.resource_skills import messages
from edara.agent.store_v2 import ObjectRef, StateStoreError


def fixture():
    reference = ObjectRef('fixture', 'run_capsule', 'fixture/v1', 'a'*64, 1).as_dict()
    config = dict(resource_discovery=configuration(), prepared_subject_data=data_configuration(),
        research=dict(intent='Run a model experiment.', constraints=['All conditions use one Subject model.'],
                      uncertainties=['Unknown effect.']),
        subject_api=None, analysis=dict(timeout_seconds=600, container=dict(
            image='sha256:'+'b'*64, cpus=1, memory_bytes=1024**3, pids_limit=64)))
    view = SimpleNamespace(get=lambda *_: dict(config_capsule=reference),
        read_blob=lambda _: canonical_json_bytes(config), read_object=lambda _: dict(initial_input_capsules=[]))
    candidate = dict(candidate_id='fixture:one', description='Uninspected prose. '*10000,
                     source='huggingface', repo='fixture/one', license='MIT', default_branch='main', query='risk')
    records = dict(search=dict(phase='search', passed=True, payload=dict(candidates=[candidate],
        failures=[dict(error='Another source unavailable')], network=[dict(status='failed',http_status=429)])),
        inspect=dict(phase='inspect', passed=True, payload=dict(inspections=[dict(candidate=candidate,
            documents=[dict(path='README.md', text='Complete inspected documentation.')],
            usage_conditions=['MIT'], files=[dict(path='data.json')], revision='c'*40)], failures=[])))
    return config, view, records, reference


@pytest.mark.parametrize('phase', ['plan', 'select'])
def test_v2_binds_research_and_reduces_only_uninspected_search_prose(phase):
    config, view, records, reference = fixture()
    # A replan after a failed inspection need not carry a successful inspection.
    if phase == 'plan':
        records['inspect']['payload']['inspections'] = []
    before = deepcopy(records)
    request = dict(phase=phase, history=list(records), task_ref=reference)
    legacy = json.loads(messages(request, records.__getitem__, view)['prompt'])
    modern = json.loads(messages(request, records.__getitem__, view, version='v2')['prompt'])
    assert records == before
    assert legacy['prior'] == records
    assert 'research_context' not in legacy
    assert modern['source_records'] == legacy['source_records']
    assert modern['research_context']['research'] == config['research']
    assert modern['research_context']['prepared_subject_data']['schema_version'] == 'edara.prepared-subject-data/v1'
    assert modern['prior']['inspect'] == records['inspect']
    projected = modern['prior']['search']['payload']
    assert projected['failures'] == records['search']['payload']['failures']
    assert 'network' not in projected
    candidate = projected['candidates'][0]
    assert 'description' not in candidate
    assert candidate['description_sha256'] == hashlib.sha256(
        records['search']['payload']['candidates'][0]['description'].encode()).hexdigest()
    if phase == 'plan':
        assert len(canonical_json_bytes(modern)) < 20000
        assert len(canonical_json_bytes(legacy)) > 96000


def test_v2_cannot_claim_unconfigured_prepared_subject_capability():
    config, view, records, reference = fixture()
    del config['prepared_subject_data']
    with pytest.raises(StateStoreError, match='prepared Subject'):
        messages(dict(phase='plan', history=[], task_ref=reference), records.__getitem__, view, version='v2')


def test_selector_v3_exposes_remaining_ids_and_requires_explicit_empty_selection():
    from edara.agent.resource_skills import validate_author
    config,view,records,reference=fixture()
    records['search']['payload']['candidates'].append(dict(candidate_id='fixture:two',description='Uninspected'))
    request=dict(phase='select',history=list(records),task_ref=reference)
    body=json.loads(messages(request,records.__getitem__,view,version='v3')['prompt'])
    assert body['uninspected_candidates']==['fixture:two']
    assert body['input_contract']=='edara.resource-research-input/v3'
    payload=dict(decision='inspect_more',candidate_id=None,paths=[],packages=[],
        comparisons=[dict(candidate_id='fixture:one',suitability='Not suitable.')],rationale='Check the next batch.')
    assert validate_author('select',payload,records,config['resource_discovery'],version='v3',remaining=['fixture:two'])==payload
    for version in ('v1','v2'):
        with pytest.raises(StateStoreError,match='Invalid resource selection'):
            validate_author('select',payload,records,config['resource_discovery'],version=version,remaining=['fixture:two'])
    for changed,remaining in [(payload,[]),(dict(payload,candidate_id='fixture:two'),['fixture:two']),
            (dict(payload,paths=['data.json']),['fixture:two']),(dict(payload,packages=['table']),['fixture:two']),
            (dict(payload,paths=None),['fixture:two']),(dict(payload,packages={}),['fixture:two'])]:
        with pytest.raises(StateStoreError,match='Inspect-more'):
            validate_author('select',changed,records,config['resource_discovery'],version='v3',remaining=remaining)


def test_model_and_inspection_resource_specs_change_version():
    before = specs()
    after = specs(model_version='v2')
    assert {s['capability_id'] for s in before} == {s['capability_id'] for s in after}
    for old, new in zip(before, after):
        version = 'v4' if old['capability_id']=='resource.inspect' else 'v3' if old['capability_id']=='resource.select' else 'v2' if old['capability_id'] in {'resource.plan','resource.prepare'} else 'v1'
        assert {k:v for k,v in new.items() if k!='skill_spec_id'} == {
            k:v for k,v in dict(old,skill_version=version).items() if k!='skill_spec_id'}
        assert (new['skill_spec_id'] != old['skill_spec_id']) is (version != 'v1')


def test_native_resource_v2_call_rebuilds_from_saved_skill_contract(tmp_path):
    import resource_discovery_fixture as f
    from edara.agent import runtime
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.runtime_config import template
    from edara.agent.resource_selection import model_input
    config=template('exploratory-experiment',proposal_rubrics=True,
        preparation_workspace=True,resource_discovery=True,prepared_subject_data=True)
    offline=f.configuration()
    for key in ('roles','network','memory','analysis'):
        config[key]=offline[key]
    topic=tmp_path/'topic.md'
    topic.write_text('Synthetic first experiment context.',encoding='utf8')
    def ports(*args):
        base,_,base_models,_=f.base.build_ports(*args)
        registry,policy,models,network=f.ports()(*args)
        registry._skills.update(base._skills)
        return registry,policy,(*models,*base_models),network
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=config,
            target='exploratory-experiment',ports_builder=ports) as task:
        for _ in range(4):
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            done=[r for r in read_skill_executions(task.store.view())
                  if r['skill_invocation']['capability_id']=='resource.plan']
            if done:break
        assert len(done)==1
        invocation=done[0]['skill_invocation']['invocation_id']
        saved=task.store.view().get('skill_invocations',invocation)
        assert saved['skill_spec']['skill_version']=='v2'
        _,body=model_input(task.store.view(),role='proposer',invocation_id=invocation)
        assert json.loads(body['prompt'])['research_context']['research']==config['research']
        task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
        assert task.store.verify()['verdict']=='passed'
