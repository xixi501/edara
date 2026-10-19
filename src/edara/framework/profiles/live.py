"""Pure public-case configuration and readiness preview; no credential or file I/O."""
from __future__ import annotations

from copy import deepcopy
import math
import re
from urllib.parse import urlsplit

from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.live import LiveRunConfig, ModelProfile, RetrievalPolicy
from ..domain.materials import MaterialProtocol
from ..domain.proposal import ProblemAnchor
from ..providers.live import PARAMETERS, prepare_call
from ..storage.science_sources import digest


PUBLIC_FIELDS = frozenset({"schema_version", "case_id", "split", "setting", "topic", "references", "source_boundary"})
SEED_FIELDS = frozenset({"reference_id", "title", "authors", "doi", "arxiv_id", "version", "pdf_url"})
GENERATION_ROLES = ("policy", "evidence", "design", "reviewer", "summary")


def validate_public_case(public):
    if not isinstance(public, dict) or set(public) != PUBLIC_FIELDS:
        raise FrameworkError("invalid_public_case", "Only the public development-case whitelist may initialize research")
    if (public["schema_version"] != "edara.ai-idea-bench-case/v1" or public["split"] != "development"
            or not isinstance(public["case_id"], str) or not public["case_id"]
            or not isinstance(public["topic"], str) or not public["topic"].strip()):
        raise FrameworkError("invalid_public_case", "The case must retain its explicit development identity and public topic")
    references = public["references"]
    if (not isinstance(references, list) or not references
            or any(not isinstance(r, dict) or set(r) != {"reference_id", "title"}
                   or any(not isinstance(r[k], str) or not r[k].strip() for k in r) for r in references)):
        raise FrameworkError("invalid_public_case", "Public inspiration references require only identities and titles")
    if len({r["reference_id"] for r in references}) != len(references):
        raise FrameworkError("invalid_public_case", "Public reference identities must be unique")
    boundary = public["source_boundary"]
    if (not isinstance(boundary, dict) or set(boundary) != {"allowed_reference_ids", "additional_papers_allowed", "fulltext_required", "target_paper_allowed"}
            or boundary["target_paper_allowed"] is not False or boundary["fulltext_required"] is not True
            or set(boundary["allowed_reference_ids"]) != {r["reference_id"] for r in references}):
        raise FrameworkError("invalid_public_case", "Public source identity and target-isolation boundaries are incomplete")
    return deepcopy(public)


def _parser_config(parser):
    allowed = {"python", "resources", "resources_sha256", "timeout"}
    if (not isinstance(parser, dict) or set(parser) - allowed
            or any(not isinstance(parser.get(k), str) or not parser[k].strip() for k in ("python", "resources", "resources_sha256"))
            or not re.fullmatch(r"[0-9a-f]{64}", parser["resources_sha256"])):
        raise FrameworkError("parser_not_ready", "Explicit parser interpreter, local resource directory and frozen resource hash are required")
    return deepcopy(parser)


def _outline(public):
    topic = public["topic"].strip()
    problem = ProblemAnchor(question=topic, research_object=topic,
        scope=("Use the public development topic and approved inspiration papers, with explicitly authorized additional evidence.",
               "Retain the original source conditions, counterevidence and unresolved transfer assumptions."),
        research_type="Evidence-grounded development proposal; any narrower scientific claim must be stated by the candidate.",
        success_conditions=("Compare two independently developed hypotheses using the same current evidence and explicit conditions.",
            "Produce the selected Method and ValidationPlan with observable predictions, controls, analysis units and stopping rules.",
            "Complete independent source and proposal review; retain open issues without inventing experimental results."),
        non_goals=("Do not read a hidden target paper, answer, evaluation score or prior generated research outcome.",
                   "Do not execute a scientific experiment or claim novelty from similarity to a reference proposal."))
    briefs = (
        "Develop a hypothesis that preserves the selected source mechanisms and their applicability conditions as closely as possible; explain its testable contribution to the public topic.",
        "Develop a distinct, testable adaptation or combination for the same public topic; make changed assumptions, directed interactions and discriminating validation explicit.")
    return problem.model_dump(mode="json"), list(briefs)


def _model_missing(config):
    missing, previews, identities = [], {}, {}
    for role, model in sorted(config.models.items()):
        prefix = "models." + role
        evaluation_disabled = role in {"judge_a", "judge_b"} and config.evaluation_limit_microusd == 0
        if model.profile_id in identities and identities[model.profile_id] != model.model_dump(mode="json"):
            missing.append({"field": prefix + ".profile_id", "reason": "One profile identity has different frozen configurations"})
        identities[model.profile_id] = model.model_dump(mode="json")
        if not model.capability_verified:
            missing.append({"field": prefix + ".capability_verified", "reason": "Need verified context, output, tools and thinking documentation for the declared endpoint or explicitly authorized upstream basis"})
        for key in ("context_window", "max_output_tokens"):
            if getattr(model, key) is None:
                missing.append({"field": prefix + "." + key, "reason": "Need an exact endpoint-specific token limit; historical request allocations are not capacity evidence"})
        if not model.pricing.verified:
            missing.append({"field": prefix + ".pricing.verified", "reason": "Need verified applicable prices and an explicit currency conversion basis where the provider bills in another currency"})
        if model.pricing.currency_basis != "USD":
            missing.append({"field": prefix + ".pricing.currency_basis", "reason": "Unified microusd accounting requires a separately verified USD price conversion; no exchange rate is inferred"})
        try:
            if model.pricing.currency_basis != "USD":
                raise FrameworkError("pricing_not_ready", "Verified USD accounting basis is missing")
            budget = None
            if model.capacity_policy == "max_available/v1":
                budget = {"schema_version": "edara.framework-capacity-budget/v1", "purpose": "configuration_only",
                    "operation_id": "configuration-preview:" + role, "run_id": "not-created", "task_id": role,
                    "campaign_id": "not-admitted", "task_calls_remaining": 1,
                    "available_microusd": (2**63 - 1 if evaluation_disabled else
                        config.evaluation_limit_microusd if role in {"judge_a", "judge_b"} else config.generation_limit_microusd),
                    "boundary": "Configured maximum before existing ledger usage; not an actual request or spend authorization."}
            prepared = prepare_call(model, [HumanMessage(content="Configuration-only preview; no request will be sent.")], [], capacity_budget=budget)
        except FrameworkError as error:
            previews[role] = {"status": "not_ready", "quote_microusd": None, "diagnostic": error.code}
            if not any(row["field"].startswith(prefix + ".") for row in missing):
                missing.append({"field": prefix, "reason": str(error)})
        else:
            previews[role] = {"status": "ready", "quote_microusd": prepared.quote.cost_bound_microusd,
                              "output_limit": prepared.output_limit, "token_estimator": prepared.token_estimator,
                              "capability_basis": model.capability_basis,
                              "endpoint_capabilities_verified": model.capability_basis == "endpoint"}
            if prepared.capacity_decision is not None:
                previews[role].update(capacity_policy=model.capacity_policy, configuration_only=True,
                    capacity_decision=prepared.capacity_decision, timeout_seconds=prepared.capacity_decision["timeout_seconds"])
            if evaluation_disabled:
                previews[role].update(status="disabled", evaluation_budget_microusd=0,
                    execution_authorized=False, configuration_only=True,
                    meaning="Technical capacity/pricing validation only; the zero evaluation scope cannot admit a request.")
    return missing, previews


def settings(config, parser_config):
    config = LiveRunConfig.model_validate(config)
    public, parser = validate_public_case(config.public_case), _parser_config(parser_config)
    if digest(public) != config.public_case_sha256 or config.case_id != public["case_id"]:
        raise FrameworkError("invalid_public_case", "Frozen public-case content or identity differs")
    missing, _ = _model_missing(config)
    if missing:
        raise FrameworkError("model_not_ready", "Live settings require complete endpoint capacity and pricing evidence for every configured role")
    problem, briefs = _outline(public)
    goal = "Produce and independently review a research Proposal addressing the public topic: " + public["topic"]
    if config.scientific_coverage_contract:
        # Execution requirements may evolve without renaming the research
        # identity used by the existing lineage and compatibility checks.
        goal += (
            ". Develop a new method or independently informative mechanism study; "
            "the topic defines the research area, not a source-attribution proposition to prove. "
            "Independently assess scoped literature exploration, relevant mechanism and experiment coverage, "
            "and the candidate's specific knowledge increment under the existing rubrics. "
            "Source faithfulness and topic classification alone do not meet this goal.")
    if config.scientific_validation:
        start = (" This is independent research in a new empty workspace; parse the user inputs anew. "
                 if config.scientific_validation.mode == "independent_research" else
                 " This authorized scientific validation reuses only original literature and exact parsing. ")
        goal += (
            start +
            "First execute scoped external literature search, then rebuild mechanisms, claims, evidence relations "
            "and independent reviews. Define a concrete research question from inspected nearest work and "
            "remaining uncertainty. Previous generated candidates and conclusions are not current answers.")
    limits = {}
    for role in GENERATION_ROLES:
        model = config.models[role]
        maximum = model.capacity_policy == "max_available/v1"
        output = model.max_output_tokens if maximum else model.parameters["max_tokens"]
        limits[role] = {"input_token_limit": model.context_window - model.context_margin - (1 if maximum else output),
                        "output_token_limit": output}
    input_limit = min(limits[role]["input_token_limit"] for role in ("evidence", "reviewer", "summary"))
    proposal_limit = min(limits[role]["input_token_limit"] for role in ("design", "reviewer", "summary"))
    return {"live": True, "setting": config.setting, "case_id": config.case_id,
        **({"memory_contract": config.memory_contract} if config.memory_contract else {}),
        **({"scientific_coverage_contract": config.scientific_coverage_contract} if config.scientific_coverage_contract else {}),
        **({"scientific_validation": config.scientific_validation.model_dump(mode="json")} if config.scientific_validation else {}),
        "review_loop_contract": "edara.proposal-review-loop/v1",
        "evidence_work_contract": "edara.evidence-work/v1",
        "public_case_sha256": config.public_case_sha256, "input_case_setting": public["setting"],
        "goal": goal,
        "question": public["topic"], "conditions": [], "problem": problem, "design_briefs": briefs,
        "providers": list(config.retrieval.providers) if config.material_protocol.supplemental_search else [],
        "material_protocol": config.material_protocol.model_dump(mode="json"),
        "material_coverage_required": bool(config.scientific_coverage_contract) or config.material_protocol.initial_materials == "user_provided",
        "query_terms": [r["title"] for r in config.seed_sources],
        "query_scope": "goal", "query_scope_context": {"topic": public["topic"], "seed_titles": [r["title"] for r in config.seed_sources],
                        "reformulation_allowed": True, "gap_binding_required": True},
        "max_searches": config.retrieval.max_searches, "max_sources": config.retrieval.max_sources,
        "selector": "lexical", "parser": parser,
        "role_limits": limits, "input_token_limit": input_limit, "proposal_input_limit": proposal_limit,
        "output_token_limit": min(limits[r]["output_token_limit"] for r in ("evidence", "reviewer")),
        "proposal_output_limit": min(limits[r]["output_token_limit"] for r in ("design", "reviewer")),
        "review_batch_objects": config.review_batch_objects,
        "summary_trigger": 12, "summary_keep": 4,
        "scope_limit_microusd": config.generation_limit_microusd,
        "experiment_status": "not_run"}


def preview(public_case, models, parser_config, *, seed_sources=None, retrieval=None, material_protocol=None):
    """Preview only explicit public objects. No environment values or files are read."""
    missing, config, outline = [], None, None
    try:
        public = validate_public_case(public_case)
        outline = dict(zip(("problem", "design_briefs"), _outline(public)))
        seeds = deepcopy(public["references"] if seed_sources is None else seed_sources)
        expected = {r["reference_id"]: r["title"] for r in public["references"]}
        if (not isinstance(seeds, (list, tuple)) or len(seeds) != len(expected)
                or any(not isinstance(s, dict) or set(s) - SEED_FIELDS or s.get("reference_id") not in expected
                       or s.get("title") != expected[s["reference_id"]] for s in seeds)
                or len({s["reference_id"] for s in seeds}) != len(expected)):
            raise FrameworkError("invalid_seed_sources", "Seeds must bind all and only the public inspiration references, without scientific outcomes or private fields")
        parsed_models = {role: ModelProfile.model_validate(value) for role, value in models.items()}
        # Unknown request options could contain credentials. Reject before any
        # configuration object is returned to a user-visible preview.
        for model in parsed_models.values():
            url = urlsplit(model.base_url)
            if set(model.parameters) - PARAMETERS or url.username or url.password or url.query:
                raise FrameworkError("invalid_model_configuration", "Only native public request parameters and credential-free endpoint URLs may enter a preview")
        config = LiveRunConfig(case_id=public["case_id"], public_case=public, public_case_sha256=digest(public),
            memory_contract="edara.research-memory/v1",
            seed_sources=tuple(seeds), models=parsed_models, retrieval=RetrievalPolicy.model_validate(retrieval or {}),
            material_protocol=MaterialProtocol.model_validate(material_protocol or {}))
        if config.models["judge_a"].model_family.casefold() == config.models["judge_b"].model_family.casefold():
            raise FrameworkError("invalid_judges", "External judges require distinct model families")
    except ValidationError as error:
        missing.extend({"field": ".".join(str(part) for part in row["loc"]), "reason": row["msg"]}
                       for row in error.errors(include_input=False, include_context=False))
    except FrameworkError as error:
        missing.append({"field": "configuration", "reason": str(error)})
    model_previews = {}
    if config is not None:
        failures, model_previews = _model_missing(config)
        missing.extend(failures)
    try:
        _parser_config(parser_config)
    except FrameworkError as error:
        missing.append({"field": "parser", "reason": str(error)})
    ready = config is not None and not missing
    return {"schema_version": "edara.live-proposal-preview/v1", "status": "ready" if ready else "not_ready",
        **execution_preview(config, ready),
        "missing": missing, "config": config.model_dump(mode="json") if config is not None else None,
        "settings": settings(config, parser_config) if ready else None, "proposal_outline": outline,
        "models": model_previews,
        "boundary": "Configuration preview only: no credential lookup, provider request, parser conversion or old-run continuation occurred. Runtime must verify actual local parser resources before any send."}


def execution_preview(config, ready):
    """Public preparation facts do not grant permission to spend a budget."""
    result = {"technical_status": "ready" if ready else "not_ready",
        "launch_status": "awaiting_live_authorization" if ready else "not_ready",
        "authorization": {"status": "not_checked", "launch_authorized": False,
            "reason": "A configuration and its budget defaults are not an authorization. Use the already approved campaign and explicit execution command."},
        "completion_cost_estimate_microusd": None}
    if config is None:
        return result
    config = LiveRunConfig.model_validate(config)
    result.update(material_protocol=config.material_protocol.model_dump(mode="json"),
        **({"scientific_coverage_contract": config.scientific_coverage_contract} if config.scientific_coverage_contract else {}),
        **({"scientific_validation": config.scientific_validation.model_dump(mode="json")} if config.scientific_validation else {}),
        budget={"kind": "hard_caps_not_estimates", "campaign_microusd": config.campaign_limit_microusd,
            "generation_microusd": config.generation_limit_microusd, "evaluation_microusd": config.evaluation_limit_microusd,
            "generation_includes": ["policy", "evidence", "design", "reviewer", "summary", "explicit_format_repair"],
            "max_format_repairs_per_task": config.max_format_repairs_per_task,
            "evaluation_requests": 6, "jev": "disabled", "scientific_experiments": "not_run"},
        retrieval_limits={"campaign_searches": config.retrieval.max_searches,
            "campaign_distinct_complete_pdfs": config.retrieval.max_sources,
            "max_candidates_per_search": config.retrieval.max_candidates,
            "max_pdf_bytes": config.retrieval.max_pdf_bytes},
        review_batch_objects=config.review_batch_objects,
        role_configuration={role: {"profile_id": model.profile_id, "model": model.model,
            "model_family": model.model_family, "endpoint": model.base_url,
            "context_window": model.context_window, "max_output_tokens": model.max_output_tokens,
            "requested_output_tokens": model.parameters.get("max_tokens"),
            "capacity_policy": model.capacity_policy or "legacy_fixed",
            "allocation_timing": "after_complete_wire_and_budget_snapshot" if model.capacity_policy else "fixed_parameters",
            "capability_checked_on": model.capability_checked_on,
            "reasoning_in_output": model.reasoning_in_output,
            "capability_basis": model.capability_basis, "capability_source": model.capability_source,
            "capability_authorization": model.capability_authorization,
            "pricing": model.pricing.model_dump(mode="json"), "tool_protocol": model.tool_protocol}
            for role, model in sorted(config.models.items())},
        quote_boundary="Model quotes describe only the preview message, not a full task or run. Actual prepared requests determine reservations.")
    return result


def legacy_public_settings(legacy):
    """Whitelist a supplied legacy config without importing credentials or a run."""
    result = {"roles": {}, "historical_prices": [], "pricing_verified": False}
    for role in ("policy", "proposer", "scientific_reviewer"):
        setting = legacy.get("roles", {}).get(role, {})
        parameters = setting.get("parameters", {})
        options = parameters.get("request_options", {})
        native = {}
        for key in ("max_tokens", "temperature", "top_p"):
            value = parameters.get(key)
            if type(value) in {int, float} and math.isfinite(value):
                native[key] = value
        effort = options.get("reasoning_effort")
        if isinstance(effort, str) and effort in {"none", "minimal", "low", "medium", "high", "max", "xhigh", "ultra"}:
            native["reasoning_effort"] = effort
        thinking = options.get("thinking")
        if isinstance(thinking, dict) and isinstance(thinking.get("type"), str) and thinking["type"] in {"enabled", "disabled"}:
            native["thinking"] = {"type": thinking["type"]}
        if parameters.get("json_mode") or parameters.get("response_format_json"):
            native["response_format"] = {"type": "json_object"}
        endpoint = setting.get("base_url")
        try:
            url = urlsplit(endpoint)
            if url.scheme != "https" or url.username or url.password or url.query:
                endpoint = None
        except (ValueError, TypeError):
            endpoint = None
        credential = setting.get("api_key_env")
        if not isinstance(credential, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", credential):
            credential = None
        identity = setting.get("identity", {})
        result["roles"][role] = {"base_url": endpoint,
            "identity": {key: identity.get(key) if isinstance(identity.get(key), str) else None
                         for key in ("adapter_id", "model_id", "provider_endpoint_id")},
            "credential_env": credential, "parameters": native,
            "context_window": None, "max_output_tokens": None, "capability_verified": False}
    fields = {"base_url", "model", "input_microusd_per_million_tokens", "output_microusd_per_million_tokens",
              "response_model_aliases", "source_checked_on", "source_url"}
    result["historical_prices"] = [{key: deepcopy(value) for key, value in row.items() if key in fields}
        for row in legacy.get("billing_policy", {}).get("pricing", ())]
    return result
