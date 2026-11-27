"""Interpret one explicit PDF declaration on the requested DOI's landing page."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import urllib.parse

DOI_HOSTS = {"doi.org", "dx.doi.org"}
PROTOCOL = "doi-pdf-declaration/v1"
OA_PROTOCOL = "oa-pdf-declaration/v1"
DOI_FIELDS = {"citation_doi", "prism.doi", "dc.identifier.doi"}
OA_PDF_META_FIELDS = {"citation_pdf_url", "bepress_citation_pdf_url"}
MAX_HTML_BYTES = 2 * 1024 * 1024
_MULTI_LABEL_PUBLIC_SUFFIXES = frozenset({
    "ac.uk", "co.uk", "org.uk", "gov.uk",
    "edu.au", "com.au", "org.au", "gov.au",
    "edu.cn", "ac.cn", "com.cn", "org.cn", "gov.cn",
    "ac.jp", "co.jp", "ne.jp", "or.jp", "go.jp",
})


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


class _OADeclarations(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metas: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self.ambiguous = False

    def handle_starttag(self, tag, attrs):
        tag_name = (tag or "").lower()
        if tag_name not in {"meta", "link"}:
            return
        values = {}
        for key, val in attrs:
            k = (key or "").lower()
            if k in values:
                self.ambiguous = True
            values[k] = val or ""
        if tag_name == "meta":
            name = (values.get("name") or "").strip().lower()
            if name in OA_PDF_META_FIELDS:
                self.metas.append({"name": name, "content": values.get("content") or ""})
        elif tag_name == "link":
            rel_tokens = {tok.strip().lower() for tok in (values.get("rel") or "").split() if tok.strip()}
            media_type = (values.get("type") or "").split(";", 1)[0].strip().lower()
            if "alternate" in rel_tokens and media_type == "application/pdf":
                self.links.append({"rel": "alternate", "type": media_type, "href": values.get("href") or ""})


def _same_site_or_allowed(page_host: str, dest_host: str, allowed_cross_hosts) -> bool:
    if not page_host or not dest_host:
        return False
    if dest_host == page_host:
        return True
    allowed = {str(h).strip().lower() for h in (allowed_cross_hosts or ()) if str(h).strip()}
    if dest_host in allowed:
        return True
    if (
        dest_host.endswith("." + page_host)
        and len(page_host.split(".")) >= 2
        and page_host not in _MULTI_LABEL_PUBLIC_SUFFIXES
    ):
        return True
    if (
        page_host.endswith("." + dest_host)
        and len(dest_host.split(".")) >= 2
        and dest_host not in _MULTI_LABEL_PUBLIC_SUFFIXES
    ):
        return True
    return False


def resolve_oa_pdf(page_url: str, raw: bytes, *, allowed_cross_hosts=()):
    """Extract one unambiguous structured OA PDF declaration from an HTML landing page."""
    if len(raw) > MAX_HTML_BYTES:
        return None
    declarations = _OADeclarations()
    try:
        declarations.feed(raw.decode("utf-8", errors="replace"))
        declarations.close()
    except ValueError:
        return None
    if declarations.ambiguous or len(declarations.metas) + len(declarations.links) > 32:
        return None
    if declarations.metas:
        if not all(item["content"].strip() for item in declarations.metas):
            return None
        try:
            destinations = {urllib.parse.urljoin(page_url, item["content"].strip()) for item in declarations.metas}
        except ValueError:
            return None
        pdf_metadata = declarations.metas
    elif declarations.links:
        if not all(item["href"].strip() for item in declarations.links):
            return None
        try:
            destinations = {urllib.parse.urljoin(page_url, item["href"].strip()) for item in declarations.links}
        except ValueError:
            return None
        pdf_metadata = declarations.links
    else:
        return None
    if len(destinations) != 1:
        return None
    destination = next(iter(destinations))
    if not destination or destination == page_url or len(destination) > 4096:
        return None
    try:
        page_parts = urllib.parse.urlsplit(page_url)
        dest_parts = urllib.parse.urlsplit(destination)
    except ValueError:
        return None
    if (
        dest_parts.scheme.lower() != "https"
        or dest_parts.username
        or dest_parts.password
        or dest_parts.fragment
    ):
        return None
    page_host = (page_parts.hostname or "").lower()
    dest_host = (dest_parts.hostname or "").lower()
    if not _same_site_or_allowed(page_host, dest_host, allowed_cross_hosts):
        return None
    return {
        "protocol": OA_PROTOCOL,
        "url": page_url,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "pdf_metadata": pdf_metadata,
        "pdf_url": destination,
    }
