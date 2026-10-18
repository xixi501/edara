"""Versioned, advisory research memory; original artifacts remain authoritative."""
from __future__ import annotations

from typing import Literal
from pydantic import Field
from .contracts import Contract


MEMORY_CONTRACT = "edara.research-memory/v1"
MEMORY_CAPABILITIES = ("search_memory", "read_memory", "read_working_history")


def augment_capabilities(settings, capabilities, *, policy=False):
    if settings.get("memory_contract") != MEMORY_CONTRACT:
        return tuple(capabilities)
    extra = MEMORY_CAPABILITIES[:2] if policy else MEMORY_CAPABILITIES
    return tuple(dict.fromkeys((*capabilities, *extra)))


class MemoryReference(Contract):
    workspace_id: str
    run_id: str
    table: Literal["science_artifacts", "proposal_artifacts", "failures"]
    object_id: str
    record_sha256: str
    family_id: str | None = None
    version: int | None = None
    lineage_id: str | None = None
    lineage_basis: Literal["research_run_binding", "task_goal_lineage", "proposal_goal", "unavailable"] = "unavailable"
    source_version: str


class MemoryNotes(Contract):
    kind: Literal["working_summary"]
    notes: str = Field(min_length=1)


class SearchMemoryInput(Contract):
    query: str = ""
    kind: Literal["all", "scientific", "engineering"] = "all"
    limit: int = Field(default=10, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


class ReadMemoryInput(Contract):
    memory_id: str
    summarize: bool = False


class ReadWorkingHistoryInput(Contract):
    reference_id: str

