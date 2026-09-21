"""Bounded query variants used by supplemental literature retrieval."""
from __future__ import annotations

import re
from typing import Mapping, Sequence


_STOPWORDS = frozenset(
    {
        "a", "an", "and", "for", "from", "in", "of", "on", "or", "the",
        "to", "with", "using", "via", "based", "study", "method", "methods", "under",
    }
)


def query_variants(query: Mapping[str, object], *, limit: int = 3) -> list[dict[str, object]]:
    """Build at most one exact query and two deterministic relaxations."""
    text = str(query["text"]).strip()
    variants = [text]
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9._/-]{2,}", text)
    meaningful = [token for token in tokens if token.casefold() not in _STOPWORDS]
    if len(meaningful) >= 4:
        relaxed = " ".join(meaningful)
        if relaxed != text:
            variants.append(relaxed)
    if len(meaningful) >= 6:
        # Keep the high-signal terms while dropping the most specific tail.
        compact = " ".join(meaningful[: max(3, len(meaningful) // 2)])
        if compact not in variants:
            variants.append(compact)
    return [
        {**dict(query), "text": value, "query_variant": index + 1}
        for index, value in enumerate(variants[: max(1, limit)])
    ]


def should_expand(*, result_count: int, attempt_index: int, max_variants: int = 3) -> bool:
    """Only relax a query after a healthy zero-result response."""
    return result_count == 0 and attempt_index + 1 < max_variants


def citation_expansion_queries(
    seeds: Sequence[Mapping[str, object]], *, limit: int = 1
) -> list[dict[str, object]]:
    """Return a bounded set of identity-based citation follow-up queries.

    Providers that cannot perform citation lookup simply return no rows; the
    caller records that fact and keeps the original gap open.
    """
    result = []
    for seed in seeds:
        identity = seed.get("doi") or seed.get("arxiv_id") or seed.get("openalex_id")
        if identity:
            result.append({"text": str(identity), "seed_id": str(identity)})
        if len(result) >= max(0, limit):
            break
    return result
