"""Stage the single-case budget so closing work keeps its reserve."""
from __future__ import annotations

CLOSING_RESERVE_MICROUSD = 2_500_000
CLOSING_FLOOR_MICROUSD = 4_500_000


def closing_reserve(budget):
    """At the $7.00 case cap keep $2.50 for Portfolio/Method/Plan closure."""
    limit = int((budget or {}).get("limit_microusd") or 0)
    return min(CLOSING_RESERVE_MICROUSD, max(0, limit - CLOSING_FLOOR_MICROUSD))


def search_allowance(budget, *, reserve=None):
    raw_available = (budget or {}).get("available_microusd")
    if raw_available is None:
        raw_available = (budget or {}).get("remaining_microusd")
    available = max(0, int(raw_available or 0))
    held = reserve if reserve is not None else closing_reserve(budget)
    return max(0, available - max(0, int(held)))


def search_budget_blocked(budget):
    return search_allowance(budget) <= 0
