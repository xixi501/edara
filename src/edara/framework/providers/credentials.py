"""Thread- and coroutine-isolated runtime credential resolution (zero global os.environ leakage)."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from typing import Iterator, Mapping

_SCOPED_CREDENTIALS: ContextVar[dict[str, str] | None] = ContextVar("edara_scoped_credentials", default=None)
_ALLOW_ENV_FALLBACK: ContextVar[bool] = ContextVar("edara_allow_env_fallback", default=True)


@contextmanager
def scoped_credentials(
    secrets: Mapping[str, str] | None = None,
    *,
    allow_env_fallback: bool = True,
) -> Iterator[None]:
    """Bind per-user/per-execution credentials strictly to the current thread/task context."""
    normalized = {
        str(k).strip(): str(v).strip()
        for k, v in (secrets or {}).items()
        if str(k).strip() and str(v or "").strip()
    }
    tok_sec = _SCOPED_CREDENTIALS.set(normalized)
    tok_fb = _ALLOW_ENV_FALLBACK.set(bool(allow_env_fallback))
    try:
        yield
    finally:
        _SCOPED_CREDENTIALS.reset(tok_sec)
        _ALLOW_ENV_FALLBACK.reset(tok_fb)


def resolve_credential(env_name: str | None) -> str | None:
    """Resolve an API credential from the active ContextVar scope first, falling back to os.environ only when allowed."""
    key = str(env_name or "").strip()
    if not key:
        return None
    scoped = _SCOPED_CREDENTIALS.get()
    if scoped is not None:
        val = scoped.get(key)
        if val and val.strip():
            return val.strip()
    if not _ALLOW_ENV_FALLBACK.get():
        return None
    val = os.environ.get(key)
    return val.strip() if val and val.strip() else None


def credential_configured(env_name: str | None) -> bool:
    return bool(resolve_credential(env_name))


def active_credential_snapshot() -> tuple[dict[str, str] | None, bool]:
    """Capture the active scoped credential map and fallback policy for propagation into worker threads."""
    scoped = _SCOPED_CREDENTIALS.get()
    return (dict(scoped) if scoped is not None else None), bool(_ALLOW_ENV_FALLBACK.get())


def env_fallback_allowed() -> bool:
    return bool(_ALLOW_ENV_FALLBACK.get())
