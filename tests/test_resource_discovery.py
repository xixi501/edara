"""Fixed public-source and binary-resolution fixtures; no real provider calls."""
import hashlib
import json
from io import BytesIO
import zipfile
import pytest

from edara.agent.resource_discovery import configuration,validate_config
from edara.agent.resource_fetch import ResourceFetch,ResourceUnavailable,checked_url
from edara.agent.resource_resolver import resolve,acquire_wheels
from edara.agent.store_v2 import StateStoreError


def target():
    return dict(python='3.11.9',implementation='cpython',tags=['cp311-cp311-manylinux_2_17_x86_64','py3-none-any'],
        markers=dict(implementation_name='cpython',implementation_version='3.11.9',os_name='posix',platform_machine='x86_64',
            platform_release='fixture',platform_system='Linux',platform_version='fixture',python_full_version='3.11.9',
            platform_python_implementation='CPython',python_version='3.11',sys_platform='linux'))


class PackageIndex:
    def __init__(self,tmp_path):
        self.config=configuration();self.files={};self.projects={};self.root=tmp_path;self.calls=[]
    def add(self,name,version,*,deps=(),extras=(),tag='py3-none-any',sidecar=True):
        metadata=('Metadata-Version: 2.3\nName: '+name+'\nVersion: '+version+'\nRequires-Python: >=3.9\n'+
            ''.join('Requires-Dist: '+d+'\n' for d in deps)+''.join('Provides-Extra: '+e+'\n' for e in extras)+'\n').encode()
        filename=f'{name}-{version}-{tag}.whl';url='https://files.pythonhosted.org/packages/'+filename
        buffer=BytesIO()
        with zipfile.ZipFile(buffer,'w') as z:z.writestr(f'{name}-{version}.dist-info/METADATA',metadata)
        raw=buffer.getvalue();sha=hashlib.sha256(raw).hexdigest();self.files[url]=raw
        self.files[url+'.metadata']=metadata
        item=dict(filename=filename,url=url,hashes={'sha256':sha},size=len(raw),yanked=False,
                  **{'requires-python':'>=3.9','core-metadata':{'sha256':hashlib.sha256(metadata).hexdigest()} if sidecar else False})
        self.projects.setdefault(name,[]).append(item)
    def get(self,source,url,**kwargs):
        self.calls.append(url)
        if '/simple/' in url:return json.dumps(dict(name=url.split('/')[-2],files=self.projects.get(url.split('/')[-2],[]))).encode(),{}
        return self.files[url],{}
    def download(self,source,url,*,expected_sha256,expected_size):
        raw=self.files[url]
        if hashlib.sha256(raw).hexdigest()!=expected_sha256 or expected_size is not None and len(raw)!=expected_size:raise ResourceUnavailable('hash/size mismatch')
        path=self.root/expected_sha256;path.write_bytes(raw)
        return raw,{},path


def test_binary_backtracking_transitive_markers_extras(tmp_path):
    f=PackageIndex(tmp_path)
    f.add('table','2.0',deps=['core>=2'],extras=['csv']);f.add('table','1.0',deps=['core<2','extra_dep; extra == "csv"','windows; sys_platform == "win32"'],extras=['csv'])
    f.add('report','1.0',deps=['core<2']);f.add('core','1.0',deps=['leaf>=1']);f.add('core','2.0')
    f.add('leaf','1.0');f.add('extra_dep','1.0');f.projects['extra-dep']=f.projects.pop('extra_dep')
    lock=resolve(f,['table[csv]','report'],target())
    assert {w['name']:w['version'] for w in lock['wheels']}=={'core':'1.0','extra-dep':'1.0','leaf':'1.0','report':'1.0','table':'1.0'}
    assert len(acquire_wheels(f,lock))==5
    assert any('table-2.0-' in url for url in f.calls)
    assert not any('/windows/' in url for url in f.calls)


def test_conflict_missing_wheel_platform_and_fallback_metadata(tmp_path):
    f=PackageIndex(tmp_path);f.add('core','1.0',sidecar=False)
    assert resolve(f,['core'],target())['wheels'][0]['version']=='1.0'
    with pytest.raises(ResourceUnavailable):resolve(f,['core<1'],target())
    f.add('windows','1.0',tag='cp311-cp311-win_amd64')
    with pytest.raises(ResourceUnavailable):resolve(f,['windows'],target())
    with pytest.raises(StateStoreError):resolve(f,['core @ https://evil.test/pkg.whl'],target())


def test_resolver_does_not_fetch_unexplored_release_metadata(tmp_path):
    f=PackageIndex(tmp_path)
    for version in ('1.0','2.0','3.0'):f.add('table',version)
    # An unavailable obsolete release cannot break a valid current closure.
    del f.files['https://files.pythonhosted.org/packages/table-1.0-py3-none-any.whl.metadata']
    assert resolve(f,['table'],target())['wheels'][0]['version']=='3.0'
    assert [url for url in f.calls if url.endswith('.metadata')]==[
        'https://files.pythonhosted.org/packages/table-3.0-py3-none-any.whl.metadata']


@pytest.mark.parametrize('version,enabled,accepted',[('v1',False,False),('v1',True,True),('v2',False,True)])
def test_frozen_response_alias_in_native_resource_entry(monkeypatch,version,enabled,accepted):
    from types import SimpleNamespace
    from edara.agent import model_transport
    from edara.agent.store_v2 import ObjectRef
    endpoint='https://fixture.invalid';model='Review';alias='review'
    config=dict(schema_version='edara.api-research-config/'+version,
        roles={'scientific_reviewer':dict(base_url=endpoint,identity=dict(model_id=model))},
        billing_policy={'pricing':[dict(base_url=endpoint,model=model,response_model_aliases=[model,alias])]})
    if enabled:config['resource_discovery']=configuration()
    ref=ObjectRef('r','run_capsule','fixture','a'*64,1)
    monkeypatch.setattr(model_transport,'read_task_root',lambda view:dict(config_capsule=ref.as_dict()))
    view=SimpleNamespace(read_blob=lambda ref:json.dumps(config).encode())
    assert model_transport._frozen_response_alias(view,base_url=endpoint,model_id=model,response_model=alias) is accepted
    assert not model_transport._frozen_response_alias(view,base_url=endpoint,model_id=model,response_model='different-model')
    assert not model_transport._frozen_response_alias(view,base_url='https://other.invalid',model_id=model,response_model=alias)


@pytest.mark.parametrize('url,source',[
    ('http://api.github.com/repos/a/b','github'),('https://api.github.com.evil.test/x','github'),
    ('https://user@huggingface.co/x','huggingface'),('https://huggingface.co:444/x','huggingface'),
    ('https://cas-bridge.xethub.hf.co/x?signature=x','huggingface'),('https://pypi.org/x#fragment','pypi')])
def test_url_authority(url,source):
    with pytest.raises(StateStoreError):checked_url(url,source)


class Response(BytesIO):
    status=200;headers={}
class Network:
    def __init__(self,raw):self.raw=raw;self.calls=0
    def open(self,*args,**kwargs):self.calls+=1;return Response(self.raw)


def test_first_hash_is_observed_and_saved_bytes_replayed(tmp_path):
    raw=b'a,b\n1,\n';network=Network(raw)
    fetch=ResourceFetch(network,tmp_path,configuration())
    data,record,path=fetch.download('github','https://raw.githubusercontent.com/a/b/'+'a'*40+'/data.csv')
    assert data==raw and record['sha256']==hashlib.sha256(raw).hexdigest()
    assert fetch.download('github',record['request']['url'])[0]==raw and network.calls==1
    (tmp_path/hashlib.sha256(__import__('edara.agent.contracts',fromlist=['canonical_json_bytes']).canonical_json_bytes(record['request'])).hexdigest()/'body').write_bytes(b'changed')
    with pytest.raises(StateStoreError):fetch.download('github',record['request']['url'])


def test_actual_byte_limit_and_unknown_hash_failure_are_saved(tmp_path):
    config=configuration();config['max_file_bytes']=4
    network=Network(b'12345');fetch=ResourceFetch(network,tmp_path,config)
    with pytest.raises(ResourceUnavailable):fetch.download('github','https://raw.githubusercontent.com/a/b/'+'b'*40+'/x.csv')
    with pytest.raises(ResourceUnavailable):fetch.download('github','https://raw.githubusercontent.com/a/b/'+'b'*40+'/x.csv')
    assert network.calls==1


def test_native_target_contract_and_independent_profile():
    from edara.agent.runtime_config import template,validate_config
    from edara.agent.runtime import skill_specs
    from edara.agent.resource_skills import tabular_profile
    config=template('resource-preparation');config['network']['mode']='offline'
    config['analysis']['container']=dict(executable='docker',context='fixture',image='sha256:'+'a'*64,cpus=1,memory_bytes=1024**3,pids_limit=64)
    validate_config(config)
    capabilities={s['capability_id'] for s in skill_specs(config)}
    assert capabilities=={'resource.'+p for p in ('plan','search','inspect','select','resolve','acquire','prepare')}|{'preparation.'+p for p in ('acquire','environment','generate','review','run','verify')}
    profile=tabular_profile(b'a,b\nx,\n,2\n','data.csv')
    assert (profile['rows'],profile['columns'],profile['empty_fields'])==(2,2,2)
    with pytest.raises(ResourceUnavailable):tabular_profile(b'a,b\nx\n','data.csv')


def test_hf_expired_signature_renews_only_fixed_locator_and_replays(tmp_path):
    origin='https://huggingface.co/datasets/a/b/resolve/'+'a'*40+'/data.csv'
    signed='https://cas-bridge.xethub.hf.co/x?signature='
    class RedirectNetwork:
        def __init__(self):self.calls=[]
        def open(self,opener,request,**kwargs):
            url=request.full_url;self.calls.append(url)
            if url==origin:
                response=Response(b'redirect body');response.status=302
                response.headers={'Location':signed+('old' if self.calls.count(origin)==1 else 'new')}
            elif url==signed+'old':response=Response(b'expired');response.status=403
            elif url==signed+'new':response=Response(b'a,b\n1,2\n')
            else:raise AssertionError(url)
            return response
    network=RedirectNetwork();fetch=ResourceFetch(network,tmp_path,configuration())
    raw,record,path=fetch.download('huggingface',origin)
    assert raw==b'a,b\n1,2\n' and network.calls==[origin,signed+'old',origin,signed+'new']
    assert all('signature=' not in json.dumps(r) for r in fetch.evidence())
    assert fetch.download('huggingface',origin)[0]==raw and len(network.calls)==4


@pytest.mark.parametrize('status',[404,429])
def test_http_failure_preserves_bytes_without_silent_retry(tmp_path,status):
    class Failure(Network):
        def open(self,*args,**kwargs):
            self.calls+=1;response=Response(b'actual error body');response.status=status
            return response
    network=Failure(b'');fetch=ResourceFetch(network,tmp_path,configuration())
    for _ in range(2):
        with pytest.raises(ResourceUnavailable):fetch.get('github','https://api.github.com/repos/a/b')
    assert network.calls==1 and fetch.records[-1]['size_bytes']==17


def test_cross_domain_redirect_is_rejected_before_destination_request(tmp_path):
    class Redirect(Network):
        def open(self,*args,**kwargs):
            self.calls+=1;response=Response(b'redirect');response.status=302
            response.headers={'Location':'https://evil.test/steal'};return response
    network=Redirect(b'');fetch=ResourceFetch(network,tmp_path,configuration())
    with pytest.raises(StateStoreError):fetch.get('huggingface','https://huggingface.co/datasets/a/b/resolve/'+'a'*40+'/x')
    assert network.calls==1


def test_interrupted_download_never_silently_resends(tmp_path):
    class Broken(Response):
        def read(self,size=-1):raise OSError('interrupted download')
    class BrokenNetwork(Network):
        def open(self,*args,**kwargs):self.calls+=1;return Broken(b'')
    network=BrokenNetwork(b'');fetch=ResourceFetch(network,tmp_path,configuration())
    for _ in range(2):
        with pytest.raises(ResourceUnavailable):fetch.get('github','https://api.github.com/repos/a/b')
    assert network.calls==1


def test_pypi_metadata_and_wheel_tampering_rejected(tmp_path):
    f=PackageIndex(tmp_path);f.add('core','1.0')
    file=f.projects['core'][0];f.files[file['url']+'.metadata']+=b'changed'
    with pytest.raises(ResourceUnavailable,match='SHA256'):resolve(f,['core'],target())
    f=PackageIndex(tmp_path);f.add('core','1.0');lock=resolve(f,['core'],target())
    f.files[lock['wheels'][0]['url']]+=b'changed'
    with pytest.raises(ResourceUnavailable):acquire_wheels(f,lock)
