"""Bounded inspection resumes saved candidates without repeating search or failures."""
import copy

import pytest

from edara.agent.resource_skills import inspection_candidates


def records():
    return dict(search=dict(phase='search', payload=dict(candidates=[
        dict(candidate_id=name) for name in ('one', 'two', 'three')])),
        first=dict(phase='inspect', payload=dict(inspections=[dict(candidate=dict(candidate_id='one'))], failures=[])),
        second=dict(phase='inspect', payload=dict(inspections=[], failures=[dict(candidate_id='two', error='HTTP 403')])))


def test_batches_preserve_legacy_prefix_and_skip_successes_and_failures():
    rows=records(); before=copy.deepcopy(rows)
    request=dict(history=['search','first','second'])
    authority=dict(max_inspections=1)
    assert inspection_candidates(request,rows.__getitem__,authority,version='v1') == [dict(candidate_id='one')]
    assert inspection_candidates(request,rows.__getitem__,authority,version='v2') == [dict(candidate_id='three')]
    rows['new-search']=dict(phase='search',payload=dict(candidates=[dict(candidate_id='one')]))
    assert inspection_candidates(dict(history=[*request['history'],'new-search']),rows.__getitem__,authority,version='v2') == [dict(candidate_id='one')]
    assert {k:rows[k] for k in before} == before


@pytest.mark.parametrize('record,retries',[
    (dict(status='failed',http_status=None,size_bytes=0,error='URLError: TLS EOF'),1),
    (dict(status='failed',http_status=403,size_bytes=0,error='URLError: denied'),0),
    (dict(status='failed',http_status=None,size_bytes=10,error='TimeoutError: partial'),0),
    (dict(status='failed',http_status=None,size_bytes=0,error='StateStoreError: budget'),0),
])
def test_only_empty_transient_transport_failures_receive_one_retry(record,retries):
    from edara.agent.resource_fetch import RetryingInspectionFetch,ResourceUnavailable
    class Fetch:
        config={}
        def __init__(self):self.calls=[]
        def get(self,source,url,**kwargs):
            self.calls.append((source,url,kwargs))
            raise ResourceUnavailable('saved failure',evidence=record)
    fetch=Fetch()
    with pytest.raises(ResourceUnavailable):RetryingInspectionFetch(fetch).get('github','https://api.github.com/fixture',accept='text/plain')
    assert len(fetch.calls)==1+retries
    if retries:assert fetch.calls[-1][2]==dict(accept='text/plain',attempt=1)


def test_native_transient_document_retry_preserves_failure_and_replays(tmp_path,monkeypatch):
    import resource_discovery_fixture as fixture
    from edara.agent import runtime
    from edara.agent.resource_discovery import specs
    from edara.agent.resource_selection import history
    config=fixture.configuration();config['resource_discovery'].update(max_inspections=1,max_rounds=1)
    underlying,http,docker=fixture.complete_ports(tmp_path,transient_document=True)
    def ports(*args):
        registry,policy,models,network=underlying(*args)
        registry.resolve('resource.inspect')._spec=next(s for s in specs(model_version='v2') if s['capability_id']=='resource.inspect')
        return registry,policy,models,network
    topic=tmp_path/'topic.md';topic.write_text('Inspect a documented source.',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=config,target='resource-preparation',ports_builder=ports) as task:
        from edara.agent.resource_fetch import ResourceFetch
        class Crash(BaseException):pass
        original=ResourceFetch.get
        def interrupt_after_saved_retry(self,*args,**kwargs):
            result=original(self,*args,**kwargs)
            if kwargs.get('attempt')==1:raise Crash()
            return result
        with monkeypatch.context() as patch:
            patch.setattr(ResourceFetch,'get',interrupt_after_saved_retry)
            with pytest.raises(Crash):
                for _ in range(12):task.loop.step(created_at=runtime.now(),policy_model=task.policy)
        before_http=list(http)
    with runtime.resume_run(tmp_path/'run',ports_builder=ports) as task:
        for _ in range(4):
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            rows=[e for e in history(task.store.view()) if e['skill_invocation']['capability_id']=='resource.inspect']
            if rows:break
        assert len(rows)==1
        assert http==before_http
        view=task.store.view();r=view.read_object(view.reference('research_artifacts',rows[0]['skill_result']['outputs']['record_sha256']))
        assert r['passed'] is True
        network=[n for n in r['payload']['network'] if n['url'].endswith('README.md')]
        assert [n['status'] for n in network]==['failed','ok']
        import json
        saved=[json.loads(view.read_blob(view.reference('research_artifacts',n['response_record_sha256']))) for n in network]
        assert [n['request']['attempt'] for n in saved]==[0,1]
        assert sum(url.endswith('README.md') for url in http)==2
        before=(list(http),task.store.head())
        assert task.store.verify()['verdict']=='passed'
        assert before==(http,task.store.head())


@pytest.mark.parametrize('modern',[False,True])
def test_native_failed_batch_reaches_remaining_candidate_and_replays(tmp_path,modern):
    import resource_discovery_fixture as fixture
    from edara.agent import runtime
    from edara.agent.resource_discovery import specs
    from edara.agent.resource_selection import next_request,history
    config=fixture.configuration()
    config['resource_discovery'].update(max_inspections=1,max_rounds=1)
    underlying,http,docker=fixture.complete_ports(tmp_path,unlicensed_first=True)
    def ports(*args):
        registry,policy,models,network=underlying(*args)
        if modern:
            registry.resolve('resource.inspect')._spec=next(s for s in specs(model_version='v2') if s['capability_id']=='resource.inspect')
        return registry,policy,models,network
    topic=tmp_path/'topic.md';topic.write_text('Find documented public data.',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=config,target='resource-preparation',ports_builder=ports) as task:
        for _ in range(15):
            state=task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            inspected=[e for e in history(task.store.view()) if e['skill_invocation']['capability_id']=='resource.inspect']
            if inspected:break
        assert len(inspected)==1
        first=task.store.view().read_object(task.store.view().reference('research_artifacts',inspected[0]['skill_result']['outputs']['record_sha256']))
        assert first['passed'] is False
        request=next_request(task.store.view())
        if modern:
            assert request['phase']=='inspect' and request['round']==1
            from edara.agent.native_routing import native_routing_context
            from edara.agent.resource_selection import candidates
            menu=candidates(native_routing_context(task.store.view()))
            assert len(menu)==1
            assert '"remaining_count": 1' in menu[0]['description']
            assert '"next_batch": ["github:sample/two"]' in menu[0]['description']
        else:
            assert request is None
        task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
    with runtime.resume_run(tmp_path/'run',ports_builder=ports) as task:
        if modern:
            for _ in range(6):
                task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                inspected=[e for e in history(task.store.view()) if e['skill_invocation']['capability_id']=='resource.inspect']
                if len(inspected)==2:break
            assert len(inspected)==2
            last=task.store.view().read_object(task.store.view().reference('research_artifacts',inspected[-1]['skill_result']['outputs']['record_sha256']))
            assert last['passed'] is True
            assert [r['candidate']['repo'] for r in last['payload']['inspections']]==['sample/two']
            assert next_request(task.store.view())['phase']=='select'
        before=(list(http),list(docker.calls),task.store.head())
        assert task.store.verify()['verdict']=='passed'
        assert before==(http,docker.calls,task.store.head())
        assert all(http.count(url)==1 for url in set(http))


def test_native_selector_requests_next_batch_without_reinterpreting_stop(tmp_path):
    import resource_discovery_fixture as f
    from edara.agent import runtime
    from edara.agent.runtime_config import template
    from edara.agent.resource_selection import history,next_request
    config=template('exploratory-experiment',proposal_rubrics=True,
        preparation_workspace=True,resource_discovery=True,prepared_subject_data=True)
    offline=f.configuration()
    for key in ('roles','network','memory','analysis'):config[key]=offline[key]
    config['resource_discovery'].update(max_inspections=1,max_rounds=1)
    def author(body,result):
        if body['operation']=='resource.select':
            ids=[r['candidate']['candidate_id'] for r in body['prior']['inspect']['payload']['inspections']]
            more=bool(body['uninspected_candidates'])
            return dict(decision='inspect_more' if more else 'stop',
                comparisons=[dict(candidate_id=i,suitability='Synthetic batch rejection.') for i in ids],
                candidate_id=None,paths=[],packages=[],rationale='Inspect remaining candidates.' if more else 'No suitable candidate.')
        return result
    underlying,http,docker=f.complete_ports(tmp_path,author_fault=author)
    def ports(*args):
        base,_,base_models,_=f.base.build_ports(*args)
        registry,policy,models,network=underlying(*args)
        registry._skills.update(base._skills)
        return registry,policy,(*models,*base_models),network
    topic=tmp_path/'topic.md';topic.write_text('Compare documented data.',encoding='utf8')
    with runtime.create_run(tmp_path/'run',topic_path=topic,config=config,target='exploratory-experiment',ports_builder=ports) as task:
        for _ in range(24):
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            rows=history(task.store.view())
            selected=[e for e in rows if e['skill_invocation']['capability_id']=='resource.select']
            if len(selected)==2:break
        assert len(selected)==2
        view=task.store.view()
        records=[view.read_object(view.reference('research_artifacts',e['skill_result']['outputs']['record_sha256'])) for e in selected]
        assert [r['payload']['decision'] for r in records]==['inspect_more','stop']
        assert all(r['passed'] is False for r in records)
        inspected=[e for e in rows if e['skill_invocation']['capability_id']=='resource.inspect']
        assert len(inspected)==2
        assert next_request(view) is None
        task.loop.pause(created_at=runtime.now(),reason_code='user_paused')
        before=(list(http),list(docker.calls),task.store.head())
        assert task.store.verify()['verdict']=='passed'
        assert before==(http,docker.calls,task.store.head())
