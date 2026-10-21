"""Typed topic planning and search-coverage contracts."""
from __future__ import annotations

from pydantic import Field

from ..domain.contracts import Contract


class QueryDirection(Contract):
    name: str = Field(min_length=2, max_length=120)
    queries: tuple[str, ...] = Field(min_length=1, max_length=4)


class TopicBrief(Contract):
    topic: str = Field(min_length=3, max_length=500)
    scope: str = Field(default="", max_length=1000)
    research_questions: tuple[str, ...] = Field(default=(), max_length=8)
    query_directions: tuple[QueryDirection, ...] = Field(min_length=1, max_length=8)
    inclusion: tuple[str, ...] = Field(default=(), max_length=8)
    exclusion: tuple[str, ...] = Field(default=(), max_length=8)
    min_papers: int = Field(default=3, ge=1, le=50)
    max_papers: int = Field(default=12, ge=1, le=100)


class CoverageAssessment(Contract):
    sufficient: bool
    confidence: float = Field(ge=0, le=1)
    papers: int = Field(ge=0)
    covered: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    recommended_queries: tuple[str, ...] = ()
    recommended_admits: tuple[str, ...] = ()
    reason: str = Field(min_length=3, max_length=2000)
