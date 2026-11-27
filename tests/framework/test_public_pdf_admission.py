"""Public PDF acquisition uses the existing pinned network protection only."""
from __future__ import annotations

import hashlib
import json
import socket
import sys

import httpcore
import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.experiments.resources import ResourceService
from edara.framework.scout.admission import _pdf_url, download_pdf
from tests.framework.test_research_versions import research

PDF = b"%PDF-1.4\nfixed complete offline document\n%%EOF\n"


def fixed_http(monkeypatch, handler):
    checked, requests, pins = [], [], []
    def resolve(host, port, *args, **kwargs):
        checked.append(host)
        address = "127.0.0.1" if host == "private.invalid" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    def transport(addresses):
        pins.append(addresses)
        def send(request):
            requests.append(request)
            assert (request.url.host, request.url.port or 443) in addresses
            return handler(request)
        return httpx.MockTransport(send)
    monkeypatch.setattr("edara.framework.experiments.acquisition.PublicHTTPTransport", transport)
    return checked, requests, pins


@pytest.mark.parametrize("source,target", [
    ("http://arxiv.org/abs/2601.01234v2", "https://arxiv.org/pdf/2601.01234v2"),
    ("https://export.arxiv.org/pdf/2601.01234v2?download=1", "https://export.arxiv.org/pdf/2601.01234v2?download=1"),
    ("https://arxiv.org/pdf/2601.01234v2.pdf", "https://arxiv.org/pdf/2601.01234v2"),
    ("https://papers.example.org/article.pdf?version=2", "https://papers.example.org/article.pdf?version=2"),
    ("https://papers.example.org/abs/article", "https://papers.example.org/abs/article"),
    ("https://arxiv.org.example.org/pdf/article", "https://arxiv.org.example.org/pdf/article"),
])
def test_only_exact_arxiv_hosts_are_normalized(source, target):
    assert _pdf_url(source) == target


def test_public_redirect_is_checked_each_hop_and_carries_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8888")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "must-not-be-forwarded")
    def send(request):
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert request.headers["accept-encoding"] == "identity"
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/final.pdf",
                                               "set-cookie": "credential=must-not-follow; Domain=.example.org"})
        return httpx.Response(200, content=PDF)
    checked, requests, pins = fixed_http(monkeypatch, send)
    monkeypatch.setattr(ResourceService, "__init__", lambda *args, **kwargs: pytest.fail("no resource service instance"))
    monkeypatch.setattr("edara.framework.experiments.acquisition.preparation_policy", lambda *args: pytest.fail("no experiment authority"))
    destination = tmp_path / "paper.pdf"
    assert download_pdf("https://papers.example.org/start", destination) == destination
    assert destination.read_bytes() == PDF
    assert checked == ["papers.example.org", "cdn.example.org"]
    assert len(requests) == 2 and len(pins) == 1


def test_doi_redirect_to_arxiv_uses_existing_pdf_normalization(tmp_path,monkeypatch):
    def send(request):
        if request.url.host=='doi.org':
            return httpx.Response(302,headers={'location':'https://arxiv.org/abs/2601.01234v2'})
        assert str(request.url)=='https://arxiv.org/pdf/2601.01234v2'
        return httpx.Response(200,content=PDF)
    _,requests,_=fixed_http(monkeypatch,send)
    assert download_pdf('https://doi.org/10.48550/arxiv.2601.01234',tmp_path/'doi.pdf').read_bytes()==PDF
    assert len(requests)==2


def test_server_pdf_redirect_is_not_rewritten_to_its_previous_address(tmp_path, monkeypatch):
    bare = 'https://arxiv.org/pdf/2601.01234v2'
    def send(request):
        if str(request.url) == bare:
            return httpx.Response(301, headers={'location': bare+'.pdf'})
        assert str(request.url) == bare+'.pdf'
        return httpx.Response(200, content=PDF)
    _, requests, _ = fixed_http(monkeypatch, send)
    assert download_pdf(bare, tmp_path/'paper.pdf').read_bytes() == PDF
    assert [str(r.url) for r in requests] == [bare, bare+'.pdf']


@pytest.mark.parametrize('fault', [None, 'challenge', 'single', 'real_loop', 'different_hops', 'status'])
def test_only_receipt_proven_client_rewrite_gets_bounded_recovery(fault):
    from edara.framework.scout.admission import legacy_redirect_retry
    origin = 'https://arxiv.org/pdf/2601.01234v2.pdf'
    receipt = {'classification': 'http_error', 'error_code': 'resource_unavailable', 'final_url': origin,
        'redirects': [{'url': origin, 'status_code': 301, 'location': '/pdf/2601.01234v2'} for _ in range(5)]}
    if fault == 'challenge': receipt['challenge'] = True
    if fault == 'single': receipt['redirects'] = receipt['redirects'][:1]
    if fault == 'real_loop':
        for h in receipt['redirects']: h['location'] = origin
    if fault == 'different_hops': receipt['redirects'][0]['url'] = origin+'?other'
    if fault == 'status': receipt['redirects'][0]['status_code'] = 403
    assert legacy_redirect_retry(receipt) is (fault is None)


@pytest.mark.parametrize("location", ["https://private.invalid/file.pdf", "http://public.invalid/file.pdf",
    "https://name:password@public.invalid/file.pdf", "https://public.invalid/file.pdf#fragment",
    "https://127.0.0.1/file.pdf", "https://169.254.169.254/latest/meta-data"])
def test_unsafe_redirect_is_rejected_before_destination_request(tmp_path, monkeypatch, location):
    checked, requests, _ = fixed_http(monkeypatch, lambda request: httpx.Response(302, headers={"location": location}))
    if "127.0.0.1" in location or "169.254.169.254" in location:
        original = socket.getaddrinfo
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kwargs:
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))] if host in {"127.0.0.1", "169.254.169.254"}
            else original(host, port, **kwargs))
    target = tmp_path / "paper.pdf"
    with pytest.raises(FrameworkError) as failure:
        download_pdf("https://public.invalid/start", target)
    assert failure.value.code == "resource_url_invalid"
    assert len(requests) == 1 and not target.exists()


def test_redirect_limit_has_no_hidden_retry(tmp_path, monkeypatch):
    _, requests, _ = fixed_http(monkeypatch, lambda request: httpx.Response(302, headers={"location": "/again"}))
    with pytest.raises(FrameworkError, match="five redirects"):
        download_pdf("https://public.invalid/again", tmp_path / "paper.pdf")
    assert len(requests) == 6


@pytest.mark.parametrize("response,code", [
    (httpx.Response(404, content=b"missing"), "resource_unavailable"),
    (httpx.Response(200, content=b"<html>landing page</html>"), "pdf_invalid"),
    (httpx.Response(200, content=b"%PDF-1.4\ntruncated content"), "pdf_invalid"),
    (httpx.Response(200, content=b"%PDF-1.4\n" + b"x" * 100), "pdf_too_large"),
    (httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"ignored")), "resource_encoding_unsupported"),
])
def test_invalid_or_incomplete_download_never_replaces_target(tmp_path, monkeypatch, response, code):
    fixed_http(monkeypatch, lambda request: response)
    target = tmp_path / "paper.pdf"; target.write_bytes(b"retained prior bytes")
    with pytest.raises(FrameworkError) as failure:
        download_pdf("https://public.invalid/document.pdf", target, max_bytes=64)
    assert failure.value.code == code
    assert target.read_bytes() == b"retained prior bytes"


def test_stream_timeout_keeps_target_unchanged(tmp_path, monkeypatch):
    class FailedBody(httpx.SyncByteStream):
        def __iter__(self):
            yield b"%PDF-1.4\n"
            raise httpx.ReadTimeout("fixed partial transfer")
    fixed_http(monkeypatch, lambda request: httpx.Response(200, stream=FailedBody()))
    target = tmp_path / "paper.pdf"
    with pytest.raises(FrameworkError, match="ReadTimeout"):
        download_pdf("https://public.invalid/document.pdf", target)
    assert not target.exists()


def test_download_connects_only_to_validated_address_preserving_tls_sni(tmp_path, monkeypatch):
    looked_up, connected, tls, sent = [], [], [], []
    def resolve(host, port, *args, **kwargs):
        looked_up.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34" if len(looked_up) == 1 else "127.0.0.1", port))]
    class Stream:
        def __init__(self):
            self.response = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(PDF)).encode() + b"\r\n\r\n" + PDF
        def read(self, max_bytes, timeout=None):
            value, self.response = self.response, b""
            return value
        def write(self, data, timeout=None): sent.append(data)
        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            tls.append(server_hostname); return self
        def get_extra_info(self, info): return None
        def close(self): pass
    def connect(self, host, port, **kwargs):
        connected.append((host, port)); return Stream()
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    assert download_pdf("https://rebind.example.org/direct.pdf", tmp_path / "paper.pdf").read_bytes() == PDF
    assert looked_up == ["rebind.example.org"]
    assert connected == [("93.184.216.34", 443)] and tls == ["rebind.example.org"]


@pytest.mark.parametrize('source_kind', ['direct', 'arxiv_redirect', 'doi_landing', 'doi_invalid', 'skip_403', 'skip_429', 'skip_404', 'skip_timeout'])
def test_public_pdf_acquisition_and_resume_preserve_receipts_and_budget(research, tmp_path, monkeypatch, source_kind):
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import now
    from edara.framework.p1a.parser import FixtureParser
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.scout.admission import AdmissionRunner
    from edara.framework.scout.db import ensure_schema as ensure_scout
    import edara.framework.scout.admission as admission

    db, _, _ = research
    ensure_scout(db)
    quote = "The bounded effect reverses when the observation threshold changes."
    resources = tmp_path / "parser-fixture"; resources.mkdir()
    raw_manifest = b'{"fixture":true}'
    (resources / "resource-manifest.json").write_bytes(raw_manifest)
    parser_config = {"python": sys.executable, "resources": str(resources),
                     "resources_sha256": hashlib.sha256(raw_manifest).hexdigest()}

    class FixedParser:
        def __init__(self, **kwargs):
            pass

        def _verify_resources(self, manifest):
            assert manifest == {"fixture": True}

        def parse(self, raw):
            assert raw == PDF
            return FixtureParser({PDF: "# Threshold measurement\n\n" + quote}).parse(raw)

    monkeypatch.setattr("edara.framework.p1a.parser.DoclingParser", FixedParser)
    downloads = []
    source_url = ('https://doi.org/10.1234/fixture' if source_kind.startswith('doi_')
                  else 'http://arxiv.org/abs/2601.01234v2' if source_kind == 'arxiv_redirect'
                  else 'https://papers.example.org/conference-paper.pdf')

    def download(request):
        downloads.append(str(request.url))
        if request.url.host == 'arxiv.org' and request.url.path.endswith('.pdf'):
            return httpx.Response(301, headers={'location': request.url.path[:-4]})
        if source_kind.startswith('skip_'):
            if source_kind == 'skip_timeout':
                raise httpx.ReadTimeout('Fixed unavailable source')
            status = {'skip_403': 403, 'skip_429': 429, 'skip_404': 404}[source_kind]
            return httpx.Response(status, headers={'content-type': 'text/html', **({'retry-after': '60'} if status == 429 else {})},
                                  content=b'<html>not a PDF</html>')
        if request.url.host == 'doi.org':
            return httpx.Response(302, headers={'location': 'https://papers.example.org/article'})
        if request.url.path == '/article':
            return httpx.Response(200, headers={'content-type': 'text/html'}, content=(
                (b'<meta name="citation_doi" content="10.1234/wrong">' if source_kind == 'doi_invalid'
                 else b'<meta name="citation_doi" content="10.1234/fixture">')
                + b'<meta name="citation_pdf_url" content="https://papers.example.org/conference-paper.pdf">'))
        return httpx.Response(200, content=PDF)

    fixed_http(monkeypatch, download)
    runner = AdmissionRunner(tmp_path)
    runner.db.execute(
        'INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) '
        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
        ('public-source', 'fixture-query', 'openalex', 'direct-public-source', 'An independent threshold measurement',
         'Fixture', '2026', source_url, quote, 'accepted', 'direct-public-source', now()),
    )
    runner.db.conn.commit()
    try:
        runtime = RuntimeService(db.conn)
        with execution_scope(db, kind='fixture', config={'mode': 'fake'}, budget_microusd=100_000) as execution:
            parent = start_job(db, kind='policy_admit_evidence', phase='policy_actions', payload={'purpose': 'Verify public PDF admission'})
            with job_scope(db, parent):
                if source_kind.startswith('skip_') or source_kind == 'doi_invalid':
                    with pytest.raises(FrameworkError):
                        runner._run('public-source', mode='fake', parser_config=parser_config, budget_microusd=100_000)
                    events = [dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")]
                    assert events
                    return
                with monkeypatch.context() as old_code:
                    if source_kind == 'direct':
                        def legacy_url(url):
                            raise FrameworkError("pdf_url_missing", "Fixed original direct-PDF limitation")
                        old_code.setattr(admission, "_pdf_url", legacy_url)
                    elif source_kind == 'arxiv_redirect':
                        import urllib.parse
                        normalize = admission._pdf_url
                        old_code.setattr(admission, "_pdf_url", lambda url, **kw: urllib.parse.urlunsplit(urllib.parse.urlsplit(normalize(url))._replace(path=urllib.parse.urlsplit(normalize(url)).path + '.pdf')))
                    else:
                        old_code.setattr(admission, 'resolve_doi_pdf', lambda *args: None)
                        old_code.setattr(admission, 'PDF_DISCOVERY_PROTOCOL', None)
                    with pytest.raises(FrameworkError):
                        runner._run('public-source', mode='fake', parser_config=parser_config, budget_microusd=100_000)
            runtime.control(execution['execution_id'], 'pause', expected_control_revision=execution['control_revision'],
                            idempotency_key='pause-after-public-failure', reason='Retain receipt before resumption')
        runtime.control(execution['execution_id'], 'resume', expected_control_revision=1,
                        idempotency_key='resume-public-pdf', reason='Resume public PDF admission')
        with execution_scope(db, kind='fixture', execution_id=execution['execution_id'], budget_microusd=100_000):
            with job_scope(db, parent, reference_existing=True):
                result = runner._run('public-source', mode='fake', parser_config=parser_config, budget_microusd=100_000)
        assert result['status'] == 'admitted'
        assert runtime.budget()['outstanding_hold_microusd'] == 0
    finally:
        runner.close()



@pytest.mark.parametrize('status,headers,code,classification,eligible',[
    (202,{'Retry-After':'60'},'public_source_wait','waiting',True),
    (202,{},'public_source_blocked','http_not_ready',False),
    (202,{'Retry-After':'not-a-date'},'public_source_blocked','http_not_ready',False),
    (202,{'x-amzn-waf-action':'challenge','Retry-After':'60'},'public_source_blocked','access_blocked',False),
    (403,{'Retry-After':'60'},'public_source_blocked','access_blocked',False),
    (200,{'cf-mitigated':'challenge','Content-Type':'application/pdf'},'public_source_blocked','access_blocked',False),
    (429,{'Retry-After':'30'},'public_source_wait','waiting',True),
])
def test_http_wait_and_challenge_receipts_never_parse_or_retry(tmp_path,monkeypatch,status,headers,code,classification,eligible):
    _,requests,_=fixed_http(monkeypatch,lambda request:httpx.Response(status,headers=headers,content=PDF))
    target=tmp_path/'retained.pdf';target.write_bytes(b'original bytes')
    receipts=[]
    with pytest.raises(FrameworkError) as failed:
        download_pdf('https://public.invalid/source',target,receipt_sink=receipts.append)
    assert failed.value.code==code and len(requests)==1
    assert target.read_bytes()==b'original bytes'
    assert len(receipts)==1 and receipts[0]==failed.value.public_source_receipt
    receipt=receipts[0]
    assert receipt['protocol']=='public-source-http/v1' and receipt['status_code']==status
    assert receipt['classification']==classification and receipt['retry_eligible'] is eligible
    assert not receipt['pdf_validated'] and not receipt['scientific_acceptance']
    assert receipt['requested_url']==receipt['final_url']=='https://public.invalid/source'
    if eligible:assert receipt['retry_at']-receipt['observed_at']==int(headers['Retry-After'])
    else:assert receipt['retry_at'] is None
    assert receipt['challenge']==any(k in headers for k in ['x-amzn-waf-action','cf-mitigated'])


def test_http_date_retry_hint_and_successful_pdf_receipt_are_separate(tmp_path,monkeypatch):
    from edara.framework.scout.admission import public_http_receipt
    observed=1700000000.0
    receipt=public_http_receipt('https://public.invalid/start','https://public.invalid/final',202,
        {'retry-after':'Tue, 14 Nov 2023 22:14:20 GMT','content-type':'text/html'},observed_at=observed)
    assert receipt['retry_at']==observed+60 and receipt['retry_eligible']
    _,requests,_=fixed_http(monkeypatch,lambda request:httpx.Response(302,headers={'location':'https://cdn.example.org/paper.pdf'})
                           if request.url.host=='public.invalid' else httpx.Response(200,headers={'content-type':'application/pdf'},content=PDF))
    receipts=[]
    target=download_pdf('https://public.invalid/start',tmp_path/'valid.pdf',receipt_sink=receipts.append)
    assert target.read_bytes()==PDF and len(requests)==2 and len(receipts)==1
    final=receipts[0]
    assert final['classification']=='downloaded' and final['pdf_validated'] and not final['scientific_acceptance']
    assert final['final_url']=='https://cdn.example.org/paper.pdf' and final['status_code']==200
    assert final['content_sha256']==hashlib.sha256(PDF).hexdigest() and len(final['redirects'])==1


def test_admission_job_keeps_challenge_receipt_without_parser_or_model(research,tmp_path,monkeypatch):
    from edara.framework.scout.admission import AdmissionRunner
    from edara.framework.execution.context import execution_scope,job_scope
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.p1a.db import now
    db,_,_=research
    runner=AdmissionRunner(tmp_path)
    runner.db.execute('INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
        ('protected-source','fixture-query','openalex','fixture-source','A public source','Fixture','2026',
         'https://public.invalid/source','Metadata only','accepted','fixture-source',now()))
    runner.db.conn.commit()
    _,requests,_=fixed_http(monkeypatch,lambda request:httpx.Response(202,headers={'x-amzn-waf-action':'challenge','content-type':'text/html'}))
    monkeypatch.setattr('edara.framework.scout.admission.SliceRunner',lambda *args,**kwargs:pytest.fail('Challenge response must never reach parsing'))
    before=db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']
    try:
        with execution_scope(db,kind='fixture',config={'mode':'fake'},budget_microusd=100000) as execution:
            parent=start_job(db,kind='policy_admit_evidence',phase='policy_actions',payload={'purpose':'Verify a source response'})
            with job_scope(db,parent):
                with pytest.raises(FrameworkError) as error:
                    runner._run('protected-source',mode='fake',budget_microusd=100000)
                assert error.value.code=='public_source_blocked'
        job=db.fetchone("SELECT job_id,status,result FROM jobs WHERE kind='admission_download'")
        assert job['status']=='blocked'
        saved=json.loads(job['result'])['public_source_receipt']
        event=json.loads(db.fetchone("SELECT payload FROM events WHERE kind='public_source_http_receipt' AND reference=?",(job['job_id'],))['payload'])
        assert event==saved==error.value.public_source_receipt
        assert event['hit_id']=='protected-source' and event['execution_id']==execution['execution_id']
        assert event['challenge'] and not event['retry_eligible']
        assert len(requests)==1 and db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']==before
        assert not (tmp_path/'scout_pdfs'/'protected-source.pdf').exists()
    finally:runner.close()


@pytest.mark.parametrize("encoding", ["gzip", "x-gzip", "deflate_zlib", "deflate_raw"])
def test_download_pdf_decodes_streamed_gzip_and_deflate(tmp_path, monkeypatch, encoding):
    import zlib
    if encoding in {"gzip", "x-gzip"}:
        comp = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        header_val = encoding
    elif encoding == "deflate_zlib":
        comp = zlib.compressobj(wbits=zlib.MAX_WBITS)
        header_val = "deflate"
    else:
        comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        header_val = "deflate"
    payload = comp.compress(PDF) + comp.flush()

    def send(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, headers={"content-encoding": header_val}, stream=httpx.ByteStream(payload))

    fixed_http(monkeypatch, send)
    target = tmp_path / f"{encoding}.pdf"
    assert download_pdf("https://papers.example.org/paper.pdf", target).read_bytes() == PDF


@pytest.mark.parametrize("encoding,raw_body,expected_code", [
    ("br", b"brotli-bytes", "resource_encoding_unsupported"),
    ("gzip", b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff", "resource_encoding_unsupported"),
])
def test_download_pdf_rejects_unsupported_or_truncated_encoding(tmp_path, monkeypatch, encoding, raw_body, expected_code):
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": encoding}, stream=httpx.ByteStream(raw_body)))
    with pytest.raises(FrameworkError) as failure:
        download_pdf("https://papers.example.org/paper.pdf", tmp_path / "bad.pdf")
    assert failure.value.code == expected_code


def test_download_pdf_rejects_compressed_zip_bomb_within_max_bytes(tmp_path, monkeypatch):
    import zlib
    bomb_plain = b"%PDF-1.4\n" + (b"0" * 50000) + b"\n%%EOF\n"
    comp = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
    bomb_gz = comp.compress(bomb_plain) + comp.flush()
    assert len(bomb_gz) < 1024
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(bomb_gz)))
    with pytest.raises(FrameworkError) as failure:
        download_pdf("https://papers.example.org/bomb.pdf", tmp_path / "bomb.pdf", max_bytes=2048)
    assert failure.value.code == "pdf_too_large"


def test_download_pdf_one_byte_chunked_deflate_variants_and_zip_bomb(tmp_path, monkeypatch):
    import zlib

    class OneByteStream(httpx.SyncByteStream):
        def __init__(self, payload: bytes):
            self._payload = payload

        def __iter__(self):
            for idx in range(len(self._payload)):
                yield self._payload[idx:idx + 1]

    # 1. 1-byte chunked raw deflate
    raw_comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw_deflate = raw_comp.compress(PDF) + raw_comp.flush()
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": "deflate"}, stream=OneByteStream(raw_deflate)))
    assert download_pdf("https://papers.example.org/raw1b.pdf", tmp_path / "raw1b.pdf").read_bytes() == PDF

    # 2. 1-byte chunked zlib deflate
    zlib_comp = zlib.compressobj(wbits=zlib.MAX_WBITS)
    zlib_deflate = zlib_comp.compress(PDF) + zlib_comp.flush()
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": "deflate"}, stream=OneByteStream(zlib_deflate)))
    assert download_pdf("https://papers.example.org/zlib1b.pdf", tmp_path / "zlib1b.pdf").read_bytes() == PDF

    # 3. 1-byte chunked corrupt deflate ("ignored") -> resource_encoding_unsupported
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": "deflate"}, stream=OneByteStream(b"ignored")))
    with pytest.raises(FrameworkError) as bad_enc:
        download_pdf("https://papers.example.org/bad1b.pdf", tmp_path / "bad1b.pdf")
    assert bad_enc.value.code == "resource_encoding_unsupported"

    # 4. 1-byte chunked raw-deflate zip bomb -> pdf_too_large
    bomb_plain = b"%PDF-1.4\n" + (b"0" * 50000) + b"\n%%EOF\n"
    bomb_comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    bomb_raw = bomb_comp.compress(bomb_plain) + bomb_comp.flush()
    assert len(bomb_raw) < 1024
    fixed_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-encoding": "deflate"}, stream=OneByteStream(bomb_raw)))
    with pytest.raises(FrameworkError) as bomb_err:
        download_pdf("https://papers.example.org/bomb1b.pdf", tmp_path / "bomb1b.pdf", max_bytes=2048)
    assert bomb_err.value.code == "pdf_too_large"
