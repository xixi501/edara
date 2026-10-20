"""Authorized immutable documents and exact delivery records, shared by tasks in one run."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from urllib.parse import urlparse

from ..domain.contracts import FrameworkError
from ..domain.science import (BinaryBlob, SourceCandidate, Source, ParsedDocument,
    DocumentRevision, SpanRef, ReadRecord, TaskPackage)
from ..domain.workspace import ScopedBlob
from .blobs import canonical
from .run_repository import dump


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def aliases(candidate):
    result = [f"provider:{candidate.provider}:{candidate.record_id}"]
    if candidate.doi:
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", candidate.doi.strip(), flags=re.I).lower()
        result.insert(0, "doi:" + doi)
    if candidate.arxiv_id:
        value = re.sub(r"^https?://arxiv\.org/abs/", "", candidate.arxiv_id.strip())
        result.append("arxiv:" + re.sub(r"v\d+$", "", value))
    return tuple(result)


class ScienceSources:
    def _live_retrieval(self, db):
        from .live_binding import config_for
        return config_for(self, db)

    def _check_live_operation_limit(self, db, kind, *, including_current):
        config = self._live_retrieval(db)
        if config is None:
            return None
        # Fulltext volume is claimed atomically before a send and counted only
        # after a complete PDF has been validated. Metadata/failures are separate.
        if kind == "fetch":
            return config
        campaign_id = self._info(db)["campaign_id"]
        from .fulltexts import check_search_admission
        if not including_current:
            # The ledger already handled reuse of an existing operation before
            # asking this authorization method about a new prepared search.
            reason = check_search_admission(db, campaign_id, None)
            if reason:
                raise FrameworkError("resource_limit", reason)
        limit = config.retrieval.max_searches
        count = db.execute("SELECT COUNT(*) FROM operations WHERE campaign_id=? AND kind='search'", (campaign_id,)).fetchone()[0]
        if count > limit or not including_current and count >= limit:
            raise FrameworkError("resource_limit", "Cumulative live search allowance is exhausted for this campaign")
        return config

    @staticmethod
    def _check_candidate_authorized(config, candidate):
        if config is not None:
            from ..providers.live_literature import identity_hashes
            if set(config.retrieval.forbidden_identity_hashes).intersection(identity_hashes(candidate)):
                raise FrameworkError("source_denied", "Source identity is excluded from this run's materials")

    def _package(self, db, task):
        self._check_task(db, task)
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=? AND package_id=?",
                         (self.run_id, task.task_id, task.package_id)).fetchone()
        if not row:
            raise FrameworkError("unauthorized", "Task has no scientific material authorization")
        package = TaskPackage.model_validate_json(row[0])
        if task.work_kind in {"synthesize", "resolve_gap"} and package.eligible_evidence_ids is None:
            settings = json.loads(self._question(db, task.target_id)["data"])
            if settings.get("eligible_evidence_contract") == "edara.eligible-evidence/v1":
                raise FrameworkError("invalid_evidence_contract", "New synthesis packages require frozen eligible_evidence_ids")
        return package

    def package(self, task):
        with self.workspace.connection() as db:
            return self._package(db, task)

    def _service(self, db, task, operation_id, kind):
        self._check_task(db, task)
        row = self._operation(db, operation_id, task.task_id)
        if row["kind"] != kind or not row["response_ref"]:
            raise FrameworkError("unbound_response", "Source facts require the original received service response")
        request = self.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
        response = self.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
        return request.get("request", request), response["payload"]

    def record_search(self, task, operation_id, candidates):
        candidates = tuple(SourceCandidate.model_validate(x) for x in candidates)
        with self.workspace.transaction() as db:
            package = self._package(db, task)
            if "search" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot discover sources")
            request, payload = self._service(db, task, operation_id, "search")
            provider, query = request.get("provider"), request.get("query", "")
            from ..literature.authorization import authorize_query
            authorize_query(package, provider, query)
            config = self._check_live_operation_limit(db, "search", including_current=True)
            from ..providers.literature import normalize_search
            if "raw" not in payload or payload.get("provider") != provider or payload.get("query") != query:
                raise FrameworkError("unbound_response", "Search response lacks its original provider payload")
            detail = None
            try:
                if config is not None:
                    from ..providers.live_literature import authorized_candidates
                    if payload.get("diagnostic"):
                        if "diagnostic_detail" in payload:
                            # Error text is derived data too. Verify it against
                            # the captured provider body before showing it to a
                            # worker or persisting it in a search receipt.
                            try:
                                authorized_candidates(config.retrieval, provider, payload["raw"])
                            except FrameworkError as derived:
                                if derived.code != payload["diagnostic"] or str(derived) != payload["diagnostic_detail"]:
                                    raise FrameworkError("unbound_response", "Search diagnostic differs from its saved provider body") from derived
                                detail = str(derived)
                            else:
                                raise FrameworkError("unbound_response", "Search diagnostic is not supported by its saved provider body")
                        raise FrameworkError(str(payload["diagnostic"]), "Saved live search has an explicit transport or protocol failure")
                    normalized = authorized_candidates(config.retrieval, provider, payload["raw"])
                else:
                    normalized = normalize_search(provider, payload["raw"])
                status, error = ("ok" if normalized else "empty"), None
            except FrameworkError as exc:
                if exc.code == "unbound_response":
                    raise
                normalized, status, error = (), "failed", exc.code
            if tuple(normalized) != candidates:
                raise FrameworkError("unbound_response", "Candidates differ from the saved search response")
            if any(x.provider != provider for x in candidates):
                raise FrameworkError("unbound_response", "Candidate provider differs from the saved request")
            search_id = "search-" + digest([self.run_id, operation_id])[:24]
            data = {"search_id": search_id, "operation_id": operation_id, "provider": provider,
                    "query": query, "status": status,
                    "candidates": [c.model_dump(mode="json") for c in candidates], "error": error}
            if detail is not None:
                data["error_detail"] = detail
            old = db.execute("SELECT data FROM searches WHERE run_id=? AND search_id=?", (self.run_id, search_id)).fetchone()
            if old:
                if json.loads(old[0]) != data:
                    raise FrameworkError("identity_conflict", "A saved search cannot change")
                return data
            count = db.execute("SELECT COUNT(*) FROM searches WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0]
            if count >= package.max_searches:
                raise FrameworkError("resource_limit", "Search allowance exhausted")
            db.execute("INSERT INTO searches VALUES (?,?,?,?,?)", (self.run_id, search_id, task.task_id, operation_id, dump(data)))
            self._consume(db, task.task_id, (operation_id,), search_id)
            return data

    def searches(self, task):
        with self.workspace.connection() as db:
            self._package(db, task)
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM searches WHERE run_id=? AND task_id=? ORDER BY rowid", (self.run_id, task.task_id))]

    def add_source(self, task, candidate, search_id):
        candidate = SourceCandidate.model_validate(candidate)
        with self.workspace.transaction() as db:
            package = self._package(db, task)
            if "acquire" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot acquire new sources")
            search = db.execute("SELECT data FROM searches WHERE run_id=? AND task_id=? AND search_id=?", (self.run_id, task.task_id, search_id)).fetchone()
            if not search or candidate.model_dump(mode="json") not in json.loads(search[0])["candidates"]:
                raise FrameworkError("scope_violation", "Source was not returned by this task's approved search")
            config = self._live_retrieval(db)
            source = self._register_source(db, candidate, task.target_id)
            source_id = source.source_id
            count = db.execute("SELECT COUNT(*) FROM task_sources WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0]
            exists = db.execute("SELECT 1 FROM task_sources WHERE run_id=? AND task_id=? AND source_id=?", (self.run_id, task.task_id, source_id)).fetchone()
            if config is None and not exists and count >= package.max_sources:
                raise FrameworkError("resource_limit", "Source allowance exhausted")
            db.execute("INSERT OR IGNORE INTO task_sources VALUES (?,?,?)", (self.run_id, task.task_id, source_id))
            return source

    def _register_source(self, db, candidate, target_id):
        """Internal identity binding after a search or operator import was checked."""
        candidate = SourceCandidate.model_validate(candidate)
        self._check_candidate_authorized(self._live_retrieval(db), candidate)
        keys = aliases(candidate)
        hits = {r[0] for key in keys for r in db.execute(
            "SELECT source_id FROM source_aliases WHERE run_id=? AND alias=?", (self.run_id, key))}
        if len(hits) > 1:
            raise FrameworkError("ambiguous_source", "Source aliases disagree; explicit disambiguation is required")
        source_id = next(iter(hits)) if hits else "source-" + digest([self.run_id, keys[0]])[:24]
        old = db.execute("SELECT data FROM sources WHERE run_id=? AND source_id=?", (self.run_id, source_id)).fetchone()
        if old:
            source = Source.model_validate_json(old[0])
            if candidate not in source.candidates:
                source = source.model_copy(update={"revision": source.revision + 1, "candidates": (*source.candidates, candidate)})
                db.execute("UPDATE sources SET data=? WHERE run_id=? AND source_id=?", (dump(source), self.run_id, source_id))
        else:
            source = Source(run_id=self.run_id, source_id=source_id, work_key=keys[0], revision=1, candidates=(candidate,))
            db.execute("INSERT INTO sources VALUES (?,?,?,?)", (self.run_id, source_id, keys[0], dump(source)))
        db.execute("INSERT OR IGNORE INTO source_revisions VALUES (?,?,?,?)", (self.run_id, source_id, source.revision, dump(source)))
        for key in keys:
            db.execute("INSERT OR IGNORE INTO source_aliases VALUES (?,?,?)", (self.run_id, key, source_id))
        db.execute("INSERT OR IGNORE INTO source_targets VALUES (?,?,?)", (self.run_id, source_id, target_id))
        return source

    def _source_ids(self, db, task):
        package = self._package(db, task)
        return set(package.source_ids) | {r[0] for r in db.execute("SELECT source_id FROM task_sources WHERE run_id=? AND task_id=?", (self.run_id, task.task_id))}

    def catalog(self, task):
        with self.workspace.connection() as db:
            ids = self._source_ids(db, task)
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM sources WHERE run_id=? ORDER BY source_id", (self.run_id,)) if json.loads(r[0])["source_id"] in ids]

    def record_document(self, task, source_id, raw, parsed, operation_id):
        parsed = ParsedDocument.model_validate(parsed)
        if not isinstance(raw, bytes) or len(raw) > 32 * 1024 * 1024 or not raw.startswith(b"%PDF-"):
            raise FrameworkError("invalid_pdf", "Expected a bounded PDF response")
        # Files are durable before a database transaction can refer to them.
        raw_ref = self.binary.put(raw, "application/pdf")
        text_ref, structure_ref = self.blobs.put(parsed.text), self.blobs.put(parsed.structure)
        with self.workspace.transaction() as db:
            if "acquire" not in task.allowed_capabilities or source_id not in self._source_ids(db, task):
                raise FrameworkError("unauthorized", "Source is outside this task's acquisition scope")
            request, payload = self._service(db, task, operation_id, "fetch")
            config = self._check_live_operation_limit(db, "fetch", including_current=True)
            try:
                saved = base64.b64decode(payload["body_base64"], validate=True)
            except (ValueError, KeyError) as exc:
                raise FrameworkError("invalid_pdf", "Saved response contains no complete PDF") from exc
            if payload.get("source_id") != source_id or request.get("source_id") != source_id or saved != raw or payload.get("sha256") != raw_ref.sha256:
                raise FrameworkError("unbound_response", "PDF differs from the received source-bound response")
            source = Source.model_validate_json(db.execute("SELECT data FROM sources WHERE run_id=? AND source_id=?", (self.run_id, source_id)).fetchone()[0])
            for candidate in source.candidates:
                self._check_candidate_authorized(config, candidate)
            allowed = {c.pdf_url for c in source.candidates if c.pdf_url}
            if request.get("url", request.get("requested_url")) not in allowed:
                raise FrameworkError("scope_violation", "Fetch location is not bound to the source")
            doc = self._store_document(db, source, raw_ref, text_ref, structure_ref, parsed, operation_id)
            self._consume(db, task.task_id, (operation_id,), operation_id + ":acquisition")
            if hasattr(self, "_refresh_proposal_invalidations"):
                self._refresh_proposal_invalidations(db, doc.document_id)
            return doc

    def _store_document(self, db, source, raw_ref, text_ref, structure_ref, parsed, operation_id):
        """Persist one validated parse; callers prove either fetch or import origin."""
        source_id = source.source_id
        cache_key = digest([raw_ref.sha256, parsed.parser.model_dump(mode="json")])
        parser_key = digest(parsed.parser.model_dump(mode="json"))
        fingerprint = digest([source_id, raw_ref.sha256, parsed.model_dump(mode="json")])
        prior = db.execute("SELECT document_id,fingerprint FROM document_receipts WHERE run_id=? AND operation_id=? AND parser_key=?", (self.run_id, operation_id, parser_key)).fetchone()
        if prior:
            if prior[1] != fingerprint:
                raise FrameworkError("identity_conflict", "A parse receipt cannot change its saved locations or content")
            return DocumentRevision.model_validate_json(db.execute("SELECT data FROM documents WHERE run_id=? AND document_id=?", (self.run_id, prior[0])).fetchone()[0])
        old = db.execute("SELECT data FROM documents WHERE run_id=? AND source_id=? AND cache_key=?", (self.run_id, source_id, cache_key)).fetchone()
        if old:
            doc = DocumentRevision.model_validate_json(old[0])
            old_spans = [s.model_dump(exclude={"run_id", "document_id", "span_id", "text_sha256"}) for s in doc.spans]
            if doc.text != text_ref or doc.structure != structure_ref or old_spans != [s.model_dump() for s in parsed.spans]:
                raise FrameworkError("identity_conflict", "Identical parser inputs produced different content")
            # A continuation can deliberately remove an invalidated head. Only
            # an actual, fully matching reparse may restore that cached parse;
            # replaying an older parse cannot replace an existing newer head.
            db.execute("INSERT OR IGNORE INTO document_heads VALUES (?,?,?)", (self.run_id, source_id, doc.document_id))
        else:
            doc_id = "doc-" + digest([self.run_id, source_id, cache_key])[:24]
            spans = tuple(SpanRef(**s.model_dump(), run_id=self.run_id, document_id=doc_id,
                span_id=doc_id + ":" + s.key, text_sha256=hashlib.sha256(parsed.text[s.start:s.end].encode()).hexdigest()) for s in parsed.spans)
            doc = DocumentRevision(run_id=self.run_id, document_id=doc_id, source_id=source_id,
                source_revision=source.revision, raw=raw_ref, parser=parsed.parser, text=text_ref,
                structure=structure_ref, spans=spans, cache_key=cache_key)
            db.execute("INSERT INTO documents VALUES (?,?,?,?,?)", (self.run_id, doc_id, source_id, cache_key, dump(doc)))
        if not old:
            db.execute("INSERT INTO document_heads VALUES (?,?,?) ON CONFLICT(run_id,source_id) DO UPDATE SET document_id=excluded.document_id", (self.run_id, source_id, doc.document_id))
        db.execute("INSERT INTO document_receipts VALUES (?,?,?,?,?)", (self.run_id, operation_id, parser_key, doc.document_id, fingerprint))
        return doc

    def _documents(self, db, task):
        package = self._package(db, task)
        ids = set(package.document_ids)
        for row in db.execute("SELECT h.document_id FROM document_heads h JOIN task_sources s ON h.run_id=s.run_id AND h.source_id=s.source_id WHERE s.run_id=? AND s.task_id=?", (self.run_id, task.task_id)):
            ids.add(row[0])
        ids.update(r[0] for r in db.execute("SELECT d.document_id FROM document_receipts d JOIN operations o ON d.run_id=o.run_id AND d.operation_id=o.operation_id WHERE o.run_id=? AND o.task_id=?", (self.run_id, task.task_id)))
        return tuple(DocumentRevision.model_validate_json(r[0]) for r in db.execute("SELECT data FROM documents WHERE run_id=? ORDER BY document_id", (self.run_id,)) if json.loads(r[0])["document_id"] in ids)

    def documents(self, task):
        with self.workspace.connection() as db:
            return self._documents(db, task)

    def read_span(self, task, span_id):
        with self.workspace.transaction() as db:
            if "read_span" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot read scientific source text")
            for doc in self._documents(db, task):
                span = next((s for s in doc.spans if s.span_id == span_id), None)
                if span is None:
                    continue
                text = self.blobs.get(doc.text)
                by_key = {s.key: s for s in doc.spans}
                # The parser supplies structural neighbors, including table notes.
                # Context is explicitly local. Recursing an adjacent-paragraph
                # chain would turn a single span request into the entire paper.
                selected = [span, *(by_key[key] for key in span.context_keys if key != span.key)]
                delivered = []
                for item in selected:
                    body = text[item.start:item.end]
                    if hashlib.sha256(body.encode()).hexdigest() != item.text_sha256:
                        raise FrameworkError("corrupt_state", "Span text failed its immutable binding")
                    read = ReadRecord(run_id=self.run_id, task_id=task.task_id, document_id=doc.document_id,
                                      span_id=item.span_id, text_sha256=item.text_sha256)
                    db.execute("INSERT OR IGNORE INTO science_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, item.span_id, dump(read)))
                    delivered.append({"ref": item.model_dump(mode="json"), "text": body})
                return {**delivered[0], "context": delivered[1:]}
        raise FrameworkError("unauthorized", "Span is outside the task's frozen document scope")

    def _science_reads(self, db, task_id):
        self._task(db, task_id)
        return tuple(ReadRecord.model_validate_json(r[0]) for r in db.execute("SELECT data FROM science_reads WHERE run_id=? AND task_id=? ORDER BY span_id", (self.run_id, task_id)))

    def science_reads(self, task_id):
        with self.workspace.connection() as db:
            return self._science_reads(db, task_id)
