"""Complete mandatory material and an explicit conservative capacity estimate."""
from __future__ import annotations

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
        return {"kind": "task_package", "package": package.model_dump(mode="json"),
                "mandatory_spans": spans, "artifacts": self.repo.artifacts(task) if package.artifact_ids else [],
                "catalog": self.repo.catalog(task)}
