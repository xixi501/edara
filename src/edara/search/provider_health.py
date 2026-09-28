"""Small cross-process provider health journal.

Only transport diagnostics are persisted.  Credentials and response bodies stay
in their existing stores.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from threading import Lock


class ProviderHealthJournal:
    def __init__(self, path: str | Path | None, *, clock=time.time) -> None:
        self.path = Path(path).resolve() if path is not None else None
        self.clock = clock
        self._lock = Lock()
        self._memory = {"schema_version": 1, "providers": {}}

    def _read(self) -> dict[str, object]:
        if self.path is None:
            return json.loads(json.dumps(self._memory))
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {"schema_version": 1, "providers": {}}
        if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("providers"), dict):
            return {"schema_version": 1, "providers": {}}
        return value

    def _write(self, value: dict[str, object]) -> None:
        if self.path is None:
            self._memory = value
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent,
            prefix=".provider-health-", suffix=".tmp", delete=False,
        )
        temporary = Path(handle.name)
        try:
            with handle:
                json.dump(value, handle, ensure_ascii=True, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def mark(
        self,
        provider: str,
        *,
        endpoint: str | None = None,
        category: str,
        cooldown_seconds: float = 0.0,
        operation: str = "search",
        quarantine: bool = False,
    ) -> None:
        with self._lock:
            value = self._read()
            providers = value["providers"]
            assert isinstance(providers, dict)
            now = float(self.clock())
            endpoint = str(endpoint or provider)
            key = provider + ":" + endpoint + ":" + operation
            existing = providers.get(key, {})
            if existing.get("state") == "quarantined":
                try:
                    if float(existing.get("cooldown_until", 0.0)) > now:
                        return
                except (TypeError, ValueError):
                    pass
            providers[key] = {
                "last_category": category,
                "operation": operation,
                "endpoint": endpoint,
                "state": "quarantined" if quarantine else "degraded",
                "updated_at": now,
                "cooldown_until": now + max(0.0, float(cooldown_seconds)),
            }
            self._write(value)

    def quarantine(self, provider: str, *, category: str, endpoint: str | None = None,
                   operation: str = "search") -> None:
        """Persist a run-scoped, non-retryable provider capability failure."""
        self.mark(provider, endpoint=endpoint, category=category, operation=operation,
                  cooldown_seconds=300, quarantine=True)

    def is_degraded(self, provider: str, *, endpoint: str | None = None,
                    operation: str = "search") -> bool:
        with self._lock:
            key = provider + ":" + str(endpoint or provider) + ":" + operation
            row = self._read().get("providers", {}).get(key, {})
            if not isinstance(row, dict):
                return False
            try:
                return float(row.get("cooldown_until", 0.0)) > float(self.clock())
            except (TypeError, ValueError):
                return False

    def is_quarantined(self, provider: str, *, endpoint: str | None = None,
                       operation: str | None = None) -> bool:
        with self._lock:
            op = "search" if operation is None else operation
            key = provider + ":" + str(endpoint or provider) + ":" + op
            row = self._read().get("providers", {}).get(key, {})
            if not isinstance(row, dict) or row.get("state") != "quarantined":
                return False
            if operation is not None and row.get("operation", "search") != operation:
                return False
            try:
                return float(row.get("cooldown_until", 0.0)) > float(self.clock())
            except (TypeError, ValueError):
                return False

    def availability(self, provider: str, *, endpoint: str | None = None,
                     operation: str = "search") -> str:
        with self._lock:
            key = provider + ":" + str(endpoint or provider) + ":" + operation
            row = self._read().get("providers", {}).get(key, {})
            if not isinstance(row, dict):
                return "healthy"
            if row.get("state") == "quarantined" and row.get("operation", "search") == operation:
                try:
                    if float(row.get("cooldown_until", 0.0)) > float(self.clock()):
                        return "quarantined"
                except (TypeError, ValueError):
                    return "healthy"
            try:
                if float(row.get("cooldown_until", 0.0)) > float(self.clock()):
                    return "degraded"
            except (TypeError, ValueError):
                pass
            return "healthy"

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._read()
