"""One-command resume of an existing P2 workspace through P3 and P4b."""
from __future__ import annotations

import json
from pathlib import Path

from ..policy.entrypoints import execute_function
from ..policy.runtime import load_profile

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p3.fake import heuristic_editor, heuristic_final_review
from ..p3.runner import P3Runner
from ..p4b.experiment import P4bExperiment
from ..p4b.fake import heuristic_generate, heuristic_judge
from ..p1a.client import LiveModelClient
from ..p1b.fake import FixtureJsonClient
from ..policy.runtime import build_reviewers


def _profile(value) -> ModelProfile:
    return load_profile(value)



def run_existing(workspace: str | Path, *, mode: str = "fake", model_config: str | Path | None = None,
                 critic_config: str | Path | None = None, p3_budget_microusd: int = 1_000_000,
                 p4b_budget_microusd: int = 1_000_000, new_p3: bool = False,
                 repeats: int = 3, review_model_configs=(), review_arbiter_model_config=None,
                 execution_context=None) -> dict:
    arguments = dict(locals())
    return execute_function(workspace, kind="flow", budget_microusd=p3_budget_microusd + p4b_budget_microusd,
                            arguments=arguments, run=lambda values: _run_existing(**values))


def _run_existing(workspace: str | Path, *, mode: str = "fake", model_config: str | Path | None = None,
                 critic_config: str | Path | None = None, p3_budget_microusd: int = 1_000_000,
                 p4b_budget_microusd: int = 1_000_000, new_p3: bool = False,
                 repeats: int = 3, review_model_configs=(), review_arbiter_model_config=None,
                 execution_context=None) -> dict:
    out = Path(workspace)
    if not (out / "research.db").exists():
        raise FrameworkError("workspace_missing", "Flow needs an existing P2 workspace")
    if mode == "live" and (model_config is None or critic_config is None):
        raise FrameworkError("model_config_required", "live flow needs model and critic configs")
    profile = _profile(model_config) if model_config else None
    critic = _profile(critic_config) if critic_config else None

    p3 = P3Runner(out, mode=mode, budget_microusd=p3_budget_microusd,
                  execution_context=execution_context)
    try:
        p3.reviewers, p3.arbiter = build_reviewers(p3.db,
            {"review_model_configs": list(review_model_configs),
             "review_arbiter_model_config": review_arbiter_model_config},
            mode=mode, budget_microusd=p3_budget_microusd)
        if mode == "fake":
            fixture = FixtureJsonClient(p3_editor=heuristic_editor, p3_final_review=heuristic_final_review)
            p3.editor_client = fixture
            p3.reviewer_client = fixture
        else:
            p3.editor_client = LiveModelClient(p3.db, profile, budget_microusd=p3_budget_microusd, phase="p3")
            p3.reviewer_client = LiveModelClient(p3.db, critic, budget_microusd=p3_budget_microusd, phase="p3")
        p3_result = p3.run(force_new=new_p3)
        if p3_result.get("status") != "done":
            return {"status": "p3_failed", "workspace": str(out), "p3": p3_result}
    finally:
        p3.close()

    p4b = P4bExperiment(out, generator_client=None, judge_client=None,
                        budget_microusd=p4b_budget_microusd, repeats=repeats)
    try:
        if mode == "fake":
            fixture = FixtureJsonClient(p4b_generate=heuristic_generate, p4b_judge=heuristic_judge)
            p4b.generator_client = fixture
            p4b.judge_client = fixture
        else:
            p4b.generator_client = LiveModelClient(p4b.db, profile, budget_microusd=p4b_budget_microusd,
                                                   phase="p4b")
            p4b.judge_client = LiveModelClient(p4b.db, critic, budget_microusd=p4b_budget_microusd,
                                               phase="p4b")
        p4b_result = p4b.run()
    finally:
        p4b.close()

    result = {"status": "done", "workspace": str(out), "p3": p3_result, "p4b": p4b_result}
    (out / "flow.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                   encoding="utf-8")
    return result
