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


def validate_live_configuration(config, parser_config):
    config = LiveRunConfig.model_validate(config)
    missing, models = _model_missing(config)
    if missing:
        return {"status": "not_ready", "missing": missing, "models": models, "config": config.model_dump(mode="json")}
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
    return {"status": "ready", "missing": [], "models": models, "config": config.model_dump(mode="json"), "settings": research_settings}


def create_live_run(workspace, campaign_id, config, parser_config, *, predecessor_run_id=None):
    config = LiveRunConfig.model_validate(config)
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
    for profile in config.models.values():
        workspace.configure_account(profile.account_id, AccountLimits(concurrent=2, requests_per_second=2,
            requests_per_minute=60, tokens_per_minute=4_194_304), rate_group=profile.rate_group)
    for provider in (*config.retrieval.providers, "pdf"):
        workspace.configure_account("literature:" + provider, AccountLimits(concurrent=1, requests_per_second=1,
            requests_per_minute=20 if provider in {"arxiv", "pdf"} else 60,
            minimum_interval_seconds=3 if provider in {"arxiv", "pdf"} else 1))
    policy = config.models["policy"]
    # All public research content is explicit. No synthetic profile is consulted.
    run_settings = dict(ready["settings"])
    run_settings.pop("scope_limit_microusd", None)
    repo = create_proposal_run(workspace, "live_proposal", campaign_id, policy.account_id,
        scope_limit=config.campaign_limit_microusd, rate_group=policy.rate_group, settings=run_settings,
        predecessor_run_id=predecessor_run_id)
    with workspace.transaction() as db:
        db.execute("INSERT INTO live_configs VALUES (?,?)", (repo.run_id, dump(config)))
        generation, evaluation = repo.run_id + ":generation", repo.run_id + ":evaluation"
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,1024)", (generation, campaign_id, repo.run_id, config.generation_limit_microusd))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,32)", (evaluation, campaign_id, repo.run_id, config.evaluation_limit_microusd))
        db.execute("UPDATE scopes SET call_limit=1056 WHERE scope_id=?", (repo.run_id,))
        db.execute("UPDATE scopes SET parent_id=?,limit_microusd=?,call_limit=128 WHERE scope_id=?",
            (generation, config.generation_limit_microusd, repo.run_id + ":policy"))
        db.execute("UPDATE scopes SET parent_id=?,limit_microusd=?,call_limit=896 WHERE scope_id=?",
            (generation, config.generation_limit_microusd, repo.run_id + ":target:method"))
        root = repo._task(db, repo.run_id + ":policy")
        root = root.model_copy(update={"resources": ResourceScope(max_model_calls=128, max_tool_calls=1,
            provider_mode="live", budget_usd=config.generation_limit_microusd / 1_000_000)})
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(root), repo.run_id, root.task_id))
    return repo
