"""One declared DOI-bound PDF, using the existing public transport and receipts."""
import hashlib

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.scout.admission import download_pdf
from tests.framework.test_public_pdf_admission import fixed_http, PDF

DOI = "10.1234/example.42"
URL = "https://doi.org/" + DOI
PAGE = "https://repository.example.org/article/42"
FILE = "https://repository.example.org/files/article.pdf"


def page(*, doi=DOI, pdf=FILE, extra=""):
    return (f'<html><head><meta name="prism.doi" content="{doi}">'
            f'<meta name="citation_pdf_url" content="{pdf}">{extra}</head></html>').encode()


def serve(monkeypatch, html, *, pdf=PDF, headers=None):
    def send(request):
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if request.url.host == "doi.org":
            return httpx.Response(302,headers={"location":PAGE})
        if str(request.url) == PAGE:
            return httpx.Response(200,content=html,headers=headers or {"content-type":"text/html; charset=utf-8"})
        return httpx.Response(200,content=pdf)
    return fixed_http(monkeypatch,send)


def test_exact_doi_landing_download_has_bounded_provenance(tmp_path,monkeypatch):
    html=page();checked,requests,_=serve(monkeypatch,html);receipts=[]
    path=download_pdf(URL,tmp_path/'paper.pdf',receipt_sink=receipts.append)
    assert path.read_bytes()==PDF and [str(r.url) for r in requests]==[URL,PAGE,FILE]
    assert checked==['doi.org','repository.example.org','repository.example.org']
    receipt=receipts[-1]
    assert receipt['requested_url']==URL and receipt['final_url']==FILE
    assert receipt['pdf_validated'] and not receipt['scientific_acceptance']
    assert receipt['landing_pages']==[{'protocol':'doi-pdf-declaration/v1','url':PAGE,
        'content_sha256':hashlib.sha256(html).hexdigest(),'doi':DOI,
        'doi_metadata':[{'name':'prism.doi','content':DOI}],
        'pdf_metadata':[{'name':'citation_pdf_url','content':FILE}],'pdf_url':FILE}]


@pytest.mark.parametrize('html',[
    page(doi='10.1234/another'),page(doi=''),
    page(extra='<meta name="citation_doi" content="10.1234/conflicting">'),
    page(extra='<meta name="citation_pdf_url" content="https://repository.example.org/another.pdf">'),
    b'<html><a href="https://repository.example.org/files/article.pdf">PDF</a></html>',
])
def test_ambiguous_or_wrong_identity_never_fetches_pdf(tmp_path,monkeypatch,html):
    _,requests,_=serve(monkeypatch,html);receipts=[];target=tmp_path/'paper.pdf'
    with pytest.raises(FrameworkError):download_pdf(URL,target,receipt_sink=receipts.append)
    assert len(requests)==2 and not target.exists() and not receipts[-1]['pdf_validated']


@pytest.mark.parametrize('destination',[
    'https://private.invalid/paper.pdf','http://repository.example.org/paper.pdf',
    'https://name:secret@repository.example.org/paper.pdf',
])
def test_declared_pdf_destination_keeps_public_transport_guards(tmp_path,monkeypatch,destination):
    _,requests,_=serve(monkeypatch,page(pdf=destination));target=tmp_path/'paper.pdf'
    with pytest.raises(FrameworkError):download_pdf(URL,target)
    assert len(requests)==2 and not target.exists()


@pytest.mark.parametrize('defect',['second_html','challenge','oversized_html','aggregate_limit','truncated_pdf'])
def test_landing_cannot_expand_transfer_or_accept_non_pdf(tmp_path,monkeypatch,defect):
    html=page();pdf=PDF;headers=None;maximum=64*1024*1024
    if defect=='second_html':pdf=page(pdf=FILE+'?second')
    elif defect=='challenge':headers={'content-type':'text/html','cf-mitigated':'challenge'}
    elif defect=='oversized_html':html=page()+b' '*(2*1024*1024)
    elif defect=='aggregate_limit':maximum=len(html)+len(PDF)-1
    else:pdf=b'%PDF-1.4\ntruncated'
    _,requests,_=serve(monkeypatch,html,pdf=pdf,headers=headers);target=tmp_path/'paper.pdf';target.write_bytes(b'old bytes')
    with pytest.raises(FrameworkError):download_pdf(URL,target,max_bytes=maximum)
    assert target.read_bytes()==b'old bytes'
    assert len(requests)<=(2 if defect in {'challenge','oversized_html'} else 3)


def test_arbitrary_html_page_without_original_doi_is_not_a_crawl_entry(tmp_path,monkeypatch):
    _,requests,_=serve(monkeypatch,page())
    with pytest.raises(FrameworkError):download_pdf(PAGE,tmp_path/'paper.pdf')
    assert len(requests)==1


def test_landing_uses_existing_request_hop_bound(tmp_path,monkeypatch):
    def send(request):
        if request.url.host=='doi.org':return httpx.Response(302,headers={'location':'https://repository.example.org/hop0'})
        step=int(request.url.path[-1])
        if step<4:return httpx.Response(302,headers={'location':'/hop'+str(step+1)})
        return httpx.Response(200,headers={'content-type':'text/html'},content=page())
    _,requests,_=fixed_http(monkeypatch,send)
    with pytest.raises(FrameworkError,match='five redirects'):
        download_pdf(URL,tmp_path/'paper.pdf')
    assert len(requests)==6 and not (tmp_path/'paper.pdf').exists()


@pytest.mark.parametrize('change',[
    {},{'requested_url':PAGE},{'status_code':403},{'challenge':True},
    {'classification':'waiting'},{'error_code':'pdf_too_large'},
    {'content_type':'application/pdf'},{'pdf_discovery_protocol':'doi-pdf-declaration/v1'},
])
def test_only_old_doi_html_failure_gets_new_capability_retry(change):
    from edara.framework.scout.landing import legacy_doi_html_retry
    receipt={'requested_url':URL,'status_code':200,'challenge':False,'classification':'invalid_pdf',
             'error_code':'pdf_invalid','content_type':'text/html; charset=utf-8'}
    assert legacy_doi_html_retry({**receipt,**change}) == (not change)
