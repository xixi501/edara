"""Explicit data/wheel acquisition using the existing per-invocation network ledger."""
import hashlib
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler
from . import resources
from .store_v2 import StateStoreError,_checked_path
from .container_execution import relative_file

ADAPTERS={'local':'local','https':'https','github':'raw.githubusercontent.com','huggingface':'huggingface.co'}


def checked_url(url, hosts):
    p=urlsplit(url)
    if (p.scheme!='https' or not p.hostname or p.hostname not in hosts or p.username or p.password
            or p.query or p.fragment or p.port not in (None,443)):
        raise StateStoreError('Download URL is outside the explicit HTTPS resource grant.')
    return p.hostname


class PreparationAcquirer:
    def __init__(self,network,*,opener_factory=build_opener):
        self.network=network;self.opener_factory=opener_factory

    def acquire(self,view,*,resource_id,expected_sha256,size_bytes,adapter,destination):
        if adapter not in ADAPTERS: raise StateStoreError('Unregistered data acquisition adapter.')
        d=resources.get(view,'resources',resource_id);g=resources.get(view,'resource_grants',resource_id)
        if d is None or g is None: raise StateStoreError('Acquisition requires a declared and authorized resource.')
        if d['identity']!=expected_sha256: raise StateStoreError('Requested data identity differs from its declaration.')
        from .preparation import sha,positive
        sha(expected_sha256,'acquisition.sha256');positive(size_bytes,'acquisition.size_bytes',zero=True)
        destination=_checked_path(Path(destination))
        if adapter=='local':
            authorized=resources.permitted(view,resource_id,'read',size_bytes=size_bytes)
        else:
            host=checked_url(d['locator'],g['allowed_hosts'])
            authorized=resources.permitted(view,resource_id,'download',size_bytes=size_bytes,host=host,require_verified=False)
        if not authorized: raise StateStoreError('Acquisition grant was withdrawn or does not cover this input.')
        if destination.exists():
            data=destination.read_bytes()
            if len(data)!=size_bytes or hashlib.sha256(data).hexdigest()!=expected_sha256:
                raise StateStoreError('Previously acquired data differs; never overwrite it.')
            return dict(resource_id=resource_id,sha256=expected_sha256,size_bytes=len(data),reused=True)
        if adapter=='local':
            if not resources.permitted(view,resource_id,'read',size_bytes=size_bytes):
                raise StateStoreError('Local input is not verified and read-authorized.')
            source=_checked_path(Path(d['locator']))
            if not source.is_absolute() or source.stat().st_size!=size_bytes:
                raise StateStoreError('Local input size/path changed.')
            data=source.read_bytes()
        else:
            host=checked_url(d['locator'],g['allowed_hosts'])
            if adapter!='https' and host!=ADAPTERS[adapter]:
                raise StateStoreError('Source does not match the registered acquisition adapter.')
            if not resources.permitted(view,resource_id,'download',size_bytes=size_bytes,host=host,require_verified=False):
                raise StateStoreError('Download lacks explicit bounded authorization.')
            hosts=tuple(g['allowed_hosts'])
            class Redirect(HTTPRedirectHandler):
                def redirect_request(self,req,fp,code,msg,headers,newurl):
                    checked_url(newurl,hosts)
                    return super().redirect_request(req,fp,code,msg,headers,newurl)
            opener=self.opener_factory(ProxyHandler({}),Redirect())
            # The native transport records every request, redirect and byte.
            with self.network.open(opener,Request(d['locator']),timeout=60,max_bytes=min(size_bytes+1,g['max_bytes'])) as response:
                data=response.read(size_bytes+1)
        if len(data)!=size_bytes or hashlib.sha256(data).hexdigest()!=expected_sha256:
            raise StateStoreError('Acquired bytes fail their frozen size or SHA256; no accepted output.')
        destination.parent.mkdir(parents=True,exist_ok=True)
        import os, uuid
        temporary=_checked_path(destination.parent/(uuid.uuid4().hex+'.pending'))
        try:
            with temporary.open('xb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            try:os.link(temporary,destination)
            except FileExistsError:
                if destination.read_bytes()!=data:raise StateStoreError('Concurrent acquisition changed immutable bytes.')
        finally:
            temporary.unlink(missing_ok=True)
        return dict(resource_id=resource_id,sha256=expected_sha256,size_bytes=len(data),reused=False)


def wheel_lock(wheels):
    """Pinned binary-only requirements; package indexes never enter the executor."""
    from .preparation import sha
    import re
    lines=[];names=set()
    for wheel in wheels:
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',wheel['name']) is None or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.!+_-]*',wheel['version']) is None:
            raise StateStoreError('Wheel name/version cannot be a pip option or URL.')
        name=wheel['name'].lower().replace('_','-').replace('.','-')
        if name in names: raise StateStoreError('Duplicate pinned package.')
        names.add(name);sha(wheel['sha256'],'wheel.sha256');relative_file(wheel['filename'])
        if not wheel['filename'].endswith('.whl'): raise StateStoreError('Only binary wheels are supported.')
        lines.append(wheel['name']+'=='+wheel['version']+' --hash=sha256:'+wheel['sha256'])
    return '\n'.join(sorted(lines))+'\n'


# Fixed harness program, not a model-supplied shell. The container is offline;
# wheels are frozen input files and pip must resolve the entire closure locally.
ENVIRONMENT_PROGRAM = """import argparse,json,pathlib,subprocess,sys,importlib.metadata
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.markers import default_environment
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
json.loads(pathlib.Path(a.input).read_text());root=pathlib.Path('/outputs/environment')
subprocess.run([sys.executable,'-I','-m','pip','install','--target',str(root),'--ignore-installed',
    '--no-compile','--no-index','--disable-pip-version-check','--only-binary=:all:',
    '--require-hashes','--find-links=/inputs/wheels','-r','/inputs/requirements.lock'],check=True)
normalize=lambda name:name.lower().replace('_','-').replace('.','-')
packages={normalize(d.metadata['Name']):d for d in importlib.metadata.distributions(path=[str(root)])}
environment=default_environment();environment['extra']=''
for d in packages.values():
    for text in d.requires or []:
        requirement=Requirement(text)
        if requirement.marker and not requirement.marker.evaluate(environment):continue
        other=packages.get(normalize(requirement.name))
        if other is None or not requirement.specifier.contains(other.version,prereleases=True):
            raise RuntimeError('Frozen wheel closure is incomplete: '+text)
pathlib.Path(a.output).write_text(json.dumps({'packages':sorted(
    [{'name':d.metadata['Name'],'version':d.version} for d in packages.values()],key=lambda row:row['name'])}))
"""


def environment_program(skill_version):
    if skill_version in {'v1','v2'}:return ENVIRONMENT_PROGRAM
    if skill_version!='v3':raise StateStoreError('Unknown environment installer version.')
    # pip --target first installs into TMPDIR, then moves into its target.
    # Separate Docker bind mounts turn that move into a full file copy.
    return ENVIRONMENT_PROGRAM.replace(
        'subprocess.run([sys.executable',
        "import os,shutil\nstaging=pathlib.Path('/outputs/.pip-staging')\nstaging.mkdir()\nos.environ['TMPDIR']=str(staging)\nsubprocess.run([sys.executable"
    ).replace('normalize=lambda name:', "shutil.rmtree(staging)\nnormalize=lambda name:")


def environment_operation_key(spec,skill_version):
    from .store_v2 import digest
    body=dict(spec=spec,environment=spec['requirement']['environment'])
    if skill_version=='v3':body['installer_sha256']=digest(environment_program(skill_version))
    return digest(body)
