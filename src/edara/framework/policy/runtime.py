"""Build Policy components from a serializable run configuration."""
from __future__ import annotations

import json
import hashlib
from collections.abc import Mapping
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import FakeModelClient, LiveModelClient, heuristic_fake_atomizer, heuristic_fake_linker
from ..p1a.db import Database
from ..research.fake import (
    FixtureJsonClient,
    heuristic_canonical,
    heuristic_cross,
    heuristic_p2_critic,
    heuristic_p2_gaps,
    heuristic_p2_ideas,
    heuristic_p2_method,
    heuristic_p2_method_critic,
)
from ..scout.coverage import CoverageJudge
from ..scout.fake import heuristic_search
from ..scout.sources import (
    DEFAULT_SEARCH_SOURCES,
    ArxivSearchClient,
    CrossrefClient,
    FakeSearchClient,
    MultiSearchClient,
    OpenAlexClient,
    SemanticScholarClient,
)
from ..topic.planner import TopicPlanner
Dispatcher = None
PolicyModel = None
PolicyDecision = None


def load_profile(path: str | Path) -> ModelProfile:
    if isinstance(path, ModelProfile):
        return path
    value = dict(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _validate_tree_config(config):
    if "final_plan_review_required" in config and type(config["final_plan_review_required"]) is not bool:
        raise FrameworkError("research_tree_authorization_invalid", "Final Plan Review constraint must be an explicit boolean")
    settings = config.get("research_tree")
    scope = config.get("authorization_scope")
    is_v2 = (
        config.get("protocol") == "tree-pipeline/v2"
        or config.get("policy_protocol") == "tree-pipeline/v2"
        or (isinstance(settings, dict) and settings.get("protocol") == "tree-pipeline/v2")
    )
    if is_v2:
        if isinstance(settings, dict):
            exec_profile = settings.get("execution_profile")
            if exec_profile is not None and exec_profile not in {"linear_fast", "tree_research", "rsi_closed_loop"}:
                raise FrameworkError("research_tree_authorization_invalid", f"Unknown execution_profile: {exec_profile!r}")
            target = settings.get("completion_target")
            if scope == "research_plan" and target not in (None, "plan_reviewed", "plan_delivered"):
                raise FrameworkError("research_tree_authorization_invalid", "Research Plan cannot target execution or preparation")
            if scope == "research_preparation" and target not in (None, "preparation_ready"):
                raise FrameworkError("research_tree_authorization_invalid", "Research Preparation requires preparation_ready target")
        if scope == "research_plan" and any(config.get(key) for key in
                ("preparation", "experiment", "experiment_config", "resource_grants", "preparation_resources", "preparation_sources")):
            raise FrameworkError("research_plan_authorization_invalid",
                "Research Plan authority cannot include preparation, execution Backend or resource grants")
        return True
    if settings is None and scope != "research_plan":
        return False
    targets = {"research_preparation": "preparation_ready", "research_plan": "plan_reviewed"}
    target = targets.get(scope)
    if scope == "research_plan" and (settings or {}).get("completion_target") == "plan_delivered":
        target = "plan_delivered"
    if target is None or settings != {"protocol": "priority-dfs/v1", "completion_target": target}:
        raise FrameworkError("research_tree_authorization_invalid",
            "DFS requires explicit research_preparation/preparation_ready or research_plan/plan_reviewed authority")
    if scope == "research_plan" and any(config.get(key) for key in
            ("preparation", "experiment", "experiment_config", "resource_grants", "preparation_resources", "preparation_sources")):
        raise FrameworkError("research_plan_authorization_invalid",
            "Research Plan authority cannot include preparation, execution Backend or resource grants")
    return True


def _validate_closeout_config(config):
    policy = (config or {}).get("plan_closeout_policy")
    if policy is not None and (
        policy != "budget-reserve/v1"
        or config.get("authorization_scope") != "research_plan"
        or (config.get("research_tree") or {}).get("completion_target") != "plan_delivered"
        or config.get("final_plan_review_required") is not True
    ):
        raise FrameworkError(
            "plan_closeout_authorization_invalid",
            "Budget reserve closeout requires explicit complete delivery and final independent Review",
        )


def freeze_runtime_config(config: dict) -> dict:
    """Resolve explicitly supplied configuration files once, without reading credentials."""
    try:
        from ..topic.scope_audit import PROTOCOLS as SCOPE_AUDIT_PROTOCOLS
        if config.get('scope_audit_protocol') not in (None, *SCOPE_AUDIT_PROTOCOLS):
            raise FrameworkError('execution_config_invalid', 'Unknown frozen scope audit protocol')
    except ImportError:
        pass
    for mod_name, attr in (
        ("edara.framework.execution.dispatch_deadline", "validate"),
        ("edara.framework.execution.control_cost", "validate"),
        ("edara.framework.storage.legacy_ro_adapter", "validate_config"),
    ):
        try:
            mod = __import__(mod_name, fromlist=[attr])
            getattr(mod, attr)(config)
        except ImportError:
            pass
    _validate_closeout_config(config)
    try:
        from .guidance import validate_version
        validate_version(config.get("policy_guidance_version"))
    except ImportError:
        pass
    from ..scout.boundary import validate as validate_boundary
    validate_boundary(config.get("literature_boundary"))
    from .research_rounds import validate_config as validate_round
    from ..research.idea_portfolio import parse_config
    validate_round(config)
    _allowed_policies = {"topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"}
    if config.get("evidence_search_policy") is not None and config.get("evidence_search_policy") not in _allowed_policies:
        raise FrameworkError("evidence_search_policy_invalid", "Unknown frozen evidence search policy")
    prefs = config.get("literature_preferences")
    if prefs is not None and prefs != {}:
        from datetime import date
        if not isinstance(prefs, dict) or set(prefs) != {"preferred_year_start", "allow_older_foundations", "as_of"}:
            raise FrameworkError("literature_preferences_invalid", "Use preferred_year_start, allow_older_foundations and as_of")
        try:
            cutoff = date.fromisoformat(prefs["as_of"])
        except (TypeError, ValueError):
            raise FrameworkError("literature_preferences_invalid", "as_of must be an ISO date")
        if type(prefs["preferred_year_start"]) is not int or not 1 <= prefs["preferred_year_start"] <= cutoff.year or type(prefs["allow_older_foundations"]) is not bool:
            raise FrameworkError("literature_preferences_invalid", "Literature preferences need a valid year and explicit foundation flag")
    if config.get("idea_portfolio"):
        parse_config(config["idea_portfolio"])
    if config.get("execution_profile") is not None:
        from .tree_engine import PROFILES as TREE_PROFILES
        if config["execution_profile"] not in TREE_PROFILES:
            raise FrameworkError("execution_config_invalid", f"Unknown execution_profile: {config['execution_profile']!r}")
    if "high_budget_authorized" in config and type(config["high_budget_authorized"]) is not bool:
        raise FrameworkError("execution_config_invalid", "high_budget_authorized must be a strict boolean")
    _validate_tree_config(config)
    from ..research.reviews import PANEL_RESILIENCE_PROTOCOL
    if config.get("review_panel_resilience") not in (None, PANEL_RESILIENCE_PROTOCOL):
        raise FrameworkError("execution_config_invalid", "Unknown review panel resilience policy")
    if config.get("runtime_config_schema") == "execution-config/v1":
        return json.loads(json.dumps(config))
    frozen = {}
    for key, value in config.items():
        if value is None:
            frozen[key] = None
        elif (
            key in {"fast_extract", "author_reasoning", "arbiter", "model_config", "critic_config"}
            or (key.endswith("model_config") and key != "alignment_model_config")
        ):
            frozen[key] = load_profile(value).model_dump(mode="json")
        elif key in {"review_panel", "standby_review_panel", "alignment_model_config"} or key.endswith("model_configs"):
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
    if frozen.get('policy_protocol') in {'research/offers-v2', 'tree-pipeline/v2'} or frozen.get('entrypoint_kind') == 'policy':
        frozen.setdefault('atom_evidence_limits', {
            "max_rounds": 3, "max_no_progress_rounds": 2, "max_queries": 24,
            "max_reads": 12, "max_candidates": 4, "max_results_per_query": 20,
            "max_sections": 4, "max_atoms_per_section": 4, "max_statements_per_section": 4,
        })
    if frozen.get('research_tree') and frozen.get('authorization_scope') == 'research_preparation':
        from ..experiments.responsibility import POLICY
        frozen['preparation'] = {**frozen.get('preparation', {}), 'responsibility_policy': POLICY}
    _validate_tree_config(frozen)
    return frozen


def stage_author_family(config: dict, stage: str | None) -> str | None:
    if not stage or not isinstance(config, dict):
        return None
    keys = {
        "idea": ("author_reasoning", "p2_model_config", "author_model_config"),
        "method": ("author_reasoning", "p2_model_config", "author_model_config"),
        "proposal": ("author_reasoning", "p3_editor_model_config", "p2_model_config", "author_model_config"),
        "experiment_plan": ("author_reasoning", "experiment_plan_model_config", "p3_editor_model_config", "p2_model_config", "author_model_config"),
        "result_assessment": ("author_reasoning", "result_assessment_model_config", "experiment_plan_model_config", "p2_model_config", "author_model_config"),
        "study_synthesis": ("author_reasoning", "study_synthesis_model_config", "p3_editor_model_config", "p2_model_config", "author_model_config"),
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
    if config.get("review_panel"):
        paths = list(config["review_panel"])
    else:
        choices = [config[key] for key in ("review_model_configs", "alignment_model_config",
                                          "alignment_model_configs") if config.get(key)]
        if len(choices) > 1 and any(list(value) != list(choices[0]) for value in choices[1:]):
            raise FrameworkError("review_config_conflict", "Review profile keys specify different suites")
        paths = list(choices[0]) if choices else []
    arbiter_path = (
        config.get("arbiter")
        or config.get("review_arbiter_model_config")
        or config.get("alignment_arbiter_model_config")
    )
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
        loaded = select_reviewers(
            loaded, required,
            author_family=author_family,
            require_cross_family=True,
        )

    return (loaded,
            configured(arbiter_path, "research-arbiter") if arbiter_path and (not light or stage is None) else None)


def build_standby_reviewers(db, config: dict, *, mode: str, budget_microusd: int):
    """Build optional standby reviewers used by panel-resilience/v1 on seat failure."""
    from ..research.reviews import Reviewer

    if mode != "live":
        return []
    paths = list(config.get("standby_review_panel") or config.get("standby_review_model_configs") or [])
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
    path = config.get("portfolio_review_model_config") or config.get("arbiter")
    if not path and config.get("idea_portfolio", {}).get("protocol") == "candidate-comparison/v2":
        return None, None  # The comparison job records unavailability; scientific Review remains independent.
    if not path:
        raise FrameworkError(
            "idea_portfolio_reviewer_required",
            "Idea portfolio mode requires portfolio_review_model_config",
        )
    profile = load_profile(path)
    author_path = config.get("author_reasoning") or config.get("p2_model_config") or config.get("author_model_config")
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
        offer = next(item for item in offers if item["action"] == "request_user_input" and item["enabled"])
        return {
            "offer_id": offer["offer_id"],
            "reason": "No research model configured for this offline runtime",
            "research_task": {
                "status": "needs_resources",
                "question": "Configure a research Policy and independent action auditor before autonomous research.",
            },
        }

    def decide(self, observation, *, repair_error=None, job_id=None):
        if observation.get("schema_version") != "policy-research/v1":
            return {"action": "stop", "reason": "fake policy stop"}
        return {
            "action": "request_user_input",
            "reason": "No research model configured for the offline runtime",
            "mandate_version": (observation.get("mandate") or {}).get("version_id"),
            "observation_id": observation["observation_id"],
            "contract_version": (observation["research"].get("topic_contract") or {}).get("version_id"),
            "expected_selection_revision": observation["research"]["selection_revision"],
            "parameters": {
                "status": "needs_resources",
                "question": "Configure a research Policy and independent action auditor before autonomous research.",
            },
        }

    def audit(self, decision, observation, *, job_id=None):
        return {
            "verdict": "approve",
            "risk": "low",
            "reason": "Offline configuration request creates no scientific acceptance",
        }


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
    names = [
        name.strip()
        for name in str(config.get("supplement_source", ",".join(DEFAULT_SEARCH_SOURCES))).split(",")
        if name.strip()
    ]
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
        try:
            from .search_contract import availability
            disabled = availability(search_history(conn), sources=names).get("blocked_sources", ())
        except ImportError:
            disabled = ()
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
        dispatcher = Dispatcher(workspace, mode="fake") if Dispatcher is not None else None
        return Runtime(policy, policy, dispatcher, config=config)
    is_v2_tree = (
        config.get("engine") == "tree"
        or (isinstance(config.get("research_tree"), dict) and config["research_tree"].get("protocol") == "tree-pipeline/v2")
    )
    if not config.get("policy_model_config") and not is_v2_tree:
        raise FrameworkError("model_config_required", "live policy needs policy_model_config")
    memory = Database(workspace / "research.db")
    if is_v2_tree and not config.get("policy_model_config"):
        policy = StopPolicy()
    elif PolicyModel is None:
        memory.close()
        raise FrameworkError("policy_loop_retired", "Legacy PolicyModel is retired; use build_tree_engine")
    else:
        policy = PolicyModel(LiveModelClient(memory, load_profile(config["policy_model_config"]),
                                             budget_microusd=budget, phase="policy"),
                             guidance_version=config.get("policy_guidance_version"))
    audit = None
    def client(key, phase):
        return (LiveModelClient(memory, load_profile(config[key]), budget_microusd=budget, phase=phase)
                if config.get(key) else None)
    p2_parser = config.get("p2_parser_config")
    parser = config.get("parser_config")
    min_papers = int(config.get("min_papers", 3))
    max_papers = int(config.get("max_papers", 12))
    topic_key = "topic_model_config" if config.get("topic_model_config") else (
        "author_model_config" if is_v2_tree and config.get("author_model_config") else "policy_model_config"
    )
    topic_client = client(topic_key, "topic")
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
    dispatcher = (
        Dispatcher(workspace, mode="live",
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
                   topic_planner=TopicPlanner(topic_client, min_papers=min_papers, max_papers=max_papers) if topic_client else None,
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
        if Dispatcher is not None
        else None
    )
    return Runtime(policy, audit, dispatcher, memory, config=config)


def build_tree_engine(
    workspace: str | Path,
    config: dict | None = None,
    *,
    execution_id: str | None = None,
    stage_adapters: dict | None = None,
):
    """Build a TreePipelineEngine with 4-tier/v2 model roles from config."""
    from ..research.policy import LEGACY_POLICY
    from ..research.reviews import PANEL_RESILIENCE_PROTOCOL
    from .tree_engine import TreePipelineEngine

    workspace = Path(workspace)
    cfg = freeze_runtime_config(dict(config or {}))
    mode = str(cfg.get("mode", "live"))
    budget = int(cfg.get("budget_microusd", 50_000))
    author_client = None
    fast_extract_client = None
    verifier_client = None
    search_client = None
    admission_runner = None
    reviewers = []
    standby_reviewers = []
    arbiter = None
    panel_resilience: str | None = None

    fast_extract_raw = (
        cfg.get("fast_extract")
        or cfg.get("fast_extract_model_config")
        or cfg.get("model_config")
        or cfg.get("coverage_model_config")
    )
    model_config: dict | None = (
        dict(fast_extract_raw)
        if isinstance(fast_extract_raw, dict)
        else (load_profile(fast_extract_raw).model_dump(mode="json") if fast_extract_raw else None)
    )
    parser_config = cfg.get("parser_config") or cfg.get("p2_parser_config")

    def _fallback_entries_for(phase: str, entry, *, disallow_family: str = "") -> list:
        explicit_candidates = []
        if isinstance(entry, Mapping) and isinstance(entry.get("fallback_profiles"), (list, tuple)):
            explicit_candidates.extend(entry["fallback_profiles"])
        phase_keys = [f"{phase}_fallback_profiles"]
        if phase == "extract":
            phase_keys.append("fast_extract_fallback_profiles")
        elif phase == "verify":
            phase_keys.append("verifier_fallback_profiles")
        for key in phase_keys:
            vals = cfg.get(key)
            if isinstance(vals, (list, tuple)):
                explicit_candidates.extend(vals)
        general_candidates = []
        general = cfg.get("fallback_profiles")
        if isinstance(general, (list, tuple)):
            general_candidates.extend(general)
        if not explicit_candidates and not general_candidates:
            return []
        norm_disallow = str(disallow_family or "").strip().casefold()
        primary_dump = json.dumps(load_profile(entry).model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        seen = {primary_dump}
        out = []
        for fb in explicit_candidates:
            if not fb:
                continue
            prof = load_profile(fb)
            if norm_disallow:
                fb_family = str(prof.model_family or "").strip().casefold()
                if not fb_family or fb_family == norm_disallow:
                    raise FrameworkError(
                        "review_independence",
                        f"Explicit {phase} fallback profile {prof.profile_id!r} (family={prof.model_family!r}) "
                        f"cannot match or omit model_family when extractor family is {disallow_family!r}",
                    )
            dump = prof.model_dump(mode="json")
            key = json.dumps(dump, sort_keys=True, separators=(",", ":"))
            if key not in seen:
                seen.add(key)
                out.append(dump)
        for fb in general_candidates:
            if not fb:
                continue
            prof = load_profile(fb)
            if norm_disallow:
                fb_family = str(prof.model_family or "").strip().casefold()
                if not fb_family or fb_family == norm_disallow:
                    continue
            dump = prof.model_dump(mode="json")
            key = json.dumps(dump, sort_keys=True, separators=(",", ":"))
            if key not in seen:
                seen.add(key)
                out.append(dump)
        return out

    memory = None
    if mode == "live":
        from ..scout.admission import AdmissionRunner
        from ..ui.profiles import resolve_legacy_roles
        role_cfg = cfg
        if cfg.get("authorization_scope") == "research_plan":
            _post_plan_keys = {
                "implementation_model_config",
                "reference_analyst_model_config",
                "implementation_verifier_model_config",
                "result_assessment_model_config",
                "study_synthesis_model_config",
            }
            role_cfg = {k: v for k, v in cfg.items() if k not in _post_plan_keys}
        resolved_roles = resolve_legacy_roles(role_cfg)
        memory = Database(workspace / "research.db")
        try:
            def _live_entry(entry, phase: str):
                if not entry:
                    return None
                profile = load_profile(entry)
                fallbacks = _fallback_entries_for(phase, entry)
                if fallbacks:
                    return LiveModelClient(
                        memory,
                        profile,
                        budget_microusd=budget,
                        phase=phase,
                        fallback_profiles=fallbacks,
                    )
                return LiveModelClient(memory, profile, budget_microusd=budget, phase=phase)

            def _live_client(key: str, phase: str):
                return _live_entry(cfg.get(key), phase)

            author_client = (
                _live_entry(resolved_roles.get("author_reasoning"), "author")
                or _live_client("author_model_config", "author")
                or _live_client("p2_model_config", "author")
            )
            fast_extract_client = (
                _live_entry(resolved_roles.get("fast_extract"), "extract")
                or _live_client("fast_extract_model_config", "extract")
                or _live_client("coverage_model_config", "extract")
            )
            fast_prof = getattr(fast_extract_client, "profile", None)
            if fast_prof is not None and hasattr(fast_prof, "model_dump"):
                model_config = fast_prof.model_dump(mode="json")
            elif resolved_roles.get("fast_extract"):
                model_config = load_profile(resolved_roles["fast_extract"]).model_dump(mode="json")
            fast_family = str(getattr(fast_prof, "model_family", "") or "").strip().casefold()

            def _pick_verifier():
                candidates = [
                    cfg.get("verifier_model_config"),
                    cfg.get("audit_model_config"),
                    resolved_roles.get("arbiter"),
                    *(list(resolved_roles.get("review_panel") or ())),
                ]
                for candidate in candidates:
                    if not candidate:
                        continue
                    profile = load_profile(candidate)
                    cand_family = str(profile.model_family or "").strip().casefold()
                    if not fast_family or (cand_family and cand_family != fast_family):
                        fallbacks = _fallback_entries_for("verify", candidate, disallow_family=fast_family)
                        if fallbacks:
                            return LiveModelClient(
                                memory,
                                profile,
                                budget_microusd=budget,
                                phase="verify",
                                fallback_profiles=fallbacks,
                            )
                        return LiveModelClient(memory, profile, budget_microusd=budget, phase="verify")
                if fast_extract_client is not None or any(candidates):
                    raise FrameworkError(
                        "review_independence",
                        "No independent cross-family verifier model configured; fast_extract self-review and same-family fallback are forbidden",
                    )
                return None

            verifier_client = _pick_verifier()
            review_keys = (
                "review_panel",
                "arbiter",
                "review_model_configs",
                "review_arbiter_model_config",
                "alignment_model_configs",
                "alignment_arbiter_model_config",
            )
            if any(cfg.get(k) for k in review_keys):
                reviewers, arbiter = build_reviewers(
                    memory,
                    cfg,
                    mode="live",
                    budget_microusd=budget,
                    policy_version=LEGACY_POLICY,
                )
            standby_reviewers = build_standby_reviewers(memory, cfg, mode="live", budget_microusd=budget)
            panel_resilience = str(
                cfg.get("review_panel_resilience")
                or cfg.get("panel_resilience")
                or PANEL_RESILIENCE_PROTOCOL
            )
            admission_runner = AdmissionRunner(workspace)
            search_client = _search(cfg, conn=memory.conn)
        except Exception:
            if admission_runner is not None:
                admission_runner.close()
            memory.close()
            raise

    engine = TreePipelineEngine(
        workspace,
        config=cfg,
        execution_id=execution_id,
        mode=mode,
        budget_microusd=budget,
        author_client=author_client,
        fast_extract_client=fast_extract_client,
        verifier_client=verifier_client,
        search_client=search_client,
        admission_runner=admission_runner,
        model_config=model_config,
        parser_config=parser_config,
        reviewers=reviewers,
        standby_reviewers=standby_reviewers,
        arbiter=arbiter,
        panel_resilience=panel_resilience,
        db=memory,
        stage_adapters=stage_adapters,
    )
    if memory is not None:
        engine._owns_db = True
    engine._owned_admission_runner = admission_runner
    return engine
