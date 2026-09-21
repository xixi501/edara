"""Provider capabilities and safe configuration for literature discovery.

The registry is deliberately small and data-only.  Discovery providers may
return metadata without being able to provide a source-bound full text.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    capabilities: frozenset[str]
    default_delay: float
    api_key_env: str | None = None
    contact_env: str | None = None


PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "arxiv": ProviderSpec(
        "arxiv", frozenset({"discovery", "identity", "fulltext", "evidence"}), 3.0
    ),
    "openalex": ProviderSpec(
        "openalex",
        frozenset({"discovery", "identity", "citation", "fulltext", "evidence"}),
        1.0,
        api_key_env="OPENALEX_API_KEY",
        contact_env="OPENALEX_MAILTO",
    ),
    "crossref": ProviderSpec(
        "crossref",
        frozenset({"discovery", "identity", "citation"}),
        1.0,
        contact_env="CROSSREF_MAILTO",
    ),
    "semantic_scholar": ProviderSpec(
        "semantic_scholar",
        frozenset({"discovery", "identity", "citation"}),
        1.0,
        api_key_env="SEMANTIC_SCHOLAR_API_KEY",
    ),
}

PROVIDER_NAMES = frozenset(PROVIDER_SPECS)


def validate_provider_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("literature sources must be a non-empty list")
    names = tuple(str(item).strip().casefold() for item in value)
    if any(name not in PROVIDER_NAMES for name in names):
        raise ValueError("unsupported literature provider")
    if len(names) != len(set(names)):
        raise ValueError("literature providers must be unique")
    return names


def provider_capabilities(names: tuple[str, ...] | list[str]) -> dict[str, frozenset[str]]:
    return {name: PROVIDER_SPECS[name].capabilities for name in validate_provider_names(names)}


def provider_config(config: Mapping[str, object] | None) -> dict[str, object]:
    """Normalize optional provider settings without reading secrets from config."""
    raw = config or {}
    if not isinstance(raw, Mapping):
        raise ValueError("search.providers must be a mapping")
    result: dict[str, object] = {}
    for name, spec in PROVIDER_SPECS.items():
        item = raw.get(name, {})
        if item is None:
            item = {}
        if not isinstance(item, Mapping):
            raise ValueError(f"search.providers.{name} must be a mapping")
        result[name] = {
            "mailto": str(item.get("mailto", "") or "").strip(),
            "api_key_env": str(item.get("api_key_env", spec.api_key_env or "") or "").strip(),
            "user_agent": str(item.get("user_agent", "E-DARA/1.0") or "E-DARA/1.0").strip(),
        }
    return result
