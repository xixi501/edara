"""Nearest-work search for P1b.

The real client uses the public arXiv Atom API. It is explicit about the
query, source and failures; there is no silent fallback to invented papers.
Tests use a deterministic fake search client.
"""
from __future__ import annotations

import asyncio
import re
import hashlib
import math
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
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
    r"|[A-Za-z]{3} [A-Za-z]{3} {1,2}[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})")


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
    receipt = {"source": "arxiv", "url": str(response.request.url), "query": query,
               "status_code": response.status_code,
               "received_at": received.isoformat(),
               "response_sha256": hashlib.sha256(response.content).hexdigest(),
               "response_bytes": len(response.content)}
    if response.status_code == 429:
        raw = response.headers.get("Retry-After")
        seconds, basis = _retry_after(raw, received_at)
        receipt.update(retry_after_raw=raw, retry_after_seconds=seconds, retry_after_basis=basis,
                       retry_at=received_at + (seconds if seconds is not None else SEARCH_RATE_LIMIT_FALLBACK_SECONDS))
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
