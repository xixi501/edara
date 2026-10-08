import io
from types import SimpleNamespace

import pytest

from edara.llm import transfer_diagnostics as td


def test_keepalive_chunks_do_not_reset_total_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(td.time, 'monotonic', lambda:clock[0])
    class Response:
        status = 200
        headers = {}
        length = None
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read1(self,_):
            clock[0] += 3.0
            return b' '
    observed = []
    with pytest.raises(TimeoutError, match='total response deadline'):
        td.read_response(lambda:Response(), SimpleNamespace(data=b'{}'), timeout=5,
            observer=lambda row,partial:observed.append((row,partial)))
    assert clock[0] == 6
    assert observed[0][0]['status'] == 'interrupted'
    assert observed[0][1] == b'  '


def test_each_native_socket_read_uses_only_remaining_total_time(monkeypatch):
    clock = [0.0];timeouts=[]
    monkeypatch.setattr(td.time,'monotonic',lambda:clock[0])
    class Response:
        status=200;headers={};length=None
        fp=SimpleNamespace(raw=SimpleNamespace(_sock=SimpleNamespace(settimeout=timeouts.append)))
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read1(self,_):
            clock[0]+=1
            return b'x' if clock[0]<3 else b''
    assert td.read_response(lambda:Response(),SimpleNamespace(data=b'{}'),timeout=5)==b'xx'
    assert timeouts[0]==5
    assert min(timeouts)==2
    assert timeouts==sorted(timeouts,reverse=True)


def test_connection_write_headers_and_body_share_one_deadline(monkeypatch):
    from edara.llm import https_connection as hc
    clock=[0.0];stages=[];observed=[]
    monkeypatch.setattr(td.time,'monotonic',lambda:clock[0])
    class Socket:
        timeout=None
        def settimeout(self,value):self.timeout=value
    sock=Socket()
    class Response:
        status=200;headers={};length=None;reads=0
        fp=SimpleNamespace(raw=SimpleNamespace(_sock=sock))
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read1(self,_):
            self.reads+=1
            stages.append(('body',clock[0],sock.timeout))
            if self.reads==1:
                clock[0]+=2
                return b'saved'
            clock[0]+=sock.timeout
            raise TimeoutError('The remaining total timeout elapsed during read.')
    def connect(connection):
        clock[0]+=2
        connection.sock=sock
    def tls(*args,**kwargs):
        stages.append(('tls',clock[0],sock.timeout))
        clock[0]+=1
        return sock
    def send(connection,data):
        stages.append(('write',clock[0],sock.timeout))
        clock[0]+=1
    def headers(connection):
        stages.append(('headers',clock[0],sock.timeout))
        clock[0]+=1
        return Response()
    monkeypatch.setattr(hc.http.client.HTTPConnection,'connect',connect)
    monkeypatch.setattr(hc.http.client.HTTPSConnection,'send',send)
    monkeypatch.setattr(hc.http.client.HTTPSConnection,'getresponse',headers)
    trace=hc.ConnectionTrace()
    connection=hc.TrackedHTTPSConnection('provider.invalid',trace=trace,timeout=10)
    connection._context=SimpleNamespace(wrap_socket=tls)
    def open_response():
        connection.connect()
        connection.send(b'{}')
        return connection.getresponse()
    with pytest.raises(TimeoutError):
        td.read_response(open_response,SimpleNamespace(data=b'{}'),timeout=10,
            connection_trace=trace,observer=lambda row,partial:observed.append((row,partial)))
    assert trace.transfer_deadline==10 and clock[0]==10
    assert stages==[('tls',2,8),('write',3,7),('headers',4,6),('body',5,5),('body',7,3)]
    assert observed[0][0]['elapsed_seconds']==10
    assert observed[0][1]==b'saved'
