from __future__ import annotations

import json

import os

import logging

import threading

import time

import urllib.error

import urllib.parse

import urllib.request
import email.utils

from dataclasses import dataclass, field

from pathlib import Path

from edara.errors import ArtifactValidationError, SearchAPIError

from edara.network_cache import NetworkCache, request_fingerprint

from edara.network_policy import NetworkOperation, NetworkPolicy, NetworkMode, load_network_policy, resolve_proxy_route

from edara.search.arxiv_fulltext import ArxivPdfArtifact, ArxivPdfError, DEFAULT_PDF_MAX_BYTES, MAX_PDF_BYTES, canonicalize_arxiv_pdf_url, fetch_arxiv_pdf as _fetch_arxiv_pdf, normalize_arxiv_id

from edara.search.openalex_fulltext import OpenAlexOaPdfArtifact, fetch_openalex_oa_pdf as _fetch_openalex_oa_pdf
from edara.search.providers import provider_config, validate_provider_names
from edara.search.provider_health import ProviderHealthJournal
from edara.search.literature_index import LiteratureIndex

logger = logging.getLogger(__name__)

_SAFE_SEARCH_CATEGORIES = frozenset(
    {
        "cache_invalid",
        "cache_miss",
        "cache_stale",
        "policy_denied",
        "provider_error",
        "authentication_required",
        "provider_forbidden",
        "rate_limited",
        "provider_server_error",
        "proxy_auth_error",
        "proxy_error",
        "timeout",
        "provider_quarantined",
        "provider_circuit_open",
    }
)

def _safe_error_category(error: Exception) -> str:
    category = getattr(error, "category", None)
    if isinstance(category, str) and category in _SAFE_SEARCH_CATEGORIES:
        return category
    message = str(error)
    for safe_category in _SAFE_SEARCH_CATEGORIES:
        if message == safe_category or message.endswith(f": {safe_category}"):
            return safe_category
    for code, category in ((401, "authentication_required"), (403, "provider_forbidden"),
                           (429, "rate_limited"), (503, "provider_server_error")):
        if f"HTTP {code}" in message or f"http {code}" in message:
            return category
    if isinstance(error, urllib.error.HTTPError):
        return {401: 'authentication_required', 403: 'provider_forbidden', 407: 'proxy_auth_error',
                429: 'rate_limited'}.get(error.code, 'provider_server_error' if error.code >= 500 else 'provider_error')
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, urllib.error.URLError) and isinstance(
        error.reason, TimeoutError
    ):
        return "timeout"
    return "provider_error"


def _retry_after_seconds(error: urllib.error.HTTPError, *, default: float) -> float:
    """Return a bounded provider cooldown from Retry-After.

    Providers may return either seconds or an HTTP date.  A malformed or
    missing header falls back to the caller's exponential delay.  The bound
    keeps one search request from sleeping indefinitely; the resulting
    rate-limited state is still persisted in the receipt for a later run.
    """
    raw = error.headers.get("Retry-After", "") if error.headers else ""
    seconds: float | None = None
    try:
        if raw.strip():
            seconds = float(raw.strip())
    except (TypeError, ValueError):
        seconds = None
    if seconds is None and raw:
        try:
            seconds = max(0.0, email.utils.parsedate_to_datetime(raw).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            seconds = None
    if seconds is None:
        seconds = default
    return max(0.0, min(float(seconds), 120.0))

_rate_lock = threading.Lock()

_shared_last_request = 0.0
# Kept as a compatibility/reset hook for existing callers and fixtures.  New
# scheduling state lives on each SearchAdapter instance below.
_provider_next_request: dict[str, float] = {}

_provider_call_locks = {
    # Stage 0 checks its circuit while holding this lock, then delegates to
    # provider methods that also hold it.
    "openalex": threading.RLock(),
    "crossref": threading.RLock(),
    "semantic_scholar": threading.RLock(),
}

@dataclass
class SearchPaper:
    """搜索结果中的论文"""

    arxiv_id: str = ""
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: int = 0
    venue: str = ""
    abstract: str = ""
    citation_count: int = 0
    provider: str = ""
    provider_record_id: str = ""
    abs_url: str = ""
    pdf_url: str = ""
    license_uri: str | None = None
    doi: str = ""
    published_date: str = ""
    updated_date: str = ""
    provider_rank: int = 0
    raw_response_sha256: str = ""
    retrieval_backend: str = "native"

@dataclass
class CitationEntry:
    """引用条目"""

    paper: SearchPaper = field(default_factory=SearchPaper)
    contexts: list[str] = field(default_factory=list)  # 引用上下文
    intents: list[str] = field(default_factory=list)  # 引用意图

def _parse_arxiv_feed(raw: str) -> list[SearchPaper]:
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise SearchAPIError("arxiv_feed_invalid") from error
    namespace = {
        "atom": "http://www.w3.org/2005/Atom",
        "arxiv": "http://arxiv.org/schemas/atom",
    }
    papers = []
    for entry in root.findall("atom:entry", namespace):
        title_element = entry.find("atom:title", namespace)
        title = (
            (title_element.text or "").strip().replace("\n", " ")
            if title_element is not None
            else ""
        )
        id_element = entry.find("atom:id", namespace)
        entry_url = (id_element.text or "").strip() if id_element is not None else ""
        arxiv_id = _arxiv_id_from_abs_url(entry_url)
        authors = []
        for author_element in entry.findall("atom:author", namespace):
            name_element = author_element.find("atom:name", namespace)
            if name_element is not None and name_element.text:
                authors.append(name_element.text.strip())
        published = entry.find("atom:published", namespace)
        published_date = (published.text or "").strip() if published is not None else ""
        try:
            year = int(published_date[:4]) if published_date else 0
        except ValueError:
            year = 0
        updated = entry.find("atom:updated", namespace)
        updated_date = (updated.text or "").strip() if updated is not None else ""
        summary = entry.find("atom:summary", namespace)
        abstract = (summary.text or "").strip() if summary is not None else ""
        abs_url = _canonical_arxiv_abs_url(arxiv_id, entry_url)
        pdf_url = ""
        for link in entry.findall("atom:link", namespace):
            href = str(link.attrib.get("href", "") or "").strip()
            relation = str(link.attrib.get("rel", "") or "").casefold()
            media_type = str(link.attrib.get("type", "") or "").casefold()
            title_attribute = str(link.attrib.get("title", "") or "").casefold()
            if relation == "alternate" and not abs_url:
                abs_url = _canonical_arxiv_abs_url(arxiv_id, href)
            if media_type == "application/pdf" or title_attribute == "pdf":
                pdf_url = _canonical_arxiv_feed_pdf_url(arxiv_id, href)
        license_element = entry.find("arxiv:license", namespace)
        license_uri = (
            (license_element.text or "").strip()
            if license_element is not None and license_element.text
            else None
        )
        doi_element = entry.find("arxiv:doi", namespace)
        doi = (
            (doi_element.text or "").strip()
            if doi_element is not None and doi_element.text
            else ""
        )
        papers.append(
            SearchPaper(
                arxiv_id=arxiv_id,
                title=title,
                authors=authors,
                year=year,
                venue="arXiv",
                abstract=abstract,
                provider="arxiv",
                provider_record_id=arxiv_id,
                abs_url=abs_url,
                pdf_url=pdf_url,
                license_uri=license_uri,
                doi=doi,
                published_date=published_date,
                updated_date=updated_date,
            )
        )
    return papers

def _arxiv_id_from_abs_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.hostname is None
            or parsed.hostname.casefold() != "arxiv.org"
            or not parsed.path.startswith("/abs/")
            or parsed.query
            or parsed.fragment
        ):
            return ""
        return normalize_arxiv_id(parsed.path[len("/abs/") :])
    except (ArxivPdfError, TypeError, ValueError):
        return ""

def _canonical_arxiv_abs_url(arxiv_id: str, candidate: str) -> str:
    if not arxiv_id:
        return ""
    try:
        parsed = urllib.parse.urlsplit(candidate)
        candidate_id = _arxiv_id_from_abs_url(candidate)
    except (TypeError, ValueError):
        return ""
    if candidate_id != arxiv_id or parsed.scheme.casefold() not in {"http", "https"}:
        return ""
    return f"https://arxiv.org/abs/{arxiv_id}"

def _canonical_arxiv_feed_pdf_url(arxiv_id: str, candidate: str) -> str:
    if not arxiv_id:
        return ""
    try:
        parsed = urllib.parse.urlsplit(candidate)
        if parsed.scheme.casefold() not in {"http", "https"}:
            return ""
        secure_candidate = urllib.parse.urlunsplit(
            ("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment)
        )
        return canonicalize_arxiv_pdf_url(arxiv_id, secure_candidate)
    except (ArxivPdfError, TypeError, ValueError):
        return ""

def _openalex_abstract(inverted_index) -> str:
    if not isinstance(inverted_index, dict):
        return ""
    positioned = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for position in positions:
            if isinstance(position, int) and not isinstance(position, bool):
                positioned.append((position, word))
    return " ".join(word for _, word in sorted(positioned))

def _openalex_arxiv_id(ids) -> str:
    if not isinstance(ids, dict):
        return ""
    value = ids.get("arxiv", "")
    if not isinstance(value, str) or not value:
        return ""
    try:
        return _arxiv_id_from_abs_url(value)
    except (ArxivPdfError, TypeError, ValueError):
        return ""

def _openalex_direct_pdf(item: object) -> tuple[str, str | None]:
    """Return only an OpenAlex record's declared direct OA PDF location."""

    if not isinstance(item, dict):
        return "", None
    locations = [item.get("best_oa_location"), *(item.get("locations") or [])]
    for location in locations:
        if not isinstance(location, dict):
            continue
        pdf_url = location.get("pdf_url")
        if isinstance(pdf_url, str) and pdf_url.strip():
            try:
                parsed = urllib.parse.urlsplit(pdf_url.strip())
            except ValueError:
                continue
            if (parsed.scheme.casefold() != "https" or not parsed.hostname
                    or parsed.username or parsed.password or parsed.fragment):
                continue
            license_uri = location.get("license")
            return pdf_url.strip(), (
                license_uri.strip()
                if isinstance(license_uri, str) and license_uri.strip()
                else None
            )
    return "", None

def compile_agent_search(provider: str, query: str) -> str:
    """Compile plain terms / quoted phrases without changing the research concepts.

    arXiv requires an explicit field for each term; OpenAlex receives its plain
    search expression. No stop-word removal or silent query truncation occurs.
    """
    import shlex
    try:
        terms = shlex.split(query)
    except ValueError as error:
        raise SearchAPIError("invalid_search_expression") from error
    if not terms:
        raise SearchAPIError("empty_search_expression")
    if provider == 'arxiv':
        return ' AND '.join('all:"' + term.replace('\\', '\\\\').replace('"', '\\"') + '"' for term in terms)
    return query


class SearchAdapter:
    """文献搜索适配器"""

    ARXIV_BASE = "https://export.arxiv.org/api/query"
    OPENALEX_BASE = "https://api.openalex.org/works"

    def __init__(
        self,
        proxy: str | None = None,
        rate_limit_delay: float = 1.0,
        *,
        stage0_primary_min_results: int = 3,
        openalex_enabled: bool = False,
        stage0_openalex_supplement: bool = False,
        arxiv_pdf_max_bytes: int = DEFAULT_PDF_MAX_BYTES,
        network_policy: NetworkPolicy | None = None,
        network_cache: NetworkCache | None = None,
        literature_index: LiteratureIndex | None = None,
        request_transport=None,
        sources: tuple[str, ...] | list[str] = ("arxiv", "openalex"),
        provider_settings: dict[str, object] | None = None,
    ):
        self.proxy = proxy
        self.rate_limit_delay = rate_limit_delay
        if (
            isinstance(stage0_primary_min_results, bool)
            or not isinstance(stage0_primary_min_results, int)
            or not 1 <= stage0_primary_min_results <= 20
        ):
            raise SearchAPIError("stage0_primary_min_results_invalid")
        if not isinstance(openalex_enabled, bool):
            raise SearchAPIError("openalex_enabled_invalid")
        if not isinstance(stage0_openalex_supplement, bool):
            raise SearchAPIError("stage0_openalex_supplement_invalid")
        if (
            isinstance(arxiv_pdf_max_bytes, bool)
            or not isinstance(arxiv_pdf_max_bytes, int)
            or not 1 <= arxiv_pdf_max_bytes <= MAX_PDF_BYTES
        ):
            raise SearchAPIError("arxiv_pdf_max_bytes_invalid")
        self.stage0_primary_min_results = stage0_primary_min_results
        self.openalex_enabled = openalex_enabled
        self.stage0_openalex_supplement = stage0_openalex_supplement
        try:
            self.sources = validate_provider_names(sources)
        except ValueError as error:
            raise SearchAPIError(str(error)) from error
        try:
            self.provider_settings = provider_config(provider_settings)
        except ValueError as error:
            raise SearchAPIError(str(error)) from error
        self.arxiv_pdf_max_bytes = arxiv_pdf_max_bytes
        self._last_request = 0.0
        # Scheduling is local to one adapter/run.  Cross-run cooldowns are
        # represented by the persisted network journal; a process-global
        # clock would leak test/run state into unrelated research runs.
        self._provider_schedule_lock = threading.Lock()
        self._provider_next_request: dict[str, float] = {}
        self._stage0_trace = threading.local()
        self._degraded_provider_lock = threading.Lock()
        self._opener = self._build_opener()
        default_policy_config = {"search": {"proxy": proxy}} if proxy else {}
        self.network_policy = network_policy or load_network_policy(
            default_policy_config
        )
        self.network_cache = network_cache
        self._policy_enforced = network_policy is not None
        self.request_transport = request_transport
        self._health_journal = (
            ProviderHealthJournal(self.network_cache.root / "provider-health.json")
            if self.network_cache is not None
            else ProviderHealthJournal(self.network_policy.cache_root / "provider-health.json"
                                       if self._policy_enforced else None)
        )
        self.literature_index = literature_index if literature_index is not None else (
            LiteratureIndex(self.network_cache.root / "literature.sqlite3")
            if self.network_cache is not None else None
        )
        self._network_events: list[dict[str, object]] = []

    def _index_papers(self, papers: list[SearchPaper]) -> list[SearchPaper]:
        if self.literature_index is not None and papers:
            self.literature_index.upsert(papers)
        return papers

    @classmethod
    def from_config(
        cls,
        config_path: str = "config.yaml",
        *,
        network_policy: NetworkPolicy | None = None,
        network_cache: NetworkCache | None = None,
        literature_index: LiteratureIndex | None = None,
    ) -> "SearchAdapter":
        """从 config.yaml 创建"""
        import yaml

        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        search_cfg = cfg.get("search", {})
        anchor_cfg = search_cfg.get("anchor", {})
        if not isinstance(anchor_cfg, dict):
            raise SearchAPIError("search.anchor must be a mapping")
        proxy = search_cfg.get("proxy", "")
        rate_limit_delay = float(search_cfg.get("rate_limit_delay", 1.0))
        sources = search_cfg.get("sources", ["arxiv", "openalex"])
        try:
            source_names = validate_provider_names(sources)
            provider_settings = provider_config(search_cfg.get("providers"))
        except ValueError as error:
            raise SearchAPIError(str(error)) from error
        policy = network_policy or load_network_policy(
            cfg,
            config_dir=Path(config_path).resolve().parent,
        )
        cache = network_cache or NetworkCache(
            policy.cache_root,
            max_age_seconds=policy.cache_max_age_seconds,
        )
        return cls(
            proxy=proxy if proxy else None,
            rate_limit_delay=rate_limit_delay,
            stage0_primary_min_results=anchor_cfg.get(
                "primary_provider_min_results", 3
            ),
            openalex_enabled=(
                "openalex" in sources
                and anchor_cfg.get("openalex_fallback_enabled", True)
            ),
            stage0_openalex_supplement=anchor_cfg.get(
                "openalex_supplement_enabled", True
            ),
            arxiv_pdf_max_bytes=anchor_cfg.get(
                "arxiv_pdf_max_bytes", DEFAULT_PDF_MAX_BYTES
            ),
            network_policy=network_policy or policy,
            network_cache=cache,
            literature_index=(literature_index if literature_index is not None else
                              LiteratureIndex(cache.root / "literature.sqlite3")),
            sources=source_names,
            provider_settings=provider_settings,
        )

    def _build_opener(self):
        """构建带代理的 URL opener"""
        if self.proxy:
            proxy_handler = urllib.request.ProxyHandler(
                {
                    "http": self.proxy,
                    "https": self.proxy,
                }
            )
            return urllib.request.build_opener(proxy_handler)
        return urllib.request.build_opener()

    def _rate_limit(self):
        """API 频率控制（线程安全，所有实例共享）"""
        global _shared_last_request
        with _rate_lock:
            elapsed = time.time() - _shared_last_request
            if elapsed < self.rate_limit_delay:
                time.sleep(self.rate_limit_delay - elapsed)
            _shared_last_request = time.time()

    def _provider_rate_limit(self, provider: str) -> None:
        delay = self.rate_limit_delay
        with self._provider_schedule_lock:
            now = time.monotonic()
            reserved = max(now, self._provider_next_request.get(provider, now))
            self._provider_next_request[provider] = reserved + delay
        wait = reserved - now
        if wait > 0:
            time.sleep(wait)

    def _provider_cooldown(self, provider: str, seconds: float) -> None:
        with self._provider_schedule_lock:
            ready = time.monotonic() + seconds
            self._provider_next_request[provider] = max(
                ready, self._provider_next_request.get(provider, ready)
            )
        if self._health_journal is not None:
            self._health_journal.mark(
                provider, category="rate_limited", cooldown_seconds=seconds
            )

    def stage0_search_trace(self) -> dict[str, object]:
        trace = getattr(self._stage0_trace, "value", None)
        return dict(trace) if isinstance(trace, dict) else {}

    def _provider_is_degraded(self, provider: str, *, operation: str = "search") -> bool:
        return self._health_journal.is_degraded(provider, endpoint=self._provider_endpoint(provider), operation=operation) if self._health_journal else False

    def _provider_endpoint(self, provider: str) -> str:
        # Provider configuration currently exposes one logical endpoint per
        # provider; keep the endpoint identity explicit for future aliases.
        return provider

    def _mark_provider_degraded(
        self,
        provider: str,
        *,
        category: str = "provider_unavailable",
        operation: str = "search",
        quarantine: bool = False,
    ) -> None:
        if self._health_journal is not None:
            self._health_journal.mark(
                provider,
                endpoint=self._provider_endpoint(provider),
                category=category,
                operation=operation,
                cooldown_seconds=300,
                quarantine=quarantine,
            )

    def provider_health_snapshot(self) -> dict[str, object]:
        return self._health_journal.snapshot() if self._health_journal else {"schema_version": 1, "providers": {}}

    def _provider_is_quarantined(self, provider: str, *, operation: str = "search") -> bool:
        return self._health_journal.is_quarantined(provider, endpoint=self._provider_endpoint(provider), operation=operation) if self._health_journal else False

    def provider_availability(self, provider: str, *, operation: str = "search") -> str:
        if self._provider_is_quarantined(provider, operation=operation):
            return "quarantined"
        if self._health_journal is not None:
            return self._health_journal.availability(provider, endpoint=self._provider_endpoint(provider), operation=operation)
        return "healthy"

    def available_providers(self, providers=None, *, operation: str = "search") -> tuple[str, ...]:
        configured = self.sources if providers is None else tuple(providers)
        return tuple(
            provider for provider in configured
            if self.provider_availability(str(provider), operation=operation) == "healthy"
        )

    def _record_provider_failure(
        self, provider: str, error: Exception, *, operation: str = "search"
    ) -> str:
        category = _safe_error_category(error)
        if category in {"authentication_required", "provider_forbidden"}:
            self._mark_provider_degraded(
                provider,
                category=category,
                operation=operation,
                quarantine=True,
            )
        elif category in {"rate_limited", "provider_server_error", "timeout", "proxy_error", "provider_error"}:
            self._mark_provider_degraded(
                provider, category=category, operation=operation
            )
        return category

    def availability_snapshot(self, providers=None, *, operation="search"):
        configured = self.sources if providers is None else tuple(providers)
        health = self.provider_health_snapshot().get("providers", {})
        diagnostic_fields = ('last_category', 'operation', 'state', 'updated_at', 'cooldown_until')
        rows = []
        for provider in sorted(configured):
            raw = health.get(provider + ":" + self._provider_endpoint(provider) + ":" + operation)
            diagnostic = None if raw is None else {key: raw[key] for key in diagnostic_fields}
            rows.append({"provider": provider, "state": self.provider_availability(provider, operation=operation),
                         "diagnostic": diagnostic})
        return {"schema_version": "edara.provider-availability/v1", "operation": operation,
                "providers": rows}

    def _cache_fingerprint(self, provider: str, operation: str, url: str) -> str:
        return request_fingerprint(
            {
                "provider": provider,
                "operation": operation,
                "url": url,
            }
        )

    def _cached_payload(
        self,
        provider: str,
        operation: str,
        url: str,
    ):
        if not self._policy_enforced or not self.network_policy.cache_read:
            return None
        if self.network_cache is None:
            if self.network_policy.mode is NetworkMode.OFFLINE:
                raise SearchAPIError("cache_miss")
            return None
        fingerprint = self._cache_fingerprint(provider, operation, url)
        try:
            return self.network_cache.read(provider, operation, fingerprint)
        except Exception as error:
            if self.network_policy.mode is NetworkMode.OFFLINE:
                raise SearchAPIError(
                    getattr(error, "category", "cache_invalid")
                ) from error
            return None

    def _stale_payload(self, provider: str, operation: str, url: str):
        """Return a validated stale entry only for explicit live-failure use."""
        if (
            not self._policy_enforced
            or self.network_cache is None
            or self.network_policy.mode is NetworkMode.OFFLINE
        ):
            return None
        try:
            entry = self.network_cache.read_stale(
                provider, operation, self._cache_fingerprint(provider, operation, url)
            )
        except Exception:
            return None
        self._network_events.append(
            {
                "provider": provider,
                "operation": operation,
                "status": "cache_stale_fallback",
                "fetched_at": entry.get("fetched_at"),
                "age_seconds": entry.get("age_seconds"),
            }
        )
        return entry

    def network_events(self) -> list[dict[str, object]]:
        return [dict(item) for item in self._network_events]

    def search_local(self, query: str, *, limit: int = 20) -> list[dict[str, object]]:
        """Search only the topic-scope index; never performs a network call."""
        if self.literature_index is None:
            return []
        return self.literature_index.search(query, limit=limit)

    def _open_transport(self, request, url: str, operation: NetworkOperation):
        if not self._policy_enforced:
            return self._open_metered(self._opener, request)
        route = resolve_proxy_route(self.network_policy, url, operation)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(
                {}
                if route.url is None
                else {
                    "http": route.url,
                    "https": route.url,
                }
            )
        )
        return self._open_metered(opener, request)

    def _open_metered(self, opener, request, *, max_bytes=8 * 1024 * 1024):
        if self.request_transport is not None:
            return self.request_transport.open(opener, request, timeout=30, max_bytes=max_bytes)
        return opener.open(request, timeout=30)

    def _write_cached_payload(
        self,
        provider: str,
        operation: str,
        url: str,
        payload,
    ) -> None:
        if not (
            self._policy_enforced
            and self.network_policy.cache_write
            and self.network_cache is not None
        ):
            return
        self.network_cache.write(
            provider,
            operation,
            self._cache_fingerprint(provider, operation, url),
            payload,
        )

    def _get_text(self, url: str, provider: str, operation: str) -> str:
        cached = self._cached_payload(provider, operation, url)
        if cached is not None:
            if not isinstance(cached, dict) or not isinstance(cached.get("body"), str):
                raise SearchAPIError("cache_invalid")
            return cached["body"]
        if self._policy_enforced:
            self.network_policy.require_live(NetworkOperation.LITERATURE_FETCH)
        last_error = None
        for attempt in range(3):
            try:
                self._rate_limit()
                req = urllib.request.Request(url, headers=self._provider_headers(provider))
                with self._open_transport(
                    req, url, NetworkOperation.LITERATURE_FETCH
                ) as resp:
                    body = resp.read().decode("utf-8")
                self._write_cached_payload(provider, operation, url, {"body": body})
                return body
            except urllib.error.HTTPError as error:
                if error.code in (429, 503):
                    time.sleep(_retry_after_seconds(error, default=10 * (attempt + 1)))
                    last_error = _safe_error_category(error)
                    continue
                stale = self._stale_payload(provider, operation, url)
                if stale is not None:
                    payload = stale.get("payload")
                    if isinstance(payload, dict) and isinstance(payload.get("body"), str):
                        return payload["body"]
                raise SearchAPIError(_safe_error_category(error)) from error
            except (urllib.error.URLError, OSError, TimeoutError) as error:
                last_error = _safe_error_category(error)
                if attempt < 2:
                    time.sleep(3**attempt)
                    continue
                stale = self._stale_payload(provider, operation, url)
                if stale is not None:
                    payload = stale.get("payload")
                    if isinstance(payload, dict) and isinstance(payload.get("body"), str):
                        return payload["body"]
                raise SearchAPIError(f"{provider} request failed: {last_error}") from error
        stale = self._stale_payload(provider, operation, url)
        if stale is not None:
            payload = stale.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("body"), str):
                return payload["body"]
        raise SearchAPIError(last_error or "provider_error")

    # ── 搜索论文 ──────────────────────────────────────

    def search_papers(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[SearchPaper]:
        """Search papers with provider-level fallback."""

        papers, _ = self.search_papers_with_audit(
            query,
            limit=limit,
            year_from=year_from,
            year_to=year_to,
        )
        return papers

    def search_papers_with_audit(
        self,
        query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> tuple[list[SearchPaper], dict[str, object]]:
        """Search configured providers and expose any auditable degradation.

        arXiv remains the primary provider. If it responds but has no papers in
        the requested window, an unavailable OpenAlex must not turn that empty
        result into a whole-pipeline failure. The unavailable provider is
        circuit-broken for the remaining run and returned in the audit.
        """

        query = _to_search_keywords(query)
        provider_status: list[dict[str, object]] = []
        arxiv_error: SearchAPIError | None = None
        try:
            papers = self._search_arxiv(query, limit)
            papers = [
                paper
                for paper in papers
                if (year_from is None or paper.year >= year_from)
                and (year_to is None or paper.year <= year_to)
            ]
            provider_status.append(
                {"provider": "arxiv", "status": "ok", "returned_count": len(papers)}
            )
        except SearchAPIError as error:
            arxiv_error = error
            self._record_provider_failure("arxiv", error)
            papers = []
            provider_status.append(
                {
                    "provider": "arxiv",
                    "status": "unavailable",
                    "category": _safe_error_category(error),
                    "returned_count": 0,
                }
            )
            logger.warning(
                "arXiv search unavailable (%s); trying %s",
                _safe_error_category(error),
                "OpenAlex" if self.openalex_enabled else "no configured fallback",
            )

        if papers:
            return papers, {
                "degraded_providers": [],
                "provider_status": provider_status,
            }

        extra_providers = [
            provider for provider in self.sources if provider not in {"arxiv", "openalex"}
        ]

        if not papers and self.openalex_enabled:
            if self._provider_is_quarantined("openalex") or self._provider_is_degraded("openalex"):
                provider_status.append(
                    {
                        "provider": "openalex",
                        "status": "circuit_open",
                        "returned_count": 0,
                    }
                )
                # Keep the run-scoped circuit breaker effective even when
                # arXiv failed for the same query. Re-entering OpenAlex here
                # would repeat its bounded 429 backoff for every query.
                if arxiv_error is not None and not extra_providers:
                    raise SearchAPIError(
                        "All literature providers failed "
                        f"(arxiv={_safe_error_category(arxiv_error)}, "
                        "openalex=circuit_open)"
                    )
                if not extra_providers:
                    return [], {
                        "degraded_providers": ["openalex"],
                        "provider_status": provider_status,
                    }
            try:
                papers = self._search_openalex(query, limit, year_from, year_to)
                provider_status.append(
                    {"provider": "openalex", "status": "ok", "returned_count": len(papers)}
                )
            except SearchAPIError as error:
                self._record_provider_failure("openalex", error)
                provider_status.append(
                    {
                        "provider": "openalex",
                        "status": "unavailable",
                        "category": _safe_error_category(error),
                        "returned_count": 0,
                    }
                )
                if arxiv_error is None and not extra_providers:
                    return [], {
                        "degraded_providers": ["openalex"],
                        "provider_status": provider_status,
                    }
                if not extra_providers:
                    raise SearchAPIError(
                        "All literature providers failed "
                        f"(arxiv={_safe_error_category(arxiv_error)}, "
                        f"openalex={_safe_error_category(error)})"
                    ) from error
        extra_failures: list[str] = []
        for provider in extra_providers:
            if self._provider_is_quarantined(provider) or self._provider_is_degraded(provider):
                provider_status.append({"provider": provider, "status": "circuit_open", "returned_count": 0})
                extra_failures.append(f"{provider}=circuit_open")
                continue
            try:
                extra_papers = self.search_provider(
                    provider, query, limit=limit, year_from=year_from, year_to=year_to
                )
                provider_status.append({"provider": provider, "status": "ok", "returned_count": len(extra_papers)})
                if extra_papers:
                    return extra_papers, {"degraded_providers": [], "provider_status": provider_status}
            except SearchAPIError as error:
                category = _safe_error_category(error)
                self._record_provider_failure(provider, error)
                provider_status.append({"provider": provider, "status": "unavailable", "category": category, "returned_count": 0})
                extra_failures.append(f"{provider}={category}")
        if not papers and arxiv_error is not None:
            raise SearchAPIError(
                "All configured literature providers failed "
                f"(arxiv={_safe_error_category(arxiv_error)}"
                + (", " + ", ".join(extra_failures) if extra_failures else "")
                + ")"
            )
        return papers, {
            "degraded_providers": [],
            "provider_status": provider_status,
        }

    def search_stage0_papers(
        self,
        *,
        arxiv_query: str,
        supplement_query: str,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> tuple[list[SearchPaper], list[dict[str, str]]]:
        """Search both configured providers, retaining single-provider fallback."""

        papers: list[SearchPaper] = []
        errors: list[dict[str, str]] = []
        attempted_providers = ["arxiv"]
        self._stage0_trace.value = {}
        try:
            arxiv_papers = self._search_arxiv(arxiv_query, limit, structured=True)
            papers.extend(
                paper
                for paper in arxiv_papers
                if (year_from is None or paper.year >= year_from)
                and (year_to is None or paper.year <= year_to)
            )
        except SearchAPIError as error:
            errors.append(
                {
                    "provider": "arxiv",
                    "category": _safe_error_category(error),
                }
            )

        if (
            self.openalex_enabled
            and (
                self.stage0_openalex_supplement
                or len(papers) < self.stage0_primary_min_results
            )
        ):
            attempted_providers.append("openalex")
            try:
                openalex_papers = self._search_stage0_openalex(
                    supplement_query, limit, year_from, year_to
                )
                if openalex_papers is None:
                    errors.append(
                        {
                            "provider": "openalex",
                            "category": "circuit_open_timeout",
                        }
                    )
                else:
                    papers.extend(openalex_papers)
            except SearchAPIError as error:
                errors.append(
                    {
                        "provider": "openalex",
                        "category": _safe_error_category(error),
                    }
                )

        for provider in self.sources:
            if provider in {"arxiv", "openalex"}:
                continue
            if len(papers) >= self.stage0_primary_min_results:
                break
            attempted_providers.append(provider)
            try:
                papers.extend(
                    self.search_provider(
                        provider,
                        supplement_query,
                        limit=limit,
                        year_from=year_from,
                        year_to=year_to,
                    )
                )
            except SearchAPIError as error:
                errors.append({"provider": provider, "category": _safe_error_category(error)})

        provider_result_counts: dict[str, int] = {}
        for paper in papers:
            provider_result_counts[paper.provider] = (
                provider_result_counts.get(paper.provider, 0) + 1
            )
        self._stage0_trace.value = {
            "attempted_providers": list(attempted_providers),
            "provider_result_counts": provider_result_counts,
        }
        if not papers and len(errors) == len(attempted_providers):
            raise SearchAPIError("All Stage 0 literature providers failed")
        return papers, errors

    def search_provider(
        self,
        provider: str,
        query: str,
        *,
        limit: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[SearchPaper]:
        """Search exactly one named literature provider for Agent Skills."""

        if provider not in self.sources:
            raise SearchAPIError("literature_provider_disabled")
        if self._provider_is_quarantined(provider):
            error = SearchAPIError("provider_quarantined")
            error.category = "provider_quarantined"
            raise error
        if self._provider_is_degraded(provider):
            error = SearchAPIError("provider_circuit_open")
            error.category = "provider_circuit_open"
            raise error
        try:
            if provider == "arxiv":
                return [
                    paper
                    for paper in self._search_arxiv(compile_agent_search(provider, query), limit, structured=True)
                    if (year_from is None or paper.year >= year_from)
                    and (year_to is None or paper.year <= year_to)
                ]
            if provider == "openalex":
                if not self.openalex_enabled:
                    raise SearchAPIError("openalex_disabled")
                papers = self._search_stage0_openalex(query, limit, year_from, year_to)
                if papers is None:
                    raise SearchAPIError("openalex_circuit_unavailable")
                return papers
            if provider == "crossref":
                return self._search_crossref(query, limit, year_from, year_to)
            if provider == "semantic_scholar":
                return self._search_semantic_scholar(query, limit, year_from, year_to)
            raise SearchAPIError("literature_provider_unsupported")
        except SearchAPIError as error:
            self._record_provider_failure(provider, error)
            raise

    def _provider_settings(self, provider: str) -> dict[str, object]:
        value = self.provider_settings.get(provider, {})
        return value if isinstance(value, dict) else {}

    def _provider_headers(self, provider: str) -> dict[str, str]:
        settings = self._provider_settings(provider)
        user_agent = str(settings.get("user_agent") or "E-DARA/1.0")
        mailto = str(settings.get("mailto") or "")
        if not mailto:
            env_name = {
                "openalex": "OPENALEX_MAILTO",
                "crossref": "CROSSREF_MAILTO",
            }.get(provider)
            mailto = os.getenv(env_name, "") if env_name else ""
        if mailto:
            user_agent = f"{user_agent} (mailto:{mailto})"
        return {
            "Accept": "application/json",
            "User-Agent": user_agent,
        }

    def _provider_url(self, provider: str, url: str) -> str:
        if provider == "openalex":
            params = []
            setting = self._provider_settings(provider)
            api_key_env = str(setting.get("api_key_env") or "OPENALEX_API_KEY")
            api_key = os.getenv(api_key_env, "").strip()
            if api_key:
                params.append(("api_key", api_key))
            mailto = str(setting.get("mailto") or os.getenv("OPENALEX_MAILTO", "")).strip()
            if mailto:
                params.append(("mailto", mailto))
            if params:
                separator = "&" if "?" in url else "?"
                url = url + separator + urllib.parse.urlencode(params)
        return url

    def _search_stage0_openalex(
        self,
        query: str,
        limit: int,
        year_from: int | None,
        year_to: int | None,
    ) -> list[SearchPaper] | None:
        """Run one Stage 0 supplement unless its timeout circuit is open."""

        with _provider_call_locks["openalex"]:
            if self._provider_is_degraded("openalex"):
                return None
            try:
                return self._search_openalex(query, limit, year_from, year_to)
            except SearchAPIError as error:
                if _safe_error_category(error) == "timeout":
                    self._mark_provider_degraded("openalex")
                raise

    def _search_arxiv(
        self, query: str, limit: int = 10, *, structured: bool = False
    ) -> list[SearchPaper]:
        """通过 arXiv API 搜索论文"""
        search_query = query if structured else f"all:{query}"
        params = urllib.parse.urlencode(
            {
                "search_query": search_query,
                "start": 0,
                "max_results": min(limit, 30),
                "sortBy": "relevance",
                "sortOrder": "descending",
            }
        )
        url = f"{self.ARXIV_BASE}?{params}"

        if self._policy_enforced:
            raw = self._get_text(url, "arxiv", "search")
        else:
            raw = ""
            for attempt in range(3):
                try:
                    self._rate_limit()
                    req = urllib.request.Request(
                        url, headers={"User-Agent": "E-DARA/1.0"}
                    )
                    with self._open_metered(self._opener, req) as resp:
                        raw = resp.read().decode("utf-8")
                    break
                except urllib.error.HTTPError as error:
                    if error.code in (429, 503):
                        wait = 10 * (attempt + 1)
                        logger.warning(
                            "arXiv rate limited (HTTP %d), waiting %ds...",
                            error.code,
                            wait,
                        )
                        time.sleep(wait)
                        continue
                    raise SearchAPIError(f"arXiv HTTP {error.code}") from error
                except (urllib.error.URLError, OSError, TimeoutError) as error:
                    category = _safe_error_category(error)
                    if attempt < 2:
                        delay = 3**attempt
                        logger.warning(
                            "arXiv attempt %d/3 failed: %s — retrying in %ds",
                            attempt + 1,
                            category,
                            delay,
                        )
                        time.sleep(delay)
                        continue
                    raise SearchAPIError(f"arXiv search failed: {category}") from error
                except ArtifactValidationError:
                    raise
                except Exception as error:
                    category = _safe_error_category(error)
                    raise SearchAPIError(f"arXiv search failed: {category}") from error
            if not raw:
                raise SearchAPIError("arXiv search failed: provider_error")

        papers = _parse_arxiv_feed(raw)
        logger.info("arXiv search returned %d results", len(papers))
        return self._index_papers(papers)

    def fetch_arxiv_pdf(
        self,
        arxiv_id: str,
        pdf_url: str = "",
        *,
        max_bytes: int | None = None,
    ) -> ArxivPdfArtifact:
        """Fetch a validated full-text PDF with policy and provenance."""

        selected_max_bytes = (
            self.arxiv_pdf_max_bytes if max_bytes is None else max_bytes
        )
        if (
            isinstance(selected_max_bytes, bool)
            or not isinstance(selected_max_bytes, int)
            or not 1 <= selected_max_bytes <= MAX_PDF_BYTES
        ):
            raise SearchAPIError("arxiv_pdf_max_bytes_invalid")
        if self._provider_is_quarantined("arxiv", operation="fulltext") or self._provider_is_degraded("arxiv", operation="fulltext"):
            error = SearchAPIError("provider_circuit_open")
            error.category = "provider_circuit_open"
            raise error
        self._rate_limit()
        cache_root = self.network_cache.root if self.network_cache is not None else None
        try:
            return _fetch_arxiv_pdf(
                arxiv_id,
                pdf_url,
                network_policy=self.network_policy,
                cache_root=cache_root,
                max_bytes=selected_max_bytes,
                request_transport=self.request_transport,
            )
        except SearchAPIError as error:
            self._record_provider_failure("arxiv", error, operation="fulltext")
            raise

    def fetch_openalex_oa_pdf(
        self,
        pdf_url: str,
        *,
        max_bytes: int | None = None,
    ) -> OpenAlexOaPdfArtifact:
        """Fetch a PDF URL supplied by the matching OpenAlex record only."""

        selected_max_bytes = (
            self.arxiv_pdf_max_bytes if max_bytes is None else max_bytes
        )
        if (
            isinstance(selected_max_bytes, bool)
            or not isinstance(selected_max_bytes, int)
            or not 1 <= selected_max_bytes <= MAX_PDF_BYTES
        ):
            raise SearchAPIError("arxiv_pdf_max_bytes_invalid")
        if self._provider_is_quarantined("openalex", operation="fulltext") or self._provider_is_degraded("openalex", operation="fulltext"):
            error = SearchAPIError("provider_circuit_open")
            error.category = "provider_circuit_open"
            raise error
        self._rate_limit()
        try:
            return _fetch_openalex_oa_pdf(
                pdf_url,
                network_policy=self.network_policy,
                max_bytes=selected_max_bytes,
                request_transport=self.request_transport,
            )
        except SearchAPIError as error:
            self._record_provider_failure("openalex", error, operation="fulltext")
            raise

    def _search_openalex(
        self, query: str, limit: int, year_from: int | None, year_to: int | None
    ) -> list[SearchPaper]:
        params = {
            "search": query,
            "per-page": min(limit, 100),
        }
        filters = []
        if year_from is not None:
            filters.append(f"from_publication_date:{year_from}-01-01")
        if year_to is not None:
            filters.append(f"to_publication_date:{year_to}-12-31")
        if filters:
            params["filter"] = ",".join(filters)
        url = self._provider_url(
            "openalex", f"{self.OPENALEX_BASE}?{urllib.parse.urlencode(params)}"
        )

        try:
            with _provider_call_locks["openalex"]:
                data = self._get_json(
                    url,
                    provider="openalex",
                    operation="search",
                    retries=3,
                )
            papers = []
            for item in data.get("results", []):
                if not isinstance(item, dict):
                    continue
                arxiv_id = _openalex_arxiv_id(item.get("ids"))
                primary_location = item.get("primary_location") or {}
                source = primary_location.get("source") or {}
                direct_pdf_url, direct_pdf_license = _openalex_direct_pdf(item)
                doi = item.get("doi", "") or ""
                if isinstance(doi, str) and doi.startswith("https://doi.org/"):
                    doi = doi[len("https://doi.org/") :]
                papers.append(
                    SearchPaper(
                        arxiv_id=arxiv_id,
                        title=item.get("display_name", "") or item.get("title", ""),
                        authors=[
                            authorship.get("author", {}).get("display_name", "")
                            for authorship in item.get("authorships", [])
                            if isinstance(authorship, dict)
                        ],
                        year=item.get("publication_year", 0) or 0,
                        venue=source.get("display_name", "") or "",
                        abstract=_openalex_abstract(
                            item.get("abstract_inverted_index")
                        ),
                        citation_count=item.get("cited_by_count", 0) or 0,
                        provider="openalex",
                        provider_record_id=str(item.get("id", "")).rsplit("/", 1)[-1],
                        abs_url=(
                            f"https://arxiv.org/abs/{arxiv_id}"
                            if arxiv_id
                            else str(item.get("id", "") or "")
                        ),
                        pdf_url=(
                            f"https://arxiv.org/pdf/{arxiv_id}"
                            if arxiv_id
                            else direct_pdf_url
                        ),
                        license_uri=direct_pdf_license,
                        doi=doi if isinstance(doi, str) else "",
                        published_date=item.get("publication_date", "") or "",
                    )
                )
            logger.info("OpenAlex search returned %d results", len(papers))
            return self._index_papers(papers)
        except ArtifactValidationError:
            raise
        except SearchAPIError:
            raise
        except Exception as error:
            category = _safe_error_category(error)
            logger.warning("OpenAlex search failed: %s", category)
            failure = SearchAPIError(f"OpenAlex search failed: {category}")
            failure.category = category
            raise failure from error

    def _search_crossref(
        self, query: str, limit: int, year_from: int | None, year_to: int | None
    ) -> list[SearchPaper]:
        params = {
            "query.bibliographic": query,
            "rows": min(limit, 50),
        }
        if year_from is not None:
            params["filter"] = f"from-pub-date:{year_from}-01-01"
        if year_to is not None:
            params["filter"] = (
                f"{params.get('filter', '')},until-pub-date:{year_to}-12-31"
            ).lstrip(",")
        url = f"https://api.crossref.org/works?{urllib.parse.urlencode(params)}"
        with _provider_call_locks["crossref"]:
            data = self._get_json(url, provider="crossref", operation="search", retries=2)
        message = data.get("message", {}) if isinstance(data, dict) else {}
        items = message.get("items", []) if isinstance(message, dict) else []
        papers: list[SearchPaper] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            doi = str(item.get("DOI", "") or "").strip()
            title_values = item.get("title") or []
            title = str(title_values[0] if title_values else "").strip()
            if not doi or not title:
                continue
            published = item.get("published-print") or item.get("published-online") or item.get("issued") or {}
            date_parts = published.get("date-parts", [[]]) if isinstance(published, dict) else [[]]
            year = int(date_parts[0][0]) if date_parts and date_parts[0] else 0
            if year_from is not None and year and year < year_from:
                continue
            if year_to is not None and year and year > year_to:
                continue
            authors = [
                " ".join(str(author.get(key, "")).strip() for key in ("given", "family") if author.get(key))
                for author in item.get("author", [])
                if isinstance(author, dict) and (author.get("given") or author.get("family"))
            ]
            papers.append(
                SearchPaper(
                    title=title,
                    authors=authors or ["Unknown"],
                    year=year or 1900,
                    venue=str((item.get("container-title") or [""])[0] or ""),
                    abstract=str(item.get("abstract", "") or "").replace("<jats:p>", "").replace("</jats:p>", ""),
                    provider="crossref",
                    provider_record_id=doi,
                    abs_url=f"https://doi.org/{doi}",
                    doi=doi,
                    published_date="-".join(str(part) for part in (date_parts[0] if date_parts else [])),
                )
            )
        return self._index_papers(papers)

    def _search_semantic_scholar(
        self, query: str, limit: int, year_from: int | None, year_to: int | None
    ) -> list[SearchPaper]:
        params = {
            "query": query,
            "limit": min(limit, 100),
            "fields": "title,abstract,authors,year,venue,externalIds,openAccessPdf,citationCount,publicationDate",
        }
        if year_from is not None:
            params["year"] = f"{year_from}-"
        if year_to is not None:
            params["year"] = f"{year_from or 1900}-{year_to}"
        url = f"https://api.semanticscholar.org/graph/v1/paper/search?{urllib.parse.urlencode(params)}"
        settings = self._provider_settings("semantic_scholar")
        api_key_env = str(settings.get("api_key_env") or "SEMANTIC_SCHOLAR_API_KEY")
        api_key = os.getenv(api_key_env, "").strip()
        cached = self._cached_payload("semantic_scholar", "search", url)
        if cached is not None:
            data = cached.get("body") if isinstance(cached, dict) else None
        else:
            if self._policy_enforced:
                self.network_policy.require_live(NetworkOperation.LITERATURE_FETCH)
            headers = self._provider_headers("semantic_scholar")
            if api_key:
                headers["x-api-key"] = api_key
            last_error: Exception | None = None
            for attempt in range(2):
                self._provider_rate_limit("semantic_scholar")
                req = urllib.request.Request(url, headers=headers)
                try:
                    with self._open_transport(req, url, NetworkOperation.LITERATURE_FETCH) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    self._write_cached_payload("semantic_scholar", "search", url, {"body": data})
                    break
                except urllib.error.HTTPError as error:
                    last_error = error
                    if error.code in (429, 503) and attempt == 0:
                        wait = _retry_after_seconds(error, default=2.0)
                        self._provider_cooldown("semantic_scholar", wait)
                        time.sleep(wait)
                        continue
                    failure = SearchAPIError(_safe_error_category(error))
                    failure.category = _safe_error_category(error)
                    raise failure from error
                except Exception as error:
                    last_error = error
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    failure = SearchAPIError(f"semantic_scholar request failed: {_safe_error_category(error)}")
                    failure.category = _safe_error_category(error)
                    raise failure from error
            else:
                failure = SearchAPIError("semantic_scholar request failed: provider_error")
                failure.category = "provider_error"
                raise failure from last_error
        rows = data.get("data", []) if isinstance(data, dict) else []
        papers: list[SearchPaper] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            external = item.get("externalIds") or {}
            doi = str(external.get("DOI", "") or "")
            arxiv_id = str(external.get("ArXiv", "") or "")
            if not doi and not arxiv_id:
                continue
            oa = item.get("openAccessPdf") or {}
            papers.append(
                SearchPaper(
                    arxiv_id=arxiv_id,
                    title=str(item.get("title", "") or ""),
                    authors=[str(author.get("name", "")) for author in item.get("authors", []) if isinstance(author, dict) and author.get("name")],
                    year=int(item.get("year") or 1900),
                    venue=str(item.get("venue", "") or ""),
                    abstract=str(item.get("abstract", "") or ""),
                    citation_count=int(item.get("citationCount") or 0),
                    provider="semantic_scholar",
                    provider_record_id=str(item.get("paperId", "") or doi or arxiv_id),
                    abs_url=f"https://doi.org/{doi}" if doi else (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else ""),
                    pdf_url=str(oa.get("url", "") or "") if isinstance(oa, dict) else "",
                    doi=doi,
                    published_date=str(item.get("publicationDate", "") or ""),
                )
            )
        return self._index_papers(papers)

    # ── 获取引用 ──────────────────────────────────────

    def get_citations(
        self,
        arxiv_id: str,
        limit: int = 20,
        year_from: int | None = None,
    ) -> list[CitationEntry]:
        """获取引用某论文的后续论文（含引用上下文）

        Args:
            arxiv_id: 锚点论文的 arXiv ID
            limit: 返回数量
            year_from: 只返回该年份之后的引用
        """
        if not arxiv_id:
            return []

        normalized_id = normalize_arxiv_id(arxiv_id)
        external_id = urllib.parse.quote(
            f"https://arxiv.org/abs/{normalized_id}", safe=""
        )
        try:
            with _provider_call_locks["openalex"]:
                anchor = self._get_json(
                    f"{self.OPENALEX_BASE}/{external_id}",
                    provider="openalex",
                    operation="citation_anchor",
                    retries=3,
                )
            openalex_id = str(anchor.get("id", "")).rsplit("/", 1)[-1]
            if not openalex_id:
                return []
            filters = [f"cites:{openalex_id}"]
            if year_from is not None:
                filters.append(f"from_publication_date:{year_from}-01-01")
            params = {
                "filter": ",".join(filters),
                "per-page": min(limit, 100),
            }
            with _provider_call_locks["openalex"]:
                data = self._get_json(
                    f"{self.OPENALEX_BASE}?{urllib.parse.urlencode(params)}",
                    provider="openalex",
                    operation="citations",
                    retries=3,
                )
            citations = []
            for item in data.get("results", []):
                if not isinstance(item, dict):
                    continue
                result_year = item.get("publication_year", 0) or 0
                if year_from is not None and result_year < year_from:
                    continue
                result_arxiv_id = _openalex_arxiv_id(item.get("ids"))
                location = item.get("primary_location") or {}
                source = location.get("source") or {}
                open_access = item.get("open_access") or {}
                doi = item.get("doi", "") or ""
                if isinstance(doi, str) and doi.startswith("https://doi.org/"):
                    doi = doi[len("https://doi.org/") :]
                citations.append(
                    CitationEntry(
                        paper=SearchPaper(
                            arxiv_id=result_arxiv_id,
                            title=item.get("display_name", "") or item.get("title", ""),
                            authors=[
                                authorship.get("author", {}).get("display_name", "")
                                for authorship in item.get("authorships", [])
                                if isinstance(authorship, dict)
                            ],
                            year=result_year,
                            venue=source.get("display_name", "") or "",
                            abstract=_openalex_abstract(item.get("abstract_inverted_index")),
                            citation_count=item.get("cited_by_count", 0) or 0,
                            provider="openalex",
                            provider_record_id=str(item.get("id", "")).rsplit("/", 1)[-1],
                            abs_url=(
                                f"https://arxiv.org/abs/{result_arxiv_id}"
                                if result_arxiv_id
                                else str(item.get("id", "") or "")
                            ),
                            pdf_url=(
                                f"https://arxiv.org/pdf/{result_arxiv_id}"
                                if result_arxiv_id
                                else open_access.get("oa_url", "") or ""
                            ),
                            doi=doi if isinstance(doi, str) else "",
                            published_date=item.get("publication_date", "") or "",
                        )
                    )
                )
            return citations
        except ArtifactValidationError:
            raise
        except Exception as error:
            category = _safe_error_category(error)
            logger.warning("OpenAlex citation lookup failed: %s", category)
            raise SearchAPIError(f"Citation lookup failed: {category}") from error

    # ── 搜索 + 引用组合 ──────────────────────────────

    def search_anchor_papers(self, topic: str, count: int = 5) -> list[SearchPaper]:
        """搜索锚点论文（Stage 0 使用）"""
        papers = self.search_papers(topic, limit=count * 3, year_from=2018)
        # 按引用数排序，取 top-K
        papers.sort(key=lambda p: p.citation_count, reverse=True)
        return papers[:count]

    def search_evidence_for_atom(
        self,
        atom_detail: str,
        anchor_arxiv_id: str,
        anchor_year: int,
        limit: int = 10,
    ) -> list[CitationEntry]:
        """为单个 TechnicalAtom 搜索证据（Stage 2 使用）

        策略:
        1. 先通过引用关系获取所有引用锚点论文的后续论文
        2. 同时用 atom 关键词搜索相关论文
        3. 合并去重
        """
        # 方法1: 引用追踪
        citations = self.get_citations(
            anchor_arxiv_id, limit=limit, year_from=anchor_year
        )

        # 方法2: 关键词搜索（中文→英文关键词提取）
        keywords = _to_search_keywords(atom_detail)
        keyword_papers = self.search_papers(keywords, limit=5, year_from=anchor_year)

        # 合并（citation 优先级更高）
        seen_arxiv_ids = {c.paper.arxiv_id for c in citations if c.paper.arxiv_id}
        for p in keyword_papers:
            if p.arxiv_id and p.arxiv_id not in seen_arxiv_ids:
                citations.append(CitationEntry(paper=p))
                seen_arxiv_ids.add(p.arxiv_id)

        return citations

    # ── HTTP 工具 ─────────────────────────────────────

    def _get_json(
        self,
        url: str,
        retries: int = 5,
        *,
        provider: str = "openalex",
        operation: str = "request",
    ) -> dict:
        """GET JSON 请求，带重试（指数退避，网络抖动时更宽容）"""
        cached = self._cached_payload(provider, operation, url)
        if cached is not None:
            if not isinstance(cached, dict) or not isinstance(cached.get("body"), dict):
                raise SearchAPIError("cache_invalid")
            return cached["body"]
        if self._policy_enforced:
            self.network_policy.require_live(NetworkOperation.LITERATURE_FETCH)
        last_err = None
        last_rate_limit: urllib.error.HTTPError | None = None
        for attempt in range(retries):
            try:
                self._provider_rate_limit(provider)
                req = urllib.request.Request(
                    url,
                    headers=self._provider_headers(provider),
                )
                with self._open_transport(
                    req, url, NetworkOperation.LITERATURE_FETCH
                ) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code in (429, 503):  # Rate limited or provider overload
                    wait = _retry_after_seconds(e, default=10 * (attempt + 1))
                    last_rate_limit = e
                    last_err = "rate_limited"
                    logger.warning("Rate limited, waiting %ds...", wait)
                    self._provider_cooldown(provider, wait)
                    if attempt == retries - 1:
                        break
                    continue
                if e.code == 404:
                    return {}
                stale = self._stale_payload(provider, operation, url)
                if stale is not None:
                    payload = stale.get("payload")
                    if isinstance(payload, dict) and isinstance(payload.get("body"), dict):
                        return payload["body"]
                raise SearchAPIError(_safe_error_category(e)) from e
            except ArtifactValidationError:
                raise
            except Exception as e:
                category = _safe_error_category(e)
                last_err = category
                if attempt == retries - 1:
                    stale = self._stale_payload(provider, operation, url)
                    if stale is not None:
                        payload = stale.get("payload")
                        if isinstance(payload, dict) and isinstance(payload.get("body"), dict):
                            return payload["body"]
                    raise SearchAPIError(f"{provider} request failed: {category}") from e
                # 对 SSL/EOF/timeout 等网络抖动使用指数退避
                delay = min(2**attempt * 2, 60)
                logger.warning(
                    "Request attempt %d/%d failed: %s — retrying in %ds",
                    attempt + 1,
                    retries,
                    category,
                    delay,
                )
                time.sleep(delay)
            else:
                self._write_cached_payload(provider, operation, url, {"body": data})
                return data

        failure = SearchAPIError(
            f"{provider} request failed: {last_err or 'provider_error'}"
        )
        if last_rate_limit is not None:
            failure.category = "rate_limited" if last_rate_limit.code == 429 else "provider_server_error"
            failure.http_status = last_rate_limit.code
            failure.retry_after = last_rate_limit.headers.get("Retry-After")
        stale = self._stale_payload(provider, operation, url)
        if stale is not None:
            payload = stale.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("body"), dict):
                return payload["body"]
        raise failure

def _to_search_keywords(text: str) -> str:
    """Return provider-safe terms already present in the input.

    Mixed-language text retains embedded English technical terms. Pure CJK
    Stage 0 topics are normalized by the configured LLM before reaching the
    adapter; this helper does not claim to translate natural language.
    """
    import re

    has_chinese = bool(re.search(r"[一-鿿]", text))
    if not has_chinese:
        return text[:300]

    # 提取英文技术术语
    english_terms = re.findall(r"[A-Za-z][A-Za-z0-9\s\-+]{2,}[A-Za-z0-9]", text)
    english_terms = [
        t.strip()
        for t in english_terms
        if len(t.strip()) > 3 and not t.strip().isdigit()
    ]
    # 去重去停用词
    stop = {"the", "and", "for", "with", "that", "this", "from", "which", "their"}
    seen = set()
    unique = []
    for t in english_terms:
        lower = t.lower()
        if lower not in seen and lower not in stop:
            seen.add(lower)
            unique.append(t)

    keywords = " ".join(unique[:15])
    return keywords[:300] if keywords else text[:200]
