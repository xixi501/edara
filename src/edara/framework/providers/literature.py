"""Explicit offline transports and pure bibliographic protocol normalization.

This module never creates a network client, reads credentials, or retries.
Search status and full raw replies remain visible at the recorded call boundary.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import stat
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from ..domain.contracts import FrameworkError
from ..domain.science import SourceCandidate

PROVIDERS = ("arxiv", "openalex", "crossref", "semantic_scholar")


def normalize_doi(value):
    if not value:
        return None
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(value).strip(), flags=re.I)
    value = re.sub(r"^doi:\s*", "", value, flags=re.I).lower()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", value):
        raise FrameworkError("source_invalid", "Malformed DOI in provider response")
    return value


def normalize_arxiv(value):
    if not value:
        return None, None
    value = re.sub(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/", "", str(value).strip())
    value = value.removesuffix(".pdf")
    match = re.fullmatch(r"((?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9.-]*/\d{7}))(v[1-9]\d*)?", value)
    if not match:
        raise FrameworkError("source_invalid", "Malformed arXiv identity in provider response")
    return match[1], match[2]


def _text(value):
    return " ".join(str(value or "").split())


def _openalex_abstract(index):
    if not index:
        return ""
    if not isinstance(index, dict):
        raise FrameworkError("search_invalid", "Invalid OpenAlex abstract index")
    positions = {}
    for token, offsets in index.items():
        for offset in offsets:
            if type(offset) is not int or offset < 0 or offset > 1000000 or offset in positions:
                raise FrameworkError("search_invalid", "Invalid OpenAlex abstract offsets")
            positions[offset] = token
    return " ".join(positions.get(i, "") for i in range(max(positions, default=-1) + 1))


def _crossref_title(item, index):
    """Use deposited titles only; grant titles live inside project metadata.

    Grant DOIs identify grants, possibly with multiple projects. A single
    display title is possible only when those reported project titles agree.
    The full raw record is retained by the caller; no project is discarded.
    """
    path = f"Crossref protocol message.items[{index}]"
    titles = item.get("title")
    if titles is not None:
        if not isinstance(titles, list):
            raise FrameworkError("search_invalid", path + ".title must be an array of strings")
        if titles:
            if not isinstance(titles[0], str) or not _text(titles[0]):
                raise FrameworkError("search_invalid", path + ".title[0] must contain a deposited title")
            return _text(titles[0])
    if item.get("type") != "grant":
        raise FrameworkError("search_invalid", path + ".title is missing or empty")
    projects = item.get("project")
    if not isinstance(projects, list) or not projects:
        raise FrameworkError("search_invalid", path + ".project requires grant project metadata")
    reported = []
    for project_index, project in enumerate(projects):
        project_path = path + f".project[{project_index}].project-title"
        values = project.get("project-title") if isinstance(project, dict) else None
        if not isinstance(values, list) or not values:
            raise FrameworkError("search_invalid", project_path + " must contain a deposited project title")
        for title_index, value in enumerate(values):
            title = value.get("title") if isinstance(value, dict) else None
            if not isinstance(title, str) or not _text(title):
                raise FrameworkError("search_invalid", project_path + f"[{title_index}].title must be nonempty text")
            reported.append(_text(title))
    distinct = tuple(dict.fromkeys(reported))
    if len(distinct) != 1:
        raise FrameworkError("search_invalid", path + ".project has multiple distinct titles; a single grant display title is ambiguous")
    return distinct[0]


def normalize_search(provider, raw):
    """Normalize all returned records, retaining order; never merge by title."""
    try:
        if provider == "arxiv":
            root = ET.fromstring(raw)
            ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
            candidates = []
            for entry in root.findall("a:entry", ns):
                identity = entry.findtext("a:id", namespaces=ns)
                arxiv, version = normalize_arxiv(identity)
                links = entry.findall("a:link", ns)
                pdf = next((item.get("href") for item in links if item.get("type") == "application/pdf" or item.get("title") == "pdf"), None)
                # arXiv Atom feeds may still advertise their own canonical PDF
                # links as HTTP. Upgrade that exact public origin only; the raw
                # feed remains immutable provenance for the normalized location.
                if pdf and pdf.startswith(("http://arxiv.org/pdf/", "http://export.arxiv.org/pdf/")):
                    pdf = "https://" + pdf.removeprefix("http://")
                candidates.append(SourceCandidate(provider=provider, record_id=identity,
                    title=_text(entry.findtext("a:title", namespaces=ns)),
                    authors=tuple(_text(a.findtext("a:name", namespaces=ns)) for a in entry.findall("a:author", ns)),
                    doi=normalize_doi(entry.findtext("x:doi", namespaces=ns)), arxiv_id=arxiv, version=version,
                    abstract=_text(entry.findtext("a:summary", namespaces=ns)), pdf_url=pdf))
            return tuple(candidates)
        if not isinstance(raw, dict):
            raise ValueError("Provider JSON must be an object")
        if provider == "local":
            candidates = tuple(SourceCandidate.model_validate(item) for item in raw["candidates"])
            if any(candidate.provider != "local" for candidate in candidates):
                raise ValueError("Local imports cannot impersonate a remote provider")
            return candidates
        if provider == "openalex":
            candidates = []
            for item in raw["results"]:
                location = item.get("best_oa_location") or item.get("primary_location") or {}
                candidates.append(SourceCandidate(provider=provider, record_id=item["id"],
                    title=_text(item.get("display_name") or item["title"]),
                    authors=tuple(a["author"]["display_name"] for a in item.get("authorships", [])),
                    doi=normalize_doi(item.get("doi")), abstract=_openalex_abstract(item.get("abstract_inverted_index")),
                    pdf_url=location.get("pdf_url"), license=location.get("license")))
            return tuple(candidates)
        if provider == "crossref":
            candidates = []
            for index, item in enumerate(raw["message"]["items"]):
                doi = normalize_doi(item["DOI"])
                title = _crossref_title(item, index)
                pdf = next((link["URL"] for link in item.get("link", []) if link.get("content-type") == "application/pdf"), None)
                licenses = item.get("license", [])
                candidates.append(SourceCandidate(provider=provider, record_id=doi, record_type=item.get("type"),
                    title=title, doi=doi,
                    authors=tuple(_text(f"{a.get('given', '')} {a.get('family', '')}") for a in item.get("author", [])),
                    abstract=item.get("abstract", ""), pdf_url=pdf,
                    license=licenses[0].get("URL") if licenses else None))
            return tuple(candidates)
        if provider == "semantic_scholar":
            candidates = []
            for item in raw["data"]:
                external = item.get("externalIds") or {}
                arxiv, version = normalize_arxiv(external.get("ArXiv"))
                pdf = item.get("openAccessPdf") or {}
                candidates.append(SourceCandidate(provider=provider, record_id=item["paperId"],
                    title=_text(item["title"]), authors=tuple(a["name"] for a in item.get("authors", [])),
                    doi=normalize_doi(external.get("DOI")), arxiv_id=arxiv, version=version,
                    abstract=item.get("abstract") or "", pdf_url=pdf.get("url"), license=pdf.get("license")))
            return tuple(candidates)
        raise FrameworkError("provider_unsupported", "Unknown literature provider")
    except FrameworkError:
        raise
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, ET.ParseError) as exc:
        raise FrameworkError("search_invalid", "Provider response does not match its protocol") from exc


def validate_pdf_response(payload, source_id, requested_url, max_bytes=32 * 1024 * 1024):
    """Validate the saved transport envelope before parsing or scientific writes."""
    if not isinstance(payload, dict):
        raise FrameworkError("fetch_invalid", "PDF response must be an object")
    if payload.get("status", "ok") != "ok":
        raise FrameworkError("fetch_failed", str(payload.get("error", "Full text unavailable")))
    if payload.get("source_id") != source_id or payload.get("requested_url") != requested_url:
        raise FrameworkError("source_mismatch", "PDF response is not bound to the authorized source")
    redirects = payload.get("redirects", [])
    if not isinstance(redirects, (list, tuple)):
        raise FrameworkError("fetch_invalid", "Invalid redirect history")
    urls = [requested_url, *redirects, payload.get("final_url")]
    if len(urls) > 7:
        raise FrameworkError("fetch_invalid", "Too many redirects")
    for url in urls:
        if not isinstance(url, str):
            raise FrameworkError("fetch_invalid", "Invalid full text location")
        parsed = urlparse(url or "")
        if parsed.scheme not in ("https", "local") or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
            raise FrameworkError("fetch_invalid", "Invalid full text location or redirect")
    if urlparse(requested_url).scheme == "local" and any(url != requested_url for url in urls):
        raise FrameworkError("fetch_invalid", "Local imports cannot redirect")
    media_type = payload.get("content_type", "")
    if not isinstance(media_type, str) or media_type.split(";", 1)[0].strip().lower() != "application/pdf":
        raise FrameworkError("fetch_invalid", "Response is not a PDF media type")
    body = payload.get("body_base64", "")
    if not isinstance(body, str) or len(body) > (max_bytes + 2) // 3 * 4:
        raise FrameworkError("fetch_invalid", "PDF exceeds the authorized size limit")
    try:
        raw = base64.b64decode(body, validate=True)
    except (ValueError, TypeError) as exc:
        raise FrameworkError("fetch_invalid", "Invalid PDF body encoding") from exc
    if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:] or len(raw) > max_bytes:
        raise FrameworkError("fetch_invalid", "Invalid or incomplete PDF bytes")
    if hashlib.sha256(raw).hexdigest() != payload.get("sha256"):
        raise FrameworkError("fetch_invalid", "PDF bytes differ from the saved response hash")
    return raw


class FixtureTransport:
    """An explicit mapping of requests to raw protocol replies, with no fallback."""
    def __init__(self, searches=None, documents=None, cost_microusd=20):
        self.searches = deepcopy(searches or {})
        self.documents = dict(documents or {})
        self.cost_microusd = cost_microusd
        self.search_count = 0
        self.fetch_count = 0

    async def search(self, provider, query):
        key = (provider, query)
        if key not in self.searches:
            raise FrameworkError("not_sent", "No offline fixture for this exact search request")
        self.search_count += 1
        return deepcopy(self.searches[key])

    async def fetch(self, source_id, url):
        if url not in self.documents:
            raise FrameworkError("not_sent", "No offline fixture for this exact full text location")
        self.fetch_count += 1
        item = self.documents[url]
        if isinstance(item, dict):
            return {"source_id": source_id, "requested_url": url, **deepcopy(item)}
        return {"source_id": source_id, "requested_url": url, "final_url": url,
                "redirects": [], "content_type": "application/pdf", "status": "ok",
                "body_base64": base64.b64encode(item).decode("ascii"),
                "sha256": hashlib.sha256(item).hexdigest()}


class LocalImportTransport(FixtureTransport):
    """One explicitly imported byte sequence; worker tools never receive a path."""
    @classmethod
    def from_bytes(cls, raw, title, query="local PDF"):
        if not isinstance(raw, bytes) or len(raw) > 32 * 1024 * 1024 or not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
            raise FrameworkError("fetch_invalid", "Local import requires a complete PDF within 32 MiB")
        identity = hashlib.sha256(raw).hexdigest()
        url = f"local://{identity}/document.pdf"
        candidate = SourceCandidate(provider="local", record_id=identity, title=title, pdf_url=url)
        return cls(searches={("local", query): {"candidates": [candidate.model_dump(mode="json")]}},
                   documents={url: raw}, cost_microusd=0)

    @classmethod
    def from_local_pdf(cls, path, title, query="local PDF"):
        path = Path(path).absolute()
        for item in (path, *path.parents):
            if item.is_symlink() or getattr(item.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                raise FrameworkError("source_denied", "Explicit imports cannot traverse links or junctions")
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            raise FrameworkError("fetch_invalid", "Invalid local PDF path or size")
        return cls.from_bytes(path.read_bytes(), title, query)
