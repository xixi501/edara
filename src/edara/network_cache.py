from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from edara.errors import NetworkCacheError

_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")


_SCHEMA_VERSION = 1


def request_fingerprint(value: Any) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class NetworkCache:
    def __init__(
        self,
        root: str | Path,
        *,
        max_age_seconds: int = 86400,
        clock: Callable[[], float] = time.time,
    ):
        if (
            isinstance(max_age_seconds, bool)
            or not isinstance(max_age_seconds, int)
            or max_age_seconds <= 0
        ):
            raise NetworkCacheError(
                "Cache max age must be positive.", category="cache_invalid"
            )
        self.root = Path(root).resolve()
        self.max_age_seconds = max_age_seconds
        self.clock = clock

    def _entry_path(self, provider: str, operation: str, fingerprint: str) -> Path:
        if not _LABEL_RE.fullmatch(provider) or not _LABEL_RE.fullmatch(operation):
            raise NetworkCacheError(
                "Cache provider or operation label is invalid.",
                category="cache_invalid",
            )
        if not _FINGERPRINT_RE.fullmatch(fingerprint):
            raise NetworkCacheError(
                "Cache request fingerprint is invalid.",
                category="cache_invalid",
            )
        path = self.root / provider / operation / f"{fingerprint}.json"
        resolved_root = self.root.resolve()
        resolved_path = path.resolve(strict=False)
        if resolved_path != resolved_root and resolved_root not in resolved_path.parents:
            raise NetworkCacheError(
                "Cache path escapes configured root.",
                category="cache_invalid",
            )
        return path

    def read(self, provider: str, operation: str, fingerprint: str) -> Any:
        path = self._entry_path(provider, operation, fingerprint)
        if not path.is_file():
            raise NetworkCacheError("Cache entry is missing.", category="cache_miss")
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise NetworkCacheError(
                "Cache entry is malformed.", category="cache_invalid"
            ) from error
        if not isinstance(envelope, dict):
            raise NetworkCacheError(
                "Cache envelope is malformed.", category="cache_invalid"
            )
        required = {
            "schema_version",
            "provider",
            "operation",
            "request_fingerprint",
            "fetched_at",
            "expires_at",
            "content_hash",
            "payload",
        }
        if set(envelope) != required:
            raise NetworkCacheError(
                "Cache envelope fields are invalid.", category="cache_invalid"
            )
        if envelope["schema_version"] != _SCHEMA_VERSION:
            raise NetworkCacheError(
                "Cache schema version is invalid.", category="cache_invalid"
            )
        if (
            envelope["provider"] != provider
            or envelope["operation"] != operation
            or envelope["request_fingerprint"] != fingerprint
        ):
            raise NetworkCacheError(
                "Cache identity does not match the request.",
                category="cache_invalid",
            )
        try:
            fetched_at = float(envelope["fetched_at"])
            expires_at = float(envelope["expires_at"])
        except (TypeError, ValueError) as error:
            raise NetworkCacheError(
                "Cache timestamps are invalid.", category="cache_invalid"
            ) from error
        now = float(self.clock())
        if (
            not all(math.isfinite(value) for value in (fetched_at, expires_at, now))
            or expires_at <= fetched_at
            or fetched_at > now
        ):
            raise NetworkCacheError(
                "Cache timestamps are invalid.", category="cache_invalid"
            )
        effective_expiry = min(
            expires_at,
            fetched_at + self.max_age_seconds,
        )
        if effective_expiry <= now:
            raise NetworkCacheError("Cache entry is stale.", category="cache_stale")
        if envelope["content_hash"] != request_fingerprint(envelope["payload"]):
            raise NetworkCacheError(
                "Cache content hash does not match.", category="cache_invalid"
            )
        return envelope["payload"]

    def read_stale(self, provider: str, operation: str, fingerprint: str) -> dict[str, Any]:
        """Read a validated expired entry for explicit live-failure fallback.

        The normal ``read`` path remains freshness enforcing.  This method is
        intentionally separate so callers must label stale data in their
        receipt instead of silently treating it as current evidence.
        """
        path = self._entry_path(provider, operation, fingerprint)
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise NetworkCacheError("Cache entry is missing.", category="cache_miss") from error
        required = {
            "schema_version", "provider", "operation", "request_fingerprint",
            "fetched_at", "expires_at", "content_hash", "payload",
        }
        if not isinstance(envelope, dict) or set(envelope) != required:
            raise NetworkCacheError("Cache envelope is malformed.", category="cache_invalid")
        if envelope["schema_version"] != _SCHEMA_VERSION or envelope["provider"] != provider or envelope["operation"] != operation or envelope["request_fingerprint"] != fingerprint:
            raise NetworkCacheError("Cache identity is invalid.", category="cache_invalid")
        try:
            fetched_at = float(envelope["fetched_at"])
            expires_at = float(envelope["expires_at"])
            now = float(self.clock())
        except (TypeError, ValueError) as error:
            raise NetworkCacheError("Cache timestamps are invalid.", category="cache_invalid") from error
        if not all(math.isfinite(value) for value in (fetched_at, expires_at, now)) or expires_at <= fetched_at or fetched_at > now:
            raise NetworkCacheError("Cache timestamps are invalid.", category="cache_invalid")
        if envelope["content_hash"] != request_fingerprint(envelope["payload"]):
            raise NetworkCacheError("Cache content hash does not match.", category="cache_invalid")
        return {
            "payload": envelope["payload"],
            "fetched_at": fetched_at,
            "age_seconds": max(0.0, now - fetched_at),
            "expired": expires_at <= now,
        }

    def write(
        self,
        provider: str,
        operation: str,
        fingerprint: str,
        payload: Any,
    ) -> None:
        path = self._entry_path(provider, operation, fingerprint)
        path.parent.mkdir(parents=True, exist_ok=True)
        now = float(self.clock())
        envelope = {
            "schema_version": _SCHEMA_VERSION,
            "provider": provider,
            "operation": operation,
            "request_fingerprint": fingerprint,
            "fetched_at": now,
            "expires_at": now + self.max_age_seconds,
            "content_hash": request_fingerprint(payload),
            "payload": payload,
        }
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=".network-cache-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                json.dump(envelope, handle, ensure_ascii=True, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            temporary_path.replace(path)
        except (OSError, TypeError, ValueError) as error:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise NetworkCacheError(
                "Cache entry could not be written.", category="cache_invalid"
            ) from error
