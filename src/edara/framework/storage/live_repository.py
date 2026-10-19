"""A fresh live Proposal run inherits one explicit generation/evaluation budget."""
from __future__ import annotations
import json
import hashlib
import tempfile
from pathlib import Path
from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.live import LiveRunConfig
from ..domain.workspace import AccountLimits
from ..profiles.live import settings, _model_missing
from ..literature.parser import DoclingParser
from .proposal_repository import create_proposal_run
from .workspace import dump


# Legacy fixed limits. An empty account_limits stays byte-identical to these
# constants, so existing account rows are never silently rewritten.
DEFAULT_MODEL_ACCOUNT_LIMITS = AccountLimits(concurrent=2, requests_per_second=2,
    requests_per_minute=60, tokens_per_minute=4_194_304)
DEFAULT_LITERATURE_ACCOUNT_LIMITS = {
    "arxiv": AccountLimits(concurrent=1, requests_per_second=1, requests_per_minute=20, minimum_interval_seconds=3),
    "crossref": AccountLimits(concurrent=1, requests_per_second=1, requests_per_minute=60, minimum_interval_seconds=1),
    "pdf": AccountLimits(concurrent=1, requests_per_second=1, requests_per_minute=20, minimum_interval_seconds=3),
}


def literature_account_ids(config):
    return tuple("literature:" + provider for provider in (*config.retrieval.providers, "pdf"))


def missing_account_limits(config):
    """Every configured account must state its own limits; there is no partial defaulting."""
    if not config.account_limits:
        return []
    required = {model.account_id for model in config.models.values()} | set(literature_account_ids(config))
    return [{"field": "account_limits." + account_id,
             "reason": "An explicit concurrency and rate limit entry is required for every configured account"}
            for account_id in sorted(required - set(config.account_limits))]


def configure_live_accounts(workspace, config):
    for profile in config.models.values():
        workspace.configure_account(profile.account_id,
            config.account_limits.get(profile.account_id, DEFAULT_MODEL_ACCOUNT_LIMITS), rate_group=profile.rate_group)
    for provider in (*config.retrieval.providers, "pdf"):
        account_id = "literature:" + provider
        workspace.configure_account(account_id,
            config.account_limits.get(account_id, DEFAULT_LITERATURE_ACCOUNT_LIMITS[provider]))


def validate_live_configuration(config, parser_config):
    config = LiveRunConfig.model_validate(config)
    missing, models = _model_missing(config)
    if missing:
        return {"status": "not_ready", "missing": missing, "models": models, "config": config.model_dump(mode="json")}
    account_missing = missing_account_limits(config)
    if account_missing:
        return {"status": "not_ready", "missing": account_missing, "models": models,
                "config": config.model_dump(mode="json")}
    research_settings = settings(config, parser_config)
    # Use a short-lived data-drive directory for the parser's cache/slot setup.
    # Only pinned resource and installed-package checks run, never conversion.
    with tempfile.TemporaryDirectory(prefix="edara-live-parser-check-") as temporary:
        parser = DoclingParser(**parser_config, workspace=Path(temporary))
        manifest = parser.resources / "resource-manifest.json"
        if not manifest.is_file() or hashlib.sha256(manifest.read_bytes()).hexdigest() != parser.resources_sha256:
            raise FrameworkError("parser_resources_invalid", "Parser resource manifest differs from its frozen identity")
        prepared = json.loads(manifest.read_bytes())
        parser._verify_resources(prepared)
        parser._verify_environment(prepared)
    return {"status": "ready", "missing": [], "models": models, "config": config.model_dump(mode="json"),
            "settings": research_settings, "parser_identity": parser.identity.model_dump(mode="json")}


def create_live_run(workspace, campaign_id, config, parser_config, *, predecessor_run_id=None,
                    handoff_paused_predecessor=False, expected_predecessor_eligibility=None,
                    expected_scientific_continuation=None):
    config = LiveRunConfig.model_validate(config)
    validation = config.scientific_validation
    independent = validation is not None and validation.mode == "independent_research" and predecessor_run_id is None
    if validation is not None and not independent and (
            predecessor_run_id is None or expected_scientific_continuation is None):
        raise FrameworkError("invalid_continuation_changes",
            "Scientific validation requires its sealed native predecessor and compatibility plan")
    if workspace.identity["mode"] != "live":
        raise FrameworkError("invalid_accounting", "A real run requires a separately created live workspace")
    ready = validate_live_configuration(config, parser_config)
    if ready["status"] != "ready":
        raise FrameworkError("live_not_ready", "All configured generation and evaluation roles must pass preparation")
    workspace.create_campaign(campaign_id, config.campaign_limit_microusd)
    from .fulltexts import SQL as fulltext_sql, configure, backfill_saved
    from .cooldowns import SQL as cooldown_sql
    from .public_get import SQL as public_get_sql
    # This explicit new-run setup adds derived resource indexes only; existing
    # scientific records, calls, fees and frozen run implementations stay intact.
    with workspace.connection() as db:
        db.executescript(fulltext_sql)
        db.executescript(cooldown_sql)
        db.executescript(public_get_sql)
    configure(workspace, campaign_id, config.retrieval.max_searches, config.retrieval.max_sources)
    backfill_saved(workspace, campaign_id)
    configure_live_accounts(workspace, config)
    policy = config.models["policy"]
    # All public research content is explicit. No synthetic profile is consulted.
    run_settings = dict(ready["settings"])
    run_settings.pop("scope_limit_microusd", None)
    def initialize_live(repo, db):
        # This callback shares the new scientific run and predecessor-binding
        # transaction. A failed scope/config insert cannot strand a handed-off
        # predecessor behind an incompletely configured successor.
        db.execute("INSERT INTO live_configs VALUES (?,?)", (repo.run_id, dump(config)))
        generation, evaluation = repo.run_id + ":generation", repo.run_id + ":evaluation"
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,0)", (generation, campaign_id, repo.run_id, config.generation_limit_microusd))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,0)", (evaluation, campaign_id, repo.run_id, config.evaluation_limit_microusd))
        db.execute("UPDATE scopes SET call_limit=0 WHERE scope_id=?", (repo.run_id,))
        db.execute("UPDATE scopes SET parent_id=?,limit_microusd=?,call_limit=0 WHERE scope_id=?",
            (generation, config.generation_limit_microusd, repo.run_id + ":policy"))
        db.execute("UPDATE scopes SET parent_id=?,limit_microusd=?,call_limit=0 WHERE scope_id=?",
            (generation, config.generation_limit_microusd, repo.run_id + ":target:method"))
        root = repo._task(db, repo.run_id + ":policy")
        root = root.model_copy(update={"resources": ResourceScope(max_model_calls=None, max_tool_calls=None,
            provider_mode="live", budget_usd=config.generation_limit_microusd / 1_000_000)})
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(root), repo.run_id, root.task_id))
        if independent:
            if handoff_paused_predecessor or expected_scientific_continuation is not None:
                raise FrameworkError("invalid_continuation_changes", "Independent research cannot activate a predecessor")
            from .scientific_validation import register_independent
            register_independent(repo, db, config)
        if expected_scientific_continuation is not None:
            from .proposal_repository import ProposalRepository
            from .continuation_compatibility import plan_continuation
            from .scientific_continuation import apply_continuation
            expected = expected_scientific_continuation
            if not isinstance(expected, dict) or expected.get("source_run_id") != predecessor_run_id:
                raise FrameworkError("identity_conflict", "Scientific continuation must use the exact authorized predecessor")
            inputs = expected["compatibility_inputs"]
            actual = plan_continuation(ProposalRepository(workspace, predecessor_run_id, verify=False), db,
                target_config=config, target_parser=ready["parser_identity"],
                target_sources=inputs["target_sources"], source_identity=inputs["source_identity"],
                changes=inputs["changes"])
            if actual != expected:
                raise FrameworkError("continuation_snapshot_changed", "Scientific continuation differs from its sealed compatibility plan")
            apply_continuation(repo, db, actual)
    return create_proposal_run(workspace, "live_proposal", campaign_id, policy.account_id,
        scope_limit=config.campaign_limit_microusd, rate_group=policy.rate_group, settings=run_settings,
        predecessor_run_id=predecessor_run_id, handoff_paused_predecessor=handoff_paused_predecessor,
        initialize=initialize_live, expected_predecessor_eligibility=expected_predecessor_eligibility)
