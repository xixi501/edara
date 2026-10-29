"""Interpret one explicit PDF declaration on the requested DOI's landing page."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import urllib.parse

DOI_HOSTS = {"doi.org", "dx.doi.org"}
PROTOCOL = "doi-pdf-declaration/v1"
DOI_FIELDS = {"citation_doi", "prism.doi", "dc.identifier.doi"}
MAX_HTML_BYTES = 2 * 1024 * 1024


def _doi(value):
    value = value.strip()
    address = urllib.parse.urlsplit(value)
    if address.hostname in DOI_HOSTS:
        value = urllib.parse.unquote(address.path.lstrip("/"))
    elif value.lower().startswith("doi:"):
        value = value[4:].strip()
    return value.lower()


class _Declarations(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.dois, self.pdfs = [], []
        self.ambiguous = False

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        values = dict(attrs)
        name = (values.get("name") or "").lower()
        if name not in DOI_FIELDS | {"citation_pdf_url"}:
            return
        if len(values) != len(attrs):
            self.ambiguous = True
        item = {"name": name, "content": values.get("content") or ""}
        (self.pdfs if name == "citation_pdf_url" else self.dois).append(item)


def resolve_doi_pdf(requested_url, page_url, raw):
    """Return provenance, never a fetch, title match or scientific qualification."""
    if urllib.parse.urlsplit(requested_url).hostname not in DOI_HOSTS or len(raw) > MAX_HTML_BYTES:
        return None
    declarations = _Declarations()
    try:
        declarations.feed(raw.decode("utf-8"))
        declarations.close()
        expected = _doi(requested_url)
        identities = {_doi(item["content"]) for item in declarations.dois}
        destinations = {urllib.parse.urljoin(page_url, item["content"].strip()) for item in declarations.pdfs}
    except (ValueError, UnicodeError):
        return None
    if (declarations.ambiguous or not expected.startswith("10.") or identities != {expected}
            or len(destinations) != 1 or not all(item["content"].strip() for item in declarations.pdfs)
            or len(declarations.dois) + len(declarations.pdfs) > 32):
        return None
    destination = next(iter(destinations))
    if destination == page_url or len(destination) > 4096:
        return None
    return {"protocol": PROTOCOL, "url": page_url,
            "content_sha256": hashlib.sha256(raw).hexdigest(), "doi": expected,
            "doi_metadata": declarations.dois, "pdf_metadata": declarations.pdfs,
            "pdf_url": destination}


def legacy_doi_html_retry(receipt):
    """One new capability can revisit an old HTML interpretation failure."""
    try:
        doi_url = urllib.parse.urlsplit(receipt.get('requested_url','')).hostname in DOI_HOSTS
    except ValueError:
        return False
    return bool(doi_url and receipt.get('status_code') == 200 and not receipt.get('challenge')
                and receipt.get('classification') == 'invalid_pdf' and receipt.get('error_code') == 'pdf_invalid'
                and (receipt.get('content_type') or '').split(';',1)[0].strip().lower() in {'text/html','application/xhtml+xml'}
                and 'pdf_discovery_protocol' not in receipt)
