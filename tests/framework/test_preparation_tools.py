import base64
import hashlib
import io
import json
import tarfile

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.acquisition import AcquisitionService, archive_files
from edara.framework.experiments.preparation_tools import PreparationTools
from edara.framework.experiments.resources import ResourceService
from tests.framework.test_experiment_effects import db, job


def policy(**changes):
    return {'schema_version': 'experiment-preparation/v1', 'public_sources': True,
            'max_download_bytes': 2000000, 'max_storage_bytes': 2000000, 'max_item_bytes': 100000,
            'timeout_seconds': 30, **changes}


def service(db, monkeypatch, handle):
    # Only the transport is fake; URL decisions are exercised separately.
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    return AcquisitionService(db.conn, db.path.parent, transport=httpx.MockTransport(handle))


def archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as tar:
        for name, raw in files.items():
            info = tarfile.TarInfo(name); info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return output.getvalue()


def test_unknown_checksum_freezes_bytes_and_replays_without_fetch(db, monkeypatch):
    calls = []
    def handle(request):
        calls.append(str(request.url)); return httpx.Response(200, content=b'original data')
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        first = svc.fetch(parent, url='https://source.invalid/data', purpose='Read prospective data', visibility=['subject'])
        assert first['sha256'] == hashlib.sha256(b'original data').hexdigest()
        assert svc.fetch(parent, url='https://source.invalid/data', purpose='Read prospective data', visibility=['subject']) == first
        assert len(calls) == 1
        assert svc.resources.read(first['resource_id'], 'subject') == b'original data'


def test_transient_get_failure_retains_original_body_and_bounded_attempts(db, monkeypatch):
    calls = []
    def handle(request):
        calls.append(1)
        return httpx.Response(503 if len(calls) == 1 else 200, content=b'failure' if len(calls) == 1 else b'passed')
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = svc.fetch(job(db), url='https://source.invalid/data', purpose='Read public data')
        effect = svc.effects.get(result['effect_id'])
        assert len(effect['attempts']) == len(calls) == 2
        receipt = db.fetchone("SELECT json_extract(result_json,'$.evidence_json') AS evidence_json FROM execution_commands WHERE kind='operation_transport_receipt' AND json_extract(result_json,'$.operation_id')=?", (result['effect_id'],))
        assert base64.b64decode(json.loads(receipt['evidence_json'])['evidence']['body_base64']) == b'failure'


def test_official_checksum_mismatch_is_not_published_or_retried(db, monkeypatch):
    calls = []
    svc = service(db, monkeypatch, lambda request: (calls.append(1) or httpx.Response(200, content=b'wrong')))
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        for _ in range(2):
            with pytest.raises(FrameworkError, match='checksum'):
                svc.fetch(parent, url='https://source.invalid/data', purpose='Read public data', expected_sha256='a' * 64)
        assert len(calls) == 1 and svc.resources.list() == []


def test_redirect_scope_and_cumulative_transfer_quota_are_enforced(db, monkeypatch):
    calls = []
    def handle(request):
        calls.append(str(request.url))
        if request.url.path == '/redirect':
            return httpx.Response(302, headers={'location': 'https://outside.invalid/private'})
        return httpx.Response(200, content=b'x' * 60)
    svc = service(db, monkeypatch, handle)
    cfg = policy(max_download_bytes=150, max_storage_bytes=150, max_item_bytes=70, source_hosts=['source.invalid'])
    with execution_scope(db, kind='prepare', config={'preparation': cfg}, budget_microusd=0):
        parent = job(db)
        with pytest.raises(FrameworkError, match='hostname'):
            svc.fetch(parent, url='https://source.invalid/redirect', purpose='Read redirected data')
        svc.fetch(parent, url='https://source.invalid/1', purpose='Read first data')
        svc.fetch(parent, url='https://source.invalid/2', purpose='Read second data')
        with pytest.raises(FrameworkError, match='download_limit'):
            svc.fetch(parent, url='https://source.invalid/3', purpose='Read third data')
        assert not any('outside' in url for url in calls)


def test_download_bytes_saved_before_lost_receipt_resume_without_network(db, monkeypatch):
    calls = []
    svc = service(db, monkeypatch, lambda request: (calls.append(1) or httpx.Response(200, content=b'durable')))
    original = svc._admit
    def crash(*args):
        raise RuntimeError('interrupted before publication')
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        monkeypatch.setattr(svc, '_admit', crash)
        with pytest.raises(RuntimeError):
            svc.fetch(parent, url='https://source.invalid/data', purpose='Read data')
        monkeypatch.setattr(svc, '_admit', original)
        result = svc.fetch(parent, url='https://source.invalid/data', purpose='Read data')
        assert svc.resources.read(result['resource_id'], 'executor') == b'durable' and len(calls) == 1


def test_repository_freezes_commit_and_surfaces_unfetched_lfs(db, monkeypatch):
    commit, calls = 'a' * 40, []
    raw = archive({'root/README.md': b'public framework', 'root/data.bin': b'version https://git-lfs.github.com/spec/v1\noid sha256:' + b'b' * 64 + b'\nsize 20\n'})
    def handle(request):
        calls.append(str(request.url))
        if '/commits/' in request.url.path:
            return httpx.Response(200, json={'sha': commit})
        if '/git/trees/' in request.url.path:
            return httpx.Response(200, json={'tree': [], 'truncated': False})
        return httpx.Response(200, content=raw)
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        first = svc.repository(parent, url='https://github.com/example/framework', ref='main', purpose='Reuse public framework')
        commit = 'c' * 40
        repeated = svc.repository(parent, url='https://github.com/example/framework', ref='main', purpose='Reuse public framework')
        assert repeated == first and first['resolved_commit'] == 'a' * 40
        assert not first['dependencies_complete'] and first['dependencies'][0]['kind'] == 'git_lfs'
        assert len(calls) == 3


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'C:/escape'])
def test_archive_never_extracts_untrusted_paths(name):
    with pytest.raises(FrameworkError, match='path'):
        archive_files(archive({name: b'bad'}), max_bytes=1000, max_entries=10)


def test_python_lock_fetches_transitive_target_wheels(db, monkeypatch):
    bodies = {'parent': b'wheel-parent', 'child': b'wheel-child'}
    def handle(request):
        url = str(request.url)
        if request.url.host == 'files.pythonhosted.org':
            return httpx.Response(200, content=bodies[request.url.path.strip('/')])
        name = request.url.path.split('/')[2]
        if request.url.path.endswith('/1.0/json'):
            return httpx.Response(200, json={'info': {'requires_dist': ['child>=1'] if name == 'parent' else []},
                'urls': [{'filename': name + '-1.0-py3-none-any.whl', 'url': 'https://files.pythonhosted.org/' + name,
                          'size': len(bodies[name]), 'packagetype': 'bdist_wheel', 'digests': {'sha256': hashlib.sha256(bodies[name]).hexdigest()}}]})
        return httpx.Response(200, json={'releases': {'1.0': [{'yanked': False}]}})
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = svc.dependencies(job(db), requirements=['parent>=1'], target_tags=['py3-none-any'],
                                  marker_environment={'python_version': '3.11', 'python_full_version': '3.11.1'})
        assert [p['name'] for p in result['packages']] == ['child', 'parent']
        assert all(p['sha256'] == hashlib.sha256(bodies[p['name']]).hexdigest() for p in result['packages'])
        assert not result['installation_verified'] and not result['build_required']


def test_inspection_never_returns_evaluator_only_material(db, monkeypatch):
    svc = service(db, monkeypatch, lambda request: httpx.Response(200, content=b'secret answer'))
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        parent = job(db)
        result = svc.fetch(parent, url='https://source.invalid/truth', purpose='Score outcome', visibility=['evaluator'])
        with pytest.raises(FrameworkError, match='visible'):
            PreparationTools(db).execute(parent, 'inspect', {'resource_id': result['resource_id']})


def test_repository_lfs_material_is_verified_and_accounted(db, monkeypatch):
    commit, data = 'a' * 40, b'actual large material'
    pointer = b'version https://git-lfs.github.com/spec/v1\noid sha256:' + hashlib.sha256(data).hexdigest().encode() + b'\nsize ' + str(len(data)).encode() + b'\n'
    raw = archive({'root/data.bin': pointer})
    def handle(request):
        if '/commits/' in request.url.path: return httpx.Response(200, json={'sha': commit})
        if '/git/trees/' in request.url.path: return httpx.Response(200, json={'tree': []})
        return httpx.Response(200, content=data if request.url.host == 'media.githubusercontent.com' else raw)
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0) as execution:
        result = svc.repository(job(db), url='https://github.com/example/framework', ref='main',
                                purpose='Reuse dataset', include_lfs=True)
        assert result['dependencies_complete']
        assert svc.resources.read(result['dependencies'][0]['resource']['resource_id'], 'worker') == data
        transferred, held, stored = svc._usage(execution['execution_id'])
        assert held == 0 and transferred >= len(raw) + len(data) and stored >= len(raw) + len(data)


def test_source_build_metadata_uses_python310_tomli_fallback(db, monkeypatch):
    import builtins
    body = archive({'demo/pyproject.toml': b'[build-system]\nrequires=[]\nbuild-backend="local"\n'})
    def handle(request):
        if request.url.host == 'files.pythonhosted.org': return httpx.Response(200, content=body)
        if request.url.path.endswith('/1.0/json'):
            return httpx.Response(200, json={'info': {'requires_dist': []}, 'urls': [{
                'filename': 'demo-1.0.tar.gz', 'url': 'https://files.pythonhosted.org/demo', 'packagetype': 'sdist',
                'size': len(body), 'digests': {'sha256': hashlib.sha256(body).hexdigest()}}]})
        return httpx.Response(200, json={'releases': {'1.0': [{'yanked': False}]}})
    svc = service(db, monkeypatch, handle)
    original = builtins.__import__
    def import_module(name, *args, **kwargs):
        if name == 'tomllib': raise ImportError('Python 3.10 fixture')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', import_module)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = svc.dependencies(job(db), requirements=['demo'], target_tags=['py3-none-any'],
            marker_environment={'python_version': '3.10', 'python_full_version': '3.10.1'})
        assert result['build_required'] and result['packages'][0]['build_requirements'] == []


def test_tool_materials_use_the_shared_experiment_resource_root(db, monkeypatch):
    from edara.framework.experiments.service import ExperimentService
    monkeypatch.setattr(ResourceService, '_public_url', staticmethod(lambda url: None))
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b'shared bytes'))
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = PreparationTools(db, transport=transport).execute(job(db), 'fetch_file', {
            'url': 'https://source.invalid/shared', 'purpose': 'Shared experiment materials'})
        experiments = ExperimentService(db.conn)
        assert ResourceService(db.conn, experiments.root).read(result['resource_id'], 'executor') == b'shared bytes'


@pytest.mark.parametrize('case', ['late_extra', 'older_python'])
def test_dependency_selection_expands_late_extras_and_uses_compatible_releases(db, monkeypatch, case):
    fetched = []
    def handle(request):
        path = request.url.path
        if request.url.host == 'files.pythonhosted.org':
            fetched.append(path)
            return httpx.Response(200, content=path.encode())
        bits = path.strip('/').split('/')
        name = bits[1]
        if len(bits) == 3:
            return httpx.Response(200, json={'releases': {'1.0': [{}], **({'2.0': [{}]} if name == 'pkg' and case == 'older_python' else {})}})
        version = bits[2]
        filename = f'{name.replace("-", "_")}-{version}-py3-none-any.whl'
        binary_path = '/' + filename
        return httpx.Response(200, json={'info': {
            'requires_dist': ['extra-dep>=1; extra == "feature"'] if name == 'pkg' and case == 'late_extra' else [],
            'requires_python': '>=3.11' if case == 'older_python' and version == '2.0' else '>=3.8'},
            'urls': [{'filename': filename, 'url': 'https://files.pythonhosted.org' + binary_path,
                      'size': len(binary_path.encode()), 'packagetype': 'bdist_wheel',
                      'digests': {'sha256': hashlib.sha256(binary_path.encode()).hexdigest()}}]})
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = svc.dependencies(job(db), requirements=['pkg', 'pkg[feature]'] if case == 'late_extra' else ['pkg'],
            target_tags=['py3-none-any'], marker_environment={'python_version': '3.10', 'python_full_version': '3.10.5'})
        packages = {entry['name']: entry for entry in result['packages']}
        if case == 'late_extra':
            assert set(packages) == {'pkg', 'extra-dep'} and len(fetched) == 2
        else:
            assert packages['pkg']['version'] == '1.0'
            assert fetched == ['/pkg-1.0-py3-none-any.whl']


def test_compressed_transfer_is_rejected_before_decoding_or_admission(db, monkeypatch):
    import gzip
    seen = []
    def handle(request):
        seen.append(request.headers['accept-encoding'])
        return httpx.Response(200, headers={'content-encoding': 'gzip'}, stream=httpx.ByteStream(gzip.compress(b'x' * 50000)))
    svc = service(db, monkeypatch, handle)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        with pytest.raises(FrameworkError) as error:
            svc.fetch(job(db), url='https://source.invalid/compressed', purpose='Read fixed bytes')
        assert error.value.code == 'resource_encoding_unsupported'
        assert seen == ['identity'] and svc.resources.list() == []
        effect_id = db.fetchone("SELECT operation_id FROM execution_operations ORDER BY rowid DESC LIMIT 1")['operation_id']
        effect = svc.effects.get(effect_id)
        assert effect['result']['error_code'] == 'resource_encoding_unsupported'
        assert any(x.get('rejected_content_encoding') == 'gzip' for x in effect['observations'])


def test_public_connection_uses_pinned_address_and_original_tls_hostname(db, monkeypatch):
    import socket
    import ssl
    import httpcore
    looked_up, connected, tls, sent = [], [], [], []
    def resolve(host, port, *args, **kwargs):
        looked_up.append(host)
        address = '93.184.216.34' if len(looked_up) == 1 else '127.0.0.1'
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]
    class Stream:
        def __init__(self): self.response = b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nraw'
        def read(self, max_bytes, timeout=None):
            value, self.response = self.response, b''
            return value
        def write(self, data, timeout=None): sent.append(data)
        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            assert ssl_context.verify_mode == ssl.CERT_REQUIRED
            tls.append(server_hostname); return self
        def get_extra_info(self, info): return None
        def close(self): pass
    def connect(self, host, port, **kwargs):
        connected.append((host, port)); return Stream()
    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp', connect)
    svc = AcquisitionService(db.conn, db.path.parent)
    with execution_scope(db, kind='prepare', config={'preparation': policy()}, budget_microusd=0):
        result = svc.fetch(job(db), url='https://rebind.example.invalid/data', purpose='Read pinned public bytes')
        assert svc.resources.read(result['resource_id'], 'executor') == b'raw'
        assert looked_up == ['rebind.example.invalid']
        assert connected == [('93.184.216.34', 443)] and tls == ['rebind.example.invalid']
        assert b'Host: rebind.example.invalid' in b''.join(sent)


def test_unapproved_network_destination_never_connects(monkeypatch):
    import httpcore
    from edara.framework.experiments.acquisition import PublicAddressBackend
    monkeypatch.setattr(httpcore.SyncBackend, 'connect_tcp', lambda *args, **kwargs: pytest.fail('must not connect'))
    with pytest.raises(FrameworkError, match='validated public'):
        PublicAddressBackend({('source.invalid', 443): ('127.0.0.1',)}).connect_tcp('source.invalid', 443)
