"""Build Policy components from a serializable run configuration."""
from __future__ import annotations

import json
import hashlib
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
from ..scout.sources import CrossrefClient, MultiSearchClient, OpenAlexClient, SemanticScholarClient
from ..topic.planner import TopicPlanner
from .dispatch import Dispatcher
from .model import PolicyModel
from .models import PolicyDecision


def load_profile(path: str | Path) -> ModelProfile:
    if isinstance(path, ModelProfile):
        return path
    value = dict(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def freeze_runtime_config(config: dict) -> dict:
    """Resolve explicitly supplied configuration files once, without reading credentials."""
    from ..topic.scope_audit import PROTOCOLS as SCOPE_AUDIT_PROTOCOLS
    if config.get('scope_audit_protocol') not in (None, *SCOPE_AUDIT_PROTOCOLS):
        raise FrameworkError('execution_config_invalid', 'Unknown frozen scope audit protocol')
    from ..execution.dispatch_deadline import validate as validate_deadline
    validate_deadline(config)
    from ..execution.control_cost import validate as validate_control_cost
    validate_control_cost(config)
    from .validation_checkpoints import validate as validate_checkpoints
    validate_checkpoints(config)
    from .guidance import validate_version
    validate_version(config.get("policy_guidance_version"))
    from ..scout.boundary import validate as validate_boundary
    validate_boundary(config.get("literature_boundary"))
    from .research_tree import validate_config
    from .search_obligations import validate_policy, validate_preferences
    from ..execution.retained_liabilities import validate_config as validate_retained_billing
    validate_retained_billing(config)
    from .research_rounds import validate_config as validate_round
    from ..research.idea_portfolio import parse_config
    validate_round(config)
    validate_policy(config.get("evidence_search_policy"))
    validate_preferences(config.get("literature_preferences"))
    if config.get("idea_portfolio"):
        parse_config(config["idea_portfolio"])
    validate_config(config)
    from .plan_completion import validate_closeout_config
    validate_closeout_config(config)
    from ..execution.wire_downgrade import validate_config as validate_wire_downgrade
    validate_wire_downgrade(config)
    from ..execution.shape_recovery import validate_adaptation_config
    validate_adaptation_config(config)
    from ..research.reviews import PANEL_RESILIENCE_PROTOCOL
    if config.get("review_panel_resilience") not in (None, PANEL_RESILIENCE_PROTOCOL):
        raise FrameworkError("execution_config_invalid", "Unknown review panel resilience policy")
    if config.get("runtime_config_schema") == "execution-config/v1":
        return json.loads(json.dumps(config))
    frozen = {}
    for key, value in config.items():
        if value is None:
            frozen[key] = None
        elif (key.endswith("model_config") and key != "alignment_model_config") or key in {"model_config", "critic_config"}:
            frozen[key] = load_profile(value).model_dump(mode="json")
        elif key.endswith("model_configs") or key == "alignment_model_config":
            frozen[key] = [load_profile(item).model_dump(mode="json") for item in value]
        elif key == "experiment_config":
            frozen["experiment"] = dict(value) if isinstance(value, dict) else json.loads(Path(value).read_text(encoding="utf-8"))
        elif key.endswith("parser_config") or key == "topic_contract":
            frozen[key] = dict(value) if isinstance(value, dict) else json.loads(Path(value).read_text(encoding="utf-8"))
        elif isinstance(value, Path):
            frozen[key] = str(value)
        elif isinstance(value, (tuple, list)):
            frozen[key] = [str(item) if isinstance(item, Path) else item for item in value]
        else:
            frozen[key] = value
    frozen["runtime_config_schema"] = "execution-config/v1"
    if frozen.get('policy_protocol') == 'research/offers-v2' or frozen.get('entrypoint_kind') == 'policy':
        from .atom_evidence import limits
        frozen.setdefault('atom_evidence_limits', limits())
    if frozen.get('research_tree') and frozen.get('authorization_scope') == 'research_preparation':
        from ..experiments.responsibility import POLICY
        frozen['preparation'] = {**frozen.get('preparation', {}), 'responsibility_policy': POLICY}
    validate_config(frozen)
    return frozen


def stage_author_family(config: dict, stage: str | None) -> str | None:
    if not stage or not isinstance(config, dict):
        return None
    keys = {
        "idea": ("p2_model_config",),
        "method": ("p2_model_config",),
        "proposal": ("p3_editor_model_config", "p2_model_config"),
        "experiment_plan": ("experiment_plan_model_config", "p3_editor_model_config", "p2_model_config"),
        "result_assessment": ("result_assessment_model_config", "experiment_plan_model_config", "p2_model_config"),
        "study_synthesis": ("study_synthesis_model_config", "p3_editor_model_config", "p2_model_config"),
    }.get(stage, ())
    for key in keys:
        entry = config.get(key)
        if not entry:
            continue
        if isinstance(entry, dict) and entry.get("model_family"):
            return entry["model_family"]
        try:
            return load_profile(entry).model_family
        except (OSError, ValueError, TypeError):
            return None
    return None


def build_reviewers(db, config: dict, *, mode: str, budget_microusd: int,
                    stage: str | None = None, policy_version: str | None = None):
    """One configured R1 review suite shared by CLI, Policy and UI."""
    from ..research.reviews import Reviewer
    from ..research.fake import fake_reviewers, FakeStageClient
    from ..research.policy import active_policy, is_light, reviewer_count, select_reviewers
    from ..research.design_oversight import is_conditional, protocol as oversight_protocol

    version = policy_version or active_policy(db.conn)
    light = is_light(version) and stage in {None, "idea", "method", "proposal"}
    required = reviewer_count(stage, version) if stage else None

    if mode == "fake":
        reviewers = fake_reviewers(db)
        arbiter = Reviewer(reviewer_id="fixture-arbiter", model_family="fixture-arbiter",
                           config_hash=hashlib.sha256(b"fixture-arbiter/v1").hexdigest(),
                           client=FakeStageClient(db))
        return select_reviewers(reviewers, required) if required else reviewers, None if light and stage else arbiter
    if mode != "live":
        raise FrameworkError("invalid_review_mode", "Review mode must be fake or live")
    choices = [config[key] for key in ("review_model_configs", "alignment_model_config",
                                      "alignment_model_configs") if config.get(key)]
    if len(choices) > 1 and any(list(value) != list(choices[0]) for value in choices[1:]):
        raise FrameworkError("review_config_conflict", "Review profile keys specify different suites")
    paths = list(choices[0]) if choices else []
    arbiter_path = config.get("review_arbiter_model_config") or config.get("alignment_arbiter_model_config")
    if (light and (len(paths) not in {1, 3} or (required and len(paths) < required))) or (
            not light and (len(paths) != 3 or not arbiter_path)):
        raise FrameworkError("review_config_required", "Review profiles do not satisfy this frozen stage policy")

    def configured(path, reviewer_id):
        try:
            profile = load_profile(path)
        except (OSError, ValueError, TypeError) as error:
            raise FrameworkError("review_configuration_invalid", "Invalid reviewer profile: " + str(error)) from error
        config_hash = hashlib.sha256(json.dumps(profile.model_dump(mode="json"),
                                               sort_keys=True).encode("utf-8")).hexdigest()
        return Reviewer(reviewer_id=reviewer_id, model_family=profile.model_family,
                        config_hash=config_hash,
                        client=LiveModelClient(db, profile, budget_microusd=budget_microusd,
                                               phase="research"))

    loaded = [configured(path, f"research-reviewer-{index + 1}") for index, path in enumerate(paths)]
    if required:
        author_family = stage_author_family(config, stage)
        oversight = (config.get("idea_portfolio") or {}).get("oversight_protocol") or oversight_protocol(db.conn)
        loaded = select_reviewers(
            loaded, required,
            author_family=author_family,
            require_cross_family=bool(is_conditional(oversight) and author_family),
        )

    return (loaded,
            configured(arbiter_path, "research-arbiter") if arbiter_path and (not light or stage is None) else None)


def build_standby_reviewers(db, config: dict, *, mode: str, budget_microusd: int):
    """Build optional standby reviewers used by panel-resilience/v1 on seat failure."""
    from ..research.reviews import Reviewer

    if mode != "live":
        return []
    paths = list(config.get("standby_review_model_configs") or [])
    result = []
    for index, path in enumerate(paths):
        try:
            profile = load_profile(path)
        except (OSError, ValueError, TypeError) as error:
            raise FrameworkError("review_configuration_invalid", "Invalid standby reviewer profile: " + str(error)) from error
        config_hash = hashlib.sha256(json.dumps(profile.model_dump(mode="json"),
                                                sort_keys=True).encode("utf-8")).hexdigest()
        result.append(Reviewer(
            reviewer_id=f"research-reviewer-standby-{index + 1}",
            model_family=profile.model_family,
            config_hash=config_hash,
            client=LiveModelClient(db, profile, budget_microusd=budget_microusd, phase="research"),
        ))
    return result


def build_portfolio_reviewer(db, config: dict, *, mode: str, budget_microusd: int):
    """Create the one independent cross-candidate reviewer under the frozen profile."""
    from ..research.idea_portfolio import FakeIdeaPortfolioClient

    if not config.get("idea_portfolio"):
        return None, None
    if mode == "fake":
        client = FakeIdeaPortfolioClient(db)
        descriptor = {
            "reviewer_id": "fixture-idea-portfolio-reviewer",
            "model_family": "fixture-idea-portfolio",
            "config_hash": hashlib.sha256(b"fixture-idea-portfolio/v1").hexdigest(),
        }
        return client, descriptor
    path = config.get("portfolio_review_model_config")
    if not path and config.get("idea_portfolio", {}).get("protocol") == "candidate-comparison/v2":
        return None, None  # The comparison job records unavailability; scientific Review remains independent.
    if not path:
        raise FrameworkError(
            "idea_portfolio_reviewer_required",
            "Idea portfolio mode requires portfolio_review_model_config",
        )
    profile = load_profile(path)
    author_path = config.get("p2_model_config")
    if author_path:
        author = load_profile(author_path)
        if author.model_family == profile.model_family:
            raise FrameworkError(
                "idea_portfolio_reviewer_not_independent",
                "The portfolio reviewer must use a model family independent from the Idea author",
            )
    config_hash = hashlib.sha256(
        json.dumps(profile.model_dump(mode="json"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    descriptor = {
        "reviewer_id": "idea-portfolio-reviewer",
        "model_family": profile.model_family,
        "config_hash": config_hash,
    }
    client = LiveModelClient(
        db,
        profile,
        budget_microusd=budget_microusd,
        phase="policy_actions",
    )
    return client, descriptor


class StopPolicy:
    def select(self, offers, observation, *, repair_error=None, job_id=None):
        from .offers import OfferSelection
        offer = next(item for item in offers if item["action"] == "request_user_input" and item["enabled"])
        return OfferSelection(offer_id=offer["offer_id"], reason="No research model configured for this offline runtime",
            research_task={"status": "needs_resources", "question":
                "Configure a research Policy and independent action auditor before autonomous research."})

    def decide(self, observation, *, repair_error=None, job_id=None):
        if observation.get("schema_version") != "policy-research/v1":
            return PolicyDecision(action="stop", reason="fake policy stop")
        return PolicyDecision(action="request_user_input", reason="No research model configured for the offline runtime",
            mandate_version=(observation.get("mandate") or {}).get("version_id"),
            observation_id=observation["observation_id"],
            contract_version=(observation["research"].get("topic_contract") or {}).get("version_id"),
            expected_selection_revision=observation["research"]["selection_revision"],
            parameters={"status": "needs_resources", "question": "Configure a research Policy and independent action auditor before autonomous research."})

    def audit(self, decision, observation, *, job_id=None):
        from .models import AuditDecision
        return AuditDecision(verdict="approve", risk="low", reason="Offline configuration request creates no scientific acceptance")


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


def _search(config, *, conn=None):
    if config.get("mode") == "fake":
        return FakeSearchClient(heuristic_search)
    names = [name.strip() for name in str(config.get("supplement_source", "arxiv,openalex,crossref")).split(",") if name.strip()]
    factories = {"arxiv": ArxivSearchClient, "semantic_scholar": SemanticScholarClient,
                 "openalex": OpenAlexClient, "crossref": CrossrefClient}
    clients = [factories[name]() for name in names if name in factories and factories[name]]
    if not clients:
        raise FrameworkError("unknown_source", str(names))
    if len(clients) == 1:
        return clients[0]
    disabled = ()
    if conn is not None:
        from ..scout.runner import search_history
        from .search_contract import availability
        disabled = availability(search_history(conn), sources=names).get("blocked_sources", ())
    return MultiSearchClient(clients, disabled_sources=disabled)


class Runtime:
    def __init__(self, policy, audit, dispatcher, memory=None, config=None):
        self.policy = policy
        self.audit = audit
        self.dispatcher = dispatcher
        self.memory = memory
        self.config = config or {}

    def close(self):
        if self.memory is not None:
            self.memory.close()


def build(workspace: str | Path, config: dict) -> Runtime:
    workspace = Path(workspace)
    config = freeze_runtime_config(config)
    budget = int(config.get("budget_microusd", 50_000))
    if config.get("mode", "live") == "fake":
        policy = StopPolicy()
        return Runtime(policy, policy, Dispatcher(workspace, mode="fake"), config=config)
    if not config.get("policy_model_config"):
        raise FrameworkError("model_config_required", "live policy needs policy_model_config")
    memory = Database(workspace / "research.db")
    policy = PolicyModel(LiveModelClient(memory, load_profile(config["policy_model_config"]),
                                         budget_microusd=budget, phase="policy"),
                         guidance_version=config.get("policy_guidance_version"))
    audit = None
    if config.get("audit_model_config"):
        audit = PolicyModel(LiveModelClient(memory, load_profile(config["audit_model_config"]),
                                            budget_microusd=budget, phase="policy_audit"))
    def client(key, phase):
        return (LiveModelClient(memory, load_profile(config[key]), budget_microusd=budget, phase=phase)
                if config.get(key) else None)
    p2_parser = config.get("p2_parser_config")
    parser = config.get("parser_config")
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
    review_keys = ("review_model_configs", "review_arbiter_model_config", "alignment_model_configs", "alignment_arbiter_model_config")
    reviewers, arbiter = (build_reviewers(memory, config, mode="live", budget_microusd=budget)
                         if any(config.get(key) for key in review_keys) else ([], None))
    standby_reviewers = build_standby_reviewers(memory, config, mode="live", budget_microusd=budget)
    portfolio_reviewer, portfolio_reviewer_descriptor = build_portfolio_reviewer(
        memory, config, mode="live", budget_microusd=budget
    )
    p2_clients = _p2_clients(memory, config, budget)
    dispatcher = Dispatcher(workspace, mode="live",
                            p3_editor=client("p3_editor_model_config", "p3"),
                            p3_reviewer=client("p3_reviewer_model_config", "p3"),
                            p4b_generator=client("p4b_generator_model_config", "p4b"),
                            p4b_judge=client("p4b_judge_model_config", "p4b"),
                            p2_clients=p2_clients,
                            p2_parser_config=p2_parser,
                            supplement_search=_search(config, conn=memory.conn),
                            scout_search=_search(config, conn=memory.conn),
                            admission_mode=config.get("supplement_admission_mode", "fake"),
                            admission_model_config=config.get("supplement_admission_model_config"),
                            parser_config=parser,
                            supplement_document=config.get("supplement_document"),
                            topic_planner=TopicPlanner(topic_client, min_papers=min_papers, max_papers=max_papers),
                            coverage_judge=CoverageJudge(coverage_client, min_papers=min_papers, max_papers=max_papers),
                            min_papers=min_papers, max_papers=max_papers,
                            reviewers=reviewers, arbiter=arbiter, standby_reviewers=standby_reviewers,
                            evidence_assessor=coverage_client,
                            portfolio_reviewer=portfolio_reviewer,
                            portfolio_reviewer_descriptor=portfolio_reviewer_descriptor,
                            experiment_clients={kind: client(kind + "_model_config", "experiment") for kind in
                                (("experiment_plan",) if config.get('authorization_scope') == 'research_plan' else
                                 ("experiment_plan", "result_assessment", "study_synthesis", "implementation",
                                  "implementation_verifier", "reference_analyst"))})
    return Runtime(policy, audit, dispatcher, memory, config=config)
