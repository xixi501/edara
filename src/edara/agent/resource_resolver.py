"""Binary-only PyPI resolution against an explicitly captured container target."""
from dataclasses import dataclass, field
from email.parser import BytesParser
from io import BytesIO
import hashlib
import zipfile

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import parse_tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version, InvalidVersion
from resolvelib import Resolver, AbstractProvider, BaseReporter
from resolvelib.resolvers import ResolutionImpossible, ResolutionTooDeep

from .resource_fetch import ResourceUnavailable, checked_url
from .store_v2 import StateStoreError

PROBE_PROGRAM = '''import json,sys,platform
from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.markers import default_environment
import argparse
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--output');a=p.parse_args()
target={'python':platform.python_version(),'implementation':sys.implementation.name,
        'markers':default_environment(),'tags':[str(t) for t in sys_tags()]}
open(a.output,'w',encoding='utf-8').write(json.dumps(target,sort_keys=True))
'''


def validate_target(target):
    if not isinstance(target,dict) or set(target)!={'python','implementation','markers','tags'}:
        raise StateStoreError('Dependency target must be captured from the fixed container.')
    if (not isinstance(target['markers'],dict) or not isinstance(target['tags'],list)
            or not target['tags'] or target['markers'].get('python_full_version')!=target['python']):
        raise StateStoreError('Dependency markers and interpreter disagree.')
    Version(target['python'])
    for tag in target['tags']:parse_tag(tag)
    return target


def wheel_metadata(raw):
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries=[i for i in archive.infolist() if i.filename.endswith('.dist-info/METADATA')]
            if len(entries)!=1 or entries[0].file_size>4*1024*1024:
                raise ResourceUnavailable('Wheel has missing, ambiguous or oversized METADATA.')
            return archive.read(entries[0])
    except zipfile.BadZipFile as error:raise ResourceUnavailable('Invalid binary wheel archive.') from error


def metadata_fields(raw):
    message=BytesParser().parsebytes(raw)
    name=message.get('Name');version=message.get('Version')
    if not name or not version:raise ResourceUnavailable('Wheel METADATA lacks identity.')
    return dict(name=canonicalize_name(name),version=str(Version(version)),
        requires_python=message.get('Requires-Python') or '',
        requires_dist=message.get_all('Requires-Dist') or [],
        provides_extra=sorted(canonicalize_name(x) for x in message.get_all('Provides-Extra') or []),
        metadata_sha256=hashlib.sha256(raw).hexdigest())


@dataclass(frozen=True)
class Candidate:
    name: str
    version: Version
    extras: tuple
    filename: str
    url: str
    sha256: str
    metadata: dict = field(compare=False,hash=False,repr=False)


class PyPIProvider(AbstractProvider):
    def __init__(self,fetch,target):
        self.fetch=fetch;self.target=validate_target(target)
        self.tags={tag:i for i,tag in enumerate(target['tags'])}
        self.index={};self.metadata_cache={}

    def identify(self, requirement_or_candidate):
        return canonicalize_name(requirement_or_candidate.name)

    def get_preference(self, identifier, resolutions, candidates, information, backtrack_causes):
        return (0 if any(any(s.operator in ('==','===') for s in i.requirement.specifier)
                         for i in information[identifier]) else 1, identifier)

    def _files(self,name):
        if name not in self.index:
            if len(self.index)>=self.fetch.config['max_packages']:
                raise ResourceUnavailable('Dependency package limit reached.')
            raw,_=self.fetch.get('pypi','https://pypi.org/simple/'+name+'/',
                                  accept='application/vnd.pypi.simple.v1+json')
            import json
            value=json.loads(raw)
            if canonicalize_name(value['name'])!=name:raise ResourceUnavailable('PyPI project identity mismatch.')
            self.index[name]=value['files']
        return self.index[name]

    def _metadata(self,file):
        url=file['url'];checked_url(url,'pypi')
        sha=file.get('hashes',{}).get('sha256')
        if not isinstance(sha,str) or len(sha)!=64:raise ResourceUnavailable('Wheel index lacks SHA256.')
        if sha not in self.metadata_cache:
            sidecar=file.get('core-metadata',file.get('data-dist-info-metadata'))
            if isinstance(sidecar,dict) and sidecar.get('sha256'):
                raw,_=self.fetch.get('pypi',url+'.metadata',max_bytes=4*1024*1024,accept='application/octet-stream')
                if hashlib.sha256(raw).hexdigest()!=sidecar['sha256']:
                    raise ResourceUnavailable('Wheel sidecar fails its published SHA256.')
            else:
                raw,_,_=self.fetch.download('pypi',url,expected_sha256=sha,expected_size=file.get('size'))
                raw=wheel_metadata(raw)
            self.metadata_cache[sha]=metadata_fields(raw)
        return self.metadata_cache[sha]

    def find_matches(self, identifier, requirements, incompatibilities):
        reqs=list(requirements[identifier]);bad=set(incompatibilities[identifier])
        extras=tuple(sorted({canonicalize_name(e) for req in reqs for e in req.extras}))
        versions=[]
        for file in self._files(identifier):
            if file.get('yanked') or not file['filename'].endswith('.whl'):continue
            try:name,version,build,tags=parse_wheel_filename(file['filename'])
            except (ValueError,InvalidVersion):continue
            ranks=[self.tags[str(t)] for t in tags if str(t) in self.tags]
            if (not ranks or canonicalize_name(name)!=identifier
                    or not all(req.specifier.contains(version) for req in reqs)
                    or not SpecifierSet(file.get('requires-python') or '').contains(self.target['python'],prereleases=True)):
                continue
            versions.append((version,-min(ranks),file))
        versions.sort(key=lambda x:(x[0],x[1],x[2]['filename']),reverse=True)
        def candidates():
            for version,rank,file in versions:
                meta=self._metadata(file)
                if meta['name']!=identifier or meta['version']!=str(version):
                    raise ResourceUnavailable('Wheel metadata and index identity disagree.')
                if not SpecifierSet(meta['requires_python']).contains(self.target['python'],prereleases=True):continue
                if not set(extras)<=set(meta['provides_extra']):continue
                candidate=Candidate(identifier,version,extras,file['filename'],file['url'],file['hashes']['sha256'],meta)
                if candidate not in bad:yield candidate
        # resolvelib eagerly consumes plain generators. An iterator factory
        # fetches METADATA only for candidates actually explored by backtracking.
        return candidates

    def is_satisfied_by(self, requirement, candidate):
        return (canonicalize_name(requirement.name)==candidate.name
                and requirement.specifier.contains(candidate.version)
                and {canonicalize_name(e) for e in requirement.extras}<=set(candidate.extras))

    def get_dependencies(self,candidate):
        result=[]
        for text in candidate.metadata['requires_dist']:
            req=Requirement(text)
            if req.url:raise ResourceUnavailable('Direct URL dependencies are outside the PyPI binary authority.')
            if req.marker is None or any(req.marker.evaluate({**self.target['markers'],'extra':extra})
                                         for extra in ('',*candidate.extras)):
                result.append(req)
        return result


def resolve(fetch,requirements,target):
    if not isinstance(requirements,list) or not requirements or len(requirements)>16:
        raise StateStoreError('Select one to sixteen explicit Python package requirements.')
    parsed=[]
    for text in requirements:
        req=Requirement(text)
        if req.url:raise StateStoreError('Only named PyPI package requirements are supported.')
        if req.marker is None or req.marker.evaluate({**target['markers'],'extra':''}):parsed.append(req)
    if not parsed:raise ResourceUnavailable('No selected requirement applies to the target environment.')
    provider=PyPIProvider(fetch,target)
    try:
        result=Resolver(provider,BaseReporter()).resolve(parsed,max_rounds=fetch.config['max_resolution_rounds'])
    except (ResolutionImpossible,ResolutionTooDeep) as error:
        raise ResourceUnavailable('Binary dependency resolution failed: '+str(error)) from error
    wheels=[]
    for name,candidate in sorted(result.mapping.items()):
        file=next(f for f in provider.index[name] if f['filename']==candidate.filename)
        wheels.append(dict(name=name,version=str(candidate.version),filename=candidate.filename,
            url=candidate.url,sha256=candidate.sha256,size_bytes=file.get('size'),extras=list(candidate.extras),
            **{k:candidate.metadata[k] for k in ('requires_dist','requires_python','metadata_sha256')}))
    return dict(requirements=requirements,target=target,wheels=wheels)


def acquire_wheels(fetch,lock):
    result=[]
    for wheel in lock['wheels']:
        raw,record,path=fetch.download('pypi',wheel['url'],expected_sha256=wheel['sha256'],expected_size=wheel['size_bytes'])
        metadata=metadata_fields(wheel_metadata(raw))
        if (metadata['metadata_sha256']!=wheel['metadata_sha256'] or metadata['name']!=wheel['name']
                or metadata['version']!=wheel['version']):
            raise ResourceUnavailable('Downloaded wheel differs from the resolved dependency metadata.')
        result.append(dict(wheel,size_bytes=len(raw),local_path=str(path)))
    return result
