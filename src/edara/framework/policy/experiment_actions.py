"""R5 delegations; experimental facts and execution authority belong to their services."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from ..experiments.responsibility import EXPERIMENT_KINDS


def service(actions):
    from ..experiments.service import ExperimentService
    return ExperimentService(actions.db.conn)


def bound_clients(actions):
    """Use action-local connections without mutating the runtime's clients."""
    from ..execution.context import database_path
    from ..p1a.client import LiveModelClient
    result = {}
    for role, client in actions.dispatcher.experiment_clients.items():
        if isinstance(client, LiveModelClient) and client.db.conn is not actions.db.conn:
            if database_path(client.db.conn) != database_path(actions.db.conn):
                raise FrameworkError("experiment_live_receipt_required", "Experimental clients must belong to this research database")
            client = LiveModelClient(actions.db, client.profile,
                budget_microusd=client.budget_microusd, phase=client.phase)
        result[role] = client
    return result


def stored_fact(experiments, identity):
    try:
        return experiments.get(identity)
    except FrameworkError as error:
        if error.code != "experiment_fact_missing":
            raise
        return None


def preflight(actions, decision):
    action = decision["action"]
    if action in {"verify_implementation", "execute_experiment", "analyze_result"} and actions.dispatcher.experiment_backend is None:
        from ..execution.context import current_context
        from ..experiments.bindings import effective_config
        config = effective_config(actions.db.conn)
        backend_config = dict(config.get("experiment", {}))
        implementation_id = (decision.get("parameters") or {}).get("implementation_id")
        if implementation_id:
            implementation = stored_fact(service(actions), implementation_id)
            environment_id = (implementation or {}).get("implementation", {}).get("environment", {}).get("environment_id")
            environment = stored_fact(service(actions), environment_id) if environment_id else None
            if environment and environment.get("installation_verified"):
                backend_config.update(image_id=environment["image_id"], environment_id=environment["environment_id"])
        if not all(backend_config.get(key) for key in ("endpoint", "image_id", "environment_id")):
            raise FrameworkError("experiment_backend_required", "Configure the frozen local experimental environment before delegation")
    role = {"implement_experiment": "implementation",
            "verify_implementation": "implementation_verifier"}.get(action)
    if role:
        client = actions.dispatcher.experiment_clients.get(role)
        if client is None:
            raise FrameworkError("author_not_configured", "Configure the exact experimental role: " + role)
        actions._credential_available(client)
    if action == "implement_experiment":
        reference = actions.dispatcher.experiment_clients.get("reference_analyst")
        if reference is None:
            raise FrameworkError("author_not_configured", "Configure the independent reference analyst")
        actions._credential_available(reference)


def author_materials(actions, decision, kind):
    """Only service-built raw/analysis packets enter interpretation and synthesis."""
    experiments = service(actions)
    parents = [actions.research.get_version(identity) for identity in decision.get("parent_versions", [])]
    proposal = next((v for v in parents if v and v["kind"] == "proposal"), None)
    complete_inventory = []
    if kind in {"experiment_plan", "study_synthesis"}:
        if proposal is None:
            raise FrameworkError("dependency_missing", "Plan and synthesis authoring require their exact Proposal")
        from ..experiments.science import inventory
        complete_inventory = inventory(actions.research, proposal["version_id"])
    if kind == "experiment_plan":
        from ..experiments.catalog import inventory as resource_inventory
        from ..experiments.resources import ResourceService
        from ..experiments.bindings import effective_config
        from ..execution.context import current_context
        config = effective_config(actions.db.conn) if current_context(actions.db.conn) else {}
        from ..experiments.responsibility import enabled, POLICY, GUIDANCE, design_tasks
        owned = enabled(actions.db.conn)
        return {**({'preparation_responsibility': POLICY, 'preparation_guidance': GUIDANCE,
                    'design_tasks': design_tasks(actions.db.conn, decision.get('target_version'))} if owned else {}),
                "resources": ResourceService(actions.db.conn, experiments.root).list(),
                "resource_inventory": resource_inventory(actions.db.conn, root=experiments.root,
                    config=config),
                "experiment_inventory": complete_inventory,
                "mandate_version": decision["mandate_version"],
                "target_rq_ids": (decision.get("parameters") or {}).get("target_rq_ids", [])}
    params = decision.get("parameters") or {}
    result_ids = params.get("result_ids", [])
    if kind == "study_synthesis":
        for identity in decision.get("parent_versions", []):
            version = actions.research.get_version(identity)
            if version and version["kind"] == "result_assessment":
                result_ids = [*result_ids, *version["payload"]["result_ids"]]
    if not result_ids:
        raise FrameworkError("experiment_result_required", "Interpretation requires exact stored experimental results")
    return {"results": [experiments.result_packet(identity) for identity in sorted(set(result_ids))],
            "experiment_inventory": complete_inventory}


def delegate(actions, decision, job):
    """One service method per action. No automatic analysis, review or next experiment."""
    experiments = service(actions)
    experiments.initialize()
    params = dict(decision.get("parameters") or {})
    reserved = {"job_id", "idempotency_key", "execution_context", "execution_id", "owner_token",
                "control_revision", "mandate_version", "contract_version", "budget_microusd"}
    if reserved & set(params):
        raise FrameworkError("experiment_request_invalid", "Policy parameters cannot supply runtime authority")
    target = actions.research.get_version(decision.get("target_version"))
    parents = [actions.research.get_version(identity) for identity in decision.get("parent_versions", [])]
    plan_ids = {value["version_id"] for value in [target, *parents] if value and value["kind"] == "experiment_plan"}
    if params.get("plan_version_id"):
        plan_ids.add(params["plan_version_id"])
    action = decision["action"]
    if action not in {"handoff_writing", "prepare_resources"} and len(plan_ids) != 1:
        raise FrameworkError("experiment_plan_required", "Experimental work requires one exact delegated Plan")
    if plan_ids:
        plan_id = next(iter(plan_ids))
        if plan_id not in {decision.get("target_version"), *decision.get("parent_versions", [])}:
            raise FrameworkError("dependency_missing", "The Plan must be a frozen Policy target or parent")
        params["plan_version_id"] = plan_id
    request = {**params, "job_id": job, "idempotency_key": job + ":experiment",
               "mandate_version": decision["mandate_version"], "contract_version": decision["contract_version"],
               "version_id": decision.get("target_version"), "reason": decision["reason"]}
    from ..experiments.responsibility import enabled
    if enabled(actions.db.conn):
        request['delegated_task'] = {key: decision.get(key) for key in
            ('action', 'reason', 'proposed_change', 'expected_information_or_resolution', 'problem_ids',
             'evidence_refs', 'strategy', 'parameters', 'target_version', 'parent_versions')}
    clients = bound_clients(actions)
    backend = actions.dispatcher.experiment_backend
    if action == "prepare_resources":
        result = experiments.prepare_resources(request, transport=actions.dispatcher.experiment_transport)
    elif action == "implement_experiment":
        result = experiments.implement(request, clients["implementation"], reference_client=clients["reference_analyst"],
            verifier=clients.get("implementation_verifier"), backend=backend, transport=actions.dispatcher.experiment_transport)
    elif action == "verify_implementation":
        result = experiments.verify_implementation(request, clients["implementation_verifier"], backend=backend)
    elif action == "execute_experiment":
        result = experiments.execute(request, backend=backend)
    elif action == "analyze_result":
        result = experiments.analyze(request, backend=backend)
    elif action == "handoff_writing":
        if not target or target["kind"] != "study_synthesis":
            raise FrameworkError("invalid_artifact", "Writing handoff requires one exact StudySynthesis")
        actions._require_audit_conditions(target)
        request["version_id"] = target["version_id"]
        result = experiments.handoff(request)
    else:
        raise FrameworkError("invalid_policy_action", action)
    return {**result, "status": result.get("status", "done"), "scientific_acceptance": False}
