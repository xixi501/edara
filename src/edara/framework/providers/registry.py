"""Loop-bound httpx.AsyncClient connection pool for live model and search transports."""
from __future__ import annotations

import asyncio
import importlib.util
import threading
import weakref
from typing import Callable

import httpx


def _http2_supported() -> bool:
    return importlib.util.find_spec("h2") is not None


def _normalize_timeout(timeout: httpx.Timeout | float | None) -> httpx.Timeout:
    if isinstance(timeout, httpx.Timeout):
        return timeout
    if timeout is None:
        return httpx.Timeout(30.0)
    return httpx.Timeout(float(timeout))


def _timeout_key(timeout: httpx.Timeout) -> tuple[float | None, float | None, float | None, float | None]:
    return (timeout.connect, timeout.read, timeout.write, timeout.pool)


class ProviderRegistry:
    """Manage a loop-bound pool of httpx.AsyncClient instances.

    Each pooled client is keyed by ``(id(loop), timeout_key, id(transport_factory), id(client_factory))``
    and retains a ``weakref.ref(loop)`` so closed or garbage-collected event loops
    are never reused even if Python reuses the loop memory address.
    """

    def __init__(self, *, http2: bool | None = None, limits: httpx.Limits | None = None):
        self.http2 = _http2_supported() if http2 is None else (bool(http2) and _http2_supported())
        self.limits = limits or httpx.Limits(max_connections=64, max_keepalive_connections=32)
        self._clients: dict[
            tuple[int, tuple[float | None, float | None, float | None, float | None], int, int],
            tuple[weakref.ref[asyncio.AbstractEventLoop], httpx.AsyncClient],
        ] = {}
        self._lock = threading.Lock()

    @property
    def pool_size(self) -> int:
        with self._lock:
            return len(self._clients)

    def prune_closed(self) -> int:
        """Evict entries whose event loop has closed or been garbage-collected."""
        removed = 0
        with self._lock:
            stale_keys = [
                key
                for key, (loop_ref, client) in self._clients.items()
                if (loop_obj := loop_ref()) is None or loop_obj.is_closed() or client.is_closed
            ]
            for key in stale_keys:
                self._clients.pop(key, None)
                removed += 1
        return removed

    def get_client(
        self,
        *,
        timeout: httpx.Timeout | float | None = None,
        socket_options=None,
        transport_factory: Callable[..., httpx.AsyncBaseTransport] | None = None,
        client_factory: Callable[..., httpx.AsyncClient] | None = None,
        follow_redirects: bool = False,
    ) -> httpx.AsyncClient:
        """Return a pooled httpx.AsyncClient bound to the current running event loop."""
        loop = asyncio.get_running_loop()
        timeout_obj = _normalize_timeout(timeout)
        t_factory = transport_factory or httpx.AsyncHTTPTransport
        c_factory = client_factory or httpx.AsyncClient
        key = (id(loop), _timeout_key(timeout_obj), id(t_factory), id(c_factory))

        with self._lock:
            stale_keys = [
                existing_key
                for existing_key, (loop_ref, existing_client) in self._clients.items()
                if (loop_obj := loop_ref()) is None or loop_obj.is_closed() or existing_client.is_closed
            ]
            for existing_key in stale_keys:
                self._clients.pop(existing_key, None)

            entry = self._clients.get(key)
            if entry is not None:
                entry_loop_ref, entry_client = entry
                if entry_loop_ref() is loop and not loop.is_closed() and not entry_client.is_closed:
                    return entry_client
                self._clients.pop(key, None)

        transport_kwargs: dict[str, object] = {"retries": 0, "trust_env": False}
        if socket_options is not None:
            transport_kwargs["socket_options"] = socket_options
        if self.http2:
            transport_kwargs["http2"] = True
        transport = t_factory(**transport_kwargs)
        client = c_factory(
            transport=transport,
            http2=self.http2,
            trust_env=False,
            follow_redirects=follow_redirects,
            timeout=timeout_obj,
            limits=self.limits,
        )

        with self._lock:
            # Double-check in case another coroutine on the same loop created it first.
            entry = self._clients.get(key)
            if entry is not None:
                entry_loop_ref, entry_client = entry
                if entry_loop_ref() is loop and not loop.is_closed() and not entry_client.is_closed:
                    return entry_client
            self._clients[key] = (weakref.ref(loop), client)
        return client

    async def aclose(self) -> None:
        """Close pooled clients owned by the current running loop and prune closed loops."""
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        to_close: list[httpx.AsyncClient] = []
        with self._lock:
            remaining: dict[
                tuple[int, tuple[float | None, float | None, float | None, float | None], int, int],
                tuple[weakref.ref[asyncio.AbstractEventLoop], httpx.AsyncClient],
            ] = {}
            for key, (loop_ref, client) in self._clients.items():
                loop_obj = loop_ref()
                if loop_obj is None or loop_obj.is_closed():
                    continue
                if current_loop is not None and loop_obj is current_loop:
                    if not client.is_closed:
                        to_close.append(client)
                else:
                    remaining[key] = (loop_ref, client)
            self._clients = remaining

        for client in to_close:
            await client.aclose()

    def clear(self) -> None:
        with self._lock:
            self._clients.clear()


_DEFAULT_REGISTRY: ProviderRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def get_provider_registry() -> ProviderRegistry:
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = ProviderRegistry()
        return _DEFAULT_REGISTRY


def reset_provider_registry() -> None:
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is not None:
            _DEFAULT_REGISTRY.clear()
        _DEFAULT_REGISTRY = None
