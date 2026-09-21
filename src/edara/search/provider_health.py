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
    def __init__(self, path: str | Path, *, clock=time.time) -> None:
        self.path = Path(path).resolve()
        self.clock = clock
        self._lock = Lock()

    def _read(self) -> dict[str, object]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {"schema_version": 1, "providers": {}}
        if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("providers"), dict):
            return {"schema_version": 1, "providers": {}}
        return value

    def _write(self, value: dict[str, object]) -> None:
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

    def mark(self, provider: str, *, category: str, cooldown_seconds: float = 0.0) -> None:
        with self._lock:
            value = self._read()
            providers = value["providers"]
            assert isinstance(providers, dict)
            now = float(self.clock())
            providers[provider] = {
                "last_category": category,
                "updated_at": now,
                "cooldown_until": now + max(0.0, float(cooldown_seconds)),
            }
            self._write(value)

    def is_degraded(self, provider: str) -> bool:
        with self._lock:
            row = self._read().get("providers", {}).get(provider, {})
            if not isinstance(row, dict):
                return False
            try:
                return float(row.get("cooldown_until", 0.0)) > float(self.clock())
            except (TypeError, ValueError):
                return False

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._read()
