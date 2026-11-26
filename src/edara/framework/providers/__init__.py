"""Model adapters; stage 1 exposes only deterministic, offline providers."""
from __future__ import annotations

from .registry import ProviderRegistry, get_provider_registry, reset_provider_registry

__all__ = ["ProviderRegistry", "get_provider_registry", "reset_provider_registry"]

