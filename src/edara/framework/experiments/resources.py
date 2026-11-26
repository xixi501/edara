"""Explicit, content-addressed experiment inputs; adapted from archived resources/files.

Read paths never create directories. Grants are part of the execution's frozen
configuration, not model-supplied filesystem or network permissions.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlsplit
from typing import Literal

import httpx
from pydantic import Field, field_validator, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import require_job
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from .effects import EffectService


ACCESS = {"worker": {"worker"}, "executor": {"worker", "executor"}, "subject": {"subject"},
          "evaluator": {"worker", "executor", "subject", "evaluator"}}


class ResourceGrant(Contract):
    kind: Literal["local", "public_http"]
    path: str | None = None
    url: str | None = None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    visibility: tuple[Literal["worker", "executor", "subject", "evaluator"], ...] = ("executor",)
    max_bytes: int = Field(default=64 * 1024 * 1024, gt=0, le=1024 * 1024 * 1024, strict=True)
    media_type: str = "application/octet-stream"
    gated: Literal[False] = False
    license_basis: str = ""
    expires_at: str | None = None

    @field_validator("visibility", mode="before")
    @classmethod
    def roles(cls, value):
        return tuple(sorted(set([value] if isinstance(value, str) else value)))

    @model_validator(mode="after")
    def exact_source(self):
        if not self.visibility or (self.kind == "local" and (not self.path or self.url)) or (self.kind == "public_http" and (not self.url or self.path)):
            raise ValueError("Grant must identify exactly one explicit source and at least one consumer role")
        if self.kind == "local" and not Path(self.path).is_absolute():
            raise ValueError("Local resource grants require an absolute user-selected path")
        if self.url:
            address = urlsplit(self.url)
            if address.scheme != "https" or not address.hostname or address.username or address.password or address.fragment:
                raise ValueError("Public resource requires a credential-free HTTPS URL")
            if not self.license_basis.strip():
                raise ValueError("Public downloads require an explicit license basis")
        if self.expires_at and datetime.fromisoformat(self.expires_at.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("Resource expiry requires an explicit timezone")
        return self


def validate_resource_grants(values):
    return [ResourceGrant.model_validate(value).model_dump(mode="json") for value in values]


def _visibility(value):
    roles = sorted(set([value] if isinstance(value, str) else value))
    if not roles or any(role not in ACCESS for role in roles):
        raise FrameworkError("resource_scope", "Unknown or empty visibility roles")
    return roles


def publish_bytes(path: Path, raw: bytes):
    """Publish without replacing an existing content-addressed file."""
    if path.exists():
        if path.is_symlink() or path.read_bytes() != raw:
            raise FrameworkError("resource_corrupt", "Frozen bytes changed")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".resource-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != raw:
                raise FrameworkError("resource_corrupt", "Concurrent immutable publication conflicts")
    finally:
        Path(temporary).unlink(missing_ok=True)


class ResourceService:
    def __init__(self, conn, root, *, transport=None):
        self.conn, self.root = conn, Path(root).resolve()
        self.effects = EffectService(conn)
        self.transport = transport

    def initialize(self):
        self.effects.initialize()
        with transaction(self.conn):
            self.conn.execute("CREATE TABLE IF NOT EXISTS experiment_resources (resource_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL, created_at TEXT NOT NULL)")
            for action in ("UPDATE", "DELETE"):
                self.conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_experiment_resources_{action.lower()} BEFORE {action} ON experiment_resources "
                                  "BEGIN SELECT RAISE(ABORT,'immutable experiment resource'); END")

    def list(self):
        if not has_table(self.conn, "experiment_resources"):
            return []
        return [self.get(value["resource_id"]) for value in rows(self.conn, "SELECT resource_id FROM experiment_resources ORDER BY rowid")]

    def snapshot(self):
        return {"resources": self.list()}

    def get(self, resource_id):
        if not has_table(self.conn, "experiment_resources"):
            return None
        found = row(self.conn, "SELECT payload_json FROM experiment_resources WHERE resource_id=?", (resource_id,))
        if not found:
            return None
        value = json.loads(found["payload_json"])
        revoked = []
        seen_ids = set()
        if has_table(self.conn, "experiment_facts"):
            for r in rows(self.conn, "SELECT id, payload_json, created_at FROM experiment_facts "
                          "WHERE fact_kind='resource_revocations' AND json_extract(payload_json,'$.resource_id')=? ORDER BY rowid", (resource_id,)):
                payload = json.loads(r["payload_json"])
                rev_id = payload.get("revocation_id") or r["id"]
                if rev_id not in seen_ids:
                    seen_ids.add(rev_id)
                    revoked.append({"revocation_id": rev_id, "reason": payload.get("reason", ""), "created_at": r["created_at"]})
        if has_table(self.conn, "execution_commands"):
            for r in rows(self.conn, "SELECT idempotency_key, result_json, created_at FROM execution_commands "
                          "WHERE kind='experiment_resource_revocation' AND json_extract(result_json,'$.resource_id')=? ORDER BY rowid", (resource_id,)):
                payload = json.loads(r["result_json"])
                rev_id = payload.get("revocation_id") or r["idempotency_key"]
                if rev_id not in seen_ids:
                    seen_ids.add(rev_id)
                    revoked.append({"revocation_id": rev_id, "reason": payload.get("reason", ""), "created_at": r["created_at"]})
        if has_table(self.conn, "experiment_resource_revocations"):
            for r in rows(self.conn, "SELECT revocation_id,reason,created_at FROM experiment_resource_revocations WHERE resource_id=? ORDER BY rowid", (resource_id,)):
                if r["revocation_id"] not in seen_ids:
                    seen_ids.add(r["revocation_id"])
                    revoked.append(r)
        expired = bool(value.get("expires_at") and datetime.fromisoformat(value["expires_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc))
        return {**value, "status": "revoked" if revoked else "expired" if expired else "available", "revocations": revoked}

    def revoke(self, resource_id, *, job_id, reason):
        from .responsibility import deny_plan_execution
        from . import store as exp_store
        deny_plan_execution(self.conn, job_id=job_id)
        if not isinstance(reason, str) or not reason.strip():
            raise FrameworkError("resource_reason_required", "Resource revocation needs a recorded reason")
        with transaction(self.conn):
            require_job(self.conn, job_id, publish=True)
            if self.get(resource_id) is None:
                raise FrameworkError("resource_missing", resource_id)
            rev_digest = digest([resource_id, job_id, reason])[:32]
            identity = "resource-revoke-" + rev_digest
            payload = {"revocation_id": identity, "resource_id": resource_id, "job_id": job_id, "reason": reason}
            stamp = now()
            has_valid_job = bool(job_id and has_table(self.conn, "jobs") and row(self.conn, "SELECT 1 FROM jobs WHERE job_id=?", (job_id,)))
            if has_valid_job:
                if not has_table(self.conn, "experiment_facts"):
                    exp_store.initialize(self.conn)
                self.conn.execute(
                    "INSERT OR IGNORE INTO experiment_facts(id, fact_kind, plan_version_id, job_id, payload_json, created_at) VALUES(?,?,?,?,?,?)",
                    (identity, "resource_revocations", None, job_id, canonical(payload), stamp),
                )
            else:
                self.conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (f"revocation:{resource_id}:{rev_digest}", digest(payload), "experiment_resource_revocation", None, canonical(payload), stamp),
                )
        return self.get(resource_id)

    def _path(self, sha256):
        if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
            raise FrameworkError("resource_hash_required", "Expected SHA-256 must identify actual bytes")
        path = self.root / "resources" / sha256[:2] / sha256
        if self.root not in path.resolve().parents:
            raise FrameworkError("resource_path_escape", "Resource store contains an unsafe link")
        return path

    def read(self, resource_id, consumer):
        resource = self.get(resource_id)
        if not resource:
            raise FrameworkError("resource_missing", resource_id)
        if resource["status"] != "available":
            raise FrameworkError("resource_" + resource["status"], "Resource grant is no longer usable")
        if not set(resource["visibility"]) & ACCESS.get(consumer, set()):
            raise FrameworkError("resource_scope", "Resource is not visible to this consumer")
        path = self._path(resource["sha256"])
        if path.is_symlink() or not path.is_file():
            raise FrameworkError("resource_corrupt", "Frozen resource file is missing or replaced by a link")
        raw = path.read_bytes()
        if len(raw) != resource["size_bytes"] or hashlib.sha256(raw).hexdigest() != resource["sha256"]:
            raise FrameworkError("resource_corrupt", "Frozen resource failed its content hash")
        return raw

    def _grant(self, job_id, kind, locator, sha256, visibility, max_bytes):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        context = require_job(self.conn, job_id)
        from .bindings import effective_config
        config = effective_config(self.conn, job_id=job_id)
        if config.get('authorization_scope') == 'research_preparation':
            from .responsibility import preparation_authorized
            if not preparation_authorized(self.conn, config):
                raise FrameworkError('preparation_not_authorized', 'Research preparation requires its active reviewed Plan binding')
        grants = validate_resource_grants(config.get("resource_grants", []))
        for grant in grants:
            if (grant.get("kind") == kind and grant.get("sha256") == sha256 and grant.get("visibility") == visibility
                    and grant.get("path" if kind == "local" else "url") == locator):
                limit = grant.get("max_bytes", 64 * 1024 * 1024)
                if grant.get("expires_at") and datetime.fromisoformat(grant["expires_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                    raise FrameworkError("resource_expired", "The frozen grant expired before acquisition")
                if type(limit) is int and 0 < max_bytes <= limit and not grant.get("gated", False):
                    return grant
        raise FrameworkError("resource_not_authorized", "No exact frozen resource grant covers this source/hash/visibility/size")

    def _save(self, raw, *, source, visibility, media_type, effect_id, sha256, grant):
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise FrameworkError("resource_hash_mismatch", "Actual source bytes differ from the authorized hash")
        publish_bytes(self._path(sha256), raw)
        value = {"resource_id": "resource-" + digest([sha256, visibility, media_type])[:32], "sha256": sha256,
                 "size_bytes": len(raw), "media_type": media_type, "visibility": visibility,
                 "source": source, "effect_id": effect_id, "scientific_validity": "not_assessed"}
        value.update(license_basis=grant["license_basis"], expires_at=grant["expires_at"])
        with transaction(self.conn):
            prior = self.get(value["resource_id"])
            if prior:
                if prior["status"] != "available":
                    raise FrameworkError("resource_" + prior["status"], "A previous resource revocation/expiry cannot be bypassed by importing the same bytes")
                value = {key: item for key, item in prior.items() if key not in {"status", "revocations"}}
            else:
                self.conn.execute("INSERT INTO experiment_resources VALUES(?,?,?)", (value["resource_id"], canonical(value), now()))
        self.effects.capture(effect_id, {"status": "succeeded", "resource": value}, cost_microusd=0)
        return self.get(value["resource_id"])

    def import_local(self, job_id, *, path, expected_sha256, visibility="executor", media_type="application/octet-stream", max_bytes=64 * 1024 * 1024):
        source = Path(path).resolve()
        visibility = _visibility(visibility)
        self._path(expected_sha256)
        grant = self._grant(job_id, "local", str(source), expected_sha256, visibility, max_bytes)
        if not source.is_file() or source.stat().st_size > max_bytes:
            raise FrameworkError("resource_unavailable", "Local source is missing or exceeds the authorized size")
        raw = source.read_bytes()
        if len(raw) > max_bytes or hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise FrameworkError("resource_hash_mismatch", "Local source changed before admission")
        request = {"source": {"kind": "local", "path": str(source)}, "sha256": expected_sha256,
                   "visibility": visibility, "media_type": media_type, "max_bytes": max_bytes}
        effect_id = "resource-copy-" + digest(request)[:32]
        effect = self.effects.prepare(effect_id, job_id=job_id, kind="resource_copy", request=request)
        if effect["result"]:
            self.read(effect["result"]["resource"]["resource_id"], "evaluator")
            return self.get(effect["result"]["resource"]["resource_id"])
        if not effect["attempts"]:
            self.effects.claim(effect_id, job_id=job_id)
        return self._save(raw, source=request["source"], visibility=visibility, media_type=media_type, effect_id=effect_id, sha256=expected_sha256, grant=grant)

    @staticmethod
    def _public_url(url):
        address = urlsplit(url)
        if address.scheme != "https" or not address.hostname or address.username or address.password or address.fragment:
            raise FrameworkError("resource_url_invalid", "Public downloads require an explicit credential-free HTTPS URL")
        addresses = []
        for result in socket.getaddrinfo(address.hostname, address.port or 443, type=socket.SOCK_STREAM):
            actual = result[4][0]
            if not ipaddress.ip_address(actual).is_global:
                raise FrameworkError("resource_url_invalid", "Public downloads cannot target private or loopback networks")
            if actual not in addresses:
                addresses.append(actual)
        if not addresses:
            raise FrameworkError("resource_unavailable", "Public source has no resolved address")
        return tuple(addresses)

    def download(self, job_id, *, url, expected_sha256, max_bytes, visibility="executor", media_type="application/octet-stream"):
        visibility = _visibility(visibility)
        self._path(expected_sha256)
        grant = self._grant(job_id, "public_http", url, expected_sha256, visibility, max_bytes)
        request = {"source": {"kind": "public_http", "url": url}, "sha256": expected_sha256,
                   "visibility": visibility, "media_type": media_type, "max_bytes": max_bytes}
        effect_id = "resource-download-" + digest(request)[:32]
        effect = self.effects.prepare(effect_id, job_id=job_id, kind="resource_download", request=request)
        if effect["result"]:
            self.read(effect["result"]["resource"]["resource_id"], "evaluator")
            return self.get(effect["result"]["resource"]["resource_id"])
        snapshot = self._path(expected_sha256)
        if effect["attempts"] and snapshot.is_file():
            return self._save(snapshot.read_bytes(), source=request["source"], visibility=visibility, media_type=media_type, effect_id=effect_id, sha256=expected_sha256, grant=grant)
        self._public_url(url)
        self.effects.claim(effect_id, job_id=job_id)
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=30, transport=self.transport) as client:
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise FrameworkError("resource_too_large", "Download exceeded the frozen size limit")
                        chunks.append(chunk)
            return self._save(b"".join(chunks), source=request["source"], visibility=visibility, media_type=media_type, effect_id=effect_id, sha256=expected_sha256, grant=grant)
        except BaseException as error:
            self.effects.fail_unknown(effect_id, type(error).__name__)
            raise
