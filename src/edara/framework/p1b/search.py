"""Nearest-work search for P1b.

The real client uses the public arXiv Atom API. It is explicit about the
query, source and failures; there is no silent fallback to invented papers.
Tests use a deterministic fake search client.
"""
from __future__ import annotations

import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Callable

import httpx

from ..domain.contracts import FrameworkError
from .models import WorkItem


ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"


def _text(node, path: str, default: str = "") -> str:
    value = node.find(path)
    if value is None or value.text is None:
        return default
    return " ".join(value.text.split())


def parse_arxiv(xml_text: str) -> list[WorkItem]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise FrameworkError("search_parse_failed", "arXiv response is not valid XML") from error
    works: list[WorkItem] = []
    for entry in root.findall(ATOM + "entry"):
        external = _text(entry, ATOM + "id")
        if not external:
            continue
        authors = ", ".join(_text(author, ATOM + "name") for author in entry.findall(ATOM + "author"))
        published = _text(entry, ATOM + "published")
        works.append(WorkItem(
            source="arxiv", external_id=external.rsplit("/", 1)[-1], title=_text(entry, ATOM + "title"),
            authors=authors, year=published[:4] if published else "", url=external,
            abstract=_text(entry, ATOM + "summary"),
        ))
    return works


class ArxivSearchClient:
    def __init__(self, *, timeout: float = 45.0, max_results: int = 3, min_interval_seconds: float = 3.0):
        self.timeout = timeout
        self.max_results = max_results
        self.min_interval_seconds = min_interval_seconds
        self._last_request = 0.0

    def search(self, query: str, *, max_results: int | None = None,
               exclude_title: str | None = None) -> list[WorkItem]:
        query = " ".join(query.split())
        if not query:
            return []
        if self._last_request:
            wait = self.min_interval_seconds - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
        self._last_request = time.monotonic()
        stop = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "by", "is", "are",
                "whether", "that", "this", "across", "under", "from", "as", "at", "be", "can", "does"}
        terms = [term for term in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]{1,}", query)
                 if term.casefold() not in stop]
        # arXiv's phrase search is too strict for model-written gap queries.
        # AND the salient terms; this is still an explicit query, not a fallback citation.
        if not terms:
            return []
        query_variants = [
            " OR ".join(f"all:{term}" for term in terms[:5]),
            " ".join(f"all:{term}" for term in terms[:3]),
        ]
        if exclude_title:
            title_terms = [term for term in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]{1,}", exclude_title)
                           if term.casefold() not in stop][:4]
            if title_terms:
                query_variants.append(" OR ".join(f"all:{term}" for term in title_terms))
        excluded = re.sub(r"[^a-z0-9]+", " ", (exclude_title or "").casefold()).strip()
        for search_query in query_variants:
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
                    with httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False,
                                      headers={"User-Agent": "E-DARA-P1b/0.1"}) as client:
                        response = client.get(url)
                    break
                except (httpx.TimeoutException, httpx.ConnectError) as error:
                    last_error = error
                    if attempt == 0:
                        time.sleep(3)
                        continue
                    raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
                except httpx.HTTPError as error:
                    raise FrameworkError("search_unavailable", "arXiv request failed: " + type(error).__name__) from error
            if response is None:
                raise FrameworkError("search_unavailable", "arXiv request failed: " + type(last_error).__name__)
            if response.status_code != 200:
                raise FrameworkError("search_http_error", f"arXiv returned HTTP {response.status_code}")
            works = []
            for work in parse_arxiv(response.text):
                normalized = re.sub(r"[^a-z0-9]+", " ", work.title.casefold()).strip()
                if excluded and normalized == excluded:
                    continue
                works.append(work)
            if works:
                return works
        return []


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
