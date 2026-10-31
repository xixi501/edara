"""Read-only search limits and source availability shared by Offers and dispatch."""
from __future__ import annotations

from datetime import datetime, timezone
import time

from ..domain.contracts import FrameworkError


def limits(config=None):
    config = config or {}
    values = config.get("search_limits", {})
    from .research_scope import from_config
    scope = from_config(config)
    if scope is not None:
        values = {
            "max_queries": scope["max_initial_queries"],
            "max_results_per_query": scope["max_results_per_query"],
        }
    result = {"max_queries": values.get("max_queries", 8),
              "max_results_per_query": values.get("max_results_per_query", 20)}
    if config.get('evidence_target'):
        target = config['evidence_target']['limits']
        result = {key: target[key] for key in ('max_queries', 'max_results_per_query')}
    if any(type(v) is not int or v < 1 for v in result.values()):
        raise FrameworkError("search_bounds_invalid", "Frozen search bounds must be positive integers")
    return result


def validate(parameters, bounds):
    queries = parameters.get("queries")
    if (not isinstance(queries, (list, tuple)) or not queries or
            not all(isinstance(q, str) and q.strip() for q in queries)):
        raise FrameworkError("search_bounds_invalid", "Explicit nonempty search queries are required")
    count = parameters.get("max_results", 4)
    if (len(queries) > bounds["max_queries"] or type(count) is not int or
            not 1 <= count <= bounds["max_results_per_query"]):
        raise FrameworkError("search_bounds_invalid", "Search batches must fit the frozen query and result limits")


def availability(history, *, sources=None, now=None):
    """A recorded rate limit is a transport constraint, never scientific rejection."""
    timestamp = time.time() if now is None else now
    blocked = []
    for item in history:
        result = item.get("result") or {}
        for receipt in result.get("transport_receipts", []):
            if receipt.get("status_code") != 429:
                continue
            stamp = receipt.get("received_at") or item.get("created_at")
            try:
                start = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                after = receipt.get("retry_after_seconds")
                delay = max(1, float(after)) if after is not None else 300
                until = start.timestamp() + delay
            except (ValueError, TypeError, AttributeError):
                continue
            if until > timestamp:
                blocked.append({"code": "search_rate_limited", "source": receipt.get("source") or "unknown",
                                "query_job_id": item.get("job_id"), "retry_at": until})
    configured = set(sources.split(",") if isinstance(sources, str) else sources or [])
    configured = {s.strip() for s in configured if s.strip()}
    blocked_sources = {b["source"] for b in blocked}
    available_sources = sorted(configured - blocked_sources)
    return {"available": bool(available_sources) if configured else not blocked, "blocking_reasons": blocked,
            "blocked_sources": sorted(blocked_sources), "available_sources": available_sources,
            "retry_at": max((b["retry_at"] for b in blocked), default=None)}
