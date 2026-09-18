"""Exercise real urllib/http.client boundaries with synthetic sockets, no network."""
import io
import json
import socket
import ssl

import pytest
import test_agent_model_transport as model
from edara.agent.call_journal import CallOutcomeUnknown
from edara.agent.network_state import NETWORK_CODEC, NetworkBudgetExceeded, network_usage, validate_network_transition
from edara.agent.run_control import CONTROL_CODECS, CONFIG_SCHEMA, control_batch, validate_control_transition
from edara.agent.store_v2 import AgentStateStoreV2
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.errors import LLMError
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient
from edara.network_policy import NetworkPolicy, NetworkMode, ProxyMode
from test_agent_kernel_contracts import NOW

CODECS = (*model.CODECS, *CONTROL_CODECS, NETWORK_CODEC)
VALIDATORS = model.VALIDATORS | {'network': validate_network_transition, 'control': validate_control_transition}


class RawPolicy(NetworkPolicy):
    @property
    def cache_write(self): return False


@pytest.fixture(autouse=True)
def budget_scope():
    LLMClient.clear_budget()
    yield
    LLMClient.clear_budget()


def create(path, monkeypatch, limit=10):
    original = model.payload
    def payload(store, **kwargs):
        root = original(store, **kwargs)
        root['permission_ceiling']['network'] = True
        config = {'billing_policy': model._policy(),
            'control': {'schema_version': CONFIG_SCHEMA, 'target': 'evidence-prefix',
            'limits': dict(max_steps=96, max_executor_calls=88, max_network_requests=limit, max_download_bytes=10000)}}
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, json.dumps(config).encode()).as_dict()
        return root
    monkeypatch.setattr(model, 'payload', payload)
    monkeypatch.setattr(model, 'create_empty', lambda path: AgentStateStoreV2.create(path,
        codecs=CODECS, validators=VALIDATORS, source_manifest={'fixture': 'connection recovery'}))
    store = model.create(path)
    store.commit(store.head(), control_batch(store, status='running', reason_code='initialized', created_at=NOW))
    return store


def transport(store, ledger, proxy=False):
    runner = model.transport(store, ledger)
    runner.client.network_policy = RawPolicy(mode=NetworkMode.STRICT, mode_source='fixture',
        proxy_mode=ProxyMode.EXPLICIT if proxy else ProxyMode.DIRECT,
        configured_proxy='http://127.0.0.1:7897' if proxy else None)
    runner.client._policy_enforced = True
    return runner


def sockets(monkeypatch, failure, *, proxy=False):
    state = {'connects': 0, 'writes': [], 'closed': [], 'tls': 0}
    class Sock:
        def settimeout(self, timeout): pass
        def setsockopt(self, *args): pass
        def connect(self, address):
            state['connects'] += 1
            if failure == 'tcp_all' or failure == 'tcp_once' and state['connects'] == 1:
                raise TimeoutError(10060, 'synthetic connect timeout')
        def close(self): state['closed'].append(self)
        def sendall(self, value):
            state['writes'].append(value)
            if failure == 'write': raise TimeoutError('synthetic partial write')
        def makefile(self, *args):
            if proxy and not getattr(self, 'tunneled', False):
                self.tunneled = True
                return io.BytesIO(b'HTTP/1.1 200 Connection established\r\n\r\n')
            if failure == 'headers' or failure == 'headers_once' and state['connects'] == 1:
                class TimeoutReader(io.BytesIO):
                    def readline(self, *args): raise TimeoutError('synthetic header timeout')
                return TimeoutReader()
            raw = model.response_bytes()
            if failure == 'redirect':
                return io.BytesIO(b'HTTP/1.1 307 Temporary Redirect\r\nLocation: https://provider.test/other\r\nContent-Length: 0\r\n\r\n')
            length = len(raw)
            if failure == 'body' or failure == 'body_once' and state['connects'] == 1: raw = raw[:10]
            return io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: '+str(length).encode()+b'\r\n\r\n'+raw)
    def wrap(context, sock, **kwargs):
        state['tls'] += 1
        if failure == 'cert': raise ssl.SSLCertVerificationError('synthetic invalid certificate')
        if failure == 'tls_once' and state['tls'] == 1: raise ssl.SSLEOFError('synthetic TLS reset')
        return sock
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1',443))])
    monkeypatch.setattr(socket, 'socket', lambda *a, **k: Sock())
    monkeypatch.setattr(ssl.SSLContext, 'wrap_socket', wrap)
    return state


@pytest.mark.parametrize('failure,proxy', [('tcp_once',False), ('tls_once',False), ('tls_once',True)])
def test_presend_reconnect_has_one_model_call_and_two_network_reservations(tmp_path, monkeypatch, failure, proxy):
    state = sockets(monkeypatch, failure, proxy=proxy)
    ledger = LLMBudgetLedger(model._policy(), tmp_path/'billing.json')
    with create(tmp_path, monkeypatch) as store:
        call, _ = model.prepare(store)
        result = transport(store, ledger, proxy).obtain(call)
        assert json.loads(result[0]) == {'answer':'fixture'}
        assert state['connects'] == 2
        assert sum(w.startswith(b'POST ') for w in state['writes']) == 1
        assert network_usage(store.view()) == dict(network_requests=2, download_bytes=0)
        assert len(ledger.receipt()['attempts']) == 1
        assert ledger.receipt()['attempts'][0]['status'] == 'completed'
        diagnostic = json.loads((tmp_path/'control/model_transfers'/f'{call}.json').read_text())
        assert diagnostic['schema_version'] == 'edara.model-transfer/v2'
        assert diagnostic['model_request_write_started'] is True
        assert [r['outcome'] for r in diagnostic['connection_attempts']] == ['failed','success']
        assert diagnostic['connection_attempts'][0]['error']['phase'] == ('tcp_connect' if failure == 'tcp_once' else 'tls')
        if proxy:
            assert sum(w.startswith(b'CONNECT ') for w in state['writes']) == 2
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS, writable=True) as store:
        assert transport(store, ledger, proxy).obtain(call) == result
        assert state['connects'] == 2 and len(ledger.receipt()['attempts']) == 1


@pytest.mark.parametrize('failure,attempts,phase,sent', [
    ('tcp_all',3,'tcp_connect',False), ('cert',1,'tls',False),
    ('write',1,'request_write',True), ('headers',1,'response_headers',True),
    ('body',1,'body',True), ('redirect',1,'response_headers',True)])
def test_no_retry_after_request_write_or_permanent_error(tmp_path, monkeypatch, failure, attempts, phase, sent):
    state = sockets(monkeypatch, failure)
    ledger = LLMBudgetLedger(model._policy(), tmp_path/'billing.json')
    with create(tmp_path, monkeypatch) as store:
        call, _ = model.prepare(store)
        with pytest.raises(LLMError): transport(store, ledger).obtain(call)
        assert state['connects'] == attempts
        assert network_usage(store.view())['network_requests'] == attempts
        assert len(ledger.receipt()['attempts']) == 1
        assert ledger.receipt()['attempts'][0]['status'] == 'billing_uncertain'
        path = tmp_path/'control/model_transfers'/f'{call}.json'
        diagnostic = json.loads(path.read_text())
        assert diagnostic['phase'] == phase
        assert diagnostic['model_request_write_started'] is sent
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=CODECS, validators=VALIDATORS, writable=True) as store:
        with pytest.raises(CallOutcomeUnknown): transport(store, ledger).obtain(call)
        assert network_usage(store.view())['network_requests'] == attempts
        assert state['connects'] == attempts and len(ledger.receipt()['attempts']) == 1
        assert json.loads(path.read_text()) == diagnostic


def test_network_limit_prevents_second_socket_attempt(tmp_path, monkeypatch):
    state = sockets(monkeypatch, 'tcp_once')
    ledger = LLMBudgetLedger(model._policy(), tmp_path/'billing.json')
    with create(tmp_path, monkeypatch, limit=1) as store:
        call, _ = model.prepare(store)
        with pytest.raises(NetworkBudgetExceeded): transport(store, ledger).obtain(call)
        assert state['connects'] == 1
        assert network_usage(store.view())['network_requests'] == 1
        assert len(ledger.receipt()['attempts']) == 1
        assert store.verify()['verdict'] == 'passed'
