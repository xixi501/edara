"""Metadata-only document directories; source bodies require read_span.

Closed field sets prevent current table cells, or future content-bearing span
fields, from becoming untracked scientific input through a directory tool.
The immutable document and its complete parser output are never changed.
"""
from __future__ import annotations

from ..domain.science import DocumentRevision, SpanRef


DEFAULT_LOCATION_PAGE = 16
MAX_LOCATION_PAGE = 32

SPAN_FIELDS = frozenset({"key", "kind", "page", "end_page", "start", "end", "bbox", "context_keys",
    "origin", "uncertain", "run_id", "document_id", "span_id", "text_sha256"})
DOCUMENT_FIELDS = frozenset({"run_id", "document_id", "source_id", "source_revision", "raw", "parser",
    "text", "structure", "cache_key"})


def span_metadata(span: SpanRef) -> dict:
    value = span.model_dump(mode="json", include=SPAN_FIELDS)
    if span.source_view:
        value["source_view"] = {"kind": "verified_digital_cells", "original_key": span.source_view.get("original_key"),
            "meaning": "Alternate literal cell view; original parser text and flags are preserved. Read the view to inspect its exact characters and proof."}
    return value


def document_metadata(document: DocumentRevision) -> dict:
    return {**document.model_dump(mode="json", include=DOCUMENT_FIELDS),
            "span_count": len(document.spans), "location_tool": "locate"}
