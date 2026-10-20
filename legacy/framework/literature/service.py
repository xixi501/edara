"""Authorized literature tools; durable identity and truth belong to the repository."""
from __future__ import annotations

import asyncio

from ..domain.contracts import FrameworkError
from ..domain.science import SourceCandidate
from ..providers.literature import normalize_search, validate_pdf_response
from .authorization import authorize_query
from .directory import document_metadata, DEFAULT_LOCATION_PAGE, MAX_LOCATION_PAGE


class LiteratureService:
    def __init__(self, repo, calls, transport, parser, selector=None):
        self.repo = repo
        self.calls = calls
        self.transport = transport
        self.parser = parser
        self.selector = selector
        self.live_config = repo.live_config() if hasattr(repo, "live_config") else None
        if getattr(getattr(repo, "workspace", None), "identity", {}).get("mode") == "live" and self.live_config is None:
            raise FrameworkError("live_not_ready", "Live literature requires its frozen run configuration")

    def _authorize(self, task, capability):
        current = self.repo.task(task.task_id)
        if current != task or capability not in current.allowed_capabilities:
            raise FrameworkError("capability_denied", "Literature tool is outside this task authorization")
        return self.repo.package(current)

    def _unavailable(self, operation_id, error):
        if self.live_config is None:
            return None
        if error.code == "prior_unknown_request":
            return {"status": "blocked_previous_unknown", "error": error.code, "retryable": False,
                "detail": "The same normalized request has an unresolved outcome. Choose a different independent query or source."}
        if error.code == "outcome_unknown":
            from ..storage.public_get import receipt
            if receipt(self.repo, operation_id) is not None:
                return {"status": "outcome_unknown", "error": error.code, "retryable": False,
                    "local_connection_closed": True,
                    "detail": "No result was received. Only the free GET account slot was released; do not repeat this request."}
        return None

    async def search(self, task, operation_id, provider, query):
        package = self._authorize(task, "search")
        authorize_query(package, provider, query)
        previous = self.repo.searches(task)
        if operation_id not in {item["operation_id"] for item in previous} and len(previous) >= package.max_searches:
            raise FrameworkError("search_denied", "Task search allowance is exhausted")

        async def send():
            raw = await self.transport.search(provider, query)
            if self.live_config is not None:
                return raw
            payload = {"provider": provider, "query": query, "raw": raw}
            return {"payload": payload, "simulation_cost_microusd": self.transport.cost_microusd}

        try:
            response = await self.calls.raw(operation_id, task, {"provider": provider, "query": query}, send, kind="search")
        except FrameworkError as error:
            unavailable = self._unavailable(operation_id, error)
            if unavailable is None:
                raise
            return {**unavailable, "provider": provider, "query": query}
        payload = response["payload"]
        try:
            if self.live_config is not None:
                from ..providers.live_literature import authorized_candidates
                candidates = (() if payload.get("diagnostic") else
                              authorized_candidates(self.live_config.retrieval, provider, payload["raw"]))
            else:
                candidates = normalize_search(provider, payload["raw"])
        except FrameworkError:
            candidates = ()
        # Storage independently verifies this derivation against the saved raw
        # provider reply, including empty versus invalid protocol status.
        return self.repo.record_search(task, operation_id, candidates)

    async def acquire(self, task, operation_id, search_id, candidate_index):
        self._authorize(task, "acquire")
        saved = next((s for s in self.repo.searches(task) if s["search_id"] == search_id), None)
        if saved is None or type(candidate_index) is not int or candidate_index < 0 or candidate_index >= len(saved["candidates"]):
            raise FrameworkError("source_denied", "Candidate is not in an authorized saved search")
        candidate = SourceCandidate.model_validate(saved["candidates"][candidate_index])
        if not candidate.pdf_url:
            return {"status": "fulltext_unavailable", "search_id": search_id, "candidate_index": candidate_index}
        source = self.repo.add_source(task, candidate, search_id)

        async def send():
            payload = await self.transport.fetch(source.source_id, candidate.pdf_url)
            if self.live_config is not None:
                return payload
            return {"payload": payload, "simulation_cost_microusd": self.transport.cost_microusd}

        try:
            response = await self.calls.raw(operation_id, task,
                {"source_id": source.source_id, "url": candidate.pdf_url}, send, kind="fetch")
        except FrameworkError as error:
            unavailable = self._unavailable(operation_id, error)
            if unavailable is None:
                raise
            return {**unavailable, "source_id": source.source_id}
        payload = response["payload"]
        try:
            raw = validate_pdf_response(payload, source.source_id, candidate.pdf_url)
        except FrameworkError as exc:
            if exc.code not in {"fetch_failed", "fetch_invalid"}:
                raise
            return {"status": "fetch_failed", "source_id": source.source_id, "error": exc.code, "detail": str(exc)}
        # Conversion has no model/network side effects. No database lock spans it.
        try:
            parsed = await asyncio.to_thread(self.parser.parse, raw)
        except FrameworkError as exc:
            if exc.code not in {"parse_failed", "parse_timeout", "parser_resources_invalid", "parser_environment_invalid"}:
                raise
            return {"status": "parse_failed", "source_id": source.source_id, "error": exc.code, "detail": str(exc)}
        document = self.repo.record_document(task, source.source_id, raw, parsed, operation_id)
        return {"status": "parsed", "source_id": source.source_id,
                "document_id": document.document_id, "parser": document.parser.model_dump(mode="json"),
                "span_count": len(document.spans), "document": document_metadata(document),
                "location_tool": "locate"}

    async def locate(self, task, query="", operation_id=None, *, document_id=None,
                     offset=0, limit=DEFAULT_LOCATION_PAGE):
        package = self._authorize(task, "locate")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_LOCATION_PAGE:
            raise FrameworkError("invalid_location_page", "Location pages require a nonnegative offset and limit from 1 to 32")
        documents = self.repo.documents(task)
        if document_id is not None and document_id not in {d.document_id for d in documents}:
            raise FrameworkError("scope_violation", "Location document is outside this task authorization")
        directory = self.repo.locate(task, query)
        if document_id is not None:
            directory = [item for item in directory if item["document_id"] == document_id]
        if self.selector is None:
            if package.selector != "lexical":
                raise FrameworkError("selector_unavailable", "The configured selector has no adapter")
        else:
            if package.selector == "jev" and not operation_id:
                raise FrameworkError("operation_required", "Jev selection needs a stable operation identity")
            by_id = {item["span_id"]: item for item in directory}
            candidates = tuple(c for c in self.repo.selection_candidates(task) if c.candidate_id in by_id)
            if candidates:
                # Rank the complete authorized scope; pagination only bounds the
                # returned metadata, never the immutable parse or candidate set.
                result = await self.selector.select(task, operation_id, query, candidates, len(candidates))
                if result.selector != package.selector:
                    raise FrameworkError("selector_mismatch", "Selector response does not match the configured adapter")
                directory = [{**by_id[identity], "score": result.scores[identity]} for identity in result.selected_ids]
        end = min(offset + limit, len(directory))
        return {"spans": directory[offset:end], "total": len(directory), "offset": offset, "limit": limit,
                "has_more": end < len(directory), "next_offset": end if end < len(directory) else None,
                "query": query, "document_id": document_id}

    def read_span(self, task, span_id):
        self._authorize(task, "read_span")
        return self.repo.read_span(task, span_id)
