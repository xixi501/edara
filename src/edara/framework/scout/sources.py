"""Metadata search clients for Scout. All return WorkItem; no PDF/evidence."""
from __future__ import annotations

import asyncio
import json
import hashlib
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable

import httpx

from ..domain.contracts import FrameworkError
from ..providers.live import tcp_keepalive_socket_options, transport_timeout
from .models import WorkItem

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
SEARCH_RATE_LIMIT_FALLBACK_SECONDS = 300
_HTTP_DATE = re.compile(
    r"(?:[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]+, [0-9]{2}-[A-Za-z]{3}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]{3} [A-Za-z]{3} {1,2}[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})"
)


def _retry_after(value: str | None, received_at: float) -> tuple[int | None, str]:
    """Adapt the archive cooldown parser without its separate storage ledger."""
    if value is None:
        return None, "fallback_missing"
    value = value.strip(" \t")
    try:
        if re.fullmatch(r"[0-9]+", value):
            seconds = int(value)
            if math.isfinite(received_at + seconds):
                return seconds, "retry_after_seconds"
        elif _HTTP_DATE.fullmatch(value):
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return math.ceil(max(0, parsed.timestamp() - received_at)), "retry_after_date"
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None, "fallback_invalid"


def _response_receipt(response, query: str) -> dict:
    received = datetime.now(timezone.utc)
    received_at = received.timestamp()
    receipt = {
        "source": "arxiv",
        "url": str(response.request.url),
        "query": query,
        "status_code": response.status_code,
        "received_at": received.isoformat(),
        "response_sha256": hashlib.sha256(response.content).hexdigest(),
        "response_bytes": len(response.content),
    }
    if response.status_code == 429:
        raw = response.headers.get("Retry-After")
        seconds, basis = _retry_after(raw, received_at)
        receipt.update(
            retry_after_raw=raw,
            retry_after_seconds=seconds,
            retry_after_basis=basis,
            retry_at=received_at + (seconds if seconds is not None else SEARCH_RATE_LIMIT_FALLBACK_SECONDS),
        )
    return receipt


def _text(node, path: str, default: str = "") -> str:
    value = node.find(path)
    if value is None or value.text is None:
        return default
    return " ".join(value.text.split())


def parse_arxiv(xml_text: str | bytes) -> list[WorkItem]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise FrameworkError("search_parse_failed", "arXiv response is not valid XML") from error
    if root.tag != ATOM + "feed":
        raise FrameworkError("search_parse_failed", "arXiv response is not an Atom feed")
    if _text(root, ATOM + "title").casefold() == "error" or any(
            item.tag.rsplit("}", 1)[-1].casefold() == "error" for item in root.iter()):
        raise FrameworkError("search_provider_error", "arXiv returned an error feed")
    works: list[WorkItem] = []
    for entry in root.findall(ATOM + "entry"):
        external = _text(entry, ATOM + "id")
        title = _text(entry, ATOM + "title")
        address = urllib.parse.urlsplit(external)
        if title.casefold() == "error" or address.path.startswith("/api/errors"):
            raise FrameworkError("search_provider_error", "arXiv returned an error entry")
        if (not external or not title or address.scheme not in {"http", "https"}
                or address.hostname not in {"arxiv.org", "www.arxiv.org"} or not address.path.startswith("/abs/")
                or not address.path[len("/abs/"):] or address.query or address.fragment):
            raise FrameworkError("search_parse_failed", "Atom entry does not identify an arXiv paper")
        authors = ", ".join(_text(author, ATOM + "name") for author in entry.findall(ATOM + "author"))
        published = _text(entry, ATOM + "published")
        works.append(WorkItem(
            source="arxiv", external_id=external.removeprefix(address.scheme + "://" + address.netloc + "/abs/"), title=title,
            authors=authors, year=published[:4] if published else "", url=external,
            abstract=_text(entry, ATOM + "summary"),
        ))
    return works


class ArxivSearchClient:
    source = "arxiv"

    def __init__(self, *, timeout: float = 45.0, max_results: int = 3, min_interval_seconds: float = 3.0,
                 transport=None):
        self.timeout = timeout
        self.max_results = max_results
        self.min_interval_seconds = min_interval_seconds
        self._last_request = 0.0
        self._next_allowed_at = 0.0
        self._rate_lock = threading.Lock()
        self.transport = transport
        self.last_receipts: list[dict] = []

    def _reserve_slot_wait(self) -> float:
        if self.min_interval_seconds <= 0:
            return 0.0
        with self._rate_lock:
            now = time.monotonic()
            base = max(self._next_allowed_at, self._last_request + float(self.min_interval_seconds) if self._last_request else 0.0)
            target = max(now, base)
            self._next_allowed_at = target + float(self.min_interval_seconds)
            self._last_request = target
            return max(0.0, target - now)

    @staticmethod
    def _prepare_query(query: str, exclude_title: str | None) -> tuple[list[str], str]:
        if not isinstance(query, str) or not query.strip():
            raise FrameworkError("search_query_invalid", "Search query must contain actual searchable text")
        normalized_query = " ".join(query.split())
        stop = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "by", "is", "are",
                "whether", "that", "this", "across", "under", "from", "as", "at", "be", "can", "does"}
        # Unicode words are real query terms, not evidence that a search found no
        # results. Keep the existing bounded variants and record their actual wire.
        terms = [term for term in re.findall(r"[^\W_]+(?:-[^\W_]+)*", normalized_query)
                 if term.casefold() not in stop and (len(term) > 1 or not term.isascii())]
        if not terms:
            raise FrameworkError("search_query_invalid", "Search query has no searchable terms")

        def field(term):
            return "all:" + term if term.isascii() else 'all:"' + term + '"'

        primary = " OR ".join(field(term) for term in terms[:5])
        variants = [primary]
        conjunctive = " ".join(field(term) for term in terms[:3])
        if conjunctive not in variants:
            variants.append(conjunctive)
        if exclude_title:
            title_terms = [term for term in re.findall(r"[^\W_]+(?:-[^\W_]+)*", exclude_title)
                           if term.casefold() not in stop and (len(term) > 1 or not term.isascii())][:4]
            if title_terms:
                title_query = " OR ".join(field(term) for term in title_terms)
                if title_query not in variants:
                    variants.append(title_query)
        excluded = re.sub(r"[\W_]+", " ", (exclude_title or "").casefold()).strip()
        return variants, excluded

    def _process_response(self, response, search_query: str, excluded: str) -> list[WorkItem]:
        if response.status_code != 200:
            self.last_receipts[-1]["error_code"] = "search_http_error"
            raise FrameworkError("search_http_error", f"arXiv returned HTTP {response.status_code}")
        try:
            parsed = parse_arxiv(response.content)
            self.last_receipts[-1]["parse_status"] = "valid_atom"
        except FrameworkError as error:
            self.last_receipts[-1].update(parse_status="invalid", error_code=error.code)
            raise
        works = []
        for work in parsed:
            normalized = re.sub(r"[\W_]+", " ", work.title.casefold()).strip()
            if excluded and normalized == excluded:
                continue
            works.append(work)
        return works

    def search(self, query: str, *, max_results: int | None = None,
               exclude_title: str | None = None) -> list[WorkItem]:
        self.last_receipts = []
        variants, excluded = self._prepare_query(query, exclude_title)
        wait = self._reserve_slot_wait()
        if wait > 0:
            time.sleep(wait)
        for index, search_query in enumerate(variants):
            if index > 0 and self.min_interval_seconds > 0:
                extra_wait = self._reserve_slot_wait()
                if extra_wait > 0:
                    time.sleep(extra_wait)
            params = urllib.parse.urlencode({
                "search_query": search_query,
                "start": 0,
                "max_results": max_results or self.max_results,
                "sortBy": "relevance",
                "sortOrder": "descending",
            })
            url = "https://export.arxiv.org/api/query?" + params
            response = None
            last_error = None
            for attempt in range(2):
                try:
                    transport = self.transport if self.transport is not None else httpx.HTTPTransport(
                        trust_env=False, socket_options=tcp_keepalive_socket_options())
                    with httpx.Client(timeout=transport_timeout(self.timeout, max_read_seconds=None),
                                      follow_redirects=True, trust_env=False,
                                      headers={"User-Agent": "E-DARA-P1b/0.1"}, transport=transport) as client:
                        response = client.get(url)
                    for captured in [*response.history, response]:
                        self.last_receipts.append(_response_receipt(captured, search_query))
                    break
                except (httpx.TimeoutException, httpx.ConnectError) as error:
                    last_error = error
                    self.last_receipts.append({"source": "arxiv", "url": url, "query": search_query,
                        "status_code": None, "response_sha256": None, "response_bytes": 0,
                        "error_code": "search_unavailable", "error_type": type(error).__name__})
                    if attempt == 0:
                        time.sleep(3)
                        continue
                    raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                except httpx.HTTPError as error:
                    self.last_receipts.append({"source": "arxiv", "url": url, "query": search_query,
                        "status_code": None, "response_sha256": None, "response_bytes": 0,
                        "error_code": "search_unavailable", "error_type": type(error).__name__})
                    raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
            if response is None:
                raise FrameworkError("search_unavailable", "arXiv request failed: " + type(last_error).__name__)
            works = self._process_response(response, search_query, excluded)
            if works:
                return works
        return []

    async def asearch(self, query: str, *, max_results: int | None = None,
                      exclude_title: str | None = None,
                      client: httpx.AsyncClient | None = None) -> list[WorkItem]:
        self.last_receipts = []
        variants, excluded = self._prepare_query(query, exclude_title)
        wait = self._reserve_slot_wait()
        if wait > 0:
            await asyncio.sleep(wait)
        owns_client = client is None
        if owns_client:
            transport = self.transport if self.transport is not None else httpx.AsyncHTTPTransport(
                trust_env=False, socket_options=tcp_keepalive_socket_options())
            client = httpx.AsyncClient(
                timeout=transport_timeout(self.timeout, max_read_seconds=None),
                follow_redirects=True,
                trust_env=False,
                headers={"User-Agent": "E-DARA-P1b/0.1"},
                transport=transport,
            )
        try:
            # Adaptive query execution: run primary query first; only issue fallback
            # variants if primary yields 0 hits, avoiding unnecessary sequential sleeps.
            for index, search_query in enumerate(variants):
                if index > 0 and self.min_interval_seconds > 0:
                    extra_wait = self._reserve_slot_wait()
                    if extra_wait > 0:
                        await asyncio.sleep(extra_wait)
                params = urllib.parse.urlencode({
                    "search_query": search_query,
                    "start": 0,
                    "max_results": max_results or self.max_results,
                    "sortBy": "relevance",
                    "sortOrder": "descending",
                })
                url = "https://export.arxiv.org/api/query?" + params
                response = None
                last_error = None
                for attempt in range(2):
                    try:
                        response = await client.get(url)
                        for captured in [*response.history, response]:
                            self.last_receipts.append(_response_receipt(captured, search_query))
                        break
                    except (httpx.TimeoutException, httpx.ConnectError) as error:
                        last_error = error
                        self.last_receipts.append({"source": "arxiv", "url": url, "query": search_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        if attempt == 0:
                            await asyncio.sleep(3)
                            continue
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                    except httpx.HTTPError as error:
                        self.last_receipts.append({"source": "arxiv", "url": url, "query": search_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                if response is None:
                    raise FrameworkError("search_unavailable", "arXiv request failed: " + type(last_error).__name__)
                works = self._process_response(response, search_query, excluded)
                if works:
                    return works
            return []
        finally:
            if owns_client:
                await client.aclose()


class FakeSearchClient:
    """Deterministic search fixture; records every query."""

    def __init__(self, results: dict[str, list[WorkItem]] | Callable[[str], list[WorkItem]]):
        self.results = results
        self.queries: list[str] = []

    def search(self, query: str, *, max_results: int | None = None,
               exclude_title: str | None = None) -> list[WorkItem]:
        self.queries.append(query)
        if callable(self.results):
            works = self.results(query)
        else:
            works = self.results.get(query, [])
        return list(works[: max_results or len(works)])

_SOURCE_RATE_GUARD = threading.Lock()
_SOURCE_NEXT_ALLOWED: dict[str, float] = {}


def _reserve_source_slot(source: str, min_interval_seconds: float) -> float:
    if min_interval_seconds <= 0:
        return 0.0
    now = time.monotonic()
    with _SOURCE_RATE_GUARD:
        allowed_at = _SOURCE_NEXT_ALLOWED.get(source, 0.0)
        target = max(now, allowed_at)
        _SOURCE_NEXT_ALLOWED[source] = target + float(min_interval_seconds)
        return max(0.0, target - now)


def _throttle_source(source: str, min_interval_seconds: float) -> None:
    wait = _reserve_source_slot(source, min_interval_seconds)
    if wait > 0:
        time.sleep(wait)


async def _athrottle_source(source: str, min_interval_seconds: float) -> None:
    wait = _reserve_source_slot(source, min_interval_seconds)
    if wait > 0:
        await asyncio.sleep(wait)


def _get(url: str, timeout: float = 30, *, source: str, query: str, receipts: list, opener=None) -> dict:
    headers = {"User-Agent": "E-DARA-scout/0.1 (research agent)"}
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if key and urllib.parse.urlsplit(url).hostname == "api.semanticscholar.org":
        headers["x-api-key"] = key
    request = urllib.request.Request(url, headers=headers)
    try:
        try:
            response = (opener or urllib.request.urlopen)(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            status = response.status if getattr(response, "status", None) is not None else response.getcode()
            received_time = datetime.now(timezone.utc)
            received = received_time.timestamp()
            receipt = {"source": source, "url": response.geturl(), "query": query, "status_code": status,
                       "received_at": received_time.isoformat(),
                       "response_sha256": hashlib.sha256(body).hexdigest(), "response_bytes": len(body)}
            if status == 429:
                raw = response.headers.get("Retry-After")
                seconds, basis = _retry_after(raw, received)
                receipt.update(retry_after_raw=raw, retry_after_seconds=seconds, retry_after_basis=basis,
                               retry_at=received + (seconds if seconds is not None else SEARCH_RATE_LIMIT_FALLBACK_SECONDS))
            receipts.append(receipt)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        receipts.append({"source": source, "url": url, "query": query, "status_code": None,
                         "received_at": datetime.now(timezone.utc).isoformat(), "response_sha256": None,
                         "response_bytes": 0, "error_code": "search_unavailable", "error_type": type(error).__name__})
        raise FrameworkError("search_unavailable", source + " request failed: " + type(error).__name__) from error
    if status != 200:
        receipt["error_code"] = "search_http_error"
        raise FrameworkError("search_http_error", f"{source} returned HTTP {status}")
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict) or data.get("error") or data.get("errors"):
            raise ValueError("Metadata response is not a successful object")
        return data
    except (ValueError, UnicodeDecodeError) as error:
        receipt.update(parse_status="invalid", error_code="search_parse_failed")
        raise FrameworkError("search_parse_failed", source + " response is not valid metadata JSON") from error


async def _aget(
    url: str,
    timeout: float = 30,
    *,
    source: str,
    query: str,
    receipts: list,
    opener=None,
    transport=None,
    client: httpx.AsyncClient | None = None,
) -> dict:
    if opener is not None:
        return await asyncio.to_thread(
            _get, url, timeout, source=source, query=query, receipts=receipts, opener=opener
        )
    headers = {"User-Agent": "E-DARA-scout/0.1 (research agent)"}
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if key and urllib.parse.urlsplit(url).hostname == "api.semanticscholar.org":
        headers["x-api-key"] = key
    owns_client = client is None
    if owns_client:
        active_transport = transport if transport is not None else httpx.AsyncHTTPTransport(
            trust_env=False, socket_options=tcp_keepalive_socket_options()
        )
        client = httpx.AsyncClient(
            timeout=transport_timeout(timeout, max_read_seconds=None),
            follow_redirects=True,
            trust_env=False,
            transport=active_transport,
        )
    try:
        try:
            response = await client.get(url, headers=headers)
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            receipts.append({
                "source": source,
                "url": url,
                "query": query,
                "status_code": None,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "response_sha256": None,
                "response_bytes": 0,
                "error_code": "search_unavailable",
                "error_type": type(error).__name__,
            })
            raise FrameworkError("search_unavailable", source + " request failed: " + type(error).__name__) from error
        body = response.content
        status = response.status_code
        received_time = datetime.now(timezone.utc)
        received = received_time.timestamp()
        receipt = {
            "source": source,
            "url": str(response.url),
            "query": query,
            "status_code": status,
            "received_at": received_time.isoformat(),
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "response_bytes": len(body),
        }
        if status == 429:
            raw = response.headers.get("Retry-After")
            seconds, basis = _retry_after(raw, received)
            receipt.update(
                retry_after_raw=raw,
                retry_after_seconds=seconds,
                retry_after_basis=basis,
                retry_at=received + (seconds if seconds is not None else SEARCH_RATE_LIMIT_FALLBACK_SECONDS),
            )
        receipts.append(receipt)
        if status != 200:
            receipt["error_code"] = "search_http_error"
            raise FrameworkError("search_http_error", f"{source} returned HTTP {status}")
        try:
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict) or data.get("error") or data.get("errors"):
                raise ValueError("Metadata response is not a successful object")
            return data
        except (ValueError, UnicodeDecodeError) as error:
            receipt.update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", source + " response is not valid metadata JSON") from error
    finally:
        if owns_client:
            await client.aclose()


def _records(data, key):
    values = data.get(key) if isinstance(data, dict) else None
    if not isinstance(values, list) or any(not isinstance(item, dict) for item in values):
        raise ValueError("Metadata response lacks an explicit result array")
    return values


def _title(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Metadata result lacks a title")
    return value


_ARXIV_ID_RE = re.compile(
    r"(?:10\.48550/arxiv\.|arxiv\.org/(?:abs|pdf)/|arxiv:)([0-9]{4}\.[0-9]{4,5}(?:v[0-9]+)?|[a-zA-Z-]+(?:\.[A-Z]{2})?/[0-9]{7}(?:v[0-9]+)?)",
    re.I,
)


def _extract_arxiv_id(text: str) -> str | None:
    match = _ARXIV_ID_RE.search(str(text or "").strip())
    if not match:
        return None
    ident = match.group(1)
    if ident.lower().endswith(".pdf"):
        ident = ident[:-4]
    return ident


def _normalize_work_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    arxiv_id = _extract_arxiv_id(raw)
    if arxiv_id:
        return "https://arxiv.org/abs/" + arxiv_id
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw
    host = (parts.hostname or "").lower()
    scheme = parts.scheme.lower()
    if scheme in {"http", "https"} and host in {"doi.org", "dx.doi.org"}:
        return urllib.parse.urlunsplit(("https", "doi.org", parts.path, parts.query, ""))
    if scheme == "http" and host in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        return urllib.parse.urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))
    if scheme in {"http", "https"} and parts.fragment:
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    return raw


class _MetadataClient:
    def __init__(self, *, timeout: float = 30, min_interval_seconds: float = 1.0, opener=None, transport=None):
        self.timeout, self.opener = timeout, opener
        self.min_interval_seconds = float(min_interval_seconds)
        self.transport = transport
        self.last_receipts = []

    def _fetch(self, url, query):
        if self.opener is None and self.min_interval_seconds > 0:
            _throttle_source(self.source, self.min_interval_seconds)
        return _get(url, self.timeout, source=self.source, query=query,
                    receipts=self.last_receipts, opener=self.opener)

    async def _afetch(self, url, query, *, client: httpx.AsyncClient | None = None):
        if self.min_interval_seconds > 0:
            await _athrottle_source(self.source, self.min_interval_seconds)
        return await _aget(
            url,
            self.timeout,
            source=self.source,
            query=query,
            receipts=self.last_receipts,
            opener=self.opener,
            transport=self.transport,
            client=client,
        )

    def clone(self, *, disabled_sources=None):
        del disabled_sources
        return type(self)(
            timeout=self.timeout,
            min_interval_seconds=self.min_interval_seconds,
            opener=self.opener,
            transport=self.transport,
        )

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        self.last_receipts = []
        if not isinstance(query, str) or not query.strip():
            raise FrameworkError("search_query_invalid", "Metadata search requires actual query text")
        try:
            works = self._search(query, max_results=max_results, exclude_title=exclude_title)
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if self.last_receipts:
                self.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", self.source + " response has invalid metadata structure") from error
        self.last_receipts[-1]["parse_status"] = "valid_metadata"
        return works

    async def asearch(
        self,
        query: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[WorkItem]:
        self.last_receipts = []
        if not isinstance(query, str) or not query.strip():
            raise FrameworkError("search_query_invalid", "Metadata search requires actual query text")
        try:
            works = await self._asearch(query, max_results=max_results, exclude_title=exclude_title, client=client)
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if self.last_receipts:
                self.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", self.source + " response has invalid metadata structure") from error
        self.last_receipts[-1]["parse_status"] = "valid_metadata"
        return works


class SemanticScholarClient(_MetadataClient):
    source = "semantic_scholar"

    def _build_url(self, query: str, max_results: int | None) -> str:
        params = urllib.parse.urlencode({"query": query, "limit": max_results or 5,
                                         "fields": "title,authors,year,url,abstract,externalIds"})
        return "https://api.semanticscholar.org/graph/v1/paper/search?" + params

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        for item in _records(data, "data"):
            title = _title(item.get("title"))
            if exclude_title and exclude_title.casefold() in title.casefold():
                continue
            authors = ", ".join(str(a.get("name", "")) for a in item.get("authors", []) if isinstance(a, dict))
            years = item.get("year")
            external = item.get("externalIds") or {}
            if not isinstance(external, dict):
                raise ValueError("Invalid Semantic Scholar external identifiers")
            arxiv = external.get("ArXiv")
            url = str(item.get("url") or "")
            if isinstance(arxiv, str) and re.fullmatch(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z-]+(?:\.[A-Z]{2})?/[0-9]{7})(?:v[0-9]+)?", arxiv):
                url = "https://arxiv.org/abs/" + arxiv
            works.append(WorkItem(source=self.source, external_id=str(item.get("paperId") or title),
                                  title=title, authors=authors, year=str(years) if years else "",
                                  url=_normalize_work_url(url), abstract=str(item.get("abstract") or "")))
        return works

    def _search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        data = self._fetch(self._build_url(query, max_results), query)
        return self._parse(data, exclude_title=exclude_title)

    async def _asearch(
        self,
        query: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[WorkItem]:
        data = await self._afetch(self._build_url(query, max_results), query, client=client)
        return self._parse(data, exclude_title=exclude_title)


class OpenAlexClient(_MetadataClient):
    source = "openalex"

    @staticmethod
    def _abstract(value) -> str:
        if value is None:
            return ""
        if not isinstance(value, dict):
            raise ValueError("Invalid OpenAlex abstract index")
        positions = []
        for word, indexes in value.items():
            for index in indexes or []:
                positions.append((int(index), word))
        return " ".join(word for _, word in sorted(positions))

    def _build_url(self, query: str, max_results: int | None) -> str:
        params = urllib.parse.urlencode({"search": query, "per-page": max_results or 5})
        return "https://api.openalex.org/works?" + params

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        for item in _records(data, "results"):
            title = _title(item.get("title"))
            if exclude_title and exclude_title.casefold() in title.casefold():
                continue
            authors = ", ".join(str(a.get("author", {}).get("display_name", ""))
                                for a in item.get("authorships", []) if isinstance(a, dict))
            locations = item.get("best_oa_location") or item.get("primary_location") or {}
            ids = item.get("ids") if isinstance(item.get("ids"), dict) else {}
            arxiv_id = (
                _extract_arxiv_id(str(ids.get("arxiv") or ""))
                or _extract_arxiv_id(str(locations.get("landing_page_url") or ""))
                or _extract_arxiv_id(str(locations.get("pdf_url") or ""))
                or _extract_arxiv_id(str(item.get("doi") or ""))
            )
            pdf_url = str(locations.get("pdf_url") or "").strip()
            if arxiv_id:
                url = "https://arxiv.org/abs/" + arxiv_id
            elif pdf_url.lower().startswith("https://"):
                url = pdf_url
            else:
                url = locations.get("landing_page_url") or item.get("doi") or item.get("id") or ""
            works.append(WorkItem(source=self.source, external_id=str(item.get("id") or title),
                                  title=title, authors=authors,
                                  year=str(item.get("publication_year") or ""),
                                  url=_normalize_work_url(url),
                                  abstract=self._abstract(item.get("abstract_inverted_index"))))
        return works

    def _search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        data = self._fetch(self._build_url(query, max_results), query)
        return self._parse(data, exclude_title=exclude_title)

    async def _asearch(
        self,
        query: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[WorkItem]:
        data = await self._afetch(self._build_url(query, max_results), query, client=client)
        return self._parse(data, exclude_title=exclude_title)


class CrossrefClient(_MetadataClient):
    source = "crossref"

    def _build_url(self, query: str, max_results: int | None) -> str:
        params = urllib.parse.urlencode({"query": query, "rows": max_results or 5})
        return "https://api.crossref.org/works?" + params

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        if data.get("status") != "ok":
            raise ValueError("Crossref did not return a successful metadata response")
        works = []
        for item in _records(data.get("message"), "items"):
            titles = item.get("title") or []
            if not isinstance(titles, list):
                raise ValueError("Invalid Crossref title array")
            title = _title(titles[0] if titles else None)
            if exclude_title and exclude_title.casefold() in title.casefold():
                continue
            authors = ", ".join(f"{a.get('given', '')} {a.get('family', '')}".strip()
                                for a in item.get("author", []) if isinstance(a, dict))
            abstract = re.sub(r"<[^>]+>", " ", str(item.get("abstract") or ""))
            doi_str = str(item.get("DOI") or "")
            raw_url = str(item.get("URL") or "")
            arxiv_id = _extract_arxiv_id(doi_str) or _extract_arxiv_id(raw_url)
            chosen_url = ("https://arxiv.org/abs/" + arxiv_id) if arxiv_id else raw_url
            if not arxiv_id and isinstance(item.get("link"), list):
                for link in item["link"]:
                    if not isinstance(link, dict):
                        continue
                    l_url = str(link.get("URL") or "").strip()
                    l_ct = str(link.get("content-type") or "").strip().lower()
                    l_arxiv = _extract_arxiv_id(l_url)
                    if l_arxiv:
                        chosen_url = "https://arxiv.org/abs/" + l_arxiv
                        break
                    if l_url.lower().startswith("https://") and (l_ct == "application/pdf" or l_url.lower().endswith(".pdf")):
                        chosen_url = l_url
                        break
            works.append(WorkItem(source=self.source, external_id=str(doi_str or title),
                                  title=title, authors=authors,
                                  year=str((item.get("issued", {}).get("date-parts") or [[""]])[0][0]),
                                  url=_normalize_work_url(chosen_url), abstract=" ".join(abstract.split())))
        return works

    def _search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        data = self._fetch(self._build_url(query, max_results), query)
        return self._parse(data, exclude_title=exclude_title)

    async def _asearch(
        self,
        query: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[WorkItem]:
        data = await self._afetch(self._build_url(query, max_results), query, client=client)
        return self._parse(data, exclude_title=exclude_title)


class MultiSearchClient:
    def __init__(self, clients, *, disabled_sources=()):
        self.clients = list(clients)
        self.source = "multi"
        self.disabled_sources = set(disabled_sources)
        self.last_receipts, self.source_results, self.errors = [], [], []

    def clone(self, *, disabled_sources=None):
        cloned = []
        for client in self.clients:
            if hasattr(client, "clone"):
                cloned.append(client.clone())
            elif isinstance(client, ArxivSearchClient):
                cloned.append(ArxivSearchClient(
                    timeout=client.timeout,
                    max_results=client.max_results,
                    min_interval_seconds=client.min_interval_seconds,
                    transport=client.transport,
                ))
            else:
                cloned.append(client)
        disabled = self.disabled_sources if disabled_sources is None else disabled_sources
        return type(self)(cloned, disabled_sources=disabled)

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        errors = []
        self.last_receipts, self.source_results, self.errors = [], [], []
        for client in self.clients:
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            result = {"source": source, "provider": type(client).__module__ + "." + type(client).__qualname__,
                      "works": [], "transport_receipts": []}
            if source in self.disabled_sources:
                result.update(status="unavailable", error_code="search_source_disabled", error="Source is unavailable under the current resource state")
                self.source_results.append(result)
                errors.append({"source": source, "error_code": result["error_code"], "error": result["error"]})
                continue
            try:
                selected = client.search(query, max_results=max_results, exclude_title=exclude_title)
                works.extend(selected)
                result.update(status="done", works=[item.model_dump(mode="json") for item in selected])
            except Exception as error:
                from ..policy.entrypoints import raise_if_control
                raise_if_control(error)
                result.update(status="failed", error_code=getattr(error, "code", "search_failed"), error=str(error))
                errors.append({"source": source, "error_code": result["error_code"], "error": result["error"]})
            result["transport_receipts"] = deepcopy(getattr(client, "last_receipts", []))
            if result["status"] != "done" and any(r.get("status_code") == 429 for r in result["transport_receipts"]):
                # Do not issue the next batch query to a source that just limited us.
                # A later runtime rebuild reads the persisted cooldown authority.
                self.disabled_sources.add(source)
            self.last_receipts.extend(result["transport_receipts"])
            self.source_results.append(result)
        self.errors = errors
        return works

    async def asearch(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        works: list[WorkItem] = []
        errors: list[dict] = []
        self.last_receipts, self.source_results, self.errors = [], [], []

        enabled_indices: list[int] = []
        coroutines = []
        for idx, client in enumerate(self.clients):
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            if source in self.disabled_sources:
                continue
            enabled_indices.append(idx)
            if hasattr(client, "asearch"):
                coroutines.append(client.asearch(query, max_results=max_results, exclude_title=exclude_title))
            else:
                coroutines.append(asyncio.to_thread(client.search, query, max_results=max_results, exclude_title=exclude_title))

        outcomes = await asyncio.gather(*coroutines, return_exceptions=True) if coroutines else []
        outcome_map = dict(zip(enabled_indices, outcomes))

        for idx, client in enumerate(self.clients):
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            result = {"source": source, "provider": type(client).__module__ + "." + type(client).__qualname__,
                      "works": [], "transport_receipts": []}
            if source in self.disabled_sources:
                result.update(status="unavailable", error_code="search_source_disabled", error="Source is unavailable under the current resource state")
                self.source_results.append(result)
                errors.append({"source": source, "error_code": result["error_code"], "error": result["error"]})
                continue
            outcome = outcome_map[idx]
            if isinstance(outcome, BaseException):
                if isinstance(outcome, Exception):
                    from ..policy.entrypoints import raise_if_control
                    raise_if_control(outcome)
                    result.update(status="failed", error_code=getattr(outcome, "code", "search_failed"), error=str(outcome))
                    errors.append({"source": source, "error_code": result["error_code"], "error": result["error"]})
                else:
                    raise outcome
            else:
                works.extend(outcome)
                result.update(status="done", works=[item.model_dump(mode="json") for item in outcome])
            result["transport_receipts"] = deepcopy(getattr(client, "last_receipts", []))
            if result["status"] != "done" and any(r.get("status_code") == 429 for r in result["transport_receipts"]):
                self.disabled_sources.add(source)
            self.last_receipts.extend(result["transport_receipts"])
            self.source_results.append(result)
        self.errors = errors
        return works


class AsyncMultiSearchClient(MultiSearchClient):
    """Concurrent multi-source search client backed by asyncio.gather."""

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.asearch(query, max_results=max_results, exclude_title=exclude_title))
        return super().search(query, max_results=max_results, exclude_title=exclude_title)


DEFAULT_SEARCH_SOURCES = ("arxiv", "openalex", "crossref", "semantic_scholar")


def build_default_multi_search_client(
    *,
    sources: tuple[str, ...] | list[str] = DEFAULT_SEARCH_SOURCES,
    disabled_sources: tuple[str, ...] | set[str] = (),
    timeout: float = 30.0,
) -> AsyncMultiSearchClient:
    """Build a concurrent 4-source AsyncMultiSearchClient across arXiv, OpenAlex, Crossref, and S2."""
    factories = {
        "arxiv": lambda: ArxivSearchClient(timeout=timeout),
        "openalex": lambda: OpenAlexClient(timeout=timeout),
        "crossref": lambda: CrossrefClient(timeout=timeout),
        "semantic_scholar": lambda: SemanticScholarClient(timeout=timeout),
    }
    clients = []
    for name in sources:
        key = str(name or "").strip().lower()
        if key not in factories:
            raise FrameworkError("unknown_source", f"Unsupported search source: {name}")
        clients.append(factories[key]())
    return AsyncMultiSearchClient(clients, disabled_sources=disabled_sources)
