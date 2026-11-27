"""Scout contracts."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class WorkItem(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    source: str
    external_id: str
    title: str
    authors: str = ""
    year: str = ""
    url: str
    abstract: str = ""
    citation_count: int | None = Field(default=None, exclude_if=lambda v: v is None)
    open_pdf_url: str = Field(default="", exclude_if=lambda v: not v)
    publication_date: str = Field(default="", exclude_if=lambda v: not v)
    doi: str = Field(default="", exclude_if=lambda v: not v)
