from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Mapping
from urllib import parse, request
from edara.errors import NetworkPolicyDeniedError, NetworkPolicyError

class NetworkMode(str, Enum):
    STRICT = "strict"
    CACHED = "cached"
    OFFLINE = "offline"


class ProxyMode(str, Enum):
    AUTO = "auto"
    DIRECT = "direct"
    EXPLICIT = "explicit"


class NetworkOperation(str, Enum):
    LLM_COMPLETION = "llm_completion"
    LITERATURE_FETCH = "literature_fetch"
    LITERATURE_FULLTEXT_FETCH = "literature_fulltext_fetch"
    DIAGNOSTIC_PROBE = "diagnostic_probe"
    DOCKER_REGISTRY = "docker_registry"


@dataclass(frozen=True)
class ProxyRoute:
    source: str
    host: str | None
    url: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class NetworkPolicy:
    mode: NetworkMode
    mode_source: str
    proxy_mode: ProxyMode
    configured_proxy: str | None = field(default=None, repr=False)
    legacy_search_proxy: str | None = field(default=None, repr=False)
    cache_root: Path = Path("cache/network")
    cache_max_age_seconds: int = 86400

    @property
    def cache_read(self) -> bool:
        return self.mode in {NetworkMode.CACHED, NetworkMode.OFFLINE}

    @property
    def cache_write(self) -> bool:
        return self.mode in {NetworkMode.STRICT, NetworkMode.CACHED}

    def require_live(self, operation: NetworkOperation) -> None:
        if self.mode is NetworkMode.OFFLINE:
            raise NetworkPolicyDeniedError(operation.value)
        if (
            self.mode is NetworkMode.CACHED
            and operation is NetworkOperation.DIAGNOSTIC_PROBE
        ):
            raise NetworkPolicyDeniedError(operation.value)


def _proxy_host(value: str, *, allow_userinfo: bool = False) -> str:
    try:
        parsed = parse.urlsplit(value)
        if (
            parsed.scheme.casefold() not in {"http", "https"}
            or not parsed.hostname
            or (
                not allow_userinfo
                and (parsed.username is not None or parsed.password is not None)
            )
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        port = parsed.port or (443 if parsed.scheme.casefold() == "https" else 80)
    except (TypeError, ValueError) as error:
        raise NetworkPolicyError(
            "Configured proxy is invalid.", category="proxy_error"
        ) from error
    return f"{parsed.hostname}:{port}"


def load_network_policy(
    config: Mapping[str, object],
    *,
    cli_mode: str | None = None,
    config_dir: str | Path | None = None,
) -> NetworkPolicy:
    network = config.get("network", {})
    if not isinstance(network, Mapping):
        raise NetworkPolicyError("network must be a mapping.")
    raw_mode = cli_mode or network.get("mode", "strict")
    try:
        mode = NetworkMode(str(raw_mode).strip().casefold())
    except ValueError as error:
        raise NetworkPolicyError("network.mode is invalid.") from error

    proxy_config = network.get("proxy", {})
    if not isinstance(proxy_config, Mapping):
        raise NetworkPolicyError("network.proxy must be a mapping.")
    try:
        proxy_mode = ProxyMode(
            str(proxy_config.get("mode", "auto")).strip().casefold()
        )
    except ValueError as error:
        raise NetworkPolicyError("network.proxy.mode is invalid.") from error
    configured = str(proxy_config.get("url", "") or "")
    search = config.get("search", {})
    legacy = str(search.get("proxy", "") or "") if isinstance(search, Mapping) else ""
    if proxy_mode is ProxyMode.EXPLICIT:
        _proxy_host(configured)
        if legacy and legacy != configured:
            raise NetworkPolicyError("Canonical and legacy proxy values conflict.")
    elif configured:
        raise NetworkPolicyError("network.proxy.url requires explicit mode.")
    if legacy:
        _proxy_host(legacy)

    cache = network.get("cache", {})
    if not isinstance(cache, Mapping):
        raise NetworkPolicyError("network.cache must be a mapping.")
    root = Path(str(cache.get("root", "./cache/network")))
    if not root.is_absolute():
        root = Path(config_dir or Path.cwd()) / root
    max_age = cache.get("max_age_sec", 86400)
    if isinstance(max_age, bool) or not isinstance(max_age, int) or max_age <= 0:
        raise NetworkPolicyError("network.cache.max_age_sec must be positive.")
    return NetworkPolicy(
        mode=mode,
        mode_source="cli" if cli_mode else ("config" if "mode" in network else "default"),
        proxy_mode=proxy_mode,
        configured_proxy=configured or None,
        legacy_search_proxy=legacy or None,
        cache_root=root.resolve(),
        cache_max_age_seconds=max_age,
    )


def resolve_proxy_route(
    policy: NetworkPolicy,
    target_url: str,
    operation: NetworkOperation,
    *,
    proxies: Mapping[str, str] | None = None,
) -> ProxyRoute:
    if policy.proxy_mode is ProxyMode.EXPLICIT:
        value = policy.configured_proxy or ""
        return ProxyRoute("config", _proxy_host(value), value)
    if policy.proxy_mode is ProxyMode.DIRECT:
        return ProxyRoute("direct", None, None)
    if (
        operation in {
            NetworkOperation.LITERATURE_FETCH,
            NetworkOperation.LITERATURE_FULLTEXT_FETCH,
        }
        and policy.legacy_search_proxy
    ):
        value = policy.legacy_search_proxy
        return ProxyRoute("config", _proxy_host(value), value)

    parsed = parse.urlsplit(target_url)
    values = dict(request.getproxies() if proxies is None else proxies)
    host = parsed.hostname or ""
    if request.proxy_bypass_environment(host, values):
        return ProxyRoute("direct", None, None)
    if os.name == "nt" and request.proxy_bypass_registry(host):
        return ProxyRoute("direct", None, None)
    value = values.get(parsed.scheme.casefold()) or values.get("all")
    if not value:
        return ProxyRoute("direct", None, None)
    try:
        safe_host = _proxy_host(value, allow_userinfo=True)
    except NetworkPolicyError as error:
        raise NetworkPolicyError(
            "System or environment proxy is invalid.", category="proxy_error"
        ) from error
    return ProxyRoute("environment", safe_host, value)
