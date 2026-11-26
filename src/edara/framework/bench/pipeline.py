"""One-command benchmark row pipeline: row.json -> P2 -> P3 -> P4b."""
from __future__ import annotations

import json
from pathlib import Path

from ..policy.entrypoints import execute_function
from ..policy.runtime import load_profile

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1b.fake import FixtureJsonClient
from ..p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic,
                       heuristic_p2_gaps, heuristic_p2_ideas, heuristic_p2_method,
                       heuristic_p2_method_critic)
from ..p2.runner import P2Runner
from ..p3.fake import heuristic_editor, heuristic_final_review
from ..p3.runner import P3Runner
from ..p4b.experiment import P4bExperiment
from ..p4b.fake import heuristic_generate, heuristic_judge
from .case import papers_for_row
from ..policy.runtime import build_reviewers
from ..research.service import ResearchService
from ..storage.readonly import open_readonly_sqlite


def _profile(value) -> ModelProfile:
    return load_profile(value)



def run_row(row_path: str | Path, workspace: str | Path, *, mode: str = "fake",
            parser_config: str | Path | None = None, parser_workspace: str | Path | None = None,
            model_config: str | Path | None = None, critic_config: str | Path | None = None,
            p2_budget_microusd: int = 5_000_000, p3_budget_microusd: int = 1_000_000,
            p4b_budget_microusd: int = 1_000_000, include_p4b: bool = True,
            review_model_configs=(), review_arbiter_model_config=None, topic_contract=None,
            execution_context=None) -> dict:
    arguments = dict(locals())
    if mode == "live" and topic_contract is None:
        raise FrameworkError("topic_contract_required", "Live raw-row research requires an explicit TopicContract JSON")
    existing = Path(workspace) / "research.db"
    if existing.exists():
        from ..execution.context import current_context
        check = open_readonly_sqlite(existing)
        try:
            active = current_context(check)
            has_papers = check.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            explicit_resume = (execution_context or {}).get("execution_id")
            if not explicit_resume and (not active or has_papers):
                raise FrameworkError("workspace_not_empty", "Pipeline needs a fresh execution workspace")
        finally:
            check.close()
    return execute_function(workspace, kind="bench_row", budget_microusd=p2_budget_microusd + p3_budget_microusd + (p4b_budget_microusd if include_p4b else 0),
                            arguments=arguments, run=lambda values: _run_row(**values))


def _run_row(row_path: str | Path, workspace: str | Path, *, mode: str = "fake",
            parser_config: str | Path | None = None, parser_workspace: str | Path | None = None,
            model_config: str | Path | None = None, critic_config: str | Path | None = None,
            p2_budget_microusd: int = 5_000_000, p3_budget_microusd: int = 1_000_000,
            p4b_budget_microusd: int = 1_000_000, include_p4b: bool = True,
            review_model_configs=(), review_arbiter_model_config=None, topic_contract=None,
            execution_context=None) -> dict:
    out = Path(workspace)
    if mode == "live" and topic_contract is None:
        raise FrameworkError("topic_contract_required", "Live raw-row research requires an explicit TopicContract JSON with RQs and scope")
    review_config = {"review_model_configs": list(review_model_configs),
                     "review_arbiter_model_config": review_arbiter_model_config}
    out.mkdir(parents=True, exist_ok=True)
    papers = papers_for_row(row_path)
    parser = (dict(parser_config) if isinstance(parser_config, dict) else json.loads(Path(parser_config).read_text(encoding="utf-8"))) if parser_config else None
    profile = _profile(model_config) if model_config else None
    critic = _profile(critic_config) if critic_config else None
    if mode == "live" and (profile is None or critic is None):
        raise FrameworkError("model_config_required", "live pipeline needs model and critic configs")

    p2 = P2Runner(out, papers, mode=mode, budget_microusd=p2_budget_microusd,
                  parser_config=parser, parser_workspace=parser_workspace or (out / "parser-cache"),
                  max_sections=3, execution_context=execution_context)
    try:
        p2.reviewers, p2.arbiter = build_reviewers(p2.db, review_config, mode=mode,
                                                  budget_microusd=p2_budget_microusd)
        if topic_contract is not None:
            contract = (json.loads(Path(topic_contract).read_text(encoding="utf-8"))
                        if isinstance(topic_contract, (str, Path)) else dict(topic_contract))
            svc = ResearchService(p2.db.conn)
            svc.initialize()
            svc.register_contract(contract)
        if mode == "fake":
            p2.atomize_client = FakeModelClient(p2.db, atomizer=heuristic_fake_atomizer,
                                                linker=heuristic_fake_linker)
            fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                        p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                        p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                        p2_method_critic=heuristic_p2_method_critic)
            p2.canonical_client = p2.cross_client = p2.gap_client = fixture
            p2.idea_client = p2.method_client = fixture
            p2.critic_client = fixture
        else:
            client = LiveModelClient(p2.db, profile, budget_microusd=p2_budget_microusd, phase="p2")
            p2.atomize_client = p2.canonical_client = p2.cross_client = p2.gap_client = client
            p2.idea_client = p2.method_client = client
            p2.critic_client = LiveModelClient(p2.db, critic, budget_microusd=p2_budget_microusd, phase="p2")
        p2_result = p2.run()
        if p2_result.get("status") != "done":
            return {"status": "p2_failed", "workspace": str(out), "p2": p2_result}
    finally:
        p2.close()

    p3 = P3Runner(out, mode=mode, budget_microusd=p3_budget_microusd,
                  execution_context=execution_context)
    try:
        p3.reviewers, p3.arbiter = build_reviewers(p3.db, review_config, mode=mode,
                                                  budget_microusd=p3_budget_microusd)
        if mode == "fake":
            fixture = FixtureJsonClient(p3_editor=heuristic_editor, p3_final_review=heuristic_final_review)
            p3.editor_client = fixture
            p3.reviewer_client = fixture
        else:
            p3.editor_client = LiveModelClient(p3.db, profile, budget_microusd=p3_budget_microusd, phase="p3")
            p3.reviewer_client = LiveModelClient(p3.db, critic, budget_microusd=p3_budget_microusd, phase="p3")
        p3_result = p3.run()
        if p3_result.get("status") != "done":
            return {"status": "p3_failed", "workspace": str(out), "p2": p2_result, "p3": p3_result}
    finally:
        p3.close()

    if not include_p4b:
        result = {"status": "p3_done", "workspace": str(out), "p2": p2_result, "p3": p3_result}
        (out / "pipeline.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8")
        return result

    p4b = P4bExperiment(out, generator_client=None, judge_client=None,
                        budget_microusd=p4b_budget_microusd, repeats=3)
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

    result = {"status": "done", "workspace": str(out), "p2": p2_result, "p3": p3_result, "p4b": p4b_result}
    (out / "pipeline.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    return result
