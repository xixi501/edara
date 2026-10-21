"""CLI for the mission Policy planner and bounded executor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..p1b.fake import FixtureJsonClient
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic,
                       heuristic_p2_gaps, heuristic_p2_ideas, heuristic_p2_method,
                       heuristic_p2_method_critic)
from ..scout.coverage import CoverageJudge
from ..scout.fake import heuristic_search
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient, SemanticScholarClient
from ..topic.planner import TopicPlanner
from ..topic.review import AlignmentPanel, TopicReviewer
from .control import set_status
from .dispatch import Dispatcher
from .loop import PolicyLoop
from .model import PolicyModel
from .state import plan


def _profile(path: Path) -> ModelProfile:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _p2_clients(db, args, budget):
    if args.mode == "fake":
        atomize = FakeModelClient(db, atomizer=heuristic_fake_atomizer, linker=heuristic_fake_linker)
        fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                    p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                    p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                    p2_method_critic=heuristic_p2_method_critic)
        return {"atomize": atomize, "canonical": fixture, "cross": fixture, "gap": fixture,
                "idea": fixture, "critic": fixture, "method": fixture}
    if args.p2_model_config is None:
        return {}
    profile = _profile(args.p2_model_config)
    critic_profile = _profile(args.p2_critic_model_config) if args.p2_critic_model_config else profile
    names = ("atomize", "canonical", "cross", "gap", "idea", "critic", "method")
    return {name: LiveModelClient(db, critic_profile if name == "critic" else profile,
                                  budget_microusd=budget, phase="p2") for name in names}


def _alignment_panel(workspace, paths, budget, *, mode: str = "topic", arbiter_path=None):
    if not paths:
        return None
    db = Database(workspace / "research.db")
    reviewers = []
    for index, path in enumerate(paths):
        profile = _profile(path)
        reviewers.append(TopicReviewer(
            LiveModelClient(db, profile, budget_microusd=budget, phase="alignment"),
            reviewer=f"{mode}-{index + 1}", family=profile.model_family, mode=mode))
    arbiter = None
    if arbiter_path:
        profile = _profile(arbiter_path)
        arbiter = TopicReviewer(
            LiveModelClient(db, profile, budget_microusd=budget, phase="alignment_arbiter"),
            reviewer=f"{mode}-arbiter", family=profile.model_family, mode=mode)
    return AlignmentPanel(db, reviewers, kind="p3_proposal" if mode == "topic" else f"p3_{mode}",
                          arbiter=arbiter)


def _supplement_search(args):
    if args.mode == "fake":
        return FakeSearchClient(heuristic_search)
    factories = {"arxiv": ArxivSearchClient, "semantic_scholar": SemanticScholarClient,
                 "openalex": OpenAlexClient, "crossref": CrossrefClient}
    names = [name.strip() for name in args.supplement_source.split(",") if name.strip()]
    clients = [factories[name]() for name in names if name in factories]
    if not clients:
        raise FrameworkError("unknown_source", args.supplement_source)
    return clients[0] if len(clients) == 1 else MultiSearchClient(clients)


class StopPolicy:
    """Deterministic fake policy for CLI smoke tests."""
    def decide(self, observation, *, repair_error=None, job_id=None):
        from .models import PolicyDecision
        return PolicyDecision(action="stop", reason="fake policy stop")

    def audit(self, decision, observation, *, job_id=None):
        raise RuntimeError("fake policy has no audit")


def _parser():
    p = argparse.ArgumentParser(description="E-DARA mission policy planner/executor")
    c = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "state"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="live")
    run.add_argument("--execute", action="store_true")
    run.add_argument("--allow-new-version", action="store_true")
    run.add_argument("--max-steps", type=int, default=4)
    run.add_argument("--budget-microusd", type=int, default=50_000)
    run.add_argument("--policy-model-config", type=Path)
    run.add_argument("--audit-model-config", type=Path)
    run.add_argument("--alignment-model-config", type=Path, action="append", default=[])
    run.add_argument("--alignment-arbiter-model-config", type=Path)
    run.add_argument("--p3-editor-model-config", type=Path)
    run.add_argument("--p3-reviewer-model-config", type=Path)
    run.add_argument("--p4b-generator-model-config", type=Path)
    run.add_argument("--p4b-judge-model-config", type=Path)
    run.add_argument("--topic-model-config", type=Path)
    run.add_argument("--coverage-model-config", type=Path)
    run.add_argument("--min-papers", type=int, default=3)
    run.add_argument("--max-papers", type=int, default=12)
    run.add_argument("--p2-model-config", type=Path)
    run.add_argument("--p2-critic-model-config", type=Path)
    run.add_argument("--p2-parser-config", type=Path)
    run.add_argument("--supplement-source", default="openalex")
    run.add_argument("--supplement-admission-mode", choices=("fake", "live"), default="fake")
    run.add_argument("--supplement-admission-model-config", type=Path)
    run.add_argument("--parser-config", type=Path)
    run.add_argument("--supplement-document", type=Path)
    run.add_argument("--resume")
    run.add_argument("--retry-unknown", action="store_true")
    run.add_argument("--skip-optional", action="store_true")
    runs = c.add_parser("runs")
    runs.add_argument("--workspace", type=Path, required=True)
    show = c.add_parser("show")
    show.add_argument("--workspace", type=Path, required=True)
    show.add_argument("--run", required=True)
    for name, status in (("pause", "paused"), ("cancel", "cancelled"), ("stop", "stopped")):
        control = c.add_parser(name)
        control.add_argument("--workspace", type=Path, required=True)
        control.add_argument("--run", required=True)
    budget = c.add_parser("budget")
    budget.add_argument("--workspace", type=Path, required=True)
    budget.add_argument("--run", required=True)
    budget.add_argument("--amount-microusd", type=int, required=True)
    budget.add_argument("--actor", default="user")
    budget.add_argument("--reason", required=True)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in {"plan", "state"}:
            print(json.dumps(plan(args.workspace), ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        if args.command in {"pause", "cancel", "stop"}:
            print(json.dumps(set_status(args.workspace, args.run,
                                        {"pause": "paused", "cancel": "cancelled", "stop": "stopped"}[args.command]),
                             ensure_ascii=False, indent=2))
            return 0
        if args.command == "budget":
            from .budget import grant
            print(json.dumps(grant(args.workspace, args.run, args.amount_microusd,
                                   actor=args.actor, reason=args.reason), ensure_ascii=False, indent=2))
            return 0
        if args.command == "runs":
            db = Database(args.workspace / "research.db")
            rows = [dict(row) for row in db.fetchall("SELECT policy_run_id,status,mode,started_at,ended_at "
                                                     "FROM policy_runs ORDER BY rowid DESC LIMIT 20")]
            db.close()
            print(json.dumps({"runs": rows}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "show":
            db = Database(args.workspace / "research.db")
            run = db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (args.run,))
            steps = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? "
                                                      "ORDER BY step", (args.run,))]
            db.close()
            print(json.dumps({"run": dict(run) if run else None, "steps": steps}, ensure_ascii=False,
                             indent=2, default=str))
            return 0
        if args.command == "run":
            if args.mode == "fake":
                policy = StopPolicy()
                audit = None
                dispatcher = Dispatcher(args.workspace, mode="fake")
            else:
                if args.policy_model_config is None:
                    raise FrameworkError("model_config_required", "live policy needs --policy-model-config")
                memory = Database(args.workspace / "research.db")
                policy = PolicyModel(LiveModelClient(memory, _profile(args.policy_model_config),
                                                       budget_microusd=args.budget_microusd, phase="policy"))
                audit = (PolicyModel(LiveModelClient(memory, _profile(args.audit_model_config),
                                                       budget_microusd=args.budget_microusd, phase="policy_audit"))
                         if args.audit_model_config else None)
                p3_editor = (LiveModelClient(memory, _profile(args.p3_editor_model_config),
                                             budget_microusd=args.budget_microusd, phase="p3")
                             if args.p3_editor_model_config else None)
                p3_reviewer = (LiveModelClient(memory, _profile(args.p3_reviewer_model_config),
                                               budget_microusd=args.budget_microusd, phase="p3")
                               if args.p3_reviewer_model_config else None)
                p4b_generator = (LiveModelClient(memory, _profile(args.p4b_generator_model_config),
                                                 budget_microusd=args.budget_microusd, phase="p4b")
                                 if args.p4b_generator_model_config else None)
                p4b_judge = (LiveModelClient(memory, _profile(args.p4b_judge_model_config),
                                             budget_microusd=args.budget_microusd, phase="p4b")
                             if args.p4b_judge_model_config else None)
                p2_parser = json.loads(args.p2_parser_config.read_text(encoding="utf-8")) if args.p2_parser_config else None
                parser_config = json.loads(args.parser_config.read_text(encoding="utf-8")) if args.parser_config else None
                alignment_panel = _alignment_panel(args.workspace, args.alignment_model_config,
                                                   args.budget_microusd, mode="topic",
                                                   arbiter_path=args.alignment_arbiter_model_config)
                experiment_panel = _alignment_panel(args.workspace, args.alignment_model_config,
                                                    args.budget_microusd, mode="experiment",
                                                    arbiter_path=args.alignment_arbiter_model_config)
                claim_panel = _alignment_panel(args.workspace, args.alignment_model_config,
                                               args.budget_microusd, mode="claim",
                                               arbiter_path=args.alignment_arbiter_model_config)
                dispatcher = Dispatcher(args.workspace, mode="live", p3_editor=p3_editor,
                                       p3_reviewer=p3_reviewer, p4b_generator=p4b_generator,
                                       p4b_judge=p4b_judge,
                                       alignment_panel=alignment_panel,
                                       experiment_panel=experiment_panel,
                                       claim_panel=claim_panel,
                                       p2_clients=_p2_clients(memory, args, args.budget_microusd),
                                       p2_parser_config=p2_parser,
                                       supplement_search=_supplement_search(args),
                                       scout_search=_supplement_search(args),
                                       admission_mode=args.supplement_admission_mode,
                                       admission_model_config=args.supplement_admission_model_config,
                                       parser_config=parser_config,
                                       supplement_document=args.supplement_document,
                                       topic_planner=TopicPlanner(
                                           LiveModelClient(memory, _profile(args.topic_model_config or args.policy_model_config),
                                                           budget_microusd=args.budget_microusd, phase="topic"),
                                           min_papers=args.min_papers, max_papers=args.max_papers),
                                       coverage_judge=CoverageJudge(
                                           LiveModelClient(memory, _profile(args.coverage_model_config or args.audit_model_config),
                                                           budget_microusd=args.budget_microusd, phase="coverage")
                                           if (args.coverage_model_config or args.audit_model_config) else None,
                                           min_papers=args.min_papers, max_papers=args.max_papers),
                                       min_papers=args.min_papers, max_papers=args.max_papers)
            config = {key: ([str(item) for item in value] if key == "alignment_model_config" else
                            str(value) if isinstance(value, Path) else value)
                      for key, value in vars(args).items() if key not in {"command", "workspace"}}
            result = PolicyLoop(args.workspace, policy, dispatcher, mode=args.mode,
                                max_steps=args.max_steps, budget_microusd=args.budget_microusd,
                                allow_new_version=args.allow_new_version, execute=args.execute,
                                audit_model=audit, run_id=args.resume, config=config,
                                retry_unknown=args.retry_unknown).run()
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, default=str))
            return 0 if result["status"] in {"done", "max_steps"} else 1
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "policy_error", "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 1
