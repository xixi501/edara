"""P4a contracts: controlled rubric-evolution experiment."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

from ..p3.models import RubricRating


class JudgeOutput(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    verdict: Literal["accepted", "accepted_with_limits", "incomplete", "rejected"]
    ratings: tuple[RubricRating, ...] = ()
    reason: str = Field(min_length=3)
