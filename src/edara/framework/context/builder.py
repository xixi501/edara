"""Complete mandatory material and an explicit conservative capacity estimate."""
from __future__ import annotations

import hashlib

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


def share_dependencies(context):
    """Factor identical provenance lists, without changing scientific records.

    Stored artifacts and read tools retain their original representation. Only
    this prepared context uses references to complete lists delivered alongside
    it; no provenance is inferred from a model summary or omitted.
    """
    records = [record for field in ("artifacts", "related_artifacts")
               for record in context.get(field, ())]
    groups = {}
    for record in records:
        dependencies = record.get("dependencies")
        if isinstance(dependencies, list) and dependencies:
            raw = canonical(dependencies)
            groups.setdefault(raw, []).append(record)
    shared, replacements = {}, {}
    for raw, identical in groups.items():
        if len(identical) < 2 or len(raw) < 512:
            continue
        key = hashlib.sha256(raw).hexdigest()
        shared[key] = identical[0]["dependencies"]
        for record in identical:
            if "dependencies_ref" in record:
                raise FrameworkError("context_coverage", "Artifact already has a provenance reference")
            replacements[id(record)] = {**{k: v for k, v in record.items() if k != "dependencies"},
                                         "dependencies_ref": key}
    if not shared:
        return context
    return {**context,
            **{field: [replacements.get(id(record), record) for record in context[field]]
               for field in ("artifacts", "related_artifacts") if field in context},
            "dependency_sets": shared,
            "dependency_encoding": "sha256-canonical-list/v1: each dependencies_ref names the complete "
                                   "original dependencies list in dependency_sets; all entries apply."}


class ContextBuilder:
    def __init__(self, repo):
        self.repo = repo

    def build(self, task) -> dict:
        package = self.repo.package(task)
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
        unique, neighbors = {}, {}
        for reading in spans:
            identity = reading["ref"]["span_id"]
            neighbors[identity] = [item["ref"]["span_id"] for item in reading.get("context", ())]
            for item in (reading, *reading.get("context", ())):
                key = item["ref"]["span_id"]
                body = {"ref": item["ref"], "text": item["text"]}
                if key in unique and unique[key] != body:
                    raise FrameworkError("context_coverage", "The same immutable span has conflicting deliveries")
                unique[key] = body
        complete = [dict(body, context_span_ids=neighbors.get(key, [])) for key, body in unique.items()]
        context = {"kind": "task_package", "package": package.model_dump(mode="json"),
                "mandatory_spans": complete, "artifacts": self.repo.artifacts(task) if package.artifact_ids else [],
                "catalog": self.repo.catalog(task)}
        if package.context_artifact_ids:
            context["related_artifacts"] = self.repo.context_artifacts(task)
        if package.submission_feedback is not None:
            from ..storage.review_corrections import deliver_source_original
            context["original_source_review_submission"] = deliver_source_original(self.repo, package)
            original_reads = self.repo.science_reads(package.submission_feedback.original_task_id)
            if any(read.document_id not in package.document_ids for read in original_reads):
                raise FrameworkError("scope_violation", "Original review sources exceed the frozen correction authority")
            context["original_source_review_submission"]["readings"] = [self.repo.read_span(task, read.span_id) for read in original_reads]
        return share_dependencies(context)
