"""Metadata search clients for Scout. All return WorkItem; no PDF/evidence."""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

from ..p1b.models import WorkItem


def _get(url: str, timeout: float = 30) -> dict:
    headers = {"User-Agent": "E-DARA-scout/0.1 (research agent)"}
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    if key and "semanticscholar.org" in url:
        headers["x-api-key"] = key
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class SemanticScholarClient:
    source = "semantic_scholar"

    def __init__(self, *, timeout: float = 30):
        self.timeout = timeout

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        params = urllib.parse.urlencode({"query": query, "limit": max_results or 5,
                                         "fields": "title,authors,year,url,abstract,externalIds"})
        data = _get("https://api.semanticscholar.org/graph/v1/paper/search?" + params, self.timeout)
        works = []
        for item in data.get("data", []):
            title = str(item.get("title") or "")
            if not title or (exclude_title and exclude_title.casefold() in title.casefold()):
                continue
            authors = ", ".join(str(a.get("name", "")) for a in item.get("authors", []) if isinstance(a, dict))
            years = item.get("year")
            works.append(WorkItem(source=self.source, external_id=str(item.get("paperId") or title),
                                  title=title, authors=authors, year=str(years) if years else "",
                                  url=str(item.get("url") or ""), abstract=str(item.get("abstract") or "")))
        return works


class OpenAlexClient:
    source = "openalex"

    def __init__(self, *, timeout: float = 30):
        self.timeout = timeout

    @staticmethod
    def _abstract(value) -> str:
        if not isinstance(value, dict):
            return ""
        positions = []
        for word, indexes in value.items():
            for index in indexes or []:
                positions.append((int(index), word))
        return " ".join(word for _, word in sorted(positions))

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        params = urllib.parse.urlencode({"search": query, "per-page": max_results or 5})
        data = _get("https://api.openalex.org/works?" + params, self.timeout)
        works = []
        for item in data.get("results", []):
            title = str(item.get("title") or "")
            if not title or (exclude_title and exclude_title.casefold() in title.casefold()):
                continue
            authors = ", ".join(str(a.get("author", {}).get("display_name", ""))
                                for a in item.get("authorships", []) if isinstance(a, dict))
            locations = item.get("best_oa_location") or item.get("primary_location") or {}
            url = locations.get("pdf_url") or locations.get("landing_page_url") or item.get("doi") or item.get("id") or ""
            works.append(WorkItem(source=self.source, external_id=str(item.get("id") or title),
                                  title=title, authors=authors,
                                  year=str(item.get("publication_year") or ""),
                                  url=str(url),
                                  abstract=self._abstract(item.get("abstract_inverted_index"))))
        return works


class CrossrefClient:
    source = "crossref"

    def __init__(self, *, timeout: float = 30):
        self.timeout = timeout

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        params = urllib.parse.urlencode({"query": query, "rows": max_results or 5})
        data = _get("https://api.crossref.org/works?" + params, self.timeout)
        works = []
        for item in (data.get("message") or {}).get("items", []):
            titles = item.get("title") or []
            title = str(titles[0]) if titles else ""
            if not title or (exclude_title and exclude_title.casefold() in title.casefold()):
                continue
            authors = ", ".join(f"{a.get('given', '')} {a.get('family', '')}".strip()
                                for a in item.get("author", []) if isinstance(a, dict))
            abstract = re.sub(r"<[^>]+>", " ", str(item.get("abstract") or ""))
            works.append(WorkItem(source=self.source, external_id=str(item.get("DOI") or title),
                                  title=title, authors=authors,
                                  year=str((item.get("issued", {}).get("date-parts") or [[""]])[0][0]),
                                  url=str(item.get("URL") or ""), abstract=" ".join(abstract.split())))
        return works


class MultiSearchClient:
    def __init__(self, clients):
        self.clients = list(clients)
        self.source = "multi"

    def search(self, query: str, *, max_results: int | None = None, exclude_title: str | None = None) -> list[WorkItem]:
        works = []
        errors = []
        for client in self.clients:
            try:
                works.extend(client.search(query, max_results=max_results, exclude_title=exclude_title))
            except Exception as error:
                errors.append({"source": getattr(client, "source", "search"), "error": str(error)})
        self.errors = errors
        return works
