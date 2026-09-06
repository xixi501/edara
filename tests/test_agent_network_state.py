import io
import json
from unittest.mock import patch
from urllib.error import HTTPError

import pytest
import control_fixture as f
from edara.agent.network_state import NetworkJournal, NetworkTransport, network_usage
from edara.agent.execution_state import prepare_skill
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import StateStoreError


def prepare_turn(store, loop, policy):
    for _ in range(10):
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        selected = turn['selected_action']
        if selected['action_type'] == 'execute_skill':
            skill = loop.registry.resolve(selected['capability_id'])
            if 'network' in skill.skill_spec['required_permissions']:
                break
        loop.step(created_at=f.NOW,policy_model=policy)
    else:
        raise AssertionError('No network Skill selected')
    inputs = loop.kernel.prepare_native_invocation(view=store.view(),capability_id=selected['capability_id'],
                                                   plan_node_id=selected['plan_node_id']).inputs
    call = build_skill_invocation(skill_spec=skill.skill_spec,source_state_ref=store.head().as_dict(),
        plan_node_id=selected['plan_node_id'],granted_permissions=skill.skill_spec['required_permissions'],inputs=inputs,created_at=f.NOW)
    prepare_skill(store,skill_spec=skill.skill_spec,invocation=call,turn_id=turn['turn_id'])
    return call['invocation_id']


def test_network_reservation_reopen_limits_and_no_implicit_resend(tmp_path):
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,*_ = f.setup(store,initialize=True)
        invocation = prepare_turn(store,loop,policy)
        journal = NetworkJournal(store)
        key = journal.prepare(invocation,{'url':'https://source.test/one'},byte_limit=1024**3)
        assert network_usage(store.view()) == {'network_requests':1,'download_bytes':1024**3}
        with pytest.raises(StateStoreError,match='budget'):
            journal.prepare(invocation,{'url':'https://source.test/two'},byte_limit=1)
    with f.open_store(tmp_path) as store:
        journal = NetworkJournal(store)
        with pytest.raises(StateStoreError,match='resent'):
            journal.prepare(invocation,{'url':'https://source.test/one'},byte_limit=1024**3)
        journal.receive(key,byte_count=10,outcome='success')
        assert network_usage(store.view()) == {'network_requests':1,'download_bytes':10}
        with pytest.raises(StateStoreError,match='repeat'):
            journal.receive(key,byte_count=0,outcome='failed')
        assert store.verify()['verdict'] == 'passed'


def test_search_internal_retry_counts_each_actual_request(tmp_path,monkeypatch):
    from edara.search.adapter import SearchAdapter
    import urllib.request
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,*_ = f.setup(store,initialize=True)
        meter = NetworkTransport(store)
        meter.bind_execution(prepare_turn(store,loop,policy))
        attempts = []
        class Opener:
            handlers=[]
            def open(self,request,timeout):
                attempts.append(request.full_url)
                if len(attempts)==1:
                    raise HTTPError(request.full_url,503,'temporary',{},None)
                return io.BytesIO(b'hello')
        adapter=SearchAdapter(rate_limit_delay=0,request_transport=meter)
        adapter._opener=Opener()
        monkeypatch.setattr('edara.search.adapter.time.sleep',lambda _:None)
        assert adapter._get_text('https://source.test/paper','arxiv','fetch') == 'hello'
        assert network_usage(store.view()) == {'network_requests':2,'download_bytes':5}
        assert store.verify()['verdict']=='passed'


def test_openalex_pdf_hash_and_metered_bytes(tmp_path,monkeypatch):
    import hashlib
    from email.message import Message
    from edara.network_policy import load_network_policy
    from edara.search.openalex_fulltext import fetch_openalex_oa_pdf
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,*_ = f.setup(store,initialize=True)
        meter=NetworkTransport(store);meter.bind_execution(prepare_turn(store,loop,policy))
        data=b'%PDF-1.7\nsynthetic\n%%EOF'
        class Response(io.BytesIO):
            headers=Message()
            headers['Content-Type']='application/pdf'
            def geturl(self):return 'https://example.org/paper.pdf'
        class Opener:
            handlers=[]
            def open(self,request,timeout):return Response(data)
        monkeypatch.setattr('edara.search.openalex_fulltext.urllib.request.build_opener',lambda *args:Opener())
        result=fetch_openalex_oa_pdf('https://example.org/paper.pdf',
            network_policy=load_network_policy({'network':{'mode':'strict'}}),request_transport=meter)
        assert result.sha256==hashlib.sha256(data).hexdigest()
        assert network_usage(store.view())=={'network_requests':1,'download_bytes':len(data)}
