"""Metadata search clients for Scout. All return WorkItem; no PDF/evidence."""
from __future__ import annotations

import asyncio
import contextvars
import json
import hashlib
import logging
import math
import os
import random
import re
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
import weakref
import xml.etree.ElementTree as ET
from copy import deepcopy
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Sequence

import httpx

from ..domain.contracts import FrameworkError
from ..providers.live import tcp_keepalive_socket_options, transport_timeout
from .models import WorkItem

_LOGGER = logging.getLogger(__name__)
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
SEARCH_RATE_LIMIT_FALLBACK_SECONDS = 300
SHORT_RETRY_WAIT_CAP_SECONDS = 15.0
CIRCUIT_BREAK_RETRY_AFTER_SECONDS = 600
TRANSIENT_HTTP_STATUSES = frozenset({500, 502, 503, 504})
_S2_HOST = "api.semanticscholar.org"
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


def _extract_iso_date(value: str | None) -> str:
    text = str(value or "").strip()
    if len(text) >= 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text[:10]):
        try:
            date.fromisoformat(text[:10])
            return text[:10]
        except ValueError:
            return ""
    if len(text) >= 7 and re.fullmatch(r"\d{4}-\d{2}", text[:7]):
        month = int(text[5:7])
        if 1 <= month <= 12:
            return text[:7]
    return ""


def _normalize_doi(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.I)
    text = re.sub(r"^doi:\s*", "", text, flags=re.I).strip()
    return text if text.startswith("10.") else ""


def _normalize_pdf_url(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    arxiv_id = _extract_arxiv_id(text)
    if arxiv_id:
        return "https://arxiv.org/pdf/" + arxiv_id
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() == "https" and parts.hostname:
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    return ""


def _is_s2_key_target(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and (parts.hostname or "").lower() == _S2_HOST


_ARXIV_QUERY_RE = re.compile(
    r"^(?:https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/|https?://(?:dx\.)?doi\.org/10\.48550/arxiv\.|10\.48550/arxiv\.|arxiv:\s*)"
    r"([0-9]{4}\.[0-9]{4,5}(?:v[0-9]+)?|[a-zA-Z-]+(?:\.[A-Z]{2})?/[0-9]{7}(?:v[0-9]+)?)(?:\.pdf)?$",
    re.I,
)


def _extract_arxiv_query_id(query: str) -> str | None:
    text = str(query or "").strip()
    if not text:
        return None
    match = _ARXIV_QUERY_RE.fullmatch(text)
    return match.group(1) if match else None


def _base_arxiv_id(arxiv_id: str) -> str:
    return re.sub(r"v[0-9]+$", "", str(arxiv_id or "").strip(), flags=re.I)


def _transient_retry_delay(
    status: int | None,
    retry_after_seconds: int | None,
    attempt: int,
    *,
    short_cap: float = SHORT_RETRY_WAIT_CAP_SECONDS,
    base_backoff: float = 1.0,
) -> float | None:
    if status == 429:
        if retry_after_seconds is not None and 0 <= retry_after_seconds <= short_cap:
            jitter = random.uniform(0.0, min(2.0, max(0.25, float(retry_after_seconds)) * 0.5))
            return min(float(short_cap), float(retry_after_seconds) + jitter)
        return None
    if status is None or status in TRANSIENT_HTTP_STATUSES:
        return random.uniform(0.0, min(float(short_cap), float(base_backoff) * (2 ** attempt)))
    return None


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
        authors = ", ".join(
            name
            for author in entry.findall(ATOM + "author")
            if (name := _text(author, ATOM + "name"))
        )
        published = _text(entry, ATOM + "published")
        pub_date = _extract_iso_date(published)
        external_id = external.removeprefix(address.scheme + "://" + address.netloc + "/abs/")
        pdf_href = ""
        for link in entry.findall(ATOM + "link"):
            if (link.attrib.get("type") or "").strip().lower() == "application/pdf" or (link.attrib.get("title") or "").strip().lower() == "pdf":
                pdf_href = (link.attrib.get("href") or "").strip()
                if pdf_href:
                    break
        open_pdf_url = _normalize_pdf_url(pdf_href) or ("https://arxiv.org/pdf/" + external_id)
        doi = _normalize_doi(_text(entry, ARXIV + "doi"))
        works.append(WorkItem(
            source="arxiv",
            external_id=external_id,
            title=title,
            authors=authors,
            year=pub_date[:4] if pub_date else (published[:4] if published else ""),
            url=external,
            abstract=_text(entry, ATOM + "summary"),
            open_pdf_url=open_pdf_url,
            publication_date=pub_date,
            doi=doi,
        ))
    return works


class _ArxivCoordinator:
    """Process/tree-shared single-connection serial gate for arXiv requests."""

    def __init__(self):
        self._thread_lock = threading.Lock()
        self._cond = threading.Condition(self._thread_lock)
        self._sync_exec_lock = threading.Lock()
        self._async_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        self._inflight: bool = False
        self._next_allowed_at: float = 0.0
        self._sync_clients: dict[tuple, httpx.Client] = {}
        self._async_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple, httpx.AsyncClient]] = weakref.WeakKeyDictionary()

    def async_lock(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        with self._thread_lock:
            lock = self._async_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[loop] = lock
            return lock

    def try_acquire_slot(self, min_interval_seconds: float) -> float:
        with self._cond:
            now = time.monotonic()
            if not self._inflight and (min_interval_seconds <= 0 or now >= self._next_allowed_at):
                self._inflight = True
                return 0.0
            if self._inflight:
                remaining = (self._next_allowed_at - now) if min_interval_seconds > 0 else 0.0
                return max(0.01, remaining)
            return max(0.001, self._next_allowed_at - now)

    def acquire_sync(self, min_interval_seconds: float) -> None:
        with self._cond:
            while True:
                now = time.monotonic()
                if not self._inflight and (min_interval_seconds <= 0 or now >= self._next_allowed_at):
                    self._inflight = True
                    return
                if self._inflight:
                    timeout = max(0.01, self._next_allowed_at - now) if min_interval_seconds > 0 else 0.01
                    self._cond.wait(timeout=timeout)
                else:
                    self._cond.wait(timeout=max(0.001, self._next_allowed_at - now))

    async def acquire_async(self, min_interval_seconds: float) -> None:
        while True:
            wait = self.try_acquire_slot(min_interval_seconds)
            if wait <= 0:
                return
            await asyncio.sleep(wait)

    def release_slot(self, min_interval_seconds: float) -> None:
        with self._cond:
            self._inflight = False
            if min_interval_seconds > 0:
                self._next_allowed_at = max(
                    self._next_allowed_at,
                    time.monotonic() + float(min_interval_seconds),
                )
            self._cond.notify_all()

    def wait_needed(self, min_interval_seconds: float) -> float:
        if min_interval_seconds <= 0:
            return 0.0
        with self._thread_lock:
            now = time.monotonic()
            return max(0.0, self._next_allowed_at - now)

    def mark_completed(self, min_interval_seconds: float) -> None:
        if min_interval_seconds <= 0:
            return
        with self._thread_lock:
            self._next_allowed_at = max(
                self._next_allowed_at,
                time.monotonic() + float(min_interval_seconds),
            )

    def get_sync_client(self, timeout: float, transport) -> httpx.Client:
        key = (float(timeout), id(transport) if transport is not None else 0, id(httpx.Client), id(httpx.HTTPTransport))
        with self._thread_lock:
            client = self._sync_clients.get(key)
            if client is not None and not getattr(client, "is_closed", False):
                return client
        active_transport = transport if transport is not None else httpx.HTTPTransport(
            trust_env=False,
            socket_options=tcp_keepalive_socket_options(),
        )
        client = httpx.Client(
            timeout=transport_timeout(timeout, max_read_seconds=None),
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "E-DARA-P1b/0.1"},
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=active_transport,
        )
        with self._thread_lock:
            existing = self._sync_clients.get(key)
            if existing is not None and not getattr(existing, "is_closed", False):
                client.close()
                return existing
            self._sync_clients[key] = client
            return client

    def get_async_client(self, loop: asyncio.AbstractEventLoop, timeout: float, transport) -> httpx.AsyncClient:
        key = (float(timeout), id(transport) if transport is not None else 0, id(httpx.AsyncClient), id(httpx.AsyncHTTPTransport))
        with self._thread_lock:
            bucket = self._async_clients.get(loop)
            if bucket is None:
                bucket = {}
                self._async_clients[loop] = bucket
            client = bucket.get(key)
            if client is not None and not getattr(client, "is_closed", False):
                return client
        active_transport = transport if transport is not None else httpx.AsyncHTTPTransport(
            trust_env=False,
            socket_options=tcp_keepalive_socket_options(),
        )
        client = httpx.AsyncClient(
            timeout=transport_timeout(timeout, max_read_seconds=None),
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": "E-DARA-P1b/0.1"},
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            transport=active_transport,
        )
        with self._thread_lock:
            bucket = self._async_clients.setdefault(loop, {})
            existing = bucket.get(key)
            if existing is not None and not getattr(existing, "is_closed", False):
                return existing
            bucket[key] = client
            return client


_LIVE_ARXIV_COORDINATORS_LOCK = threading.Lock()
_LIVE_ARXIV_COORDINATORS: dict[tuple, _ArxivCoordinator] = {}


def _get_live_arxiv_coordinator() -> _ArxivCoordinator:
    key = (httpx.HTTPTransport, httpx.AsyncHTTPTransport, httpx.Client, httpx.AsyncClient)
    with _LIVE_ARXIV_COORDINATORS_LOCK:
        coord = _LIVE_ARXIV_COORDINATORS.get(key)
        if coord is None:
            coord = _ArxivCoordinator()
            _LIVE_ARXIV_COORDINATORS[key] = coord
        return coord


class ArxivSearchClient:
    source = "arxiv"

    def __init__(
        self,
        *,
        timeout: float = 45.0,
        max_results: int = 3,
        min_interval_seconds: float = 3.0,
        transport=None,
        max_attempts: int = 2,
        max_retry_wait_seconds: float = SHORT_RETRY_WAIT_CAP_SECONDS,
        retry_backoff_seconds: float = 1.0,
        _coordinator: _ArxivCoordinator | None = None,
    ):
        self.timeout = timeout
        self.max_results = max_results
        self.min_interval_seconds = min_interval_seconds
        self.transport = transport
        self.max_attempts = max(1, int(max_attempts))
        self.max_retry_wait_seconds = float(max_retry_wait_seconds)
        self.retry_backoff_seconds = float(retry_backoff_seconds)
        self._coordinator = _coordinator or (
            _get_live_arxiv_coordinator() if transport is None else _ArxivCoordinator()
        )
        self.last_receipts: list[dict] = []

    def clone(self, *, disabled_sources=None):
        del disabled_sources
        return type(self)(
            timeout=self.timeout,
            max_results=self.max_results,
            min_interval_seconds=self.min_interval_seconds,
            transport=self.transport,
            max_attempts=self.max_attempts,
            max_retry_wait_seconds=self.max_retry_wait_seconds,
            retry_backoff_seconds=self.retry_backoff_seconds,
            _coordinator=self._coordinator,
        )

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

    def _query_plan(self, query: str, max_results: int | None, exclude_title: str | None) -> tuple[list[tuple[str, str]], str]:
        arxiv_id = _extract_arxiv_query_id(query)
        if arxiv_id:
            excluded = re.sub(r"[\W_]+", " ", (exclude_title or "").casefold()).strip()
            params = urllib.parse.urlencode({
                "id_list": arxiv_id,
                "start": 0,
                "max_results": max_results or self.max_results,
            })
            return [(f"id_list:{arxiv_id}", "https://export.arxiv.org/api/query?" + params)], excluded
        variants, excluded = self._prepare_query(query, exclude_title)
        plan = []
        for search_query in variants:
            params = urllib.parse.urlencode({
                "search_query": search_query,
                "start": 0,
                "max_results": max_results or self.max_results,
                "sortBy": "relevance",
                "sortOrder": "descending",
            })
            plan.append((search_query, "https://export.arxiv.org/api/query?" + params))
        return plan, excluded

    def _process_response(self, response, receipts: list[dict], excluded: str) -> list[WorkItem]:
        if response.status_code != 200:
            receipts[-1]["error_code"] = "search_http_error"
            raise FrameworkError("search_http_error", f"arXiv returned HTTP {response.status_code}")
        try:
            parsed = parse_arxiv(response.content)
            receipts[-1]["parse_status"] = "valid_atom"
        except FrameworkError as error:
            receipts[-1].update(parse_status="invalid", error_code=error.code)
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
        receipts: list[dict] = []
        plan, excluded = self._query_plan(query, max_results, exclude_title)
        try:
            for receipt_query, url in plan:
                response = None
                for attempt in range(self.max_attempts):
                    try:
                        with self._coordinator._sync_exec_lock:
                            self._coordinator.acquire_sync(self.min_interval_seconds)
                            apply_cooldown = False
                            try:
                                client = self._coordinator.get_sync_client(self.timeout, self.transport)
                                response = client.get(url)
                                apply_cooldown = True
                            except (httpx.HTTPError, TimeoutError, OSError):
                                apply_cooldown = True
                                raise
                            finally:
                                self._coordinator.release_slot(
                                    self.min_interval_seconds if apply_cooldown else 0.0
                                )
                        for captured in [*response.history, response]:
                            receipts.append(_response_receipt(captured, receipt_query))
                        if response.status_code != 200:
                            receipts[-1]["error_code"] = "search_http_error"
                            retry_after = receipts[-1].get("retry_after_seconds") if response.status_code == 429 else None
                            delay = (
                                _transient_retry_delay(
                                    response.status_code,
                                    retry_after,
                                    attempt,
                                    short_cap=self.max_retry_wait_seconds,
                                    base_backoff=self.retry_backoff_seconds,
                                )
                                if attempt + 1 < self.max_attempts
                                else None
                            )
                            if delay is not None:
                                if delay > 0:
                                    time.sleep(delay)
                                continue
                            raise FrameworkError("search_http_error", f"arXiv returned HTTP {response.status_code}")
                        break
                    except (httpx.TimeoutException, httpx.ConnectError) as error:
                        receipts.append({"source": "arxiv", "url": url, "query": receipt_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        if attempt + 1 < self.max_attempts:
                            delay = _transient_retry_delay(
                                None, None, attempt,
                                short_cap=self.max_retry_wait_seconds,
                                base_backoff=self.retry_backoff_seconds,
                            )
                            if delay is not None:
                                if delay > 0:
                                    time.sleep(delay)
                                continue
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                    except httpx.HTTPError as error:
                        receipts.append({"source": "arxiv", "url": url, "query": receipt_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                if response is None:
                    raise FrameworkError("search_unavailable", "arXiv request failed")
                works = self._process_response(response, receipts, excluded)
                if works:
                    return works
            return []
        finally:
            self.last_receipts = receipts

    async def asearch(self, query: str, *, max_results: int | None = None,
                      exclude_title: str | None = None,
                      client: httpx.AsyncClient | None = None) -> list[WorkItem]:
        self.last_receipts = []
        receipts: list[dict] = []
        plan, excluded = self._query_plan(query, max_results, exclude_title)
        loop = asyncio.get_running_loop()
        async_lock = self._coordinator.async_lock(loop)
        try:
            for receipt_query, url in plan:
                response = None
                for attempt in range(self.max_attempts):
                    try:
                        async with async_lock:
                            await self._coordinator.acquire_async(self.min_interval_seconds)
                            apply_cooldown = False
                            try:
                                active_client = client if client is not None else self._coordinator.get_async_client(
                                    loop, self.timeout, self.transport
                                )
                                response = await active_client.get(url)
                                apply_cooldown = True
                            except (httpx.HTTPError, TimeoutError, OSError):
                                apply_cooldown = True
                                raise
                            finally:
                                self._coordinator.release_slot(
                                    self.min_interval_seconds if apply_cooldown else 0.0
                                )
                        for captured in [*response.history, response]:
                            receipts.append(_response_receipt(captured, receipt_query))
                        if response.status_code != 200:
                            receipts[-1]["error_code"] = "search_http_error"
                            retry_after = receipts[-1].get("retry_after_seconds") if response.status_code == 429 else None
                            delay = (
                                _transient_retry_delay(
                                    response.status_code,
                                    retry_after,
                                    attempt,
                                    short_cap=self.max_retry_wait_seconds,
                                    base_backoff=self.retry_backoff_seconds,
                                )
                                if attempt + 1 < self.max_attempts
                                else None
                            )
                            if delay is not None:
                                if delay > 0:
                                    await asyncio.sleep(delay)
                                continue
                            raise FrameworkError("search_http_error", f"arXiv returned HTTP {response.status_code}")
                        break
                    except (httpx.TimeoutException, httpx.ConnectError) as error:
                        receipts.append({"source": "arxiv", "url": url, "query": receipt_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        if attempt + 1 < self.max_attempts:
                            delay = _transient_retry_delay(
                                None, None, attempt,
                                short_cap=self.max_retry_wait_seconds,
                                base_backoff=self.retry_backoff_seconds,
                            )
                            if delay is not None:
                                if delay > 0:
                                    await asyncio.sleep(delay)
                                continue
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                    except httpx.HTTPError as error:
                        receipts.append({"source": "arxiv", "url": url, "query": receipt_query,
                            "status_code": None, "response_sha256": None, "response_bytes": 0,
                            "error_code": "search_unavailable", "error_type": type(error).__name__})
                        raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                if response is None:
                    raise FrameworkError("search_unavailable", "arXiv request failed")
                works = self._process_response(response, receipts, excluded)
                if works:
                    return works
            return []
        finally:
            self.last_receipts = receipts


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
_SOURCE_SYNC_LOCKS: dict[str, threading.Lock] = {}
_SOURCE_ASYNC_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_RESERVED_SLOT_HOLDER: contextvars.ContextVar[list[tuple[bool, float, float | None]] | None] = (
    contextvars.ContextVar("_RESERVED_SLOT_HOLDER", default=None)
)


def _source_sync_lock(source: str) -> threading.Lock:
    with _SOURCE_RATE_GUARD:
        lock = _SOURCE_SYNC_LOCKS.get(source)
        if lock is None:
            lock = threading.Lock()
            _SOURCE_SYNC_LOCKS[source] = lock
        return lock


def _source_async_lock(source: str, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
    with _SOURCE_RATE_GUARD:
        bucket = _SOURCE_ASYNC_LOCKS.get(loop)
        if bucket is None:
            bucket = {}
            _SOURCE_ASYNC_LOCKS[loop] = bucket
        lock = bucket.get(source)
        if lock is None:
            lock = asyncio.Lock()
            bucket[source] = lock
        return lock


def _reserve_source_slot_with_target(source: str, min_interval_seconds: float) -> tuple[float, float | None]:
    if min_interval_seconds <= 0:
        return 0.0, None
    now = time.monotonic()
    with _SOURCE_RATE_GUARD:
        had_prev = source in _SOURCE_NEXT_ALLOWED
        prev_allowed = _SOURCE_NEXT_ALLOWED.get(source, 0.0)
        target = max(now, prev_allowed)
        reserved_allowed = target + float(min_interval_seconds)
        _SOURCE_NEXT_ALLOWED[source] = reserved_allowed
        holder = _RESERVED_SLOT_HOLDER.get()
        if holder is not None:
            holder[0] = (had_prev, prev_allowed, reserved_allowed)
        return max(0.0, target - now), reserved_allowed


def _reserve_source_slot(source: str, min_interval_seconds: float) -> float:
    wait, _ = _reserve_source_slot_with_target(source, min_interval_seconds)
    return wait


def _throttle_source(source: str, min_interval_seconds: float) -> float | None:
    wait, reserved_allowed = _reserve_source_slot_with_target(source, min_interval_seconds)
    if wait > 0:
        time.sleep(wait)
    return reserved_allowed


async def _athrottle_source(source: str, min_interval_seconds: float) -> float | None:
    wait, reserved_allowed = _reserve_source_slot_with_target(source, min_interval_seconds)
    if wait > 0:
        await asyncio.sleep(wait)
    return reserved_allowed


_DEFAULT_THROTTLE_SOURCE = _throttle_source
_DEFAULT_ATHROTTLE_SOURCE = _athrottle_source


def _build_metadata_headers(
    target_url: str,
    extra_headers: dict[str, str] | None = None,
    *,
    is_post: bool = False,
) -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": "E-DARA-scout/0.1 (research agent)"}
    if extra_headers:
        for k, v in extra_headers.items():
            if str(k).lower() == "x-api-key":
                continue
            headers[k] = v
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if key and _is_s2_key_target(target_url):
        headers["x-api-key"] = key
    if is_post:
        headers.setdefault("Content-Type", "application/json")
    return headers


def _parse_metadata_json(
    body: bytes,
    *,
    source: str,
    receipt: dict,
    allow_list: bool = False,
):
    try:
        data = json.loads(body.decode("utf-8"))
        if isinstance(data, list):
            if not allow_list:
                raise ValueError("Metadata response is not a successful object")
            return data
        if not isinstance(data, dict) or data.get("error") or data.get("errors"):
            raise ValueError("Metadata response is not a successful object")
        return data
    except (ValueError, UnicodeDecodeError) as error:
        receipt.update(parse_status="invalid", error_code="search_parse_failed")
        raise FrameworkError("search_parse_failed", source + " response is not valid metadata JSON") from error


def _get(
    url: str,
    timeout: float = 30,
    *,
    source: str,
    query: str,
    receipts: list,
    opener=None,
    transport=None,
    extra_headers: dict[str, str] | None = None,
    method: str = "GET",
    json_body: dict | None = None,
    allow_list: bool = False,
):
    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    if opener is not None:
        headers = _build_metadata_headers(url, extra_headers, is_post=(method.upper() == "POST" and body_bytes is not None))
        request = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
        try:
            try:
                response = opener(request, timeout=timeout)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                body = response.read()
                status = response.status if getattr(response, "status", None) is not None else response.getcode()
                received_time = datetime.now(timezone.utc)
                received = received_time.timestamp()
                receipt = {
                    "source": source,
                    "url": response.geturl(),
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
        except (urllib.error.URLError, TimeoutError, OSError) as error:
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
        if status != 200:
            receipt["error_code"] = "search_http_error"
            raise FrameworkError("search_http_error", f"{source} returned HTTP {status}")
        return _parse_metadata_json(body, source=source, receipt=receipt, allow_list=allow_list)

    active_transport = transport if transport is not None else httpx.HTTPTransport(
        trust_env=False,
        socket_options=tcp_keepalive_socket_options(),
    )
    current_url = url
    current_method = method.upper()
    current_body = body_bytes
    with httpx.Client(
        timeout=transport_timeout(timeout, max_read_seconds=None),
        follow_redirects=False,
        trust_env=False,
        transport=active_transport,
    ) as client:
        response = None
        try:
            for hop in range(6):
                hop_headers = _build_metadata_headers(
                    current_url,
                    extra_headers,
                    is_post=(current_method == "POST" and current_body is not None),
                )
                response = client.request(
                    current_method,
                    current_url,
                    headers=hop_headers,
                    content=current_body,
                )
                if response.status_code in {301, 302, 303, 307, 308} and response.headers.get("location"):
                    if hop == 5:
                        raise httpx.TooManyRedirects("Exceeded 5 redirects", request=response.request)
                    next_url = urllib.parse.urljoin(current_url, response.headers["location"])
                    if response.status_code in {301, 302, 303} and current_method == "POST":
                        current_method = "GET"
                        current_body = None
                    current_url = next_url
                    continue
                break
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            receipts.append({
                "source": source,
                "url": current_url,
                "query": query,
                "status_code": None,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "response_sha256": None,
                "response_bytes": 0,
                "error_code": "search_unavailable",
                "error_type": type(error).__name__,
            })
            raise FrameworkError("search_unavailable", source + " request failed: " + type(error).__name__) from error
    assert response is not None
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
    return _parse_metadata_json(body, source=source, receipt=receipt, allow_list=allow_list)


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
    extra_headers: dict[str, str] | None = None,
    method: str = "GET",
    json_body: dict | None = None,
    allow_list: bool = False,
):
    if opener is not None:
        return await asyncio.to_thread(
            _get,
            url,
            timeout,
            source=source,
            query=query,
            receipts=receipts,
            opener=opener,
            extra_headers=extra_headers,
            method=method,
            json_body=json_body,
            allow_list=allow_list,
        )
    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    owns_client = client is None
    if owns_client:
        active_transport = transport if transport is not None else httpx.AsyncHTTPTransport(
            trust_env=False, socket_options=tcp_keepalive_socket_options()
        )
        client = httpx.AsyncClient(
            timeout=transport_timeout(timeout, max_read_seconds=None),
            follow_redirects=False,
            trust_env=False,
            transport=active_transport,
        )
    try:
        current_url = url
        current_method = method.upper()
        current_body = body_bytes
        response = None
        try:
            for hop in range(6):
                hop_headers = _build_metadata_headers(
                    current_url,
                    extra_headers,
                    is_post=(current_method == "POST" and current_body is not None),
                )
                response = await client.request(
                    current_method,
                    current_url,
                    headers=hop_headers,
                    content=current_body,
                )
                if response.status_code in {301, 302, 303, 307, 308} and response.headers.get("location"):
                    if hop == 5:
                        raise httpx.TooManyRedirects("Exceeded 5 redirects", request=response.request)
                    next_url = urllib.parse.urljoin(current_url, response.headers["location"])
                    if response.status_code in {301, 302, 303} and current_method == "POST":
                        current_method = "GET"
                        current_body = None
                    current_url = next_url
                    continue
                break
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            receipts.append({
                "source": source,
                "url": current_url,
                "query": query,
                "status_code": None,
                "received_at": datetime.now(timezone.utc).isoformat(),
                "response_sha256": None,
                "response_bytes": 0,
                "error_code": "search_unavailable",
                "error_type": type(error).__name__,
            })
            raise FrameworkError("search_unavailable", source + " request failed: " + type(error).__name__) from error
        assert response is not None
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
        return _parse_metadata_json(body, source=source, receipt=receipt, allow_list=allow_list)
    finally:
        if owns_client:
            await client.aclose()


def _records(data, key):
    values = data.get(key) if isinstance(data, dict) else None
    if not isinstance(values, list):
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
    def __init__(
        self,
        *,
        timeout: float = 30,
        min_interval_seconds: float = 1.0,
        opener=None,
        transport=None,
        max_attempts: int = 3,
        max_retry_wait_seconds: float = SHORT_RETRY_WAIT_CAP_SECONDS,
        retry_backoff_seconds: float = 1.0,
    ):
        self.timeout, self.opener = timeout, opener
        self.min_interval_seconds = float(min_interval_seconds)
        self.transport = transport
        self.max_attempts = max(1, int(max_attempts))
        self.max_retry_wait_seconds = float(max_retry_wait_seconds)
        self.retry_backoff_seconds = float(retry_backoff_seconds)
        self.last_receipts: list[dict] = []

    def _request_headers(self) -> dict[str, str]:
        return {}

    def _fetch(
        self,
        url: str,
        query: str,
        *,
        receipts: list[dict] | None = None,
        method: str = "GET",
        json_body: dict | None = None,
        allow_list: bool = False,
    ):
        target_receipts = self.last_receipts if receipts is None else receipts
        extra_headers = self._request_headers()
        for attempt in range(self.max_attempts):
            try:
                if self.opener is None and self.min_interval_seconds > 0:
                    with _source_sync_lock(self.source):
                        slot_holder: list[tuple[bool, float, float | None]] = [(False, 0.0, None)]
                        token = _RESERVED_SLOT_HOLDER.set(slot_holder)
                        try:
                            if _throttle_source is _DEFAULT_THROTTLE_SOURCE:
                                wait, _ = _reserve_source_slot_with_target(
                                    self.source, self.min_interval_seconds
                                )
                                if wait > 0:
                                    time.sleep(wait)
                            else:
                                _throttle_source(self.source, self.min_interval_seconds)
                            return _get(
                                url,
                                self.timeout,
                                source=self.source,
                                query=query,
                                receipts=target_receipts,
                                opener=self.opener,
                                transport=self.transport,
                                extra_headers=extra_headers,
                                method=method,
                                json_body=json_body,
                                allow_list=allow_list,
                            )
                        except FrameworkError:
                            raise
                        except BaseException:
                            had_prev, prev_allowed, reserved_allowed = slot_holder[0]
                            if reserved_allowed is not None:
                                with _SOURCE_RATE_GUARD:
                                    current = _SOURCE_NEXT_ALLOWED.get(self.source)
                                    if current == reserved_allowed:
                                        if had_prev:
                                            _SOURCE_NEXT_ALLOWED[self.source] = prev_allowed
                                        else:
                                            _SOURCE_NEXT_ALLOWED.pop(self.source, None)
                            raise
                        finally:
                            _RESERVED_SLOT_HOLDER.reset(token)
                return _get(
                    url,
                    self.timeout,
                    source=self.source,
                    query=query,
                    receipts=target_receipts,
                    opener=self.opener,
                    transport=self.transport,
                    extra_headers=extra_headers,
                    method=method,
                    json_body=json_body,
                    allow_list=allow_list,
                )
            except FrameworkError as error:
                if error.code not in {"search_http_error", "search_unavailable"} or attempt + 1 >= self.max_attempts:
                    raise
                last = target_receipts[-1] if target_receipts else {}
                status = last.get("status_code")
                retry_after = last.get("retry_after_seconds") if status == 429 else None
                delay = _transient_retry_delay(
                    status,
                    retry_after,
                    attempt,
                    short_cap=self.max_retry_wait_seconds,
                    base_backoff=self.retry_backoff_seconds,
                )
                if delay is None:
                    raise
                if delay > 0:
                    time.sleep(delay)

    async def _afetch(
        self,
        url: str,
        query: str,
        *,
        client: httpx.AsyncClient | None = None,
        receipts: list[dict] | None = None,
        method: str = "GET",
        json_body: dict | None = None,
        allow_list: bool = False,
    ):
        target_receipts = self.last_receipts if receipts is None else receipts
        extra_headers = self._request_headers()
        for attempt in range(self.max_attempts):
            try:
                if self.min_interval_seconds > 0:
                    loop = asyncio.get_running_loop()
                    async with _source_async_lock(self.source, loop):
                        slot_holder: list[tuple[bool, float, float | None]] = [(False, 0.0, None)]
                        token = _RESERVED_SLOT_HOLDER.set(slot_holder)
                        try:
                            if _athrottle_source is _DEFAULT_ATHROTTLE_SOURCE:
                                wait, _ = _reserve_source_slot_with_target(
                                    self.source, self.min_interval_seconds
                                )
                                if wait > 0:
                                    await asyncio.sleep(wait)
                            else:
                                await _athrottle_source(self.source, self.min_interval_seconds)
                            return await _aget(
                                url,
                                self.timeout,
                                source=self.source,
                                query=query,
                                receipts=target_receipts,
                                opener=self.opener,
                                transport=self.transport,
                                client=client,
                                extra_headers=extra_headers,
                                method=method,
                                json_body=json_body,
                                allow_list=allow_list,
                            )
                        except FrameworkError:
                            raise
                        except BaseException:
                            had_prev, prev_allowed, reserved_allowed = slot_holder[0]
                            if reserved_allowed is not None:
                                with _SOURCE_RATE_GUARD:
                                    current = _SOURCE_NEXT_ALLOWED.get(self.source)
                                    if current == reserved_allowed:
                                        if had_prev:
                                            _SOURCE_NEXT_ALLOWED[self.source] = prev_allowed
                                        else:
                                            _SOURCE_NEXT_ALLOWED.pop(self.source, None)
                            raise
                        finally:
                            _RESERVED_SLOT_HOLDER.reset(token)
                return await _aget(
                    url,
                    self.timeout,
                    source=self.source,
                    query=query,
                    receipts=target_receipts,
                    opener=self.opener,
                    transport=self.transport,
                    client=client,
                    extra_headers=extra_headers,
                    method=method,
                    json_body=json_body,
                    allow_list=allow_list,
                )
            except FrameworkError as error:
                if error.code not in {"search_http_error", "search_unavailable"} or attempt + 1 >= self.max_attempts:
                    raise
                last = target_receipts[-1] if target_receipts else {}
                status = last.get("status_code")
                retry_after = last.get("retry_after_seconds") if status == 429 else None
                delay = _transient_retry_delay(
                    status,
                    retry_after,
                    attempt,
                    short_cap=self.max_retry_wait_seconds,
                    base_backoff=self.retry_backoff_seconds,
                )
                if delay is None:
                    raise
                if delay > 0:
                    await asyncio.sleep(delay)

    def clone(self, *, disabled_sources=None):
        del disabled_sources
        return type(self)(
            timeout=self.timeout,
            min_interval_seconds=self.min_interval_seconds,
            opener=self.opener,
            transport=self.transport,
            max_attempts=self.max_attempts,
            max_retry_wait_seconds=self.max_retry_wait_seconds,
            retry_backoff_seconds=self.retry_backoff_seconds,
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
        for receipt in self.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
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
        for receipt in self.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
        return works


class SemanticScholarClient(_MetadataClient):
    source = "semantic_scholar"
    FIELDS = "title,authors,year,url,abstract,externalIds,citationCount,openAccessPdf,publicationDate"

    def _build_url(self, query: str, max_results: int | None) -> str:
        params = urllib.parse.urlencode({"query": query, "limit": max_results or 5, "fields": self.FIELDS})
        return "https://api.semanticscholar.org/graph/v1/paper/search?" + params

    def _build_batch_url(self) -> str:
        params = urllib.parse.urlencode({"fields": self.FIELDS})
        return "https://api.semanticscholar.org/graph/v1/paper/batch?" + params

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        for idx, item in enumerate(_records(data, "data")):
            try:
                if not isinstance(item, dict):
                    raise ValueError("Metadata item is not an object")
                title = _title(item.get("title"))
                if exclude_title and exclude_title.casefold() in title.casefold():
                    continue
                authors = ", ".join(
                    name
                    for a in (item.get("authors") or [])
                    if isinstance(a, dict) and (name := str(a.get("name") or "").strip())
                )
                years = item.get("year")
                external = item.get("externalIds") or {}
                if not isinstance(external, dict):
                    raise ValueError("Invalid Semantic Scholar external identifiers")
                arxiv = external.get("ArXiv")
                url = str(item.get("url") or "")
                arxiv_str = ""
                if isinstance(arxiv, str) and re.fullmatch(
                    r"(?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z-]+(?:\.[A-Z]{2})?/[0-9]{7})(?:v[0-9]+)?",
                    arxiv,
                ):
                    arxiv_str = arxiv
                    url = "https://arxiv.org/abs/" + arxiv
                raw_cit = item.get("citationCount")
                citation_count = (
                    int(raw_cit)
                    if isinstance(raw_cit, int) and not isinstance(raw_cit, bool) and raw_cit >= 0
                    else None
                )
                oap = item.get("openAccessPdf")
                open_pdf_url = _normalize_pdf_url(oap.get("url")) if isinstance(oap, dict) else ""
                if not open_pdf_url and arxiv_str:
                    open_pdf_url = "https://arxiv.org/pdf/" + arxiv_str
                pub_date = _extract_iso_date(item.get("publicationDate"))
                doi = _normalize_doi(external.get("DOI") if isinstance(external.get("DOI"), str) else "")
                year_str = str(years) if years else (pub_date[:4] if pub_date else "")
                works.append(
                    WorkItem(
                        source=self.source,
                        external_id=str(item.get("paperId") or title),
                        title=title,
                        authors=authors,
                        year=year_str,
                        url=_normalize_work_url(url),
                        abstract=str(item.get("abstract") or ""),
                        citation_count=citation_count,
                        open_pdf_url=open_pdf_url,
                        publication_date=pub_date,
                        doi=doi,
                    )
                )
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                _LOGGER.warning("%s skipping malformed record at index %d: %s", self.source, idx, exc)
                continue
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

    def fetch_batch(self, paper_ids: Sequence[str], *, exclude_title: str | None = None) -> list[WorkItem]:
        self.last_receipts = []
        cleaned = [str(pid).strip() for pid in paper_ids if isinstance(pid, str) and pid.strip()]
        if not cleaned:
            return []
        works: list[WorkItem] = []
        url = self._build_batch_url()
        try:
            for start in range(0, len(cleaned), 500):
                chunk = cleaned[start:start + 500]
                payload = self._fetch(
                    url,
                    f"batch:{len(chunk)}",
                    method="POST",
                    json_body={"ids": chunk},
                    allow_list=True,
                )
                items = [item for item in payload if item is not None] if isinstance(payload, list) else _records(payload, "data")
                works.extend(self._parse({"data": items}, exclude_title=exclude_title))
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if self.last_receipts:
                self.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", self.source + " batch response has invalid metadata structure") from error
        for receipt in self.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
        return works

    async def afetch_batch(
        self,
        paper_ids: Sequence[str],
        *,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[WorkItem]:
        self.last_receipts = []
        cleaned = [str(pid).strip() for pid in paper_ids if isinstance(pid, str) and pid.strip()]
        if not cleaned:
            return []
        works: list[WorkItem] = []
        url = self._build_batch_url()
        try:
            for start in range(0, len(cleaned), 500):
                chunk = cleaned[start:start + 500]
                payload = await self._afetch(
                    url,
                    f"batch:{len(chunk)}",
                    client=client,
                    method="POST",
                    json_body={"ids": chunk},
                    allow_list=True,
                )
                items = [item for item in payload if item is not None] if isinstance(payload, list) else _records(payload, "data")
                works.extend(self._parse({"data": items}, exclude_title=exclude_title))
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if self.last_receipts:
                self.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", self.source + " batch response has invalid metadata structure") from error
        for receipt in self.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
        return works


class OpenAlexClient(_MetadataClient):
    source = "openalex"

    def __init__(
        self,
        *,
        timeout: float = 30,
        min_interval_seconds: float = 1.0,
        opener=None,
        transport=None,
        mailto: str | None = None,
        api_key: str | None = None,
        arxiv_client: ArxivSearchClient | None = None,
        max_attempts: int = 3,
        max_retry_wait_seconds: float = SHORT_RETRY_WAIT_CAP_SECONDS,
        retry_backoff_seconds: float = 1.0,
    ):
        super().__init__(
            timeout=timeout,
            min_interval_seconds=min_interval_seconds,
            opener=opener,
            transport=transport,
            max_attempts=max_attempts,
            max_retry_wait_seconds=max_retry_wait_seconds,
            retry_backoff_seconds=retry_backoff_seconds,
        )
        self.mailto = mailto
        self.api_key = api_key
        self.arxiv_client = arxiv_client

    def clone(self, *, disabled_sources=None):
        del disabled_sources
        return type(self)(
            timeout=self.timeout,
            min_interval_seconds=self.min_interval_seconds,
            opener=self.opener,
            transport=self.transport,
            mailto=self.mailto,
            api_key=self.api_key,
            arxiv_client=self.arxiv_client.clone() if self.arxiv_client is not None else None,
            max_attempts=self.max_attempts,
            max_retry_wait_seconds=self.max_retry_wait_seconds,
            retry_backoff_seconds=self.retry_backoff_seconds,
        )

    def _resolved_mailto(self) -> str:
        return (self.mailto if self.mailto is not None else os.environ.get("OPENALEX_MAILTO", "")).strip()

    def _resolved_api_key(self) -> str:
        return (self.api_key if self.api_key is not None else os.environ.get("OPENALEX_API_KEY", "")).strip()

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

    def _build_url(self, query: str, max_results: int | None, *, extra_params: dict | None = None) -> str:
        q_params: dict[str, object] = (
            dict(extra_params)
            if extra_params is not None
            else {"search": query, "per-page": max_results or 5}
        )
        mailto = self._resolved_mailto()
        if mailto:
            q_params["mailto"] = mailto
        api_key = self._resolved_api_key()
        if api_key:
            q_params["api_key"] = api_key
        return "https://api.openalex.org/works?" + urllib.parse.urlencode(q_params)

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        for idx, item in enumerate(_records(data, "results")):
            try:
                if not isinstance(item, dict):
                    raise ValueError("Metadata item is not an object")
                title = _title(item.get("title"))
                if exclude_title and exclude_title.casefold() in title.casefold():
                    continue
                authors = ", ".join(
                    name
                    for a in (item.get("authorships") or [])
                    if isinstance(a, dict) and isinstance(a.get("author"), dict)
                    and (name := str(a["author"].get("display_name") or "").strip())
                )
                locations = item.get("best_oa_location")
                if not isinstance(locations, dict):
                    locations = item.get("primary_location")
                if not isinstance(locations, dict):
                    locations = {}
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
                raw_cit = item.get("cited_by_count")
                citation_count = (
                    int(raw_cit)
                    if isinstance(raw_cit, int) and not isinstance(raw_cit, bool) and raw_cit >= 0
                    else None
                )
                open_pdf_url = _normalize_pdf_url(pdf_url)
                if not open_pdf_url and arxiv_id:
                    open_pdf_url = "https://arxiv.org/pdf/" + arxiv_id
                pub_date = _extract_iso_date(item.get("publication_date"))
                doi = _normalize_doi(item.get("doi") or ids.get("doi"))
                year_str = str(item.get("publication_year") or "") or (pub_date[:4] if pub_date else "")
                works.append(
                    WorkItem(
                        source=self.source,
                        external_id=str(item.get("id") or title),
                        title=title,
                        authors=authors,
                        year=year_str,
                        url=_normalize_work_url(url),
                        abstract=self._abstract(item.get("abstract_inverted_index")),
                        citation_count=citation_count,
                        open_pdf_url=open_pdf_url,
                        publication_date=pub_date,
                        doi=doi,
                    )
                )
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                _LOGGER.warning("%s skipping malformed record at index %d: %s", self.source, idx, exc)
                continue
        return works

    @staticmethod
    def _backfill_from_arxiv(works: list[WorkItem], arxiv_work: WorkItem | None) -> list[WorkItem]:
        if arxiv_work is None:
            return works
        enriched: list[WorkItem] = []
        for item in works:
            enriched.append(
                item.model_copy(
                    update={
                        "abstract": item.abstract or arxiv_work.abstract,
                        "authors": item.authors or arxiv_work.authors,
                        "year": item.year or arxiv_work.year,
                        "publication_date": item.publication_date or arxiv_work.publication_date,
                        "open_pdf_url": item.open_pdf_url or arxiv_work.open_pdf_url,
                        "doi": item.doi or arxiv_work.doi,
                    }
                )
            )
        return enriched

    def _resolve_arxiv_work_sync(self, query: str) -> WorkItem | None:
        client = self.arxiv_client
        if client is None and self.opener is None and self.transport is None:
            client = ArxivSearchClient(timeout=self.timeout)
        if client is None:
            return None
        try:
            works = client.search(query, max_results=1)
            return works[0] if works else None
        except Exception:
            return None

    async def _resolve_arxiv_work_async(self, query: str) -> WorkItem | None:
        client = self.arxiv_client
        if client is None and self.opener is None and self.transport is None:
            client = ArxivSearchClient(timeout=self.timeout)
        if client is None:
            return None
        try:
            works = await client.asearch(query, max_results=1)
            return works[0] if works else None
        except Exception:
            return None

    def _search_arxiv_cascade(
        self,
        query: str,
        arxiv_id: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        arxiv_work: WorkItem | None = None,
        skip_arxiv_lookup: bool = False,
    ) -> list[WorkItem]:
        if arxiv_work is None and not skip_arxiv_lookup:
            arxiv_work = self._resolve_arxiv_work_sync(query)
        base_id = _base_arxiv_id(arxiv_id)
        doi_filter = f"doi:10.48550/arXiv.{base_id}"
        url = self._build_url(
            query,
            max_results,
            extra_params={"filter": doi_filter, "per-page": max_results or 5},
        )
        data = self._fetch(url, doi_filter)
        works = self._parse(data, exclude_title=exclude_title)
        if not works and arxiv_work is not None and arxiv_work.title:
            title_url = self._build_url(arxiv_work.title, max_results)
            data = self._fetch(title_url, arxiv_work.title)
            works = self._parse(data, exclude_title=exclude_title)
        return self._backfill_from_arxiv(works, arxiv_work)

    async def _asearch_arxiv_cascade(
        self,
        query: str,
        arxiv_id: str,
        *,
        max_results: int | None = None,
        exclude_title: str | None = None,
        client: httpx.AsyncClient | None = None,
        arxiv_work: WorkItem | None = None,
        skip_arxiv_lookup: bool = False,
    ) -> list[WorkItem]:
        if arxiv_work is None and not skip_arxiv_lookup:
            arxiv_work = await self._resolve_arxiv_work_async(query)
        base_id = _base_arxiv_id(arxiv_id)
        doi_filter = f"doi:10.48550/arXiv.{base_id}"
        url = self._build_url(
            query,
            max_results,
            extra_params={"filter": doi_filter, "per-page": max_results or 5},
        )
        data = await self._afetch(url, doi_filter, client=client)
        works = self._parse(data, exclude_title=exclude_title)
        if not works and arxiv_work is not None and arxiv_work.title:
            title_url = self._build_url(arxiv_work.title, max_results)
            data = await self._afetch(title_url, arxiv_work.title, client=client)
            works = self._parse(data, exclude_title=exclude_title)
        return self._backfill_from_arxiv(works, arxiv_work)

    def _search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        arxiv_id = _extract_arxiv_query_id(query)
        if arxiv_id:
            return self._search_arxiv_cascade(query, arxiv_id, max_results=max_results, exclude_title=exclude_title)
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
        arxiv_id = _extract_arxiv_query_id(query)
        if arxiv_id:
            return await self._asearch_arxiv_cascade(
                query,
                arxiv_id,
                max_results=max_results,
                exclude_title=exclude_title,
                client=client,
            )
        data = await self._afetch(self._build_url(query, max_results), query, client=client)
        return self._parse(data, exclude_title=exclude_title)


class CrossrefClient(_MetadataClient):
    source = "crossref"

    def __init__(
        self,
        *,
        timeout: float = 30,
        min_interval_seconds: float = 1.0,
        opener=None,
        transport=None,
        mailto: str | None = None,
        max_attempts: int = 3,
        max_retry_wait_seconds: float = SHORT_RETRY_WAIT_CAP_SECONDS,
        retry_backoff_seconds: float = 1.0,
    ):
        super().__init__(
            timeout=timeout,
            min_interval_seconds=min_interval_seconds,
            opener=opener,
            transport=transport,
            max_attempts=max_attempts,
            max_retry_wait_seconds=max_retry_wait_seconds,
            retry_backoff_seconds=retry_backoff_seconds,
        )
        self.mailto = mailto

    def clone(self, *, disabled_sources=None):
        del disabled_sources
        return type(self)(
            timeout=self.timeout,
            min_interval_seconds=self.min_interval_seconds,
            opener=self.opener,
            transport=self.transport,
            mailto=self.mailto,
            max_attempts=self.max_attempts,
            max_retry_wait_seconds=self.max_retry_wait_seconds,
            retry_backoff_seconds=self.retry_backoff_seconds,
        )

    def _resolved_mailto(self) -> str:
        if self.mailto is not None:
            return self.mailto.strip()
        return (os.environ.get("CROSSREF_MAILTO") or os.environ.get("OPENALEX_MAILTO") or "").strip()

    def _request_headers(self) -> dict[str, str]:
        mailto = self._resolved_mailto()
        if mailto:
            return {"User-Agent": f"E-DARA-scout/0.1 (mailto:{mailto})"}
        return {}

    def _build_url(self, query: str, max_results: int | None) -> str:
        q_params: dict[str, object] = {"query": query, "rows": max_results or 5}
        mailto = self._resolved_mailto()
        if mailto:
            q_params["mailto"] = mailto
        return "https://api.crossref.org/works?" + urllib.parse.urlencode(q_params)

    @staticmethod
    def _extract_dates(item: dict) -> tuple[str, str]:
        issued = item.get("issued")
        if not isinstance(issued, dict):
            return "", ""
        parts_outer = issued.get("date-parts")
        if not isinstance(parts_outer, list) or not parts_outer:
            return "", ""
        parts = parts_outer[0]
        if not isinstance(parts, list) or not parts:
            return "", ""
        try:
            year_num = int(parts[0])
        except (TypeError, ValueError):
            return "", ""
        year_str = str(year_num)
        if len(parts) >= 3:
            try:
                month_num, day_num = int(parts[1]), int(parts[2])
                pub = f"{year_num:04d}-{month_num:02d}-{day_num:02d}"
                date.fromisoformat(pub)
                return year_str, pub
            except (TypeError, ValueError):
                pass
        if len(parts) >= 2:
            try:
                month_num = int(parts[1])
                if 1 <= month_num <= 12:
                    return year_str, f"{year_num:04d}-{month_num:02d}"
            except (TypeError, ValueError):
                pass
        return year_str, ""

    def _parse(self, data: dict, *, exclude_title: str | None = None) -> list[WorkItem]:
        if data.get("status") != "ok":
            raise ValueError("Crossref did not return a successful metadata response")
        works = []
        for idx, item in enumerate(_records(data.get("message"), "items")):
            try:
                if not isinstance(item, dict):
                    raise ValueError("Metadata item is not an object")
                titles = item.get("title") or []
                if not isinstance(titles, list):
                    raise ValueError("Invalid Crossref title array")
                title = _title(titles[0] if titles else None)
                if exclude_title and exclude_title.casefold() in title.casefold():
                    continue
                authors = ", ".join(
                    name
                    for a in (item.get("author") or [])
                    if isinstance(a, dict)
                    and (name := f"{str(a.get('given') or '').strip()} {str(a.get('family') or '').strip()}".strip())
                )
                abstract = re.sub(r"<[^>]+>", " ", str(item.get("abstract") or ""))
                doi_str = str(item.get("DOI") or "")
                raw_url = str(item.get("URL") or "")
                arxiv_id = _extract_arxiv_id(doi_str) or _extract_arxiv_id(raw_url)
                chosen_url = ("https://arxiv.org/abs/" + arxiv_id) if arxiv_id else raw_url
                open_pdf_url = ("https://arxiv.org/pdf/" + arxiv_id) if arxiv_id else ""
                if isinstance(item.get("link"), list):
                    for link in item["link"]:
                        if not isinstance(link, dict):
                            continue
                        l_url = str(link.get("URL") or "").strip()
                        l_ct = str(link.get("content-type") or "").strip().lower()
                        l_arxiv = _extract_arxiv_id(l_url)
                        if l_arxiv and not arxiv_id:
                            chosen_url = "https://arxiv.org/abs/" + l_arxiv
                            if not open_pdf_url:
                                open_pdf_url = "https://arxiv.org/pdf/" + l_arxiv
                            break
                        if l_url.lower().startswith("https://") and (l_ct == "application/pdf" or l_url.lower().endswith(".pdf")):
                            if not arxiv_id:
                                chosen_url = l_url
                            if not open_pdf_url:
                                open_pdf_url = _normalize_pdf_url(l_url)
                            break
                year_str, pub_date = self._extract_dates(item)
                raw_cit = item.get("is-referenced-by-count")
                citation_count = (
                    int(raw_cit)
                    if isinstance(raw_cit, int) and not isinstance(raw_cit, bool) and raw_cit >= 0
                    else None
                )
                works.append(
                    WorkItem(
                        source=self.source,
                        external_id=str(doi_str or title),
                        title=title,
                        authors=authors,
                        year=year_str,
                        url=_normalize_work_url(chosen_url),
                        abstract=" ".join(abstract.split()),
                        citation_count=citation_count,
                        open_pdf_url=open_pdf_url,
                        publication_date=pub_date,
                        doi=_normalize_doi(doi_str),
                    )
                )
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                _LOGGER.warning("%s skipping malformed record at index %d: %s", self.source, idx, exc)
                continue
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
    def __init__(
        self,
        clients,
        *,
        disabled_sources=(),
        _disabled_lock: threading.RLock | None = None,
        _shared_disabled_sources: set[str] | None = None,
    ):
        self.clients = list(clients)
        self.source = "multi"
        self._disabled_lock = _disabled_lock if _disabled_lock is not None else threading.RLock()
        self.disabled_sources = (
            _shared_disabled_sources if _shared_disabled_sources is not None else set(disabled_sources)
        )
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
                    max_attempts=client.max_attempts,
                    max_retry_wait_seconds=client.max_retry_wait_seconds,
                    retry_backoff_seconds=client.retry_backoff_seconds,
                    _coordinator=client._coordinator,
                ))
            else:
                cloned.append(client)
        if disabled_sources is None:
            return type(self)(
                cloned,
                _disabled_lock=self._disabled_lock,
                _shared_disabled_sources=self.disabled_sources,
            )
        return type(self)(cloned, disabled_sources=disabled_sources)

    def _is_disabled(self, source: str) -> bool:
        with self._disabled_lock:
            return source in self.disabled_sources

    @staticmethod
    def _should_circuit_break(result: dict) -> bool:
        if result.get("status") == "done":
            return False
        receipts = result.get("transport_receipts") or []
        if any(r.get("status_code") == 429 for r in receipts):
            return True
        if result.get("error_code") in {"search_http_error", "search_unavailable"} and any(
            r.get("status_code") in TRANSIENT_HTTP_STATUSES or r.get("status_code") is None
            for r in receipts
        ):
            return True
        return False

    def _maybe_disable(self, source: str, result: dict) -> None:
        if self._should_circuit_break(result):
            with self._disabled_lock:
                self.disabled_sources.add(source)

    @staticmethod
    def _run_openalex_with_arxiv_sync(
        client: OpenAlexClient,
        query: str,
        arxiv_id: str,
        *,
        max_results: int | None,
        exclude_title: str | None,
        arxiv_work: WorkItem | None,
    ) -> list[WorkItem]:
        client.last_receipts = []
        try:
            works = client._search_arxiv_cascade(
                query,
                arxiv_id,
                max_results=max_results,
                exclude_title=exclude_title,
                arxiv_work=arxiv_work,
                skip_arxiv_lookup=True,
            )
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if client.last_receipts:
                client.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", client.source + " response has invalid metadata structure") from error
        for receipt in client.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
        return works

    @staticmethod
    async def _run_openalex_with_arxiv_async(
        client: OpenAlexClient,
        query: str,
        arxiv_id: str,
        *,
        max_results: int | None,
        exclude_title: str | None,
        arxiv_work: WorkItem | None,
    ) -> list[WorkItem]:
        client.last_receipts = []
        try:
            works = await client._asearch_arxiv_cascade(
                query,
                arxiv_id,
                max_results=max_results,
                exclude_title=exclude_title,
                arxiv_work=arxiv_work,
                skip_arxiv_lookup=True,
            )
        except FrameworkError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            if client.last_receipts:
                client.last_receipts[-1].update(parse_status="invalid", error_code="search_parse_failed")
            raise FrameworkError("search_parse_failed", client.source + " response has invalid metadata structure") from error
        for receipt in client.last_receipts:
            if receipt.get("status_code") == 200 and "parse_status" not in receipt:
                receipt["parse_status"] = "valid_metadata"
        return works

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        errors = []
        self.last_receipts, self.source_results, self.errors = [], [], []
        arxiv_query_id = _extract_arxiv_query_id(query)
        has_arxiv_first = (
            arxiv_query_id is not None
            and any(
                isinstance(c, ArxivSearchClient) and not self._is_disabled(c.source)
                for c in self.clients
            )
        )
        skip_arxiv_for_oa = (
            arxiv_query_id is not None
            and (
                any(isinstance(c, ArxivSearchClient) for c in self.clients)
                or self._is_disabled("arxiv")
            )
        )
        # Execute arXiv before OpenAlex when an arXiv ID query is detected, while
        # preserving original self.clients order in self.source_results.
        order = list(range(len(self.clients)))
        if has_arxiv_first:
            arxiv_idxs = [i for i, c in enumerate(self.clients) if isinstance(c, ArxivSearchClient)]
            other_idxs = [i for i in order if i not in set(arxiv_idxs)]
            order = arxiv_idxs + other_idxs

        resolved_arxiv_work: WorkItem | None = None
        per_idx_works: dict[int, list[WorkItem]] = {}
        per_idx_results: dict[int, dict] = {}
        per_idx_error: dict[int, dict] = {}

        for idx in order:
            client = self.clients[idx]
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            result = {
                "source": source,
                "provider": type(client).__module__ + "." + type(client).__qualname__,
                "works": [],
                "transport_receipts": [],
            }
            if self._is_disabled(source):
                result.update(
                    status="unavailable",
                    error_code="search_source_disabled",
                    error="Source is unavailable under the current resource state",
                )
                per_idx_results[idx] = result
                per_idx_error[idx] = {"source": source, "error_code": result["error_code"], "error": result["error"]}
                continue
            try:
                if skip_arxiv_for_oa and arxiv_query_id and isinstance(client, OpenAlexClient):
                    selected = self._run_openalex_with_arxiv_sync(
                        client,
                        query,
                        arxiv_query_id,
                        max_results=max_results,
                        exclude_title=exclude_title,
                        arxiv_work=resolved_arxiv_work,
                    )
                else:
                    selected = client.search(query, max_results=max_results, exclude_title=exclude_title)
                if isinstance(client, ArxivSearchClient) and selected and resolved_arxiv_work is None:
                    resolved_arxiv_work = selected[0]
                per_idx_works[idx] = selected
                result.update(status="done", works=[item.model_dump(mode="json") for item in selected])
            except Exception as error:
                from ..policy.entrypoints import raise_if_control
                raise_if_control(error)
                result.update(status="failed", error_code=getattr(error, "code", "search_failed"), error=str(error))
                per_idx_error[idx] = {"source": source, "error_code": result["error_code"], "error": result["error"]}
            result["transport_receipts"] = deepcopy(getattr(client, "last_receipts", []))
            self._maybe_disable(source, result)
            per_idx_results[idx] = result

        for idx in range(len(self.clients)):
            result = per_idx_results[idx]
            works.extend(per_idx_works.get(idx, ()))
            self.last_receipts.extend(result["transport_receipts"])
            self.source_results.append(result)
            if idx in per_idx_error:
                errors.append(per_idx_error[idx])
        self.errors = errors
        return works

    async def asearch(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        works: list[WorkItem] = []
        errors: list[dict] = []
        self.last_receipts, self.source_results, self.errors = [], [], []
        arxiv_query_id = _extract_arxiv_query_id(query)
        has_arxiv_and_openalex = (
            arxiv_query_id is not None
            and any(isinstance(c, ArxivSearchClient) and not self._is_disabled(c.source) for c in self.clients)
            and any(isinstance(c, OpenAlexClient) and not self._is_disabled(c.source) for c in self.clients)
        )
        skip_arxiv_for_oa = (
            arxiv_query_id is not None
            and (
                any(isinstance(c, ArxivSearchClient) for c in self.clients)
                or self._is_disabled("arxiv")
            )
        )

        outcome_map: dict[int, object] = {}
        batch1_indices: list[int] = []
        batch1_coros = []
        oa_indices: list[int] = []
        for idx, client in enumerate(self.clients):
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            if self._is_disabled(source):
                continue
            if has_arxiv_and_openalex and isinstance(client, OpenAlexClient):
                oa_indices.append(idx)
                continue
            batch1_indices.append(idx)
            if skip_arxiv_for_oa and arxiv_query_id is not None and isinstance(client, OpenAlexClient):
                batch1_coros.append(
                    self._run_openalex_with_arxiv_async(
                        client,
                        query,
                        arxiv_query_id,
                        max_results=max_results,
                        exclude_title=exclude_title,
                        arxiv_work=None,
                    )
                )
            elif hasattr(client, "asearch"):
                batch1_coros.append(client.asearch(query, max_results=max_results, exclude_title=exclude_title))
            else:
                batch1_coros.append(asyncio.to_thread(client.search, query, max_results=max_results, exclude_title=exclude_title))

        batch1_outcomes = await asyncio.gather(*batch1_coros, return_exceptions=True) if batch1_coros else []
        for idx, out in zip(batch1_indices, batch1_outcomes):
            outcome_map[idx] = out

        if oa_indices and arxiv_query_id is not None:
            resolved_arxiv_work: WorkItem | None = None
            for idx in batch1_indices:
                if isinstance(self.clients[idx], ArxivSearchClient):
                    out = outcome_map.get(idx)
                    if isinstance(out, list) and out:
                        resolved_arxiv_work = out[0]
                        break
            oa_coros = [
                self._run_openalex_with_arxiv_async(
                    self.clients[idx],
                    query,
                    arxiv_query_id,
                    max_results=max_results,
                    exclude_title=exclude_title,
                    arxiv_work=resolved_arxiv_work,
                )
                for idx in oa_indices
            ]
            oa_outcomes = await asyncio.gather(*oa_coros, return_exceptions=True)
            for idx, out in zip(oa_indices, oa_outcomes):
                outcome_map[idx] = out

        for idx, client in enumerate(self.clients):
            source = getattr(client, "source", "arxiv" if isinstance(client, ArxivSearchClient) else type(client).__name__)
            result = {
                "source": source,
                "provider": type(client).__module__ + "." + type(client).__qualname__,
                "works": [],
                "transport_receipts": [],
            }
            if idx not in outcome_map:
                result.update(
                    status="unavailable",
                    error_code="search_source_disabled",
                    error="Source is unavailable under the current resource state",
                )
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
            self._maybe_disable(source, result)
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
