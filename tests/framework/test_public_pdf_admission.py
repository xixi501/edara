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


@pytest.mark.parametrize('source_kind',['direct','arxiv_redirect','doi_landing','doi_invalid','skip_html','skip_403','skip_429','skip_404','skip_timeout','skip_all'])
def test_original_policy_atom_round_resumes_without_rebuying_search_or_screen(research, tmp_path, monkeypatch, source_kind):
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.parser import FixtureParser
    from edara.framework.p1b.models import WorkItem
    from edara.framework.p1b.search import FakeSearchClient
    from edara.framework.policy.atom_evidence import limits, observation as atom_observation
    from edara.framework.policy.dispatch import Dispatcher
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.offers import OfferSelection
    from edara.framework.policy.models import AuditDecision
    from edara.framework.policy.science import PolicyScienceService
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    import edara.framework.scout.admission as admission

    db, _, contract = research
    science = PolicyScienceService(db.conn); science.initialize(); science.ensure_mandate(contract["version_id"])
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline")
    quote = "The bounded effect reverses when the observation threshold changes."
    resources = tmp_path / "parser-fixture"; resources.mkdir()
    raw_manifest = b'{"fixture":true}'
    (resources / "resource-manifest.json").write_bytes(raw_manifest)
    parser_config = {"python": sys.executable, "resources": str(resources),
                     "resources_sha256": hashlib.sha256(raw_manifest).hexdigest()}
    class FixedParser:
        def __init__(self, **kwargs): pass
        def _verify_resources(self, manifest): assert manifest == {"fixture": True}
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
        if source_kind.startswith('skip_') and (source_kind=='skip_all' or request.url.path=='/unavailable.pdf'):
            if source_kind=='skip_timeout':raise httpx.ReadTimeout('Fixed unavailable source')
            status={'skip_403':403,'skip_429':429,'skip_404':404}.get(source_kind,200)
            return httpx.Response(status,headers={'content-type':'text/html',**({'retry-after':'60'} if status==429 else {})},content=b'<html>not a PDF</html>')
        if request.url.host=='doi.org':
            return httpx.Response(302,headers={'location':'https://papers.example.org/article'})
        if request.url.path=='/article':
            return httpx.Response(200,headers={'content-type':'text/html'},content=(
                (b'<meta name="citation_doi" content="10.1234/wrong">' if source_kind=='doi_invalid'
                 else b'<meta name="citation_doi" content="10.1234/fixture">')+
                b'<meta name="citation_pdf_url" content="https://papers.example.org/conference-paper.pdf">'))
        return httpx.Response(200,content=PDF)
    fixed_http(monkeypatch, download)
    sends = []
    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        if "candidates" in packet and packet["candidates"] and "hit_id" in packet["candidates"][0]:
            role = "screen"
            result = {"assessments": [{"hit_id": item["hit_id"], "relevant": True, "reason": "Direct atomic comparison", "limitations": []}
                                      for item in packet["candidates"]]}
        elif "sections" in packet:
            role = "sections"; result = {"section_ids": [packet["sections"][0]["section_id"]], "reason": "A source measurement"}
        elif "section_text" in packet:
            role = "extract"; result = {"atoms": [], "statements": [{"claim": quote, "quote": quote, "metric": "bounded response",
                                                                  "conditions": ["changed threshold"]}]}
        elif "candidates" in packet:
            role = "relate"; result = {"assessments": [{"evidence_id": item["evidence_id"], "actual_relation": "contradicts",
                       "reason": "The source reports the opposite measured direction", "conditions": ["changed threshold"],
                       "limitations": ["Single observation"]} for item in packet["candidates"]]}
        else:
            role = "critic"; result = {"verdict": "accepted_with_limits", "scores": {"support": 4, "specificity": 4},
                         "findings": [], "reason": "The exact source quote supports only the bounded relation."}
        sends.append(role)
        return _raw(prepared, content=json.dumps(result), model=configured.model)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    search = FakeSearchClient({"mechanism query": [WorkItem(source="openalex", external_id="direct-public-source",
        title="An independent threshold measurement", authors="Fixture", year="2026",
        url=source_url, abstract=quote)]})
    if source_kind.startswith('skip_'):
        search=FakeSearchClient({'mechanism query':[
            WorkItem(source='fixture',external_id='unavailable',title='Unavailable source',authors='Fixture',year='2026',
                     url='https://papers.example.org/unavailable.pdf',abstract=quote),
            WorkItem(source='fixture',external_id='alternative',title='Accessible source',authors='Fixture',year='2026',
                     url='https://papers.example.org/alternative.pdf',abstract=quote)]})
    client = LiveModelClient(db, profile, budget_microusd=1_000_000)
    dispatcher = Dispatcher(tmp_path, mode="fake", scout_search=search, evidence_assessor=client,
        p2_clients={"cross": client, "critic": client}, admission_mode="live",
        admission_model_config=profile.model_dump(mode="json"), parser_config=parser_config)
    class Policy:
        def select(self, offers, observation, **kwargs):
            if not atom_observation(db.conn):
                offer = next(o for o in offers if o["enabled"] and o["operation"] == "atom_evidence"
                             and o["parameters"].get("identity") == "e1" and "support" in o["parameters"].get("available_needs", []))
                return OfferSelection(offer_id=offer["offer_id"], reason="Check the source-bound mechanism.",
                    research_task={"problem_refs": [], "queries": ["mechanism query"], "max_results": 2,
                        "requested_need": "support", "search_scope": "Check the exact source mechanism.",
                        "approach": "Read the source and obtain an independent relationship review.",
                        "expected_information": "A bounded measured relation."})
            assert atom_observation(db.conn)[0]["pending_job_id"] is None
            offer = next(o for o in offers if o["enabled"] and o["action"] == "request_user_input")
            return OfferSelection(offer_id=offer["offer_id"], reason="The offline transport recovery check is complete.",
                research_task={"question": "The isolated check is complete.", "status": "needs_resources",
                               "options": ["Finish offline verification"], "independent_work_remaining": False})
        def audit(self, *args, **kwargs):
            return AuditDecision(verdict="approve", risk="low", reason="Fixed offline test only.")
    policy = Policy()
    config = {"mode": "fake", "policy_protocol": "research/offers-v2", "atom_evidence_limits": limits({"max_sections": 1}),
              "profile": profile.model_dump(mode="json")}
    loop = PolicyLoop(tmp_path, policy, dispatcher, mode="fake", execute=True, budget_microusd=1_000_000,
                      audit_model=policy, config=config)
    if source_kind.startswith('skip_'):
        first=loop.run()
        assert first['status']=='needs_resources'  # Explicit fixture finish, after the source action completed.
        step=db.fetchone("SELECT status FROM policy_steps WHERE action='seek_evidence'")
        assert step['status']=='done'
        outcome=json.loads(db.fetchone('SELECT result_json FROM policy_evidence_rounds')['result_json'])
        assert outcome['status']=='done' and outcome['search_outcome']=='results_returned'
        assert len(outcome['acquisition_failures'])==(2 if source_kind=='skip_all' else 1)
        assert outcome['new_fact_count']==(0 if source_kind=='skip_all' else 1)
        from edara.framework.policy.source_reading import verify_acquisition_failure,resolved_acquisition_failure
        for failure in outcome['acquisition_failures']:
            value=failure['outcome'];assert value['user_material_required'] is False
            assert verify_acquisition_failure(db.conn,value)==value
            assert resolved_acquisition_failure(db.conn,value['download_job_id'])
            altered={**value,'receipt_sha256':'0'*64}
            with pytest.raises(FrameworkError):verify_acquisition_failure(db.conn,altered)
        assert len(downloads)==2 and len(search.queries)==1
        assert sends==(['screen'] if source_kind=='skip_all' else ['screen','sections','extract','relate','critic'])
        return
    def legacy_url(url):
        raise FrameworkError("pdf_url_missing", "Fixed original direct-PDF limitation")
    normalize = admission._pdf_url
    def legacy_rewrite(url, **kwargs):
        import urllib.parse
        value = urllib.parse.urlsplit(normalize(url))
        return urllib.parse.urlunsplit(value._replace(path=value.path+'.pdf'))
    dispatch = dispatcher.dispatch
    def pause_after_failed_acquisition(decision):
        from edara.framework.execution.service import RuntimeControlError
        try:
            return dispatch(decision)
        except FrameworkError as error:
            runtime = RuntimeService(db.conn); state = runtime.get_execution(loop.execution_id)
            runtime.control(loop.execution_id, 'pause', expected_control_revision=state['control_revision'],
                idempotency_key='pause-old-downloader')
            raise RuntimeControlError('runtime_paused', 'Retain the paid task before downloader maintenance') from error
    with monkeypatch.context() as old_code:
        old_code.setattr('edara.framework.policy.source_reading.acquisition_failure',lambda *a,**k:None)
        old_code.setattr(dispatcher, 'dispatch', pause_after_failed_acquisition)
        if source_kind=='direct':old_code.setattr(admission, "_pdf_url", legacy_url)
        elif source_kind=='arxiv_redirect':old_code.setattr(admission, "_pdf_url", legacy_rewrite)
        else:
            old_code.setattr(admission, 'resolve_doi_pdf', lambda *args:None)
            old_code.setattr(admission, 'PDF_DISCOVERY_PROTOCOL', None)
        first = loop.run()
    runtime = RuntimeService(db.conn)
    original = runtime.get_execution(loop.execution_id)
    assert first["status"] == "paused" and original["status"] == "paused"
    assert original["desired_control"] == "pause" and original["control_revision"] == 1
    assert sends == ["screen"] and len(search.queries) == 1
    assert len(downloads)==(2 if source_kind.startswith('doi_') else 6 if source_kind=='arxiv_redirect' else 0)
    failures_before=[dict(r) for r in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")]
    if source_kind.startswith('doi_'):
        assert len(failures_before)==1 and json.loads(failures_before[0]['payload'])['classification']=='invalid_pdf'
    if source_kind=='arxiv_redirect':
        from edara.framework.policy.source_reading import public_source_waits
        wait=public_source_waits(db.conn)[0]
        assert wait['status']=='retry_ready' and wait['attempt_count']==1
        assert wait['recovery_protocol']=='public-pdf-redirect/v1'
    round_before = dict(db.fetchone("SELECT * FROM policy_evidence_rounds"))
    read_before = dict(db.fetchone("SELECT * FROM policy_evidence_reads"))
    jobs_before = {row["kind"]: row["job_id"] for row in db.fetchall("SELECT kind,job_id FROM jobs WHERE kind IN ('scout_query','atom_evidence_screen','atom_evidence_source','admission_download')")}
    calls_before = {row["call_id"]: row["cost_microusd"] for row in db.fetchall("SELECT call_id,cost_microusd FROM calls")}
    assert round_before["status"] == "running" and read_before["result_json"] is None
    assert runtime.budget()["outstanding_hold_microusd"] == 0
    runtime.control(loop.execution_id, "resume", expected_control_revision=1, idempotency_key="resume-fixed-public-pdf",
                    reason="The compatible downloader now accepts explicit public HTTPS PDFs.")
    resumed = PolicyLoop(tmp_path, policy, dispatcher, mode="fake", execute=True, budget_microusd=1_000_000,
        audit_model=policy, config=original["config"], run_id=loop.run_id, resume=True, execution_id=loop.execution_id).run()
    after = runtime.get_execution(loop.execution_id)
    assert after["config_sha256"] == original["config_sha256"] and after["control_revision"] == 2
    if source_kind=='doi_invalid':
        assert resumed['status']=='needs_resources' and len(downloads)==4 and sends==['screen']
        assert db.fetchone('SELECT status FROM policy_evidence_rounds')['status']=='done'
        assert json.loads(db.fetchone('SELECT result_json FROM policy_evidence_reads')['result_json'])['status']=='source_unavailable'
        from edara.framework.policy.source_reading import public_source_waits
        wait=public_source_waits(db.conn)[0]
        assert wait['status']=='access_blocked' and not wait['retry_eligible'] and wait['attempt_count']==2
        assert wait['receipt']['pdf_discovery_protocol']=='doi-pdf-declaration/v1'
        runtime.control(loop.execution_id,'resume',expected_control_revision=2,idempotency_key='verify-discovery-exhausted')
        again=PolicyLoop(tmp_path,policy,dispatcher,mode='fake',execute=True,budget_microusd=1_000_000,
            audit_model=policy,config=original['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
        assert again['status']=='needs_resources' and len(downloads)==4 and sends==['screen']
        for identity,amount in calls_before.items():
            assert db.fetchone('SELECT cost_microusd FROM calls WHERE call_id=?',(identity,))['cost_microusd']==amount
        assert all(r in [dict(x) for x in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")] for r in failures_before)
        return
    assert len(search.queries) == 1 and sends.count("screen") == 1 and len(downloads)==(5 if source_kind=='doi_landing' else 7 if source_kind=='arxiv_redirect' else 1)
    assert all(r in [dict(x) for x in db.fetchall("SELECT * FROM events WHERE kind='public_source_http_receipt'")] for r in failures_before)
    assert sends == ["screen", "sections", "extract", "relate", "critic"]
    for identity, amount in calls_before.items():
        assert db.fetchone("SELECT cost_microusd FROM calls WHERE call_id=?", (identity,))["cost_microusd"] == amount
    round_after = dict(db.fetchone("SELECT * FROM policy_evidence_rounds"))
    read_after = dict(db.fetchone("SELECT * FROM policy_evidence_reads"))
    assert round_after["status"] == "done" and read_after["result_json"] is not None
    for key in ("job_id", "need_id", "ordinal", "request_json", "query_count"):
        assert round_after[key] == round_before[key]
    for key in ("need_id", "source_key", "job_id", "hit_id"):
        assert read_after[key] == read_before[key]
    jobs_after = {row["kind"]: row["job_id"] for row in db.fetchall("SELECT kind,job_id FROM jobs WHERE kind IN ('scout_query','atom_evidence_screen','atom_evidence_source','admission_download')")}
    assert {kind: jobs_after[kind] for kind in jobs_before} == jobs_before
    # Source preflight may reject the original URL before any download job.
    # The one real GET then gets its own new auditable job, without replacing old work.
    assert set(jobs_after) - set(jobs_before) <= {'admission_download'}
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='admission_download'")['n'] == 1
    downloaded = db.fetchone("SELECT result FROM jobs WHERE job_id=?", (jobs_after['admission_download'],))
    receipt = json.loads(downloaded['result'])['public_source_receipt']
    assert receipt['pdf_validated'] and receipt['status_code'] == 200
    assert receipt['final_url'] == downloads[-1]
    if source_kind=='doi_landing':assert receipt['landing_pages'][0]['doi']=='10.1234/fixture'
    assert db.fetchone("SELECT COUNT(*) n FROM policy_evidence_rounds")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM policy_evidence_reads")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 5
    assert runtime.budget()["outstanding_hold_microusd"] == 0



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
    before=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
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
        assert len(requests)==1 and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==before
        assert not (tmp_path/'scout_pdfs'/'protected-source.pdf').exists()
    finally:runner.close()
