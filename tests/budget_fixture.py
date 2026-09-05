from __future__ import annotations

from edara.llm.budget import POLICY_SCHEMA_VERSION

BASE_URL = "https://provider.test/v1"


MODEL = "model-a"


def _policy(*, max_calls=8, max_cost=1_000_000, max_tokens=1_000_000):
    return {
        "currency": "USD",
        "max_calls": max_calls,
        "max_cost_microusd": max_cost,
        "max_total_tokens": max_tokens,
        "pricing": [
            {
                "base_url": BASE_URL,
                "input_microusd_per_million_tokens": 1_000_000,
                "model": MODEL,
                "output_microusd_per_million_tokens": 2_000_000,
                "response_model_aliases": [MODEL],
                "source_checked_on": "2026-08-01",
                "source_url": "https://provider.test/pricing",
            }
        ],
        "schema_version": POLICY_SCHEMA_VERSION,
    }
