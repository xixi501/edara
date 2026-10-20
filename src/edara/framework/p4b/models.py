"""P4b contracts: baseline value validation."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class PairJudgment(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)
    winner: Literal["A", "B", "tie"]
    scores: dict[str, int] = Field(default_factory=dict)
    reason: str = Field(min_length=3)
