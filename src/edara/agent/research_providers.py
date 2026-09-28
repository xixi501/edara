from __future__ import annotations

from pathlib import Path
import urllib.parse

from typing import Mapping

from edara.errors import SearchAPIError

from edara.search.adapter import SearchAdapter, SearchPaper

from edara.search.openalex_fulltext import OpenAlexOaPdfError


DEFAULT_FULLTEXT_ALLOWED_HOSTS = frozenset({
    "arxiv.org",
    "openreview.net",
    "proceedings.mlr.press",
    "aclanthology.org",
    "openaccess.thecvf.com",
    "europepmc.org",
    "ncbi.nlm.nih.gov",
    "zenodo.org",
    "figshare.com",
})


class LiveLiteratureProvider:
    def __init__(
        self,
        adapter: SearchAdapter,
        *,
        inject_targeted_fault: bool = False,
        fault_already_injected: bool = False,
        providers=('arxiv','openalex'),
    ) -> None:
        self.adapter = adapter
        self.inject_targeted_fault = inject_targeted_fault
        self.injected = fault_already_injected
        self.providers = tuple(providers)

    def provider_availability(self, provider: str) -> str:
        """Expose the run-scoped discovery capability view to the planner."""
        checker = getattr(self.adapter, "provider_availability", None)
        if callable(checker):
            return str(checker(provider, operation="search"))
        return "healthy" if provider in self.providers else "disabled"

    def available_providers(self) -> tuple[str, ...]:
        checker = getattr(self.adapter, "available_providers", None)
        if callable(checker):
            return tuple(checker(self.providers, operation="search"))
        return tuple(self.providers)

    def is_provider_available(self, provider: str) -> bool:
        return self.provider_availability(provider) == "healthy"

    def availability_snapshot(self, providers=None):
        snapshot = getattr(self.adapter, "availability_snapshot", None)
        if callable(snapshot):
            return snapshot(self.providers if providers is None else providers)
        return None

    @staticmethod
    def _row(paper: SearchPaper) -> dict[str, object]:
        provider = str(paper.provider).casefold()
        openalex_id = paper.provider_record_id if provider == "openalex" else None
        arxiv_id = paper.arxiv_id or None
        authors = []
        seen_authors = set()
        for raw_author in paper.authors:
            author = raw_author.strip()
            identity = " ".join(author.casefold().split())
            if author and identity not in seen_authors:
                seen_authors.add(identity)
                authors.append(author)
        locations = []
        if paper.pdf_url:
            parsed_pdf = None
            try:
                parsed_pdf = urllib.parse.urlsplit(str(paper.pdf_url).strip())
            except ValueError:
                parsed_pdf = None
            safe_provider_pdf = bool(
                parsed_pdf
                and parsed_pdf.scheme.casefold() == "https"
                and parsed_pdf.hostname
                and not parsed_pdf.username
                and not parsed_pdf.password
                and not parsed_pdf.fragment
            )
            if "arxiv.org/" in paper.pdf_url and arxiv_id and safe_provider_pdf:
                locations.append(
                    {
                        "provider": "arxiv",
                        "location_type": "arxiv_pdf",
                        "locator": paper.pdf_url,
                        "version": paper.updated_date or paper.published_date or None,
                        "license": paper.license_uri,
                    }
                )
            elif provider == "openalex" and safe_provider_pdf:
                locations.append(
                    {
                        "provider": "openalex",
                        "location_type": "openalex_oa_pdf",
                        "locator": paper.pdf_url,
                        "version": paper.published_date or None,
                        "license": paper.license_uri,
                    }
                )
        return {
            "provider_id": paper.provider_record_id or paper.arxiv_id,
            "doi": paper.doi or None,
            "arxiv_id": arxiv_id,
            "openalex_id": openalex_id,
            "title": paper.title.strip(),
            "authors": authors,
            "year": int(paper.year),
            "abstract": paper.abstract.strip(),
            "access_locations": locations,
        }

    def search(self, provider: str, query: Mapping[str, object]):
        if provider not in self.providers:
            from .store_v2 import StateStoreError
            raise StateStoreError('Literature provider is disabled in the frozen run.')
        if (
            self.inject_targeted_fault
            and not self.injected
            and query["purpose"] in {"boundary_condition", "conflict_failure"}
            and query["parent_query_id"] is not None
        ):
            self.injected = True
            error = SearchAPIError("provider_unavailable_validation_fault")
            error.category = "provider_unavailable_validation_fault"
            raise error
        papers = self.adapter.search_provider(
            provider, str(query["text"]), limit=5, year_to=2026
        )
        metadata_provider = str(provider).casefold() in {"crossref", "semantic_scholar"}
        return [
            self._row(paper)
            for paper in papers
            if paper.title.strip()
            and (metadata_provider or len(paper.abstract.strip()) <= 8192)
            and (metadata_provider or paper.abstract.strip())
            and not any(
                ord(character) < 32 and character not in "\n\t"
                for character in paper.abstract
            )
            and any(item.strip() for item in paper.authors)
            and 1900 <= int(paper.year) <= 2026
            and (paper.doi or paper.arxiv_id or str(provider).casefold() == "openalex")
        ]

class LiveFullTextAcquisition:
    def __init__(
        self,
        adapter: SearchAdapter,
        run_dir: Path,
        *,
        allowed_hosts: frozenset[str] = DEFAULT_FULLTEXT_ALLOWED_HOSTS,
    ) -> None:
        self.adapter = adapter
        self.run_dir = run_dir
        self.allowed_hosts = frozenset(
            item.casefold().strip(".") for item in allowed_hosts
        )

    def _require_allowed_route(self, route: Mapping[str, object]) -> None:
        if route["location_type"] == "local_pdf":
            return
        from urllib.parse import urlsplit

        host = (urlsplit(str(route["locator"])).hostname or "").casefold().strip(".")
        if not any(
            host == allowed or host.endswith("." + allowed)
            for allowed in self.allowed_hosts
        ):
            error = SearchAPIError("route_host_not_allowed")
            error.category = "route_host_not_allowed"
            error.phase = "policy"
            raise error

    def fetch(
        self,
        *,
        candidate: Mapping[str, object],
        route: Mapping[str, object],
        max_bytes: int,
    ):
        self._require_allowed_route(route)
        if route["location_type"] == "arxiv_pdf":
            artifact = self.adapter.fetch_arxiv_pdf(
                str(candidate["arxiv_id"]), str(route["locator"]), max_bytes=max_bytes
            )
        elif route["location_type"] == "openalex_oa_pdf":
            try:
                artifact = self.adapter.fetch_openalex_oa_pdf(
                    str(route["locator"]), max_bytes=max_bytes
                )
            except OpenAlexOaPdfError as error:
                # Keep provider transport/validation failures on the same
                # receipt path as arXiv failures. A 403 or invalid OA route
                # must not abort the whole research run.
                normalized = SearchAPIError(str(error))
                normalized.category = str(getattr(error, "category", "provider_error"))
                raise normalized from error
        elif route["location_type"] == "local_pdf":
            root = (self.run_dir / "local-pdf").resolve(strict=True)
            candidate_path = (self.run_dir / str(route["locator"])).resolve(
                strict=True
            )
            try:
                candidate_path.relative_to(root)
            except ValueError as error:
                raise SearchAPIError("local_pdf_path_uncontained") from error
            data = candidate_path.read_bytes()
            if len(data) > max_bytes:
                raise SearchAPIError("local_pdf_too_large")
            return {
                "data": data,
                "media_type": "application/pdf",
                "license": route["license"],
            }
        else:
            raise SearchAPIError("local_pdf_not_mounted")
        return {
            "data": artifact.data,
            "media_type": artifact.media_type,
            "license": route["license"],
        }
