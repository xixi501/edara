"""Metered public HTTP reads with durable, immutable response checkpoints."""
import hashlib
import json
import os
import uuid
import traceback
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urljoin, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from .contracts import canonical_json_bytes
from .resource_discovery import HOSTS, validate_config
from .store_v2 import StateStoreError, _checked_path


class ResourceUnavailable(StateStoreError):
    def __init__(self, message, *, evidence=None):
        super().__init__(message)
        self.evidence=evidence or {}


def atomic_bytes(path, raw):
    path=_checked_path(Path(path));path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        if path.read_bytes()!=raw:raise StateStoreError('Immutable resource checkpoint changed.')
        return
    temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.pending')
    try:
        with temp.open('xb') as stream:
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        try:os.link(temp,path)
        except FileExistsError:
            if path.read_bytes()!=raw:raise StateStoreError('Concurrent resource checkpoint changed.')
    finally:temp.unlink(missing_ok=True)


def checked_url(url, source, *, redirect=False):
    p=urlsplit(url)
    try:port=p.port
    except ValueError as error:raise StateStoreError('Invalid resource port.') from error
    if (p.scheme!='https' or p.hostname not in HOSTS[source] or p.username or p.password
            or p.fragment or port not in (None,443) or '\\' in url
            or any(ord(c)<32 for c in url)):
        raise StateStoreError('Resource URL is outside its registered public source.')
    if source=='github' and p.hostname=='raw.githubusercontent.com' and p.query:
        raise StateStoreError('GitHub raw resources cannot carry query parameters.')
    if source=='huggingface' and p.hostname!='huggingface.co' and not redirect:
        raise StateStoreError('HF storage URLs require a verified Hub redirect predecessor.')
    return p


def public_url(url):
    p=urlsplit(url)
    return p._replace(query='',fragment='').geturl()


class RetryingInspectionFetch:
    """One explicit, separately journaled retry for an empty transport failure."""
    def __init__(self,fetch):
        self.fetch=fetch;self.config=fetch.config

    def get(self,source,url,**kwargs):
        try:return self.fetch.get(source,url,**kwargs)
        except ResourceUnavailable as error:
            record=error.evidence
            if (record.get('status')!='failed' or record.get('http_status') is not None
                    or record.get('size_bytes')!=0 or not str(record.get('error','')).startswith(
                        ('URLError:','TimeoutError:','ConnectionResetError:','SSLError:'))):
                raise
        return self.fetch.get(source,url,**dict(kwargs,attempt=1))

    def json(self,source,url):
        raw,record=self.get(source,url,accept='application/json')
        try:return json.loads(raw),record
        except (ValueError,UnicodeError) as error:
            raise ResourceUnavailable('Source returned malformed JSON.',evidence=record) from error


class ResourceFetch:
    """All requests use the injected native transport, including HTTP redirects.

    A complete response is fsynced before the transport closes its reservation.
    Failed operations are also durable; replay never silently repeats them.
    """
    def __init__(self, network, root, config, *, opener_factory=build_opener):
        self.network=network;self.root=_checked_path(Path(root))
        self.config=validate_config(config);self.opener_factory=opener_factory
        self.records=[]

    def _network_rows(self):
        journal=getattr(self.network,'journal',None)
        if journal is None:return {}
        view=journal.store.view()
        return {key:view.read_object(ref) for key,ref in view.references('network_operations')}

    def _reconcile(self,record):
        rows=self._network_rows()
        journal=getattr(self.network,'journal',None)
        if journal is None:return
        for key in record['network_operation_ids']:
            row=rows.get(key)
            if row is None:raise StateStoreError('Resource response lost its network reservation.')
            if row['phase']=='prepared':
                # The durable body proves only this exact completed response.
                if key!=record['body_operation_id']:
                    raise StateStoreError('Unknown redirect operation needs explicit reconciliation.')
                journal.receive(key,byte_count=record['size_bytes'],outcome='success' if record['status']=='ok' else 'failed')

    def get(self, source, url, *, max_bytes=None, accept=None, attempt=0, _chain=()):
        if source not in self.config['sources'] and source!='pypi':
            raise StateStoreError('Source is outside the task discovery authority.')
        checked_url(url,source,redirect=bool(_chain))
        if len(_chain)>self.config['max_redirects']:raise ResourceUnavailable('Resource redirect limit exceeded.')
        bound=min(max_bytes or self.config['metadata_max_bytes'],self.config['max_file_bytes'])
        identity=dict(source=source,url=url,accept=accept,attempt=attempt,max_bytes=bound)
        key=hashlib.sha256(canonical_json_bytes(identity)).hexdigest()
        directory=self.root/key; saved=directory/'response.json'; body=directory/'body'
        if saved.exists():
            record=json.loads(saved.read_bytes());raw=body.read_bytes()
            if (record['request']!=identity or len(raw)!=record['size_bytes']
                    or hashlib.sha256(raw).hexdigest()!=record['sha256']):
                raise StateStoreError('Saved resource response differs from its frozen bytes.')
            self._reconcile(record);self.records.append(record)
            return self._follow(source,url,raw,record,max_bytes=max_bytes,accept=accept,attempt=attempt,chain=_chain)
        if body.exists():raise StateStoreError('Incomplete resource checkpoint requires reconciliation.')
        before=self._network_rows();redirects=list(_chain)
        class Redirect(HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                # Each HTTP response, including redirect/error bodies, has its
                # own durable reservation. urllib must not drain an unmetered body.
                return None
        headers={'User-Agent':'E-DARA-resource-discovery/1','Accept':accept or 'application/json'}
        if source=='github':headers['X-GitHub-Api-Version']='2022-11-28'
        opener=self.opener_factory(ProxyHandler({}),Redirect())
        request=Request(url,headers=headers)
        raw=b'';record=None
        try:
            with self.network.open(opener,request,timeout=60,max_bytes=bound,capture_http_errors=True) as response:
                chunks=[];size=0
                while True:
                    chunk=response.read(min(1024*1024,bound-size+1))
                    if not chunk:break
                    chunks.append(chunk);size+=len(chunk)
                    if size>bound:
                        raw=b''.join(chunks)
                        raise StateStoreError('Resource exceeds its actual byte limit.')
                raw=b''.join(chunks)
                after=self._network_rows();ids=sorted(set(after)-set(before))
                body_ids=[k for k in ids if after[k]['phase']=='prepared']
                status=getattr(response,'status',200)
                record=dict(request=identity,status='ok' if 200<=status<400 else 'failed',http_status=status,
                    headers={k:v for k,v in response.headers.items() if k.lower() in
                             {'content-type','etag','x-repo-commit','x-linked-etag','x-linked-size','content-length','last-modified','location',
                              'retry-after','x-ratelimit-remaining','x-ratelimit-reset','x-ratelimit-resource'}},
                    redirects=redirects,sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw),
                    network_operation_ids=ids,body_operation_id=body_ids[0] if len(body_ids)==1 else None)
                if record['status']=='failed':record['error']='HTTP '+str(status)
                atomic_bytes(body,raw);atomic_bytes(saved,canonical_json_bytes(record))
        except Exception as error:
            if record is None:
                ids=sorted(set(self._network_rows())-set(before))
                record=dict(request=identity,status='failed',http_status=getattr(error,'code',None),
                    error=type(error).__name__+': '+str(error),redirects=redirects,
                    error_frames=[dict(file=Path(frame.filename).name,function=frame.name,line=frame.lineno)
                                  for frame in traceback.extract_tb(error.__traceback__)],
                    sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw),
                    network_operation_ids=ids,body_operation_id=None)
                atomic_bytes(body,raw);atomic_bytes(saved,canonical_json_bytes(record))
            self.records.append(record)
            raise ResourceUnavailable('Public resource request failed.',evidence=record) from error
        self.records.append(record)
        return self._follow(source,url,raw,record,max_bytes=max_bytes,accept=accept,attempt=attempt,chain=_chain)

    def _follow(self,source,url,raw,record,*,max_bytes,accept,attempt,chain):
        if record['status']!='ok':
            message='HTTP '+str(record['http_status']) if record['http_status'] is not None else 'Public resource request failed.'
            raise ResourceUnavailable(message,evidence=record)
        if record['http_status'] in {301,302,303,307,308}:
            location=next((v for k,v in record['headers'].items() if k.lower()=='location'),None)
            if not location:raise ResourceUnavailable('Redirect lacks its Location header.',evidence=record)
            destination=urljoin(url,location);checked_url(destination,source,redirect=True)
            hop=dict(from_url=url,to_url=destination,status=record['http_status'])
            return self.get(source,destination,max_bytes=max_bytes,accept=accept,attempt=attempt,_chain=(*chain,hop))
        if not 200<=record['http_status']<300:raise ResourceUnavailable('Unsupported HTTP response.',evidence=record)
        return raw,record

    def json(self, source, url):
        raw,record=self.get(source,url,accept='application/json')
        try:return json.loads(raw),record
        except (ValueError,UnicodeError) as error:
            raise ResourceUnavailable('Source returned malformed JSON.',evidence=record) from error

    def download(self,source,url,*,expected_sha256=None,expected_size=None):
        if expected_size is not None and expected_size>self.config['max_file_bytes']:
            raise ResourceUnavailable('Selected file exceeds the task single-file bound.')
        try:raw,record=self.get(source,url,max_bytes=self.config['max_file_bytes'],accept='application/octet-stream')
        except ResourceUnavailable as error:
            # A known HTTP signature failure may renew the exact immutable Hub
            # locator once. This never changes its repository, revision or path.
            if source!='huggingface' or error.evidence.get('http_status') not in (401,403) or not error.evidence.get('redirects'):
                raise
            raw,record=self.get(source,url,max_bytes=self.config['max_file_bytes'],accept='application/octet-stream',attempt=1)
        if expected_sha256 is not None and hashlib.sha256(raw).hexdigest()!=expected_sha256:
            raise ResourceUnavailable('Source content hash differs from its selected identity.',evidence=record)
        if expected_size is not None and len(raw)!=expected_size:
            raise ResourceUnavailable('Source content size differs from its selected identity.',evidence=record)
        destination=self.root/'objects'/hashlib.sha256(raw).hexdigest()
        atomic_bytes(destination,raw)
        return raw,record,destination

    def evidence(self):
        """Original records remain local; this projection is suitable for artifacts."""
        result=[]
        for record in self.records:
            result.append(dict(request_sha256=hashlib.sha256(canonical_json_bytes(record['request'])).hexdigest(),
                response_record_sha256=hashlib.sha256(canonical_json_bytes(record)).hexdigest(),
                url=public_url(record['request']['url']),source=record['request']['source'],
                status=record['status'],http_status=record['http_status'],sha256=record['sha256'],
                size_bytes=record['size_bytes'],network_operation_ids=record['network_operation_ids'],
                redirects=[dict(from_url=public_url(r['from_url']),to_url=public_url(r['to_url']),status=r['status'])
                           for r in record['redirects']]))
        return result
