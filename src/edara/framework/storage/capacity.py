"""Read the existing shared ledger; never create a second budget authority."""
from __future__ import annotations

from decimal import Decimal
import json

from ..domain.contracts import FrameworkError
from .live_binding import config_for


def budget_snapshot(repo, db, task, operation_id, *, purpose="admission"):
    repo._check_task(db, task)
    info = repo._info(db)
    campaign_id = info["campaign_id"]
    campaign = db.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
    if campaign["blocked"]:
        raise FrameworkError("budget_blocked", "Campaign is frozen after an accounting overrun")
    totals = db.execute("SELECT COALESCE(SUM(cost),0),COALESCE(SUM(hold),0) FROM operations WHERE campaign_id=?",
                        (campaign_id,)).fetchone()
    campaign_state = {"limit_microusd": campaign["limit_microusd"], "spent_microusd": totals[0],
                      "held_microusd": totals[1], "blocked": bool(campaign["blocked"])}
    available = campaign["limit_microusd"] - sum(totals)
    own = db.execute("SELECT COALESCE(SUM(cost),0),COALESCE(SUM(hold),0),"
        "COALESCE(SUM(CASE WHEN kind IN ('model','summary','decisions') THEN send_count ELSE 0 END),0) "
        "FROM operations WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
    calls = None if task.resources.max_model_calls is None else task.resources.max_model_calls - own[2]
    task_money = None
    if task.resources.budget_usd > 0:
        task_money = int(Decimal(str(task.resources.budget_usd)) * 1_000_000) - own[0] - own[1]
        available = min(available, task_money)
    scopes, seen, identity = [], set(), task.budget_scope_id
    while identity:
        if identity in seen:
            raise FrameworkError("invalid_budget", "Budget scope ancestry is cyclic")
        seen.add(identity)
        row = db.execute("SELECT * FROM scopes WHERE scope_id=?", (identity,)).fetchone()
        if row is None or row["campaign_id"] != campaign_id:
            raise FrameworkError("unauthorized", "Capacity scope is outside the campaign")
        scopes.append(dict(row))
        identity = row["parent_id"]
    config = config_for(repo, db)
    if config is None:
        raise FrameworkError("live_not_ready", "Capacity planning requires the frozen live configuration")
    if config.generation_limit_microusd + config.evaluation_limit_microusd > campaign["limit_microusd"]:
        raise FrameworkError("invalid_budget", "Frozen live sublimits exceed the actual campaign")
    name = "evaluation" if task.work_kind == "external_evaluation" else "generation"
    shared = "campaign:" + campaign_id + ":" + name
    limit = config.evaluation_limit_microusd if name == "evaluation" else config.generation_limit_microusd
    row = db.execute("SELECT * FROM scopes WHERE scope_id=?", (shared,)).fetchone()
    parent = "campaign:" + campaign_id
    if row and (row["limit_microusd"], row["parent_id"]) != (limit, parent):
        raise FrameworkError("identity_conflict", "Shared sublimits cannot change in a new run")
    if shared not in seen:
        scopes.append(dict(row) if row else {"scope_id": shared, "campaign_id": campaign_id,
            "parent_id": parent, "limit_microusd": limit, "call_limit": 0})
    evidence = []
    for scope in scopes:
        used = db.execute("SELECT COALESCE(SUM(o.cost),0),COALESCE(SUM(o.hold),0),COALESCE(SUM(o.send_count),0) "
            "FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?",
            (scope["scope_id"],)).fetchone()
        available = min(available, scope["limit_microusd"] - used[0] - used[1])
        if calls is not None and scope["call_limit"] > 0:
            calls = min(calls, scope["call_limit"] - used[2])
        evidence.append({key: scope[key] for key in ("scope_id", "parent_id", "limit_microusd", "call_limit")} |
            {"spent_microusd": used[0], "held_microusd": used[1], "attempts": used[2]})
    return {"schema_version": "edara.framework-capacity-budget/v1", "purpose": purpose,
        "operation_id": operation_id, "run_id": repo.run_id, "task_id": task.task_id, "campaign_id": campaign_id,
        "available_microusd": max(0, available), "task_calls_remaining": None if calls is None else max(0, calls),
        "campaign": campaign_state, "scopes": sorted(evidence, key=lambda item: item["scope_id"]),
        "task_budget_remaining_microusd": None if task_money is None else max(0, task_money)}


def model_request(task, messages, tools, profile, model_identity, purpose, prepared, parameters):
    from langchain_core.messages import messages_to_dict

    return {"model_identity": model_identity, "provider_mode": "live", "purpose": purpose,
        "task": task.model_dump(mode="json"), "messages": messages_to_dict(messages), "tools": tools,
        "parameters": {"automatic_retries": 0, "output_limit": prepared.output_limit},
        "capacity_parameters": dict(parameters or {}),
        "prepared_call": prepared.model_dump(mode="json"), "pricing_version": prepared.quote.pricing_version}


def preview_saved_requests(workspace, run_id, proposed, operation_ids):
    """Inspect complete public generation inputs without executing an old task.

    External packets remain behind the evaluation authority; this public CLI
    cannot expose their messages or use private answers as generation feedback.
    No operation, task, scope, reservation or blob is published here.
    """
    from langchain_core.messages import messages_from_dict
    from ..domain.workspace import ScopedBlob
    from ..providers.live import request_timeout
    from .resources import ResourceLedger
    from .run_repository import RunRepository

    repo = RunRepository(workspace, run_id)
    ledger = ResourceLedger(repo)
    result = []
    for identity in operation_ids:
        row = {"original_operation_id": identity, "status": "not_ready", "sends": 0,
               "boundary": "Prospective complete-input preview only; original request is immutable and must not be resent."}
        try:
            with workspace.connection() as db:
                original = repo._operation(db, identity)
                task = repo._task(db, original["task_id"])
                if task.work_kind == "external_evaluation":
                    raise FrameworkError("unauthorized", "Private evaluation requests are not public generation previews")
                request = repo.blobs.get(ScopedBlob.model_validate_json(original["request_ref"]))
            purpose = request.get("purpose")
            if purpose not in proposed.models:
                raise FrameworkError("invalid_operation", "Only saved live model requests have a capacity preview")
            profile = proposed.models[purpose]
            if profile.capacity_policy != "max_available/v1":
                raise FrameworkError("invalid_capacity_policy", "Saved request preview requires maximum capacity")
            row.update(purpose=purpose, original_request_ref=json.loads(original["request_ref"]))
            # Preserve actual original options, replacing only the obsolete
            # static allocation; complete logical input is projected anew.
            if "capacity_parameters" in request:
                parameters = request["capacity_parameters"]
            else:
                from ..providers.live import PARAMETERS
                parameters = {key: value for key, value in request["prepared_call"]["body"].items()
                              if key in PARAMETERS and key != "max_tokens"}
            prepared = ledger.preview_capacity("preview:" + identity, task,
                messages_from_dict(request["messages"]), request["tools"], profile, parameters=parameters)
            row.update(status="ready", request_parameters={key: value for key, value in prepared.body.items()
                if key not in {"messages", "tools"}}, input_bound=prepared.input_bound,
                output_limit=prepared.output_limit, quote_microusd=prepared.quote.cost_bound_microusd,
                timeout_seconds=request_timeout(profile, prepared), capacity_decision=prepared.capacity_decision,
                request_fingerprint=prepared.request_fingerprint)
        except FrameworkError as error:
            row.update(diagnostic=error.code, reason=str(error))
        result.append(row)
    return result
