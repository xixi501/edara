"""Frozen live configuration is the authority for role, account and pricing."""
from __future__ import annotations
from ..domain.contracts import FrameworkError
from ..domain.live import LiveRunConfig, PreparedModelCall


def config_for(repo, db):
    row = db.execute("SELECT data FROM live_configs WHERE run_id=?", (repo.run_id,)).fetchone()
    return LiveRunConfig.model_validate_json(row[0]) if row else None


def permitted_profiles(config, task):
    if task.work_kind == "external_evaluation":
        if task.subject_id not in {"judge_a", "judge_b"}:
            raise FrameworkError("unauthorized", "Evaluation task has no frozen judge identity")
        keys = (task.subject_id,)
    else:
        keys = (task.role, "summary")
    return {key: config.models[key] for key in keys if key in config.models}


def select_profile(config, task, identity):
    for key, profile in permitted_profiles(config, task).items():
        if identity == f"edara-live:{profile.profile_id}:{profile.model}":
            return key, profile
    raise FrameworkError("unauthorized", "Model identity is outside this task's frozen roles")


def operation_account(repo, db, task, request, quote, kind):
    mode = repo.workspace.identity["mode"]
    if quote.mode != mode:
        raise FrameworkError("invalid_accounting", "Request accounting mode differs from its workspace")
    if mode == "simulation":
        if request.get("provider_mode") == "live":
            raise FrameworkError("invalid_accounting", "Live requests cannot use a simulation workspace")
        return task.account_id, task.rate_group
    config = config_for(repo, db)
    if config is None or request.get("provider_mode") != "live":
        raise FrameworkError("live_not_ready", "Live requests require a frozen run configuration")
    from .user_materials import require_prepared_materials
    require_prepared_materials(repo, db, config)
    if kind in {"job", "subject", "decisions"}:
        raise FrameworkError("unauthorized", "This live pilot only authorizes proposal generation and evaluation")
    if kind in {"search", "fetch"}:
        provider = request["request"].get("provider") if kind == "search" else "pdf"
        if provider != "pdf" and provider not in config.retrieval.providers:
            raise FrameworkError("scope_violation", "Literature provider was not approved")
        if quote.cost_bound_microusd != 0 or quote.token_bound != 0 or quote.pricing_version != "public-literature-zero-v1":
            raise FrameworkError("invalid_accounting", "Public literature uses explicit zero-charge accounting")
        return "literature:" + provider, "default"
    _, profile = select_profile(config, task, request.get("model_identity"))
    prepared = PreparedModelCall.model_validate(request["prepared_call"])
    expected_protocol = getattr(profile, "tool_protocol", "native") if request.get("tools") else "native"
    if getattr(prepared, "response_protocol", "native") != expected_protocol:
        raise FrameworkError("identity_conflict", "Prepared response protocol differs from the frozen role and actual tool set")
    if (prepared.profile_id != profile.profile_id or prepared.account_id != profile.account_id
            or prepared.rate_group != profile.rate_group or prepared.quote != quote
            or quote.pricing_version != profile.pricing.version or prepared.body.get("model") != profile.model):
        raise FrameworkError("identity_conflict", "Prepared request differs from its frozen model/account/price")
    if not profile.capability_verified or not profile.pricing.verified:
        raise FrameworkError("live_not_ready", "Capacity must have a verified endpoint or approved upstream source, and prices a verified billing source")
    if getattr(profile, "capacity_policy", None) == "max_available/v1":
        from langchain_core.messages import messages_from_dict
        from ..providers.live import verify_prepared_call
        if not isinstance(request.get("capacity_parameters"), dict):
            raise FrameworkError("identity_conflict", "Maximum request lacks its exact option binding")
        verify_prepared_call(profile, prepared, messages=messages_from_dict(request.get("messages", [])),
                             tools=request.get("tools", []), parameters=request["capacity_parameters"])
    return profile.account_id, profile.rate_group
