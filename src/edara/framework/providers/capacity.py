"""Pure maximum-output planning over complete wire input and a caller snapshot.

No environment, ledger, clock, credential or network access belongs here. The
caller supplies available money and effective remaining task calls; all other
budget fields are retained evidence rather than a second accounting authority.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from urllib.parse import urlsplit

from ..domain.contracts import FrameworkError
from ..domain.workspace import Quote


POLICY = "max_available/v1"
BUDGET_SCHEMA = "edara.framework-capacity-budget/v1"
DECISION_SCHEMA = "edara.capacity-decision/v1"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _budget(value):
    if (not isinstance(value, dict) or value.get("schema_version") != BUDGET_SCHEMA
            or any(not isinstance(value.get(key), str) or not value[key].strip()
                   for key in ("operation_id", "run_id", "task_id", "campaign_id"))
            or type(value.get("available_microusd")) is not int or value["available_microusd"] < 0
            or "task_calls_remaining" not in value
            or (value["task_calls_remaining"] is not None and type(value["task_calls_remaining"]) is not int)):
        raise FrameworkError("invalid_capacity_budget", "Maximum capacity requires an explicit versioned integer budget snapshot")
    try:
        snapshot = json.loads(canonical(value))
    except (TypeError, ValueError, OverflowError) as error:
        raise FrameworkError("invalid_capacity_budget", "Capacity budget evidence must be complete finite JSON") from error
    if snapshot["task_calls_remaining"] is not None and snapshot["task_calls_remaining"] <= 0:
        raise FrameworkError("resource_limit", "Maximum capacity cannot refresh an exhausted task call allowance")
    return snapshot


def quote_for(profile, input_bound, output_limit):
    price = profile.pricing
    input_rate = max(price.input_microusd_per_million, price.cached_input_microusd_per_million or 0)
    bound = (input_bound * input_rate + output_limit * price.output_microusd_per_million + 999999) // 1000000
    return Quote(pricing_version=price.version, mode="live", cost_bound_microusd=bound,
                 token_bound=input_bound + output_limit)


def maximum_timeout(output_limit):
    if type(output_limit) is not int or output_limit < 1:
        raise FrameworkError("model_capacity", "A positive integer output allocation is required")
    return 900 * ((output_limit + 65535) // 65536)


def plan_maximum(profile, body, capacity_budget, *, estimator, max_response_bytes):
    """Return body, wire, input bound, Quote and a reproducible decision.

    ``body`` already contains the complete protocol-projected messages/tools.
    The binary search serializes each candidate, including max_tokens itself;
    it therefore uses the same integer ceiling as the eventual wire quote.
    """
    authorized_upstream = (profile.capability_basis == "upstream_documented_authorized"
        and isinstance(profile.capability_authorization, str) and bool(profile.capability_authorization.strip()))
    if (profile.capacity_policy != POLICY or not profile.capability_verified
            or not (profile.capability_basis == "endpoint" or authorized_upstream) or not profile.capability_source
            or type(profile.context_window) is not int or profile.context_window < 1
            or type(profile.max_output_tokens) is not int or profile.max_output_tokens < 1
            or type(profile.context_margin) is not int or profile.context_margin < 0):
        raise FrameworkError("model_not_ready", "Maximum capacity requires verified endpoint or explicitly authorized upstream capabilities")
    if not profile.pricing.verified or profile.pricing.currency_basis != "USD":
        raise FrameworkError("model_not_ready", "Maximum capacity requires verified USD pricing")
    try:
        date.fromisoformat(profile.capability_checked_on)
        sources = [urlsplit(source.strip()) for source in profile.capability_source.split(";")]
    except (TypeError, ValueError) as error:
        raise FrameworkError("model_not_ready", "Maximum endpoint capability requires its dated verification source") from error
    if (not sources or any(source.scheme != "https" or not source.netloc or source.username or source.password for source in sources)
            or type(profile.reasoning_in_output) is not bool):
        raise FrameworkError("model_not_ready", "Maximum capacity requires explicit capability sources and reasoning-output accounting")
    if "max_tokens" in body:
        raise FrameworkError("capacity_override", "Maximum capacity cannot inherit a fixed max_tokens allocation")
    budget = _budget(capacity_budget)

    def candidate(output):
        actual = {**body, "max_tokens": output}
        wire = canonical(actual)
        inputs = len(wire) + 1024
        quote = quote_for(profile, inputs, output)
        return actual, wire, inputs, quote

    def blockers(output, inputs, quote):
        return [name for name, blocked in (
            ("endpoint", output > profile.max_output_tokens),
            ("context", inputs + output + profile.context_margin > profile.context_window),
            ("budget", quote.cost_bound_microusd > budget["available_microusd"])) if blocked]

    first = candidate(1)
    impossible = blockers(1, first[2], first[3])
    if "context" in impossible:
        raise FrameworkError("context_capacity", "Complete wire input leaves no positive output capacity; no material was trimmed")
    if "budget" in impossible:
        raise FrameworkError("budget_exhausted", "The explicit available budget cannot cover complete input and one output token")
    low, high = 1, profile.max_output_tokens
    while low < high:
        middle = (low + high + 1) // 2
        value = candidate(middle)
        if blockers(middle, value[2], value[3]):
            high = middle - 1
        else:
            low = middle
    actual, wire, inputs, quote = candidate(low)
    following = candidate(low + 1)
    decision = {
        "schema_version": DECISION_SCHEMA, "policy": POLICY,
        "budget_snapshot": budget, "budget_sha256": digest(budget),
        "capability": {key: getattr(profile, key) for key in (
            "profile_id", "model", "model_family", "capability_source", "capability_basis",
            "capability_verified", "capability_checked_on", "reasoning_in_output", "context_window", "max_output_tokens", "context_margin")},
        "pricing": profile.pricing.model_dump(mode="json"),
        "input_estimator": estimator, "input_bound": inputs, "input_bound_is_token_count": False,
        "output_limit": low,
        "constraints": {"binding": blockers(low + 1, following[2], following[3]),
            "endpoint_max_output_tokens": profile.max_output_tokens,
            "context_window": profile.context_window, "context_margin": profile.context_margin,
            "available_microusd": budget["available_microusd"],
            "task_calls_remaining": budget["task_calls_remaining"],
            "next_output_limit": low + 1, "next_input_bound": following[2],
            "next_quote_microusd": following[3].cost_bound_microusd},
        "wire_sha256": hashlib.sha256(wire).hexdigest(), "quote": quote.model_dump(mode="json"),
        "timeout_seconds": maximum_timeout(low), "timeout_rule": "900 * ceil(output_limit / 65536)",
        "configured_timeout_seconds": profile.timeout_seconds,
        "transport_limits": {"max_response_bytes": max_response_bytes,
            "response_byte_limit_is_independent_of_output_tokens": True, "automatic_retries": 0},
    }
    if authorized_upstream:
        decision["capability"]["capability_authorization"] = profile.capability_authorization
    return actual, wire, inputs, quote, decision
