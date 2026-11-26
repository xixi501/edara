"""Bounded public acquisition using the existing R2 effect and resource stores.

An Agent selects sources, never grants authority or invents a content hash.
Only idempotent public reads can use the new confirmed-failure retry policy.
"""
from __future__ import annotations

import base64
import configparser
import hashlib
import io
import json
import re
import tarfile
import time
import ssl
import ipaddress
import zipfile
from pathlib import PurePosixPath
from urllib.parse import quote, urljoin, urlsplit
from typing import Literal

import httpx
import httpcore
import certifi
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version, InvalidVersion
from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import require_job
from ..execution.store import canonical, digest, rows, transaction
from .resources import ResourceService, _visibility, publish_bytes


class PublicAddressBackend(httpcore.SyncBackend):
    """Connect to the already validated numeric address, preserving TLS SNI.

    httpcore starts TLS using the original request hostname after connect_tcp;
    only the TCP destination is replaced. No hostname is resolved a second time.
    """
    def __init__(self, addresses):
        self.addresses = addresses

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        name = host.decode('ascii') if isinstance(host, bytes) else host
        permitted = self.addresses.get((name.lower(), port), ())
        if not permitted or any(not ipaddress.ip_address(value).is_global for value in permitted):
            raise FrameworkError('resource_url_invalid', 'Connection lacks its validated public destination')
        # No hidden retry/failover: a failed connection becomes a recorded read
        # failure under the frozen effect's bounded attempt policy.
        return super().connect_tcp(permitted[0], port, timeout=timeout,
            local_address=local_address, socket_options=socket_options)


class PublicHTTPTransport(httpx.HTTPTransport):
    def __init__(self, addresses):
        # HTTPTransport owns exception mapping and response streaming; its pool
        # accepts the public httpcore network-backend extension point.
        self._pool = httpcore.ConnectionPool(ssl_context=ssl.create_default_context(cafile=certifi.where()),
            network_backend=PublicAddressBackend(addresses), retries=0, max_connections=1, max_keepalive_connections=0)


class PreparationPolicy(Contract):
    responsibility_policy: Literal['system-preparation/v1'] | None = Field(default=None, exclude_if=lambda value: value is None)
    schema_version: Literal['experiment-preparation/v1'] = 'experiment-preparation/v1'
    public_sources: bool = True
    max_download_bytes: int = Field(gt=0, strict=True)
    max_storage_bytes: int = Field(gt=0, strict=True)
    max_item_bytes: int = Field(gt=0, strict=True)
    timeout_seconds: int = Field(default=60, gt=0, le=3600, strict=True)
    max_attempts: int = Field(default=3, ge=1, le=20, strict=True)
    max_corrections: int = Field(default=2, ge=0, strict=True)
    max_redirects: int = Field(default=5, ge=0, le=20, strict=True)
    max_archive_entries: int = Field(default=10000, gt=0, strict=True)
    max_dependency_packages: int = Field(default=200, gt=0, strict=True)
    source_hosts: tuple[str, ...] = ()

    @model_validator(mode='after')
    def limits(self):
        if self.max_item_bytes > min(self.max_download_bytes, self.max_storage_bytes):
            raise ValueError('A single object cannot exceed the complete preparation allowance')
        if any(not re.fullmatch(r'[A-Za-z0-9.-]+', host) for host in self.source_hosts):
            raise ValueError('Source hosts must be exact DNS hostnames')
        return self


def validate_preparation_policy(value):
    return PreparationPolicy.model_validate(value).model_dump(mode='json')


def preparation_policy(conn, job_id):
    from .bindings import effective_config
    from .responsibility import deny_plan_execution
    deny_plan_execution(conn, job_id=job_id)
    context = require_job(conn, job_id)
    config = effective_config(conn, job_id=job_id)
    if config.get('authorization_scope') == 'research_preparation':
        from .responsibility import preparation_authorized
        if not preparation_authorized(conn, config):
            raise FrameworkError('preparation_not_authorized', 'Research preparation requires its active reviewed Plan binding')
    value = config.get('preparation')
    if not value:
        raise FrameworkError('preparation_not_authorized', 'An explicit preparation resource allowance is required')
    return PreparationPolicy.model_validate(value), context


def archive_files(raw, *, max_bytes, max_entries):
    """Read bounded regular files; never extract archive paths on the host."""
    result, total = {}, 0

    def accept(name, data):
        nonlocal total
        path = PurePosixPath(name)
        if (not name or path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name
                or any(part in ('', '.') for part in name.split('/'))):
            raise FrameworkError('resource_archive_invalid', 'Archive contains a non-relative file path')
        if name.casefold() in {key.casefold() for key in result}:
            raise FrameworkError('resource_archive_invalid', 'Archive contains duplicate file identities')
        total += len(data)
        if total > max_bytes or len(result) >= max_entries:
            raise FrameworkError('resource_capacity_exceeded', 'Expanded archive exceeds its authorized bounds')
        result[name] = data

    stream = io.BytesIO(raw)
    if zipfile.is_zipfile(stream):
        with zipfile.ZipFile(stream) as archive:
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                if (entry.external_attr >> 16) & 0o170000 == 0o120000 or entry.file_size > max_bytes - total:
                    raise FrameworkError('resource_archive_invalid', 'Archive links or oversized files are not supported')
                accept(entry.filename, archive.read(entry))
    else:
        try:
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode='r:*') as archive:
                for entry in archive:
                    if entry.isdir():
                        continue
                    if not entry.isfile() or entry.size > max_bytes - total:
                        raise FrameworkError('resource_archive_invalid', 'Archive links/devices or oversized files are not supported')
                    accept(entry.name, archive.extractfile(entry).read(max_bytes - total + 1))
        except tarfile.TarError as error:
            raise FrameworkError('resource_archive_invalid', 'Source is not a supported archive') from error
    return result


class AcquisitionService:
    def __init__(self, conn, root, *, transport=None):
        self.conn, self.resources = conn, ResourceService(conn, root, transport=transport)
        self.root, self.effects, self.transport = self.resources.root, self.resources.effects, transport

    def _usage(self, execution_id):
        from ..execution.store import has_table
        records_by_id = {}
        if has_table(self.conn, 'execution_operations'):
            for r in rows(self.conn,
                          "SELECT operation_id, prepared_json FROM execution_operations "
                          "WHERE execution_id=? AND json_extract(profile_json,'$.effect_type') IS NOT NULL",
                          (execution_id,)):
                prepared = json.loads(r['prepared_json'] or '{}')
                if 'definition' in prepared:
                    records_by_id[r['operation_id']] = prepared['definition']
        if has_table(self.conn, 'execution_effects'):
            for r in rows(self.conn, 'SELECT o.operation_id,e.definition_json FROM execution_operations o '
                          'JOIN execution_effects e ON e.operation_id=o.operation_id WHERE o.execution_id=?', (execution_id,)):
                records_by_id.setdefault(r['operation_id'], json.loads(r['definition_json']))
        transferred, held, image_sizes, byte_objects = 0, 0, {}, {}
        for resource in self.resources.list():
            if resource.get('source',{}).get('kind')=='generated_draft' and resource['source'].get('execution_id')==execution_id:
                byte_objects[resource['sha256']]=resource['size_bytes']
        if has_table(self.conn, 'experiment_facts') and has_table(self.conn, 'jobs') and has_table(self.conn, 'experiment_resources'):
            for item in rows(self.conn,
                             "SELECT d.payload_json,r.payload_json resource_json FROM experiment_facts d "
                             "JOIN jobs j ON j.job_id=d.job_id "
                             "JOIN experiment_resources r ON r.resource_id=json_extract(d.payload_json,'$.resource_id') "
                             "WHERE d.fact_kind='draft_files' AND j.execution_id=?",
                             (execution_id,)):
                resource=json.loads(item['resource_json']);byte_objects[resource['sha256']]=resource['size_bytes']
        if (has_table(self.conn,'experiment_draft_files')
                and self.conn.execute('SELECT 1 FROM experiment_draft_files LIMIT 1').fetchone()):
            for item in rows(self.conn,"SELECT d.payload_json,r.payload_json resource_json FROM experiment_draft_files d JOIN jobs j ON j.job_id=d.job_id JOIN experiment_resources r ON r.resource_id=json_extract(d.payload_json,'$.resource_id') WHERE j.execution_id=?",(execution_id,)):
                resource=json.loads(item['resource_json']);byte_objects[resource['sha256']]=resource['size_bytes']
        for op_id, definition in records_by_id.items():
            if definition.get('request', {}).get('protocol') == 'environment-build/v1':
                effect = self.effects.get(op_id)
                result = effect.get('result') or {}
                if result.get('image_id') and result.get('size_bytes'):
                    image_sizes[result['image_id']] = result['size_bytes']
            if definition.get('request', {}).get('protocol') != 'preparation-acquire/v1':
                continue
            effect = self.effects.get(op_id)
            transferred += sum(value.get('transfer_bytes', 0) for value in effect['observations'])
            for value in effect['observations']:
                complete = value.get('download_complete')
                if complete:
                    byte_objects[complete['sha256']] = complete['size_bytes']
            image = effect.get('result') or next((v['acquired_image'] for v in effect['observations'] if 'acquired_image' in v), {})
            if image.get('image_id') and image.get('size_bytes'):
                image_sizes[image['image_id']] = image['size_bytes']
            if effect['attempts'] and not effect['raw'] and effect['transport_status'] in {'dispatching', 'outcome_unknown'}:
                held += definition['request']['max_bytes']
        for resource in self.resources.list():
            if resource.get('source', {}).get('preparation_execution_id') == execution_id:
                byte_objects[resource['sha256']] = resource['size_bytes']
        return transferred, held, sum(byte_objects.values()) + sum(image_sizes.values())

    def _url(self, url, policy):
        addresses = self.resources._public_url(url)
        host = (urlsplit(url).hostname or '').lower()
        if policy.source_hosts and host not in {h.lower() for h in policy.source_hosts}:
            raise FrameworkError('resource_not_authorized', 'Source is outside the authorized hostname set')
        return addresses

    def fetch(self, job_id, *, url, purpose, visibility=('executor',), expected_sha256=None,
              max_bytes=None, media_type='application/octet-stream', license_basis='unknown', source_version=None):
        policy, context = preparation_policy(self.conn, job_id)
        if not policy.public_sources:
            raise FrameworkError('resource_not_authorized', 'Public source acquisition is disabled')
        if not isinstance(purpose, str) or len(purpose.strip()) < 3:
            raise FrameworkError('resource_reason_required', 'Acquisition needs its task purpose')
        if expected_sha256 is not None and not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
            raise FrameworkError('resource_hash_required', 'An optional official checksum must be SHA-256')
        roles = _visibility(visibility)
        maximum = policy.max_item_bytes if max_bytes is None else max_bytes
        if type(maximum) is not int or not 0 < maximum <= policy.max_item_bytes:
            raise FrameworkError('resource_capacity_exceeded', 'Requested item exceeds its preparation allowance')
        self.resources.initialize()
        request = {'protocol': 'preparation-acquire/v1', 'url': url, 'purpose': purpose,
                   'visibility': roles, 'expected_sha256': expected_sha256, 'max_bytes': maximum,
                   'media_type': media_type, 'license_basis': license_basis, 'source_version': source_version,
                   'authority': digest(policy.model_dump(mode='json')), 'accept_encoding': 'identity'}
        identity = 'acquire-' + digest(request)[:40]
        effect = self.effects.prepare(identity, job_id=job_id, kind='resource_download', request=request,
            retry_policy={'schema_version': 'preparation-read-retry/v1', 'max_attempts': policy.max_attempts})
        if effect['result']:
            if effect['result']['status'] != 'succeeded':
                raise FrameworkError(effect['result'].get('error_code', 'resource_acquisition_failed'), effect['result'].get('reason', 'Original acquisition failed'))
            proof = self.effects.receipt(identity, job_id=job_id, request=request)
            resource = self.resources.get(proof['result']['resource']['resource_id'])
            self.resources.read(resource['resource_id'], 'evaluator')
            return resource
        # Material bytes are published before the terminal receipt. This saved
        # transfer observation binds recovery to that same immutable content.
        saved = next((o for o in effect['observations'] if 'download_complete' in o), None)
        if saved:
            data = self.resources._path(saved['download_complete']['sha256']).read_bytes()
            return self._admit(identity, data, request, context, saved['download_complete']['final_url'])
        if effect['attempts'] and effect['transport_status'] in {'dispatching', 'outcome_unknown'}:
            self.effects.claim(identity, job_id=job_id)  # raises; never disguise unknown as missing quota
        while True:
            transferred, held, stored = self._usage(context['execution_id'])
            if transferred + held + maximum > policy.max_download_bytes or stored + maximum > policy.max_storage_bytes:
                raise FrameworkError('resource_capacity_exceeded', canonical({'downloaded': transferred, 'pending': held, 'stored': stored,
                    'requested_bound': maximum, 'download_limit': policy.max_download_bytes, 'storage_limit': policy.max_storage_bytes}))
            initial_addresses = self._url(url, policy)
            try:
                claim = self.effects.claim(identity, job_id=job_id)
            except FrameworkError as error:
                if error.code != 'effect_retry_exhausted':
                    raise
                self.effects.capture(identity, {'status': 'failed', 'error_code': error.code, 'reason': str(error)})
                raise
            number, current, chunks, size = claim['attempt_number'], url, [], 0
            started = time.monotonic()
            try:
                addresses = {}
                transport = self.transport if self.transport is not None else PublicHTTPTransport(addresses)
                with httpx.Client(trust_env=False, follow_redirects=False, timeout=policy.timeout_seconds,
                                  transport=transport, headers={'Accept-Encoding': 'identity'}) as client:
                    for redirect in range(policy.max_redirects + 1):
                        resolved = initial_addresses if redirect == 0 else self._url(current, policy)
                        target = urlsplit(current)
                        addresses[((target.hostname or '').lower(), target.port or 443)] = resolved or ()
                        if resolved:
                            self.effects.observe(identity, {'attempt': number, 'redirect': redirect, 'resolved_addresses': list(resolved),
                                                             'hostname': target.hostname, 'port': target.port or 443})
                        with client.stream('GET', current) as response:
                            encoding = response.headers.get('content-encoding', 'identity').strip().lower()
                            if encoding not in {'', 'identity'}:
                                self.effects.observe(identity, {'attempt': number, 'redirect': redirect,
                                    'rejected_content_encoding': encoding, 'http_status': response.status_code})
                                raise FrameworkError('resource_encoding_unsupported', 'Server ignored identity encoding; compressed transfers are not admitted')
                            # Account all returned bytes, including failure and
                            # redirect bodies. HTTPX must not decompress first.
                            response_chunks, response_size = [], 0
                            chunks_iter = (response.content,) if response.is_stream_consumed else response.iter_raw()
                            for index, chunk in enumerate(chunks_iter):
                                require_job(self.conn, job_id)
                                size += len(chunk); response_size += len(chunk)
                                self.effects.observe(identity, {'attempt': number, 'redirect': redirect, 'chunk': index,
                                                                 'transfer_bytes': len(chunk)})
                                if size > maximum or time.monotonic() - started > policy.timeout_seconds:
                                    raise FrameworkError('resource_capacity_exceeded', 'Transfer exceeded its frozen byte/time bound')
                                response_chunks.append(chunk)
                            body = b''.join(response_chunks)
                            if response.is_redirect:
                                if redirect >= policy.max_redirects or not response.headers.get('location'):
                                    raise FrameworkError('resource_redirect_limit', 'Redirect chain is incomplete or too long')
                                self.effects.observe(identity, {'attempt': number, 'redirect': redirect, 'from': current,
                                                                 'to': urljoin(current, response.headers['location'])})
                                current = urljoin(current, response.headers['location'])
                                continue
                            if response.status_code >= 400:
                                retry = response.status_code in {408, 429, 500, 502, 503, 504}
                                evidence = {'http_status': response.status_code, 'url': current,
                                            'body_base64': base64.b64encode(body).decode(), 'transfer_bytes': size}
                                self.effects.confirmed_failure(identity, evidence, retryable=retry)
                                if retry and number < policy.max_attempts:
                                    break
                                code = 'resource_access_required' if response.status_code in {401, 403} else 'resource_unavailable'
                                self.effects.capture(identity, {'status': 'failed', 'error_code': code, 'reason': 'Public source returned HTTP ' + str(response.status_code)})
                                raise FrameworkError(code, 'Public source returned HTTP ' + str(response.status_code))
                            chunks = response_chunks
                            data = b''.join(chunks)
                            actual = hashlib.sha256(data).hexdigest()
                            if expected_sha256 and actual != expected_sha256:
                                raise FrameworkError('resource_hash_mismatch', 'Downloaded bytes differ from the official checksum')
                            publish_bytes(self.resources._path(actual), data)
                            self.effects.observe(identity, {'download_complete': {'sha256': actual, 'size_bytes': len(data), 'final_url': current}})
                            return self._admit(identity, data, request, context, current)
                    else:
                        raise FrameworkError('resource_redirect_limit', 'Too many redirects')
            except httpx.TransportError as error:
                # A GET cannot start an experimental process. The missing
                # transfer is a known failed read, not an unknown model bill.
                self.effects.confirmed_failure(identity, {'error_class': type(error).__name__, 'url': current,
                                                          'transfer_bytes': size}, retryable=True)
                if number >= policy.max_attempts:
                    self.effects.capture(identity, {'status': 'failed', 'error_code': 'resource_unavailable', 'reason': type(error).__name__})
                    raise FrameworkError('resource_unavailable', 'Public transfer exhausted its read attempts') from error
            except FrameworkError as error:
                effect = self.effects.get(identity)
                if not effect['raw']:
                    if error.code.startswith('runtime_'):
                        self.effects.confirmed_failure(identity, {'error_class': error.code, 'transfer_bytes': size}, retryable=True)
                    else:
                        self.effects.capture(identity, {'status': 'failed', 'error_code': error.code, 'reason': str(error)})
                raise

    def _admit(self, identity, data, request, context, final_url):
        actual = hashlib.sha256(data).hexdigest()
        if request['expected_sha256'] and actual != request['expected_sha256']:
            raise FrameworkError('resource_hash_mismatch', 'Saved transfer differs from its expected checksum')
        require_job(self.conn, context['job_id'], publish=True)
        return self.resources._save(data, source={'kind': 'public_http', 'url': request['url'], 'final_url': final_url,
            'version': request['source_version'], 'purpose': request['purpose'], 'preparation_execution_id': context['execution_id']},
            visibility=request['visibility'], media_type=request['media_type'], effect_id=identity, sha256=actual,
            grant={'license_basis': request['license_basis'], 'expires_at': None})

    def json(self, job_id, url, purpose):
        resource = self.fetch(job_id, url=url, purpose=purpose, visibility=['worker'], media_type='application/json')
        try:
            return json.loads(self.resources.read(resource['resource_id'], 'worker')), resource
        except (ValueError, UnicodeDecodeError) as error:
            raise FrameworkError('resource_metadata_invalid', 'Source metadata is not JSON') from error

    def search(self, job_id, *, provider, query, limit=10):
        if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(query, str) or not query.strip():
            raise FrameworkError('resource_search_invalid', 'Search requires a nonempty query and bounded result count')
        if provider == 'github':
            url = 'https://api.github.com/search/repositories?q=' + quote(query) + '&per_page=' + str(limit)
            value, source = self.json(job_id, url, 'Find public repositories: ' + query)
            entries = [{'name': x['full_name'], 'url': x['html_url'], 'description': x.get('description'),
                        'default_branch': x.get('default_branch'), 'license': x.get('license')} for x in value.get('items', [])[:limit]]
        elif provider == 'huggingface':
            url = 'https://huggingface.co/api/datasets?search=' + quote(query) + '&limit=' + str(limit)
            value, source = self.json(job_id, url, 'Find public datasets: ' + query)
            entries = [{'name': x['id'], 'url': 'https://huggingface.co/datasets/' + x['id'], 'gated': x.get('gated', False),
                        'revision': x.get('sha')} for x in value[:limit]]
        elif provider == 'pypi':
            value, source = self.json(job_id, 'https://pypi.org/pypi/' + quote(query, safe='') + '/json', 'Inspect Python framework package: ' + query)
            info = value['info']; entries = [{k: info.get(k) for k in ('name', 'version', 'summary', 'project_urls', 'license', 'requires_dist')}]
        else:
            raise FrameworkError('resource_search_provider', 'Supported discovery sources are github, huggingface and pypi')
        return {'entries': entries, 'source_resource_id': source['resource_id'], 'scientific_suitability': 'not_assessed'}

    def repository(self, job_id, *, url, ref, purpose, visibility=('worker',), include_submodules=False, include_lfs=False, _chain=()):
        """Use public host APIs; never run clone/hooks or source code on the host."""
        parsed = urlsplit(url)
        policy, _ = preparation_policy(self.conn, job_id)
        if (url, ref) in _chain or len(_chain) >= policy.max_dependency_packages:
            raise FrameworkError('resource_dependency_cycle', 'Repository dependencies cycle or exceed their bound')
        path = parsed.path.strip('/').removesuffix('.git')
        if parsed.scheme != 'https' or parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise FrameworkError('resource_repository_invalid', 'Repository must be an explicit public HTTPS location')
        if parsed.hostname == 'github.com' and len(path.split('/')) == 2:
            api = 'https://api.github.com/repos/' + path
            meta, resolved = self.json(job_id, api + '/commits/' + quote(ref, safe=''), 'Resolve repository revision: ' + purpose)
            commit = meta['sha']; archive_url = api + '/tarball/' + commit
            tree, tree_record = self.json(job_id, api + '/git/trees/' + commit + '?recursive=1', 'Inspect repository dependencies: ' + purpose)
            if tree.get('truncated'):
                raise FrameworkError('resource_capacity_exceeded', 'Repository tree is incomplete; select a bounded source snapshot')
            submodules = {x['path']: x['sha'] for x in tree.get('tree', []) if x.get('type') == 'commit'}
        elif parsed.hostname == 'gitlab.com' and len(path.split('/')) >= 2:
            api = 'https://gitlab.com/api/v4/projects/' + quote(path, safe='')
            meta, resolved = self.json(job_id, api + '/repository/commits/' + quote(ref, safe=''), 'Resolve repository revision: ' + purpose)
            commit = meta['id']; archive_url = api + '/repository/archive.tar.gz?sha=' + commit
            # GitLab's archive carries .gitmodules, but the exact gitlink object
            # must be obtained for each selected path before it can be fetched.
            submodules = {}
        else:
            raise FrameworkError('resource_repository_adapter_required', 'Use a supported public repository host or supply its immutable archive URL')
        if not re.fullmatch(r'[0-9a-f]{40,64}', commit):
            raise FrameworkError('resource_metadata_invalid', 'Repository API did not resolve a complete commit identity')
        archive = self.fetch(job_id, url=archive_url, purpose=purpose, visibility=visibility,
                             media_type='application/gzip', source_version=commit)
        files = archive_files(self.resources.read(archive['resource_id'], 'evaluator'), max_bytes=policy.max_storage_bytes,
                              max_entries=policy.max_archive_entries)
        prefix = next(iter(files), '').split('/')[0] + '/'
        files = {name.removeprefix(prefix): data for name, data in files.items()}
        dependencies = []
        if '.gitmodules' in files:
            config = configparser.ConfigParser(interpolation=None); config.read_string(files['.gitmodules'].decode('utf8'))
            for section in config.sections():
                subpath, remote = config.get(section, 'path'), config.get(section, 'url')
                if not remote.startswith('https://'):
                    remote = urljoin(url.rstrip('/') + '/', remote)
                exact = submodules.get(subpath)
                if exact is None and parsed.hostname == 'gitlab.com':
                    info, _ = self.json(job_id, api + '/repository/tree?ref=' + commit + '&path=' + quote(str(PurePosixPath(subpath).parent), safe=''), 'Resolve submodule: ' + subpath)
                    exact = next((x['id'] for x in info if x.get('path') == subpath and x.get('type') == 'commit'), None)
                dependency = {'kind': 'git_submodule', 'path': subpath, 'url': remote, 'commit': exact, 'included': False}
                if include_submodules:
                    if not exact:
                        raise FrameworkError('resource_metadata_invalid', 'Submodule has no verified fixed commit')
                    dependency['snapshot'] = self.repository(job_id, url=remote, ref=exact, purpose='Required submodule: ' + purpose,
                        visibility=visibility, include_submodules=True, include_lfs=include_lfs, _chain=(*_chain, (url, ref)))
                    dependency['included'] = dependency['snapshot']['dependencies_complete']
                dependencies.append(dependency)
        lfs = []
        for name, data in files.items():
            if data.startswith(b'version https://git-lfs.github.com/spec/v1\n'):
                match = re.search(rb'oid sha256:([0-9a-f]{64})\nsize ([0-9]+)', data)
                if not match:
                    raise FrameworkError('resource_metadata_invalid', 'Malformed Git LFS pointer')
                item = {'kind': 'git_lfs', 'path': name, 'sha256': match[1].decode(), 'size_bytes': int(match[2]), 'included': False}
                if include_lfs:
                    if parsed.hostname != 'github.com':
                        raise FrameworkError('resource_access_required', 'This host requires an explicit LFS download source')
                    lfs_url = 'https://media.githubusercontent.com/media/' + path + '/' + commit + '/' + quote(name, safe='/')
                    item['resource'] = self.fetch(job_id, url=lfs_url, purpose='Required LFS material: ' + purpose,
                        visibility=visibility, expected_sha256=item['sha256'], max_bytes=item['size_bytes'])
                    item['included'] = True
                lfs.append(item)
        return {'resource_id': archive['resource_id'], 'url': url, 'requested_ref': ref, 'resolved_commit': commit,
                'resolution_resource_id': resolved['resource_id'], 'tree_hash': digest({k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}),
                'archive_root': prefix, 'file_count': len(files), 'next_file_offset': 200 if len(files) > 200 else None,
                'files': [{'path': k, 'archive_path': prefix + k, 'bytes': len(v), 'sha256': hashlib.sha256(v).hexdigest()} for k, v in sorted(files.items())[:200]],
                'dependencies': dependencies + lfs, 'dependencies_complete': all(x['included'] for x in dependencies + lfs)}

    def dependencies(self, job_id, *, requirements, target_tags, marker_environment):
        """Resolve Python metadata and fetch exact transitive distributions.

        target_tags come from the selected environment, never this host's Python.
        Dependency conflicts are surfaced for bounded recipe correction.
        """
        policy, _ = preparation_policy(self.conn, job_id)
        if not target_tags or not isinstance(marker_environment, dict) or not marker_environment.get('python_version'):
            raise FrameworkError('environment_target_required', 'Dependency resolution needs the target Python tags and marker environment')
        constraints, resolved, queue, expanded_extras = {}, {}, [Requirement(x) for x in requirements], {}

        def expand_dependencies(name, extras):
            selected_extras = (set(extras) or {''}) - expanded_extras.setdefault(name, set())
            if not selected_extras:
                return
            expanded_extras[name].update(selected_extras)
            for dependency in resolved[name]['requires_dist']:
                child = Requirement(dependency)
                if not child.marker or any(child.marker.evaluate({**marker_environment, 'extra': extra}) for extra in selected_extras):
                    child.marker = None  # already evaluated against the parent's target extras
                    queue.append(child)
        while queue:
            item = queue.pop(0)
            if item.url:
                raise FrameworkError('resource_dependency_source_required', 'Acquire direct source requirements explicitly before building')
            if item.marker and not item.marker.evaluate({**marker_environment, 'extra': ''}):
                continue
            name = canonicalize_name(item.name)
            constraints.setdefault(name, []).append(str(item.specifier))
            combined = SpecifierSet(','.join(v for v in constraints[name] if v))
            if name in resolved:
                if resolved[name]['version'] not in combined:
                    raise FrameworkError('environment_dependency_conflict', 'Incompatible requirements for ' + name)
                expand_dependencies(name, item.extras)
                continue
            if len(resolved) >= policy.max_dependency_packages:
                raise FrameworkError('resource_capacity_exceeded', 'Dependency graph exceeds the preparation allowance')
            metadata, metadata_resource = self.json(job_id, 'https://pypi.org/pypi/' + quote(name, safe='') + '/json', 'Resolve Python dependency ' + name)
            versions = []
            for version, entries in metadata.get('releases', {}).items():
                try:
                    parsed = Version(version)
                except InvalidVersion:
                    continue
                if parsed in combined and not parsed.is_prerelease and any(not x.get('yanked') for x in entries):
                    versions.append(parsed)
            if not versions:
                raise FrameworkError('environment_dependency_conflict', 'No available release satisfies ' + str(item))
            selected = None
            for candidate_version in sorted(versions, reverse=True):
                version = str(candidate_version)
                detail, detail_resource = self.json(job_id, 'https://pypi.org/pypi/' + quote(name, safe='') + '/' + quote(version, safe='') + '/json', 'Lock Python dependency ' + name)
                candidates = []
                for entry in detail.get('urls', []):
                    if entry.get('yanked'):
                        continue
                    python = entry.get('requires_python') or detail.get('info', {}).get('requires_python')
                    if python and marker_environment.get('python_full_version', marker_environment['python_version']) not in SpecifierSet(python):
                        continue
                    if entry['filename'].endswith('.whl'):
                        _, _, _, tags = parse_wheel_filename(entry['filename'])
                        if not set(map(str, tags)) & set(target_tags):
                            continue
                        priority = 0
                    elif entry.get('packagetype') == 'sdist':
                        priority = 1
                    else:
                        continue
                    candidates.append((priority, entry['filename'], entry))
                if candidates:
                    _, _, selected = min(candidates, key=lambda x: (x[0], x[1]))
                    break
            if selected is None:
                raise FrameworkError('environment_dependency_unavailable', 'No target-compatible distribution for ' + name)
            resource = self.fetch(job_id, url=selected['url'], purpose='Frozen dependency ' + name + '==' + version,
                expected_sha256=selected.get('digests', {}).get('sha256'), visibility=['executor'],
                max_bytes=selected.get('size') or None, media_type='application/octet-stream', source_version=version)
            resolved[name] = {'name': name, 'version': version, 'filename': selected['filename'], 'resource_id': resource['resource_id'],
                'sha256': resource['sha256'], 'kind': 'wheel' if selected['filename'].endswith('.whl') else 'sdist',
                'metadata_resource_id': detail_resource['resource_id'], 'requires_dist': detail['info'].get('requires_dist') or []}
            if resolved[name]['kind'] == 'sdist':
                try:
                    import tomllib
                except ImportError:
                    try:
                        import tomli as tomllib
                    except ImportError as error:
                        raise FrameworkError('environment_toolchain_required', 'Install the experiments TOML parser for Python 3.10') from error
                source_files = archive_files(self.resources.read(resource['resource_id'], 'executor'),
                    max_bytes=policy.max_storage_bytes, max_entries=policy.max_archive_entries)
                pyproject = next((raw for path, raw in source_files.items() if path.count('/') <= 1 and path.endswith('pyproject.toml')), None)
                build_requirements = (tomllib.loads(pyproject.decode('utf8')).get('build-system', {}).get('requires', [])
                                      if pyproject else ['setuptools', 'wheel'])
                resolved[name]['build_requirements'] = build_requirements
                queue.extend(Requirement(value) for value in build_requirements)
            expand_dependencies(name, item.extras)
        return {'packages': [resolved[k] for k in sorted(resolved)], 'target_tags': target_tags,
            'marker_environment': marker_environment, 'requirements': '\n'.join(x['name'] + '==' + x['version'] + ' --hash=sha256:' + x['sha256'] for x in resolved.values()),
            'build_required': any(x['kind'] == 'sdist' for x in resolved.values()), 'installation_verified': False}
