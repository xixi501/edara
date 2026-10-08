from contextlib import contextmanager
from io import BytesIO
from hashlib import sha256
from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent.preparation_acquisition import PreparationAcquirer,checked_url,wheel_lock
from edara.agent.store_v2 import StateStoreError
from edara.agent import resources


class View:
    def __init__(self,url,data):
        self.ref=SimpleNamespace(sha256='a'*64)
        self.values={
            'resources':dict(resource_id='data',kind='data',description='fixture',locator=url,
                             identity=sha256(data).hexdigest(),available='declared'),
            'resource_grants':dict(resource_id='data',declaration_sha256=self.ref.sha256,
                actions=['download'],stages=['design'],max_bytes=100,max_cost_microusd=0,
                allowed_hosts=['example.org'],revoked=False)}
    def get(self,collection,key):
        payload=self.values.get(collection)
        if payload is None:return None
        return dict(schema_version=resources.SCHEMA,collection=collection,key='data',payload=payload,
                    source_state_ref=dict(schema_version='edara.agent-state-ref/v2',run_id='r',sequence=1,sha256='b'*64),command_id='fixture')
    def reference(self,collection,key):return self.ref


class Network:
    def __init__(self,data):self.data=data;self.calls=0
    @contextmanager
    def open(self,opener,request,*,timeout,max_bytes):
        self.calls+=1
        yield BytesIO(self.data)


def test_acquired_cache_does_not_bypass_revocation(tmp_path):
    data=b'fixed data';v=View('https://example.org/data',data);network=Network(data)
    a=PreparationAcquirer(network);args=dict(resource_id='data',expected_sha256=sha256(data).hexdigest(),
        size_bytes=len(data),adapter='https',destination=tmp_path/'data')
    assert not a.acquire(v,**args)['reused']
    assert a.acquire(v,**args)['reused'] and network.calls==1
    v.values['resource_grants']['revoked']=True
    with pytest.raises(StateStoreError,match='grant'):a.acquire(v,**args)
    assert network.calls==1


@pytest.mark.parametrize('bad',[b'wrong',b'fixed data plus hidden suffix'])
def test_download_wrong_bytes_never_become_artifact(tmp_path,bad):
    data=b'fixed data';v=View('https://example.org/data',data)
    a=PreparationAcquirer(Network(bad))
    with pytest.raises(StateStoreError,match='size or SHA256'):
        a.acquire(v,resource_id='data',expected_sha256=sha256(data).hexdigest(),size_bytes=len(data),
                  adapter='https',destination=tmp_path/'data')
    assert not (tmp_path/'data').exists()


@pytest.mark.parametrize('url',['http://example.org/x','https://elsewhere.org/x',
    'https://secret@example.org/x','https://example.org/x?token=secret','https://example.org:8443/x'])
def test_download_source_scope_is_explicit(url):
    with pytest.raises(StateStoreError):checked_url(url,['example.org'])


def test_wheel_lock_cannot_request_source_or_arbitrary_pip_options():
    w=dict(name='example',version='1.2.3',filename='example-1.2.3-py3-none-any.whl',sha256='a'*64)
    assert '--hash=sha256:' in wheel_lock([w])
    for bad in (dict(w,name='--index-url'),dict(w,version='https://example.org'),dict(w,filename='source.tar.gz')):
        with pytest.raises(StateStoreError):wheel_lock([bad])


@pytest.mark.parametrize('capability,category',[('preparation.acquire','preparation_data'),('preparation.environment','preparation_dependency')])
def test_preparation_network_category_cannot_use_legacy_or_other_stage(capability,category):
    from edara.agent.network_state import validate_network_transition,NETWORK_SCHEMA,PREPARATION_NETWORK_SCHEMA
    from edara.agent.store_v2 import digest
    identity=dict(invocation_id='prepared-fixture',request_sha256='a'*64)
    base=dict(schema_version=NETWORK_SCHEMA,operation_id='network-'+digest(identity),**identity,phase='prepared',
        source_state_ref=dict(schema_version='edara.agent-state-ref/v2',run_id='r',sequence=1,sha256='b'*64),
        reserved_bytes=100,received_bytes=0,outcome=None)
    class BoundView:
        def get(self,collection,key):
            return dict(invocation=dict(capability_id=capability)) if collection=='skill_invocations' else None
        def read_object(self,ref):return self.row
    view=BoundView()
    update=SimpleNamespace(collection='network_operations',key=base['operation_id'],value=SimpleNamespace(kind='network_operation'))
    batch=SimpleNamespace(updates=[update])
    for row in (base,dict(base,schema_version=PREPARATION_NETWORK_SCHEMA,
            operation_kind='preparation_dependency' if category=='preparation_data' else 'preparation_data')):
        view.row=row
        with pytest.raises(StateStoreError,match='category'):
            validate_network_transition(view,batch)
