"""Scout contracts."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class WorkItem(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    source: str
    external_id: str
    title: str
    authors: str = ""
    year: str = ""
    url: str
    abstract: str = ""
