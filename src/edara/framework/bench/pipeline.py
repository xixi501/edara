"""Retired legacy benchmark row pipeline (P2 -> P3 -> P4b replaced by TreePipelineEngine)."""
from __future__ import annotations

from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..policy.runtime import load_profile


def _profile(value) -> ModelProfile:
    return load_profile(value)


def run_row(row_path: str | Path, workspace: str | Path, *, mode: str = "fake",
            parser_config: str | Path | None = None, parser_workspace: str | Path | None = None,
            model_config: str | Path | None = None, critic_config: str | Path | None = None,
            p2_budget_microusd: int = 5_000_000, p3_budget_microusd: int = 1_000_000,
            p4b_budget_microusd: int = 1_000_000, include_p4b: bool = True,
            review_model_configs=(), review_arbiter_model_config=None, topic_contract=None,
            execution_context=None) -> dict:
    raise FrameworkError(
        "legacy_pipeline_retired",
        "Legacy p2/p3/p4b benchmark row pipeline is retired; use TreePipelineEngine or ideabench-run",
    )
