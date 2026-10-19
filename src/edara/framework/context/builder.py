"""Complete mandatory material and an explicit conservative capacity estimate."""
from __future__ import annotations

import hashlib
import json

from langchain_core.messages import messages_to_dict
from langchain_core.utils.function_calling import convert_to_openai_tool

from ..domain.contracts import FrameworkError
from ..storage.blobs import canonical


def token_bound(messages, tools=()) -> int:
    """UTF-8 JSON bytes plus framing, not a claim of exact provider tokenization.

    This deliberately conservative local fake profile has no remote tokenizer.
    It includes complete message content, schemas and 1024 framing units.
    """
    return len(canonical({"messages": messages_to_dict(list(messages)),
                          "tools": [convert_to_openai_tool(t) for t in tools]})) + 1024


def check_capacity(messages, tools, input_limit: int) -> int:
    estimate = token_bound(messages, tools)
    if estimate > input_limit:
        raise FrameworkError("context_capacity", f"Complete prepared input requires {estimate} "
                             f"UTF-8-byte/framing units; authorized input limit is {input_limit}. "
                             "Split the task or authorize greater capacity; no material was trimmed.")
    return estimate


def unique_readings(readings):
    """Keep each immutable source body once and retain ordered neighbor edges."""
    unique, neighbors = {}, {}
    for reading in readings:
        identity = reading["ref"]["span_id"]
        edges = [item["ref"]["span_id"] for item in reading.get("context", ())]
        if identity in neighbors and neighbors[identity] != edges:
            raise FrameworkError("context_coverage", "The same immutable span has conflicting context edges")
        neighbors[identity] = edges
        for item in (reading, *reading.get("context", ())):
            key = item["ref"]["span_id"]
            body = {"ref": item["ref"], "text": item["text"]}
            if key in unique and unique[key] != body:
                raise FrameworkError("context_coverage", "The same immutable span has conflicting deliveries")
            unique[key] = body
    return [dict(body, context_span_ids=neighbors.get(key, [])) for key, body in unique.items()]


_SHARED_FIELDS_V2 = {"dependencies", "read_set"}
_SHARED_FIELDS = _SHARED_FIELDS_V2 | {"original_reviews", "candidates"}
_DEPENDENCY_ENCODING = (
    "sha256-canonical-list/v3: Recursively, each dependencies_ref, read_set_ref, original_reviews_ref "
    "or candidates_ref names the complete "
    "original list in dependency_sets. Expand at its original field; all entries and their order apply. "
    "Shared lists may themselves contain these references. Each SHA256 binds the fully restored canonical "
    "list. This changes no source, review, citation, task binding or authority.")


def restore_dependencies(context):
    """Restore complete input; each encoding keeps its original field rules."""
    encoding, shared = context.get("dependency_encoding"), context.get("dependency_sets")
    if encoding is None and shared is None:
        return context
    if (not isinstance(encoding, str) or not isinstance(shared, dict) or not shared
            or not encoding.startswith(("sha256-canonical-list/v1:", "sha256-canonical-list/v2:",
                                        "sha256-canonical-list/v3:"))):
        raise FrameworkError("context_coverage", "Invalid shared provenance encoding")
    fields = ({"dependencies"} if encoding.startswith("sha256-canonical-list/v1:") else
              _SHARED_FIELDS_V2 if encoding.startswith("sha256-canonical-list/v2:") else _SHARED_FIELDS)
    references = {field + "_ref": field for field in fields}
    restored, active, used = {}, set(), set()

    def expand(key):
        if (not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                or key not in shared or not isinstance(shared[key], list) or not shared[key]):
            raise FrameworkError("context_coverage", "A complete shared provenance list is missing")
        if key in active:
            raise FrameworkError("context_coverage", "Shared provenance references form a cycle")
        used.add(key)
        if key not in restored:
            active.add(key)
            value = walk(shared[key])
            if hashlib.sha256(canonical(value)).hexdigest() != key:
                raise FrameworkError("context_coverage", "Shared provenance failed its complete-list hash")
            restored[key] = value
            active.remove(key)
        return restored[key]

    def walk(value):
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key in references:
                    field = references[key]
                    if field in value:
                        raise FrameworkError("context_coverage", "Shared provenance conflicts with an inline list")
                    result[field] = expand(item)
                else:
                    result[key] = walk(item)
            return result
        return value

    result = walk({key: value for key, value in context.items()
                   if key not in {"dependency_sets", "dependency_encoding"}})
    if used != set(shared):
        raise FrameworkError("context_coverage", "A shared provenance list has no reference")
    return result


def share_dependencies(context):
    """Deliver repeated complete provenance lists once, including nested reviews.

    Only prepared input uses references. Stored records, actual reads and source
    bodies stay unchanged; restoring this encoding recovers every original field.
    """
    context = restore_dependencies(context)
    groups = {}

    def collect(value):
        if isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            if any(field + "_ref" in value for field in _SHARED_FIELDS):
                raise FrameworkError("context_coverage", "Context already has an unbound provenance reference")
            for key, item in value.items():
                if key in _SHARED_FIELDS and isinstance(item, list) and item:
                    raw = canonical(item)
                    group = groups.setdefault(raw, [item, 0])
                    group[1] += 1
                collect(item)

    collect(context)
    selected = {raw: hashlib.sha256(raw).hexdigest() for raw, (_, count) in groups.items()
                if count >= 2 and len(raw) >= 512}
    if not selected:
        return context

    def encode(value):
        if isinstance(value, list):
            return [encode(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                raw = canonical(item) if key in _SHARED_FIELDS and isinstance(item, list) and item else None
                if raw in selected:
                    result[key + "_ref"] = selected[raw]
                else:
                    result[key] = encode(item)
            return result
        return value

    shared = {key: encode(groups[raw][0]) for raw, key in sorted(selected.items())}
    result = {**encode(context), "dependency_sets": shared, "dependency_encoding": _DEPENDENCY_ENCODING}
    if restore_dependencies(result) != context:
        raise FrameworkError("context_coverage", "Shared provenance did not preserve the complete context")
    return result if len(canonical(result)) < len(canonical(context)) else context


def context_package(task, package):
    """Return the validated model-facing projection of an immutable package."""

    if task.work_kind in {"review", "check_candidate"}:
        updates = {}
        if package.acquisition_outcomes:
            updates["acquisition_outcomes"] = ()
        if updates:
            return package.model_copy(update=updates)
    return package


_context_package = context_package


def mandatory_artifact_ids(package):
    """Legacy packages require all artifacts; new packages freeze the subset."""
    if getattr(package, "context_contract", None) == "edara.research-memory/v1":
        if package.mandatory_artifact_ids is None:
            raise FrameworkError("unbound_package", "Memory context has no frozen mandatory read set")
        return package.mandatory_artifact_ids
    return package.artifact_ids


class ContextBuilder:
    def __init__(self, repo):
        self.repo = repo

    def build(self, task) -> dict:
        stored_package = self.repo.package(task)
        package = context_package(task, stored_package)
        if package.task_id != task.task_id or package.run_id != task.run_id:
            raise FrameworkError("scope_violation", "Task package belongs to another task or run")
        # read_span records every body and contextual span actually put in input.
        spans = [self.repo.read_span(task, span_id)
                 for span_id in sorted(set(package.required_span_ids))]
        found = {s["ref"]["span_id"] for s in spans}
        if found != set(package.required_span_ids):
            raise FrameworkError("context_coverage", "Mandatory source span coverage differs")
        # A required paragraph may also be returned as a neighbor of another.
        # Deliver each immutable body once and preserve the context edges by ID.
        # This removes duplication, not scientific content or mandatory coverage.
        complete = unique_readings(spans)
        required = mandatory_artifact_ids(package)
        selective = getattr(package, "context_contract", None) == "edara.research-memory/v1"
        artifacts = ([self.repo.read_artifact(task, identity) for identity in required] if selective
                     else self.repo.artifacts(task) if package.artifact_ids else [])
        context = {"kind": "task_package", "package": package.model_dump(mode="json"),
                "mandatory_spans": complete, "artifacts": artifacts,
                "catalog": self.repo.catalog(task)}
        if selective:
            optional = sorted(set(package.artifact_ids) - set(required))
            with self.repo.workspace.connection() as db:
                records = [self.repo._any_artifact(db, identity) for identity in optional]
            context["optional_artifacts"] = [{key: record[key] for key in
                ("artifact_id", "kind", "content_hash", "current", "family_id", "version") if key in record}
                for record in records]
            context["optional_artifact_rule"] = (
                "Historical background is an authorized index, not a scientific reading. Use read_artifact for "
                "an exact body and read_span for its source text before relying on it. Required scientific "
                "inputs, findings, counterevidence and their dependencies remain in artifacts.")
        if task.work_kind == "review":
            refs = {s.span_id: s for doc in self.repo.documents(task) for s in doc.spans}
            context["source_review_checklist"] = [{"artifact_id": artifact["artifact_id"],
                "required_source_span_ids": artifact["required_source_span_ids"],
                "source_constraints": [{"span_id": key, "origin": refs[key].origin, "uncertain": refs[key].uncertain,
                    "source_view": refs[key].source_view} for key in artifact["required_source_span_ids"]],
                "rule": "Exactly one verdict covering every required citation. Accepted requires all adopted original citations reliable; adding another reliable citation does not cancel an unreliable necessary citation."}
                for artifact in context["artifacts"] if artifact["artifact_id"] in package.review_artifact_ids]
            from ..domain.workspace import ScopedBlob
            from ..storage.scientific_continuation import inherited_author_report
            reports = []
            with self.repo.workspace.connection() as db:
                for identity in sorted({a["task_id"] for a in context["artifacts"] if a["artifact_id"] in package.review_artifact_ids}):
                    inherited = inherited_author_report(self.repo, db, identity)
                    if inherited is not None:
                        reports.append(inherited)
                    elif stored_package.acquisition_outcomes:
                        row = db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?", (task.run_id,identity)).fetchone()
                        if row:
                            body = self.repo.blobs.get(ScopedBlob.model_validate(json.loads(row[0])["content"]))
                            reports.append({"task_id":identity,"report":body["text"],
                                "meaning":"Author work explanation, not independent evidence or resolution."})
            if reports or stored_package.acquisition_outcomes:
                context["source_author_reports"] = reports
        if package.context_artifact_ids:
            context["related_artifacts"] = self.repo.context_artifacts(task)
        if package.submission_feedback is not None:
            from ..storage.review_corrections import deliver_source_original
            context["original_source_review_submission"] = deliver_source_original(self.repo, package)
            original_reads = self.repo.science_reads(package.submission_feedback.original_task_id)
            if any(read.document_id not in package.document_ids for read in original_reads):
                raise FrameworkError("scope_violation", "Original review sources exceed the frozen correction authority")
            original = context["original_source_review_submission"]
            readings = [self.repo.read_span(task, read.span_id) for read in original_reads]
            original["readings"] = unique_readings(readings)
            original["original_reading_span_ids"] = [read.span_id for read in original_reads]
            original["readings_encoding"] = (
                "unique-span-bodies/v1: readings contains every complete ref/text body once. "
                "original_reading_span_ids preserves the original reading order; each body's "
                "context_span_ids preserves its ordered neighbors in readings. No source, "
                "quality flag, citation or original review was changed or omitted.")
        return share_dependencies(context)
