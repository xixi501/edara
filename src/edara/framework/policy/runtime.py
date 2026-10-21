"""Build Policy components from a serializable run configuration."""
from __future__ import annotations

import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..p1b.fake import FixtureJsonClient
from ..p1b.search import ArxivSearchClient, FakeSearchClient
from ..p2.fake import (heuristic_canonical, heuristic_cross, heuristic_p2_critic, heuristic_p2_gaps,
                       heuristic_p2_ideas, heuristic_p2_method, heuristic_p2_method_critic)
from ..scout.coverage import CoverageJudge
from ..scout.fake import heuristic_search
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient
from ..topic.planner import TopicPlanner
from ..topic.review import AlignmentPanel, TopicReviewer
from .dispatch import Dispatcher
from .model import PolicyModel
from .models import PolicyDecision


def load_profile(path: str | Path) -> ModelProfile:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


class StopPolicy:
    def decide(self, observation, *, repair_error=None, job_id=None):
        return PolicyDecision(action="stop", reason="fake policy stop")

    def audit(self, decision, observation, *, job_id=None):
        raise RuntimeError("fake policy has no audit")


def _p2_clients(db, config, budget):
    if config.get("mode") == "fake":
        atomize = FakeModelClient(db, atomizer=heuristic_fake_atomizer, linker=heuristic_fake_linker)
        fixture = FixtureJsonClient(canonicalize=heuristic_canonical, cross_edges=heuristic_cross,
                                    p2_gaps=heuristic_p2_gaps, p2_ideas=heuristic_p2_ideas,
                                    p2_critic=heuristic_p2_critic, p2_method=heuristic_p2_method,
                                    p2_method_critic=heuristic_p2_method_critic)
        return {"atomize": atomize, "canonical": fixture, "cross": fixture, "gap": fixture,
                "idea": fixture, "critic": fixture, "method": fixture}
    if not config.get("p2_model_config"):
        return {}
    profile = load_profile(config["p2_model_config"])
    critic = load_profile(config["p2_critic_model_config"]) if config.get("p2_critic_model_config") else profile
    return {name: LiveModelClient(db, critic if name == "critic" else profile,
                                  budget_microusd=budget, phase="p2")
            for name in ("atomize", "canonical", "cross", "gap", "idea", "critic", "method")}


def _search(config):
    if config.get("mode") == "fake":
        return FakeSearchClient(heuristic_search)
    names = [name.strip() for name in str(config.get("supplement_source", "openalex")).split(",") if name.strip()]
    factories = {"arxiv": ArxivSearchClient, "semantic_scholar": None,
                 "openalex": OpenAlexClient, "crossref": CrossrefClient}
    clients = [factories[name]() for name in names if name in factories and factories[name]]
    if not clients:
        raise FrameworkError("unknown_source", str(names))
    return clients[0] if len(clients) == 1 else MultiSearchClient(clients)


class Runtime:
    def __init__(self, policy, audit, dispatcher, memory=None):
        self.policy = policy
        self.audit = audit
        self.dispatcher = dispatcher
        self.memory = memory

    def close(self):
        if self.memory is not None:
            self.memory.close()


def build(workspace: str | Path, config: dict) -> Runtime:
    workspace = Path(workspace)
    budget = int(config.get("budget_microusd", 50_000))
    if config.get("mode", "live") == "fake":
        return Runtime(StopPolicy(), None, Dispatcher(workspace, mode="fake"))
    if not config.get("policy_model_config"):
        raise FrameworkError("model_config_required", "live policy needs policy_model_config")
    memory = Database(workspace / "research.db")
    policy = PolicyModel(LiveModelClient(memory, load_profile(config["policy_model_config"]),
                                         budget_microusd=budget, phase="policy"))
    audit = None
    if config.get("audit_model_config"):
        audit = PolicyModel(LiveModelClient(memory, load_profile(config["audit_model_config"]),
                                            budget_microusd=budget, phase="policy_audit"))
    def client(key, phase):
        return (LiveModelClient(memory, load_profile(config[key]), budget_microusd=budget, phase=phase)
                if config.get(key) else None)
    p2_parser = (json.loads(Path(config["p2_parser_config"]).read_text(encoding="utf-8"))
                 if config.get("p2_parser_config") else None)
    parser = (json.loads(Path(config["parser_config"]).read_text(encoding="utf-8"))
              if config.get("parser_config") else None)
    min_papers = int(config.get("min_papers", 3))
    max_papers = int(config.get("max_papers", 12))
    topic_client = (LiveModelClient(memory, load_profile(config["topic_model_config"]),
                                    budget_microusd=budget, phase="topic")
                    if config.get("topic_model_config") else
                    LiveModelClient(memory, load_profile(config["policy_model_config"]),
                                    budget_microusd=budget, phase="topic"))
    coverage_client = (LiveModelClient(memory, load_profile(config["coverage_model_config"]),
                                       budget_microusd=budget, phase="coverage")
                       if config.get("coverage_model_config") else
                       (LiveModelClient(memory, load_profile(config["audit_model_config"]),
                                        budget_microusd=budget, phase="coverage")
                        if config.get("audit_model_config") else None))
    alignment_paths = config.get("alignment_model_configs") or []
    alignment_panel = None
    if alignment_paths:
        reviewers = []
        for index, path in enumerate(alignment_paths):
            profile = load_profile(path)
            reviewers.append(TopicReviewer(
                LiveModelClient(memory, profile, budget_microusd=budget, phase="alignment"),
                reviewer=f"alignment-{index + 1}", family=profile.model_family))
        alignment_panel = AlignmentPanel(memory, reviewers)
    dispatcher = Dispatcher(workspace, mode="live",
                            p3_editor=client("p3_editor_model_config", "p3"),
                            p3_reviewer=client("p3_reviewer_model_config", "p3"),
                            p4b_generator=client("p4b_generator_model_config", "p4b"),
                            p4b_judge=client("p4b_judge_model_config", "p4b"),
                            p2_clients=_p2_clients(memory, config, budget),
                            p2_parser_config=p2_parser,
                            supplement_search=_search(config),
                            scout_search=_search(config),
                            admission_mode=config.get("supplement_admission_mode", "fake"),
                            admission_model_config=config.get("supplement_admission_model_config"),
                            parser_config=parser,
                            supplement_document=config.get("supplement_document"),
                            topic_planner=TopicPlanner(topic_client, min_papers=min_papers, max_papers=max_papers),
                            coverage_judge=CoverageJudge(coverage_client, min_papers=min_papers, max_papers=max_papers),
                            min_papers=min_papers, max_papers=max_papers,
                            alignment_panel=alignment_panel)
    return Runtime(policy, audit, dispatcher, memory)
