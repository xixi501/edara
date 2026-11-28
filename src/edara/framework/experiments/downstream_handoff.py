"""Decoupled /v2 JSON handoff & result-feedback adapter for external experiment executors.

Upgrades the downstream loop to `edara.downstream-experiment-handoff/v2` and
`edara.downstream-result-feedback/v2` with:
- Dual-tier attestation (Tier A host-signed/RO-verified `metrics_manifest` + Decimal numeric lock
  vs Tier B quarantined `[UNVERIFIED_EXTERNAL_FEEDBACK]` requiring `execution_commands` confirmation)
- 4-level deterministic `failure_attribution` + `(failure_attribution, recommended_action)` tuple gate
- 2-strike non-scientific `execution_infra` circuit breaker
- R1 `dependencies` upstream resolution + `reopening.editable_fields` + 4D circuit breakers
- `dataset_split_id` inheritance + family-wide `external_exposure_receipts` anti-leakage
- Full 8-step `TreePipelineEngine` wakeup (`reconcile`, unsuspend, `superseded_by_upstream`, `fork_branch`)
"""
from __future__ import annotations

import base64
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..domain.numeric_lock import _decimal_equal_in_set, extract_numeric_anchors
from ..execution.context import current_context, execution_scope, inherited_execution_context
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService, TERMINAL
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..p1a.db import Database
from ..policy import reopening, research_rounds, tree_store
from ..research import design_oversight
from ..research.service import ResearchService
from ..storage.readonly import readonly_connection
from . import science as exp_science, store as exp_store, tasks as exp_tasks

HANDOFF_SCHEMA_V1 = "edara.downstream-experiment-handoff/v1"
HANDOFF_SCHEMA_V2 = "edara.downstream-experiment-handoff/v2"
HANDOFF_SCHEMA = HANDOFF_SCHEMA_V2

FEEDBACK_SCHEMA_V1 = "edara.downstream-result-feedback/v1"
FEEDBACK_SCHEMA_V2 = "edara.downstream-result-feedback/v2"
FEEDBACK_SCHEMA = FEEDBACK_SCHEMA_V2

_EXIT_CODE_REF_RE = re.compile(r"\bexit(?:_|\s)?code\b", re.IGNORECASE)
_OUTCOME_TO_EXEC_STATUS = {
    "supported": "succeeded",
    "falsified": "succeeded",
    "inconclusive": "partial",
    "failed_execution": "failed",
    "infra_error": "infra_error",
}
_OUTCOME_TO_DISPOSITION = {
    "supported": "positive_supported",
    "falsified": "negative_refuted",
    "inconclusive": "inconclusive_underpowered",
    "failed_execution": "execution_failed",
    "infra_error": "execution_failed",
}
_ATTRIBUTION_ALIASES = {
    "method_architecture": "method_design",
    "idea_hypothesis": "core_hypothesis",
}
_COMPLETE_ACTIONS = frozenset({"complete", "conclude_design"})
_INFRA_ACTIONS = frozenset({"retry_infra_only", "retry_infra"})
_PLAN_ACTIONS = frozenset({"revise_current_plan", "revise_plan"})
_METHOD_ACTIONS = frozenset({"reopen_upstream", "revise_method", "revise_proposal"})
_IDEA_ACTIONS = frozenset({"reopen_upstream", "revise_idea"})


class _ConnDatabaseProxy:
    """Lightweight Database-like wrapper reusing caller's open SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, db_path: Path):
        self.conn = conn
        self.path = db_path


class ObservedClaim(Contract):
    claim_id: str = Field(min_length=1, max_length=120)
    rq_ids: tuple[str, ...] = Field(min_length=1)
    text: str = Field(min_length=3)
    relation: Literal["supports", "contradicts", "bounds", "inconclusive", "not_assessable"]
    metric_summary: dict[str, Any] = Field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    result_ids: tuple[str, ...] = ()


class MetricsManifestRef(Contract):
    manifest_id: str = Field(min_length=1)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_stdout_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    exit_code: int = Field(strict=True)
    metrics: dict[str, Any] = Field(default_factory=dict)
    verification_status: Literal["verified", "unverified", "failed", "tampered"] = "unverified"
    collector_origin: Literal["host_sandbox", "external_attested"]
    attestation_signature: str | None = None
    artifact_store_relpath: str | None = None


class DownstreamResultFeedback(Contract):
    schema_version: Literal[FEEDBACK_SCHEMA_V1, FEEDBACK_SCHEMA_V2] = FEEDBACK_SCHEMA_V2
    run_id: str = "workspace"
    handoff_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    target_version_id: str = Field(min_length=1)
    branch_id: str | None = None
    checkpoint_id: str | None = None
    lineage_id: str | None = None
    execution_status: Literal["succeeded", "failed", "partial", "resource_blocked", "infra_error"] = "succeeded"
    outcome: Literal["supported", "falsified", "inconclusive", "failed_execution", "infra_error"] | None = None
    failure_attribution: Literal[
        "none",
        "plan_protocol",
        "method_design",
        "core_hypothesis",
        "method_architecture",
        "idea_hypothesis",
        "execution_infra",
    ] | None = None
    recommended_action: Literal[
        "complete",
        "conclude_design",
        "revise_current_plan",
        "revise_plan",
        "reopen_upstream",
        "revise_proposal",
        "revise_method",
        "revise_idea",
        "retry_infra_only",
        "retry_infra",
    ] = "revise_plan"
    failure_stage: str | None = None
    summary: str = Field(min_length=3)
    observed_metrics: dict[str, Any] = Field(default_factory=dict)
    claims: tuple[ObservedClaim, ...] = ()
    deviations: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    suggested_reopen_scope: Literal["idea", "method", "proposal", "experiment_plan", "none"] = "none"
    resolved_target_kind: Literal["idea", "method", "proposal", "experiment_plan", "none"] = "none"
    affected_fields: tuple[str, ...] = ()
    dataset_split_id: str | None = None
    units: tuple[str, ...] = ()
    evidence_summary: str = ""
    artifacts: dict[str, str] = Field(default_factory=dict)
    artifact_uris: tuple[str, ...] = ()
    metrics_manifest: MetricsManifestRef | None = None
    execution_commands_receipt_id: str | None = None
    execution_phase: Literal["pilot_probe", "core_experiment", "extended_ablations", "full"] = "full"
    pilot_decision: Literal["go", "pivot", "kill"] | None = None


def _normalize_scalar(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _normalize_scalar(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_scalar(v) for v in value]
    return value


def _manifest_canonical_bytes(
    *,
    manifest_id: str,
    manifest_sha256: str,
    raw_stdout_sha256: str,
    exit_code: int,
    metrics: Mapping[str, Any],
    collector_origin: str,
) -> bytes:
    payload = {
        "manifest_id": manifest_id,
        "manifest_sha256": manifest_sha256,
        "raw_stdout_sha256": raw_stdout_sha256,
        "exit_code": int(exit_code),
        "metrics": _normalize_scalar(dict(metrics or {})),
        "collector_origin": collector_origin,
    }
    return canonical(payload).encode("utf-8")


def sign_metrics_manifest(
    manifest_or_payload: MetricsManifestRef | Mapping[str, Any],
    *,
    hmac_key: bytes | None = None,
    private_key_pem: bytes | None = None,
) -> str:
    """Create a host-side attestation signature for a MetricsManifestRef."""
    if isinstance(manifest_or_payload, MetricsManifestRef):
        data = {
            "manifest_id": manifest_or_payload.manifest_id,
            "manifest_sha256": manifest_or_payload.manifest_sha256,
            "raw_stdout_sha256": manifest_or_payload.raw_stdout_sha256,
            "exit_code": manifest_or_payload.exit_code,
            "metrics": manifest_or_payload.metrics,
            "collector_origin": manifest_or_payload.collector_origin,
        }
    else:
        data = dict(manifest_or_payload)
    msg = _manifest_canonical_bytes(
        manifest_id=str(data["manifest_id"]),
        manifest_sha256=str(data["manifest_sha256"]),
        raw_stdout_sha256=str(data["raw_stdout_sha256"]),
        exit_code=int(data["exit_code"]),
        metrics=data.get("metrics") or {},
        collector_origin=str(data["collector_origin"]),
    )
    if hmac_key is not None:
        return hmac.new(hmac_key, msg, hashlib.sha256).hexdigest()
    if private_key_pem is not None:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

        priv = serialization.load_pem_private_key(private_key_pem, password=None)
        if isinstance(priv, ed25519.Ed25519PrivateKey):
            sig = priv.sign(msg)
        elif isinstance(priv, rsa.RSAPrivateKey):
            sig = priv.sign(msg, padding.PKCS1v15(), hashes.SHA256())
        elif isinstance(priv, ec.EllipticCurvePrivateKey):
            sig = priv.sign(msg, ec.ECDSA(hashes.SHA256()))
        else:
            raise FrameworkError("unsupported_attestation_key", f"Unsupported private key type: {type(priv).__name__}")
        return base64.b64encode(sig).decode("ascii")
    raise FrameworkError("attestation_key_missing", "Either hmac_key or private_key_pem is required to sign manifest")


def _normalize_feedback_input(raw: dict[str, Any] | DownstreamResultFeedback) -> DownstreamResultFeedback:
    if isinstance(raw, DownstreamResultFeedback):
        fb = raw
        if fb.failure_attribution is not None:
            return fb
        data = fb.model_dump(mode="python")
    elif isinstance(raw, Mapping):
        data = dict(raw)
    else:
        raise FrameworkError("invalid_feedback_input", "Downstream feedback must be a mapping or DownstreamResultFeedback")

    if data.get("execution_phase") == "pilot_probe":
        pdec = data.get("pilot_decision")
        if pdec == "go":
            data.setdefault("outcome", "supported")
            data.setdefault("execution_status", "succeeded")
            data.setdefault("recommended_action", "complete")
            data.setdefault("failure_attribution", "none")
        elif pdec == "pivot":
            data.setdefault("outcome", "falsified")
            data.setdefault("execution_status", "succeeded")
            if data.get("failure_attribution") == "plan_protocol":
                data.setdefault("recommended_action", "revise_current_plan")
            else:
                data.setdefault("recommended_action", "reopen_upstream")
                data.setdefault("failure_attribution", "method_design")
        elif pdec == "kill":
            data.setdefault("outcome", "falsified")
            data.setdefault("execution_status", "succeeded")
            data.setdefault("recommended_action", "reopen_upstream")
            data.setdefault("failure_attribution", "core_hypothesis")

    if "outcome" in data and data["outcome"] is not None and "execution_status" not in data:
        mapped_status = _OUTCOME_TO_EXEC_STATUS.get(str(data["outcome"]))
        if mapped_status:
            data["execution_status"] = mapped_status

    if "recommended_action" not in data or data.get("recommended_action") is None:
        if data.get("outcome") == "supported":
            data["recommended_action"] = "complete"
        elif data.get("outcome") == "infra_error" or data.get("execution_status") == "infra_error":
            data["recommended_action"] = "retry_infra_only"
        elif data.get("suggested_reopen_scope") in {"idea", "method", "proposal"}:
            data["recommended_action"] = "reopen_upstream"
        else:
            data["recommended_action"] = "revise_current_plan"

    if data.get("failure_attribution") is None:
        action = data.get("recommended_action")
        scope = data.get("suggested_reopen_scope")
        if data.get("outcome") == "supported" or action in _COMPLETE_ACTIONS:
            data["failure_attribution"] = "none"
        elif data.get("outcome") == "infra_error" or data.get("execution_status") == "infra_error" or action in _INFRA_ACTIONS:
            data["failure_attribution"] = "execution_infra"
        elif action == "revise_idea" or scope == "idea":
            data["failure_attribution"] = "core_hypothesis"
        elif action in {"revise_method", "revise_proposal"} or scope in {"method", "proposal"}:
            data["failure_attribution"] = "method_design"
        else:
            data["failure_attribution"] = "plan_protocol"

    return DownstreamResultFeedback.model_validate(data)


def _safe_ro_store_path(root: Path, relpath: str) -> Path:
    if not relpath or not isinstance(relpath, str):
        raise FrameworkError("tampered_metrics_manifest", "Artifact store relative path is missing")
    rel = Path(relpath)
    if rel.is_absolute() or ".." in rel.parts:
        raise FrameworkError("tampered_metrics_manifest", "Artifact store path escapes read-only root")
    root_resolved = root.resolve()
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            target = cur.resolve()
            if not target.is_relative_to(root_resolved):
                raise FrameworkError("tampered_metrics_manifest", "Symlink escapes read-only artifact store root")
    resolved = (root_resolved / rel).resolve()
    if not resolved.is_relative_to(root_resolved):
        raise FrameworkError("tampered_metrics_manifest", "Artifact store path resolves outside read-only root")
    return resolved


def _metric_values_equal(va: Any, vb: Any) -> bool:
    if isinstance(va, bool) or isinstance(vb, bool):
        return va is vb
    if isinstance(va, (int, float, Decimal)) and isinstance(vb, (int, float, Decimal)):
        return Decimal(str(va)) == Decimal(str(vb))
    if isinstance(va, (Decimal, str)) and isinstance(vb, (Decimal, str)):
        try:
            return Decimal(str(va)) == Decimal(str(vb))
        except InvalidOperation:
            return str(va) == str(vb)
    if isinstance(va, (list, tuple)) and isinstance(vb, (list, tuple)):
        return len(va) == len(vb) and all(_metric_values_equal(xa, xb) for xa, xb in zip(va, vb))
    if isinstance(va, Mapping) and isinstance(vb, Mapping):
        return _metrics_equal(va, vb)
    return va == vb


def _metrics_equal(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    if set(a.keys()) != set(b.keys()):
        return False
    for k, va in a.items():
        if not _metric_values_equal(va, b[k]):
            return False
    return True


def _verify_public_key_signature(public_key_pem: bytes, msg: bytes, signature_str: str) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

    try:
        raw_sig = base64.b64decode(signature_str, validate=True)
    except Exception:
        try:
            raw_sig = bytes.fromhex(signature_str)
        except ValueError:
            return False
    pub = serialization.load_pem_public_key(public_key_pem)
    try:
        if isinstance(pub, ed25519.Ed25519PublicKey):
            pub.verify(raw_sig, msg)
            return True
        if isinstance(pub, rsa.RSAPublicKey):
            pub.verify(raw_sig, msg, padding.PKCS1v15(), hashes.SHA256())
            return True
        if isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(raw_sig, msg, ec.ECDSA(hashes.SHA256()))
            return True
    except InvalidSignature:
        return False
    return False


def verify_metrics_manifest(
    manifest: MetricsManifestRef | None,
    *,
    feedback: DownstreamResultFeedback,
    hmac_key: bytes | None = None,
    public_key_pem: bytes | None = None,
    artifact_store_root: Path | str | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify host-side Tier A manifest attestation + Decimal exact numeric lock."""
    if manifest is None:
        return (False, "tier_b_no_manifest", {})
    if manifest.verification_status == "tampered":
        raise FrameworkError("tampered_metrics_manifest", "Metrics manifest is marked tampered")

    ro_verified = False
    crypto_verified = False

    if artifact_store_root is not None:
        if not manifest.artifact_store_relpath:
            raise FrameworkError("tampered_metrics_manifest", "artifact_store_root configured but artifact_store_relpath missing")
        root_path = Path(artifact_store_root)
        manifest_file = _safe_ro_store_path(root_path, manifest.artifact_store_relpath)
        if not manifest_file.is_file():
            raise FrameworkError("tampered_metrics_manifest", f"Missing manifest file in RO artifact store: {manifest.artifact_store_relpath}")
        raw_bytes = manifest_file.read_bytes()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != manifest.manifest_sha256:
            raise FrameworkError("tampered_metrics_manifest", "Manifest SHA-256 mismatch against RO artifact store")
        try:
            stored = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise FrameworkError("tampered_metrics_manifest", "Unreadable manifest JSON in RO artifact store") from exc
        if not isinstance(stored, Mapping):
            raise FrameworkError("tampered_metrics_manifest", "Stored manifest must be a JSON object")
        stdout_rel = stored.get("raw_stdout_relpath") or stored.get("stdout_relpath")
        if stdout_rel:
            stdout_file = _safe_ro_store_path(root_path, str(stdout_rel))
            if not stdout_file.is_file():
                raise FrameworkError("tampered_metrics_manifest", f"Missing stdout file in RO artifact store: {stdout_rel}")
            actual_stdout_sha = hashlib.sha256(stdout_file.read_bytes()).hexdigest()
            if actual_stdout_sha != manifest.raw_stdout_sha256:
                raise FrameworkError("tampered_metrics_manifest", "Stdout SHA-256 mismatch against RO artifact store")
        elif "raw_stdout" in stored:
            actual_stdout_sha = hashlib.sha256(str(stored["raw_stdout"]).encode("utf-8")).hexdigest()
            if actual_stdout_sha != manifest.raw_stdout_sha256:
                raise FrameworkError("tampered_metrics_manifest", "Inline raw_stdout SHA-256 mismatch")
        elif stored.get("raw_stdout_sha256") != manifest.raw_stdout_sha256:
            raise FrameworkError("tampered_metrics_manifest", "Stored raw_stdout_sha256 mismatch")
        if stored.get("exit_code") != manifest.exit_code:
            raise FrameworkError("tampered_metrics_manifest", "Manifest exit_code mismatch against RO artifact store")
        stored_metrics = stored.get("metrics") if isinstance(stored.get("metrics"), Mapping) else {}
        if not _metrics_equal(stored_metrics, manifest.metrics):
            raise FrameworkError("tampered_metrics_manifest", "Manifest metrics mismatch against RO artifact store")
        ro_verified = True

    canonical_msg = _manifest_canonical_bytes(
        manifest_id=manifest.manifest_id,
        manifest_sha256=manifest.manifest_sha256,
        raw_stdout_sha256=manifest.raw_stdout_sha256,
        exit_code=manifest.exit_code,
        metrics=manifest.metrics,
        collector_origin=manifest.collector_origin,
    )

    if hmac_key is not None:
        if not manifest.attestation_signature:
            return (False, "tier_b_unverified_attestation", {"reason": "Missing HMAC attestation signature"})
        expected_hex = hmac.new(hmac_key, canonical_msg, hashlib.sha256).hexdigest()
        sig = manifest.attestation_signature.strip()
        if sig.startswith("hmac-sha256:"):
            sig = sig.split(":", 1)[1]
        if not hmac.compare_digest(sig, expected_hex):
            raise FrameworkError("tampered_metrics_manifest", "Invalid HMAC-SHA256 attestation signature")
        crypto_verified = True

    if public_key_pem is not None:
        if not manifest.attestation_signature:
            return (False, "tier_b_unverified_attestation", {"reason": "Missing public-key attestation signature"})
        if not _verify_public_key_signature(public_key_pem, canonical_msg, manifest.attestation_signature.strip()):
            raise FrameworkError("tampered_metrics_manifest", "Invalid public-key attestation signature")
        crypto_verified = True

    if not (ro_verified or crypto_verified):
        return (
            False,
            "tier_b_unverified_attestation",
            {"reason": "Inline manifest without host RO store or cryptographic verification is untrusted"},
        )

    if manifest.verification_status != "verified":
        return (
            False,
            "tier_b_manifest_not_verified",
            {"verification_status": manifest.verification_status},
        )

    if feedback.outcome == "supported" and manifest.exit_code != 0:
        return (
            False,
            "tier_b_nonzero_exit_for_supported",
            {"exit_code": manifest.exit_code},
        )

    # Decimal exact numeric lock against attested manifest.metrics
    candidate_set: set[str] = set()

    def _collect_attested(val: Any) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, (int, float, Decimal)):
            dec = Decimal(str(val))
            candidate_set.add(str(val))
            if dec.is_finite():
                candidate_set.add(format(dec, "f"))
                candidate_set.add(str(dec.normalize()))
        elif isinstance(val, str):
            for tok in extract_numeric_anchors(val):
                candidate_set.add(tok)
        elif isinstance(val, (list, tuple)):
            for item in val:
                _collect_attested(item)
        elif isinstance(val, Mapping):
            for item in val.values():
                _collect_attested(item)

    for val in manifest.metrics.values():
        _collect_attested(val)

    def _check_text_anchors(text: str) -> None:
        allowed = set(candidate_set)
        if _EXIT_CODE_REF_RE.search(text or ""):
            allowed.add(str(manifest.exit_code))
        for anchor in extract_numeric_anchors(text):
            if not _decimal_equal_in_set(anchor, allowed):
                raise FrameworkError(
                    "numeric_lock_mismatch",
                    f"Numeric anchor {anchor!r} in feedback text is not attested in metrics_manifest",
                )

    def _check_metric_value(val: Any) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, (int, float, Decimal)):
            if not _decimal_equal_in_set(str(val), candidate_set):
                raise FrameworkError(
                    "numeric_lock_mismatch",
                    f"Numeric metric {val!r} is not attested in metrics_manifest",
                )
        elif isinstance(val, str):
            _check_text_anchors(val)
        elif isinstance(val, Mapping):
            _check_metric_mapping(val)
        elif isinstance(val, (list, tuple, set, frozenset)):
            for item in val:
                _check_metric_value(item)

    def _check_metric_mapping(mapping: Mapping[str, Any]) -> None:
        for val in mapping.values():
            _check_metric_value(val)

    _check_text_anchors(feedback.summary)
    for claim in feedback.claims:
        _check_text_anchors(claim.text)
        if claim.metric_summary:
            _check_metric_mapping(claim.metric_summary)
    if feedback.observed_metrics:
        _check_metric_mapping(feedback.observed_metrics)

    return (
        True,
        "tier_a_attested",
        {
            "manifest_id": manifest.manifest_id,
            "manifest_sha256": manifest.manifest_sha256,
            "collector_origin": manifest.collector_origin,
        },
    )


def _walk_upstream_chain(research: ResearchService, chosen: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return ordered root-to-leaf ancestor chain (idea -> method -> proposal -> experiment_plan)."""
    collected: dict[str, dict[str, Any]] = {}
    stack = [dict(chosen)]
    while stack:
        cur = stack.pop()
        vid = cur.get("version_id")
        if not vid or vid in collected:
            continue
        collected[vid] = cur
        for dep in cur.get("dependencies") or ():
            dep_id = dep.get("version_id")
            if dep_id and dep_id not in collected:
                parent = research.get_version(dep_id)
                if parent:
                    stack.append(parent)
    stage_rank = {"idea": 0, "method": 1, "proposal": 2, "experiment_plan": 3}
    ordered = sorted(
        collected.values(),
        key=lambda v: (stage_rank.get(v.get("kind", ""), 99), v.get("created_at") or "", v.get("version_id") or ""),
    )
    return ordered


def _compute_novelty_verified(
    conn: sqlite3.Connection,
    research: ResearchService,
    chain: list[dict[str, Any]],
    ckpt: Mapping[str, Any] | None,
    *,
    lineage_id: str | None = None,
) -> bool:
    if ckpt and isinstance(ckpt.get("score_metrics"), Mapping):
        if "novelty_verified" in ckpt["score_metrics"]:
            return bool(ckpt["score_metrics"]["novelty_verified"])
    idea_ver = next((v for v in chain if v.get("kind") == "idea"), None)
    if ckpt:
        seen_ckpts: set[str] = set()
        curr_pid = ckpt.get("parent_checkpoint_id")
        while curr_pid and curr_pid not in seen_ckpts and len(seen_ckpts) < 64:
            seen_ckpts.add(str(curr_pid))
            anc_ckpt = tree_store.get_checkpoint(conn, str(curr_pid))
            if not anc_ckpt:
                break
            anc_metrics = anc_ckpt.get("score_metrics")
            if isinstance(anc_metrics, Mapping) and "novelty_verified" in anc_metrics:
                return bool(anc_metrics["novelty_verified"])
            curr_pid = anc_ckpt.get("parent_checkpoint_id")
        if ckpt.get("branch_id"):
            branch_ckpts = tree_store.list_checkpoints(
                conn,
                execution_id=ckpt.get("execution_id"),
                branch_id=ckpt["branch_id"],
            )
            for b_ckpt in reversed(branch_ckpts):
                b_metrics = b_ckpt.get("score_metrics")
                if isinstance(b_metrics, Mapping) and "novelty_verified" in b_metrics:
                    return bool(b_metrics["novelty_verified"])
    if idea_ver and has_table(conn, "research_tree_checkpoints"):
        rows_ck = conn.execute(
            "SELECT score_metrics_json FROM research_tree_checkpoints WHERE version_id=? ORDER BY rowid DESC",
            (idea_ver["version_id"],),
        ).fetchall()
        for ck_row in rows_ck:
            try:
                metrics = json.loads(ck_row["score_metrics_json"] or "{}")
            except (TypeError, ValueError):
                metrics = {}
            if isinstance(metrics, Mapping) and "novelty_verified" in metrics:
                return bool(metrics["novelty_verified"])
    target = idea_ver or (chain[-1] if chain else None)
    if target is None:
        return False
    target_with_lineage = (
        {**target, "lineage_id": lineage_id}
        if lineage_id and not target.get("lineage_id")
        else target
    )
    search_ref = lineage_id or target.get("lineage_id") or target.get("artifact_id")
    try:
        if design_oversight.enabled(conn) or (
            search_ref and design_oversight.novelty_search_count(conn, search_ref) > 0
        ):
            grounding = design_oversight.novelty_grounding_status(conn, target_with_lineage)
            return bool(grounding.get("novelty_verified"))
    except Exception:
        pass
    try:
        elig = research.eligibility(target["version_id"])
        if elig.get("novelty_status") == "duplicate":
            return False
        if elig.get("novelty_status") == "contrast_supported":
            return True
    except Exception:
        pass
    return False


def _active_tree_execution_id(conn: sqlite3.Connection) -> str | None:
    if not has_table(conn, "execution_state"):
        return None
    cols = {c[1] for c in conn.execute("PRAGMA table_info(execution_state)")}
    if "active_branch_id" not in cols:
        return None
    rec = row(
        conn,
        "SELECT execution_id FROM execution_state WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
    )
    return rec["execution_id"] if rec else None


def _resolve_dataset_split_id(
    research: ResearchService,
    version: Mapping[str, Any],
    feedback: DownstreamResultFeedback,
) -> str:
    if feedback.dataset_split_id:
        return feedback.dataset_split_id
    payload = version.get("payload") or {}
    if feedback.execution_phase == "pilot_probe":
        pilot = payload.get("pilot_probe")
        if isinstance(pilot, Mapping) and pilot.get("pilot_split_id"):
            return str(pilot["pilot_split_id"])
    if payload.get("dataset_split_id"):
        return str(payload["dataset_split_id"])
    for anc in reversed(_walk_upstream_chain(research, version)):
        split_id = (anc.get("payload") or {}).get("dataset_split_id")
        if split_id:
            return str(split_id)
    return "default"


def _validate_attribution_action_tuple(
    feedback: DownstreamResultFeedback,
    canonical_attr: str,
) -> None:
    outcome = feedback.outcome
    exec_status = feedback.execution_status
    action = feedback.recommended_action
    suggested = feedback.suggested_reopen_scope

    if outcome == "supported":
        if canonical_attr != "none" or action not in _COMPLETE_ACTIONS or exec_status != "succeeded":
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                "outcome='supported' requires failure_attribution='none', recommended_action='complete', and succeeded execution",
            )
    if canonical_attr == "none":
        if (
            outcome in {"falsified", "inconclusive", "failed_execution", "infra_error"}
            or action not in _COMPLETE_ACTIONS
            or exec_status != "succeeded"
        ):
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                "failure_attribution='none' requires outcome='supported' (or None with succeeded execution) and recommended_action='complete'/'conclude_design'",
            )
        if suggested not in ("none", None):
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                "failure_attribution='none' cannot request suggested_reopen_scope",
            )
    elif canonical_attr == "execution_infra":
        if (exec_status != "infra_error" and outcome != "infra_error") or action not in _INFRA_ACTIONS:
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                "failure_attribution='execution_infra' requires infra_error and retry_infra_only/retry_infra",
            )
        if suggested not in ("none", None):
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                "execution_infra cannot specify a scientific reopen scope",
            )
    else:
        if exec_status == "infra_error" or outcome == "infra_error" or action in (_INFRA_ACTIONS | _COMPLETE_ACTIONS):
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                f"failure_attribution={canonical_attr!r} conflicts with action={action!r} or infra_error",
            )
        if canonical_attr == "plan_protocol" and action not in _PLAN_ACTIONS:
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                f"failure_attribution='plan_protocol' requires revise_current_plan/revise_plan, got {action!r}",
            )
        if canonical_attr == "method_design" and action not in _METHOD_ACTIONS:
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                f"failure_attribution='method_design' requires reopen_upstream/revise_method/revise_proposal, got {action!r}",
            )
        if canonical_attr == "core_hypothesis" and action not in _IDEA_ACTIONS:
            raise FrameworkError(
                "invalid_attribution_action_tuple",
                f"failure_attribution='core_hypothesis' requires reopen_upstream/revise_idea, got {action!r}",
            )


def _execution_profile_limits(conn: sqlite3.Connection, execution_id: str | None) -> tuple[int, int, int]:
    from . import __name__ as _unused  # noqa: F401
    from ..policy.tree_engine import ExecutionProfileLimits

    profile = "tree_research"
    cfg: dict[str, Any] = {}
    if execution_id and has_table(conn, "execution_state"):
        rec = row(conn, "SELECT execution_profile, config_json FROM execution_state WHERE execution_id=?", (execution_id,))
        if rec:
            cfg = json.loads(rec.get("config_json") or "{}")
            profile = rec.get("execution_profile") or cfg.get("execution_profile") or profile
    limits = ExecutionProfileLimits.for_profile(profile, cfg)
    return limits.max_branches_per_run, limits.max_backtrack_depth, limits.per_lineage_reopen_limit


@scoped_read
def build_handoff(
    conn: sqlite3.Connection,
    *,
    run_id: str = "workspace",
    target_version_id: str | None = None,
    strict: bool = True,
    _include_target_exposures: bool = True,
) -> dict[str, Any]:
    """Project the active qualified/latest ExperimentPlan or Proposal into /v2 JSON contract."""
    research = ResearchService(conn)
    snap = research.snapshot()
    contract = snap.get("topic_contract")
    all_versions = snap.get("artifacts") or []
    by_id = {v["version_id"]: v for v in all_versions}

    chosen = None
    if target_version_id:
        chosen = by_id.get(target_version_id) or research.get_version(target_version_id)
        if not chosen:
            raise FrameworkError("version_not_found", f"Target version not found: {target_version_id}")
    else:
        for stage in ("experiment_plan", "proposal", "method", "idea"):
            stage_heads = [
                v for v in all_versions
                if v["kind"] == stage and (research.head(v["artifact_id"]) or {}).get("version_id") == v["version_id"]
            ]
            eligible = [v for v in stage_heads if (v.get("eligibility") or {}).get("qualification") == "eligible"]
            if eligible:
                chosen = eligible[-1]
                break
            if stage_heads and chosen is None:
                chosen = stage_heads[-1]

    if chosen is None:
        raise FrameworkError("handoff_artifact_missing", "No research design artifact is available for downstream export")

    elig = chosen.get("eligibility") or research.eligibility(chosen["version_id"])
    eids = [e["evidence_id"] for e in chosen.get("evidence", []) if isinstance(e, dict) and e.get("evidence_id")]
    cited_evidence = []
    if eids and has_table(conn, "evidence"):
        placeholders = ",".join("?" for _ in eids)
        ev_rows = rows(
            conn,
            f"SELECT e.evidence_id,e.paper_id,e.claim,e.quote,p.title AS paper_title "
            f"FROM evidence e LEFT JOIN papers p ON p.paper_id=e.paper_id WHERE e.evidence_id IN ({placeholders})",
            tuple(eids),
        )
        cited_evidence = [dict(r) for r in ev_rows]

    branch = tree_store.branch_for_version(conn, chosen["version_id"])
    branch_id = branch["branch_id"] if branch else None
    lineage_id = (
        (branch.get("lineage_id") if branch else None)
        or exp_science._branch_lineage_id(research, chosen["version_id"])
        or chosen.get("lineage_id")
        or "root"
    )
    ckpt = (
        tree_store.latest_checkpoint(conn, branch_id, execution_id=branch.get("execution_id"))
        if branch_id and branch
        else None
    )
    checkpoint_id = ckpt["checkpoint_id"] if ckpt else None

    chain = _walk_upstream_chain(research, chosen)
    upstream_lineage = [
        {
            "kind": ver["kind"],
            "version_id": ver["version_id"],
            "artifact_id": ver["artifact_id"],
            "editable_fields": sorted(reopening.editable_fields(ver["kind"])) if ver["kind"] in reopening.KINDS else [],
        }
        for ver in chain
    ]

    exposed_result_set: set[str] = set()
    exposed_split_set: set[str] = set()
    for ver in chain:
        v_payload = ver.get("payload") or {}
        for rid in v_payload.get("exposed_result_ids") or ():
            if rid:
                exposed_result_set.add(str(rid))
        if v_payload.get("dataset_split_id"):
            exposed_split_set.add(str(v_payload["dataset_split_id"]))
    try:
        inv = exp_science.inventory(research, chosen["version_id"])
    except Exception:
        inv = []
    for entry in inv:
        if not _include_target_exposures and entry.get("fact_kind") == "external_exposure_receipts" and entry.get("plan_version_id") == chosen["version_id"]:
            continue
        for rid in entry.get("result_ids") or ():
            if rid:
                exposed_result_set.add(str(rid))
        if entry.get("fact_kind") == "external_exposure_receipts" and entry.get("id"):
            exposed_result_set.add(str(entry["id"]))
        if entry.get("dataset_split_id"):
            exposed_split_set.add(str(entry["dataset_split_id"]))
        for r in entry.get("results") or ():
            if isinstance(r, Mapping) and r.get("dataset_split_id"):
                exposed_split_set.add(str(r["dataset_split_id"]))
        pvid = entry.get("plan_version_id")
        if pvid:
            pver = research.get_version(pvid)
            if pver and (pver.get("payload") or {}).get("dataset_split_id"):
                exposed_split_set.add(str(pver["payload"]["dataset_split_id"]))

    round_id = research_rounds.scope_id(conn)
    novelty_verified = _compute_novelty_verified(conn, research, chain, ckpt, lineage_id=lineage_id)
    manifest_verification_policy = {
        "default_mode": "host_signed_manifest",
        "fallback_mode": "quarantine_unverified",
        "tier_a": {
            "require_host_attestation": True,
            "require_decimal_numeric_lock": True,
            "origins": ["host_sandbox", "external_attested"],
        },
        "tier_b": {
            "tag": "[UNVERIFIED_EXTERNAL_FEEDBACK]",
            "empirically_validated": False,
            "require_confirmation_receipt": True,
        },
    }

    body = {
        "schema_version": HANDOFF_SCHEMA,
        "run_id": run_id,
        "round_id": round_id,
        "topic": ((contract or {}).get("payload") or {}).get("topic") or run_id,
        "topic_contract_version": (contract or {}).get("version_id"),
        "source_stage": chosen["kind"],
        "source_version_id": chosen["version_id"],
        "artifact_id": chosen["artifact_id"],
        "qualification": elig.get("qualification"),
        "review_completed": bool(elig.get("review_completed")),
        "empirically_validated": False,
        "branch_id": branch_id,
        "checkpoint_id": checkpoint_id,
        "lineage_id": lineage_id,
        "upstream_lineage": upstream_lineage,
        "lineage": {
            "lineage_id": lineage_id,
            "branch_id": branch_id,
            "checkpoint_id": checkpoint_id,
            "upstream": upstream_lineage,
        },
        "exposed_result_ids": sorted(exposed_result_set),
        "exposed_dataset_split_ids": sorted(exposed_split_set),
        "novelty_verified": novelty_verified,
        "manifest_verification_policy": manifest_verification_policy,
        "payload": chosen["payload"],
        "carried_limits": elig.get("carried_limits") or [],
        "cited_evidence": cited_evidence,
        "provenance": {
            "source_version_id": chosen["version_id"],
            "topic_contract_version": (contract or {}).get("version_id"),
            "round_id": round_id,
        },
    }
    chosen_payload = chosen.get("payload") or {}
    if chosen["kind"] == "experiment_plan" and (
        chosen_payload.get("pilot_probe") is not None or chosen_payload.get("execution_tiers") is not None
    ):
        phases: dict[str, Any] = {
            "confirmatory_dataset_split_id": chosen_payload.get("dataset_split_id", "default"),
        }
        if isinstance(chosen_payload.get("pilot_probe"), Mapping):
            phases["pilot_probe"] = dict(chosen_payload["pilot_probe"])
        if isinstance(chosen_payload.get("execution_tiers"), Mapping):
            phases["execution_tiers"] = dict(chosen_payload["execution_tiers"])
        body["execution_phases"] = phases
    return {**body, "handoff_sha256": digest(body)}


def export_handoff(workspace: str | Path, output: str | Path | None = None, *, target_version_id: str | None = None) -> dict[str, Any]:
    ws = Path(workspace).resolve()
    db_path = ws / "research.db"
    if not db_path.is_file():
        raise FrameworkError("workspace_missing", f"Missing research.db in {ws}")
    with readonly_connection(db_path) as conn:
        handoff = build_handoff(conn, run_id=ws.name, target_version_id=target_version_id)
    if output is not None:
        out_path = Path(output).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return handoff


def _record_feedback_receipt(conn: sqlite3.Connection, idempotency_key: str, request_hash: str, receipt: dict[str, Any]) -> dict[str, Any]:
    if has_table(conn, "research_commands"):
        cmd_key = f"downstream-fb:{idempotency_key}"
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (cmd_key, request_hash, "downstream_feedback_receipt", str(receipt.get("target_version_id") or "downstream"), canonical(receipt), now()),
        )
    return receipt


def ingest_downstream_feedback(
    conn: sqlite3.Connection,
    feedback_input: dict[str, Any] | DownstreamResultFeedback,
    *,
    idempotency_key: str,
    actor: str = "downstream-experiment",
    hmac_key: bytes | None = None,
    public_key_pem: bytes | None = None,
    artifact_store_root: Path | str | None = None,
    auto_wakeup: bool = True,
) -> dict[str, Any]:
    """Execute the 8-step deterministic downstream feedback & wakeup protocol (/v2)."""
    feedback = _normalize_feedback_input(feedback_input)
    request_hash = digest(feedback.model_dump(mode="json"))

    # Step 1: Idempotency + stale_snapshot (active target_version_id & handoff_sha256)
    if has_table(conn, "research_commands"):
        cmd_key = f"downstream-fb:{idempotency_key}"
        prior = row(conn, "SELECT request_hash, result_json FROM research_commands WHERE idempotency_key=?", (cmd_key,))
        if prior:
            if prior["request_hash"] != request_hash:
                raise FrameworkError("idempotency_conflict", "Downstream feedback idempotency_key reused with different inputs")
            return json.loads(prior["result_json"])

    research = ResearchService(conn)
    version = research.get_version(feedback.target_version_id)
    if not version:
        raise FrameworkError("version_not_found", f"Unknown target_version_id: {feedback.target_version_id}")
    head = research.head(version["artifact_id"])
    if not head or head["version_id"] != version["version_id"]:
        raise FrameworkError("stale_snapshot", "Feedback target_version_id is no longer the active artifact head")

    branch = (
        tree_store.get_branch(conn, feedback.branch_id)
        if feedback.branch_id
        else tree_store.branch_for_version(conn, version["version_id"])
    )
    if branch:
        latest_ckpt = tree_store.latest_checkpoint(conn, branch["branch_id"], execution_id=branch.get("execution_id"))
        if latest_ckpt and latest_ckpt.get("stage_status") == "invalidated":
            raise FrameworkError("stale_snapshot", "Feedback branch checkpoint has already been invalidated")
        if latest_ckpt and latest_ckpt.get("version_id") and latest_ckpt["version_id"] != version["version_id"]:
            raise FrameworkError("stale_snapshot", "Feedback target_version_id is stale relative to branch checkpoint")

    valid_hashes: set[str] = set()
    labels = list(dict.fromkeys([feedback.run_id or "workspace", "workspace"]))
    db_list = conn.execute("PRAGMA database_list").fetchone()
    db_file = db_list[2] if db_list and len(db_list) > 2 else None
    if db_file and str(db_file) != ":memory:":
        parent_label = Path(db_file).resolve().parent.name
        if parent_label not in labels:
            labels.append(parent_label)
    for label in labels:
        for inc_exp in (True, False):
            valid_hashes.add(
                build_handoff(
                    conn,
                    run_id=label,
                    target_version_id=feedback.target_version_id,
                    _include_target_exposures=inc_exp,
                )["handoff_sha256"]
            )
    if feedback.handoff_sha256 not in valid_hashes:
        raise FrameworkError("stale_snapshot", "Downstream feedback handoff_sha256 does not match the active handoff snapshot")

    # Step 2: Dual-tier attestation (Tier A vs Tier B)
    attested, attest_reason, attest_meta = verify_metrics_manifest(
        feedback.metrics_manifest,
        feedback=feedback,
        hmac_key=hmac_key,
        public_key_pem=public_key_pem,
        artifact_store_root=artifact_store_root,
    )
    tier = "A" if attested else "B"
    empirically_validated = bool(attested)

    branch_id = branch["branch_id"] if branch else feedback.branch_id
    tree_exec_id = (branch["execution_id"] if branch else None) or _active_tree_execution_id(conn)
    round_id = (branch.get("round_id") if branch else None) or research_rounds.scope_id(conn) or "default"
    lineage_id = (
        (branch.get("lineage_id") if branch else None)
        or feedback.lineage_id
        or exp_science._branch_lineage_id(research, version["version_id"])
        or version.get("lineage_id")
        or "root"
    )
    dataset_split_id = _resolve_dataset_split_id(research, version, feedback)
    units = tuple(feedback.units) or tuple((version.get("payload") or {}).get("units") or ())

    manifest_fact: dict[str, Any] | None = None
    if empirically_validated and feedback.metrics_manifest is not None:
        m = feedback.metrics_manifest
        existing_commitments = exp_store.values(conn, "commitments", plan_version_id=version["version_id"])
        commitment_id = (
            existing_commitments[-1]["id"]
            if existing_commitments
            else "ds-commit-" + digest([version["version_id"], m.manifest_id])[:16]
        )
        manifest_payload = {
            "commitment_id": commitment_id,
            "plan_version_id": version["version_id"],
            "branch_id": branch_id,
            "lineage_id": lineage_id,
            "dataset_split_id": dataset_split_id,
            "units": list(units),
            "execution_status": feedback.execution_status,
            "manifest_id": m.manifest_id,
            "manifest_sha256": m.manifest_sha256,
            "raw_stdout_sha256": m.raw_stdout_sha256,
            "exit_code": m.exit_code,
            "metrics": _normalize_scalar(dict(m.metrics)),
            "verification_status": "verified",
            "collector_origin": m.collector_origin,
            "empirically_validated": True,
        }
        with transaction(conn):
            manifest_fact = exp_store.put(conn, "result_manifests", version["version_id"], None, manifest_payload)

    # Step 3: Validate (failure_attribution, recommended_action) tuple consistency
    raw_attr = feedback.failure_attribution or "plan_protocol"
    canonical_attr = _ATTRIBUTION_ALIASES.get(raw_attr, raw_attr)
    _validate_attribution_action_tuple(feedback, canonical_attr)

    is_pilot_phase = feedback.execution_phase == "pilot_probe"
    plan_pilot_spec = (
        (version.get("payload") or {}).get("pilot_probe")
        if isinstance(version.get("payload"), Mapping)
        else None
    )
    if is_pilot_phase:
        if not isinstance(plan_pilot_spec, Mapping):
            raise FrameworkError(
                "invalid_pilot_feedback",
                "execution_phase='pilot_probe' requires a target ExperimentPlan declaring pilot_probe",
            )
        if canonical_attr != "execution_infra" and feedback.pilot_decision not in {"go", "pivot", "kill"}:
            raise FrameworkError(
                "invalid_pilot_feedback",
                "Non-infra pilot_probe feedback must specify pilot_decision in {'go', 'pivot', 'kill'}",
            )
        if feedback.pilot_decision == "go" and canonical_attr != "none":
            raise FrameworkError(
                "invalid_pilot_feedback",
                "pilot_decision='go' requires failure_attribution='none' and outcome='supported'",
            )
        if feedback.pilot_decision in {"pivot", "kill"} and canonical_attr == "none":
            raise FrameworkError(
                "invalid_pilot_feedback",
                f"pilot_decision={feedback.pilot_decision!r} cannot use failure_attribution='none'",
            )

    fb_digest = digest(feedback.model_dump(mode="json"))

    if canonical_attr == "none":
        with transaction(conn):
            exposure_fact = exp_science.record_external_exposure(
                conn,
                plan_version_id=version["version_id"],
                branch_id=branch_id,
                lineage_id=lineage_id,
                target_version_id=version["version_id"],
                dataset_split_id=dataset_split_id,
                units=units,
                exposed_result_ids=(
                    ([manifest_fact["id"]] if manifest_fact else [])
                    or list(feedback.artifacts.keys())
                ),
                empirically_validated=empirically_validated,
                feedback_sha256=fb_digest,
                execution_status=feedback.execution_status,
            )
            if tier == "A":
                if is_pilot_phase:
                    # A passing pilot NEVER validates or closes the main confirmatory hypothesis.
                    receipt = {
                        "status": "pilot_passed_ready_for_core",
                        "tier": "A",
                        "execution_phase": "pilot_probe",
                        "pilot_decision": "go",
                        "pilot_validated": True,
                        "empirically_validated": False,
                        "next_phase": "core_experiment",
                        "next_dataset_split_id": (version.get("payload") or {}).get("dataset_split_id", "default"),
                        "target_version_id": version["version_id"],
                        "target_kind": version["kind"],
                        "branch_id": branch_id,
                        "lineage_id": lineage_id,
                        "dataset_split_id": dataset_split_id,
                        "manifest_fact_id": manifest_fact["id"] if manifest_fact else None,
                        "exposure_receipt_id": exposure_fact["id"],
                        "wakeup_executed": False,
                    }
                else:
                    outcome_disposition = (
                        _OUTCOME_TO_DISPOSITION.get(feedback.outcome, "positive_supported")
                        if feedback.outcome is not None
                        else "positive_supported"
                    )
                    receipt = {
                        "status": "completed",
                        "tier": "A",
                        "execution_phase": feedback.execution_phase,
                        "empirically_validated": True,
                        "outcome_disposition": outcome_disposition,
                        "target_version_id": version["version_id"],
                        "target_kind": version["kind"],
                        "branch_id": branch_id,
                        "lineage_id": lineage_id,
                        "dataset_split_id": dataset_split_id,
                        "manifest_fact_id": manifest_fact["id"] if manifest_fact else None,
                        "exposure_receipt_id": exposure_fact["id"],
                        "wakeup_executed": False,
                    }
            else:
                receipt = {
                    "status": "awaiting_user_confirmation",
                    "tier": "B",
                    "execution_phase": feedback.execution_phase,
                    **({"pilot_decision": feedback.pilot_decision} if is_pilot_phase else {}),
                    "empirically_validated": False,
                    "attestation_reason": attest_reason,
                    "target_version_id": version["version_id"],
                    "target_kind": version["kind"],
                    "branch_id": branch_id,
                    "lineage_id": lineage_id,
                    "dataset_split_id": dataset_split_id,
                    "reason": f"[UNVERIFIED_EXTERNAL_FEEDBACK] {feedback.summary}",
                    "exposure_receipt_id": exposure_fact["id"],
                    "wakeup_executed": False,
                }
            return _record_feedback_receipt(conn, idempotency_key, request_hash, receipt)

    # Step 4: 2-strike execution_infra non-scientific escalation
    if canonical_attr == "execution_infra":
        bkey = branch_id or "default"
        prior_strikes = 0
        if has_table(conn, "execution_commands"):
            for cmd in rows(
                conn,
                "SELECT execution_id, result_json FROM execution_commands WHERE kind='downstream_infra_failure' ORDER BY rowid ASC",
            ):
                data = json.loads(cmd["result_json"] or "{}")
                if data.get("branch_id", "default") == bkey and data.get("target_version_id") == version["version_id"]:
                    prior_strikes += 1
        strike_count = prior_strikes + 1
        with transaction(conn):
            if has_table(conn, "execution_commands"):
                infra_payload = {
                    "branch_id": bkey,
                    "target_version_id": version["version_id"],
                    "strike_count": strike_count,
                    "failure_stage": feedback.failure_stage,
                    "summary": feedback.summary,
                    "scientific_reopen": False,
                }
                conn.execute(
                    "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        f"downstream-infra:{idempotency_key}",
                        digest(infra_payload),
                        "downstream_infra_failure",
                        tree_exec_id,
                        canonical(infra_payload),
                        now(),
                    ),
                )
            if tree_exec_id and has_table(conn, "execution_state"):
                RuntimeService(conn).record_execution_infra_strike(
                    tree_exec_id,
                    branch_id=bkey,
                    failure_attribution="execution_infra",
                    reason=feedback.summary,
                )
            if strike_count >= 2:
                if tree_exec_id and has_table(conn, "execution_state"):
                    conn.execute(
                        "UPDATE execution_state SET error='infra_retry_exhausted', tree_status='blocked' WHERE execution_id=?",
                        (tree_exec_id,),
                    )
                if tree_exec_id and has_table(conn, "jobs"):
                    conn.execute(
                        "UPDATE jobs SET status='blocked', error='infra_retry_exhausted' "
                        "WHERE execution_id=? AND status NOT IN ('completed','failed','stopped','cancelled')",
                        (tree_exec_id,),
                    )
                receipt = {
                    "status": "execution_paused_infra",
                    "blocking_diagnostic": "infra_retry_exhausted",
                    "strike_count": strike_count,
                    "scientific_reopen": False,
                    "empirically_validated": empirically_validated,
                    "tier": tier,
                    "target_version_id": version["version_id"],
                    "branch_id": branch_id,
                    "wakeup_executed": False,
                }
            else:
                receipt = {
                    "status": "retry_infra_allowed",
                    "strike_count": strike_count,
                    "scientific_reopen": False,
                    "empirically_validated": empirically_validated,
                    "tier": tier,
                    "target_version_id": version["version_id"],
                    "branch_id": branch_id,
                    "wakeup_executed": False,
                }
            return _record_feedback_receipt(conn, idempotency_key, request_hash, receipt)

    # Step 6: R1 dependencies upstream resolution -> resolved_target_kind & resolved_target_version_id
    chain = _walk_upstream_chain(research, version)
    by_kind = {v["kind"]: v for v in chain}
    if is_pilot_phase and isinstance(plan_pilot_spec, Mapping) and feedback.pilot_decision in {"pivot", "kill"}:
        pilot_target = (
            plan_pilot_spec.get("pivot_target_kind")
            if feedback.pilot_decision == "pivot"
            else plan_pilot_spec.get("kill_target_kind")
        )
        if pilot_target in by_kind and (
            (canonical_attr == "plan_protocol" and pilot_target == "experiment_plan")
            or (canonical_attr == "method_design" and pilot_target in {"method", "proposal"})
            or (canonical_attr == "core_hypothesis" and pilot_target == "idea")
        ):
            desired_kind = str(pilot_target)
        elif canonical_attr == "plan_protocol":
            desired_kind = "experiment_plan" if version["kind"] == "experiment_plan" else version["kind"]
        elif canonical_attr == "method_design":
            desired_kind = "proposal" if (feedback.recommended_action == "revise_proposal" and "proposal" in by_kind) else ("method" if "method" in by_kind else "proposal")
        else:
            desired_kind = "idea"
    elif canonical_attr == "plan_protocol":
        desired_kind = "experiment_plan" if version["kind"] == "experiment_plan" else version["kind"]
    elif canonical_attr == "method_design":
        if feedback.recommended_action == "revise_proposal" and "proposal" in by_kind:
            desired_kind = "proposal"
        elif "method" in by_kind:
            desired_kind = "method"
        else:
            desired_kind = "proposal"
    else:  # core_hypothesis
        desired_kind = "idea"

    resolved_ver = by_kind.get(desired_kind)
    if not resolved_ver:
        raise FrameworkError(
            "invalid_reopen_target",
            f"No upstream {desired_kind!r} exists in R1 dependencies of {version['version_id']}",
        )
    if feedback.resolved_target_kind not in (None, "none") and feedback.resolved_target_kind != resolved_ver["kind"]:
        raise FrameworkError(
            "invalid_reopen_target",
            f"Requested resolved_target_kind={feedback.resolved_target_kind!r} conflicts with R1 dependency target {resolved_ver['kind']!r}",
        )
    resolved_target_kind = resolved_ver["kind"]
    resolved_target_version_id = resolved_ver["version_id"]

    # Step 7: reopening.editable_fields(resolved_target_kind) & 4D circuit breakers
    if not feedback.affected_fields:
        raise FrameworkError(
            "invalid_affected_fields",
            f"Scientific reopen ({canonical_attr} -> {resolved_target_kind}) requires non-empty affected_fields",
        )
    allowed_fields = reopening.editable_fields(resolved_target_kind)
    invalid = [f for f in feedback.affected_fields if f not in allowed_fields]
    if invalid:
        raise FrameworkError(
            "invalid_affected_fields",
            f"Fields not editable on {resolved_target_kind}: {invalid}",
        )

    max_branches, max_depth, max_reopens = _execution_profile_limits(conn, tree_exec_id)
    if tree_exec_id and has_table(conn, "research_tree_branches"):
        if tree_store.total_branches(conn, tree_exec_id, round_id) >= max_branches:
            raise FrameworkError(
                "reopen_circuit_breaker_tripped",
                f"total_branches limit ({max_branches}) reached for execution {tree_exec_id}",
            )
        if lineage_id and tree_store.lineage_backtrack_depth(conn, lineage_id, execution_id=tree_exec_id, round_id=round_id) >= max_depth:
            raise FrameworkError(
                "reopen_circuit_breaker_tripped",
                f"lineage_backtrack_depth limit ({max_depth}) reached for lineage {lineage_id}",
            )
        if lineage_id and tree_store.lineage_reopen_count(conn, lineage_id, execution_id=tree_exec_id, round_id=round_id) >= max_reopens:
            raise FrameworkError(
                "reopen_circuit_breaker_tripped",
                f"lineage_reopen_count limit ({max_reopens}) reached for lineage {lineage_id}",
            )

    # Trigger deduplication check across unconsumed reopen_triggers for same lineage/target/fields
    if has_table(conn, "reopen_triggers"):
        consumed_triggers = (
            {
                c["reopen_trigger_id"]
                for c in tree_store.list_checkpoints(conn, execution_id=tree_exec_id, round_id=round_id)
                if c.get("reopen_trigger_id")
            }
            if tree_exec_id and has_table(conn, "research_tree_checkpoints")
            else set()
        )
        req_fields_norm = sorted(feedback.affected_fields)
        for existing_trg in tree_store.list_reopen_triggers(conn, tree_exec_id, round_id=round_id, target_version_id=resolved_target_version_id):
            if existing_trg["trigger_id"] in consumed_triggers:
                continue
            if (
                existing_trg.get("target_kind") == resolved_target_kind
                and sorted(existing_trg.get("affected_fields") or ()) == req_fields_norm
                and existing_trg.get("failure_attribution") == canonical_attr
            ):
                raise FrameworkError(
                    "reopen_circuit_breaker_tripped",
                    f"Duplicate unconsumed reopen trigger already active for {resolved_target_version_id}",
                )

    # Step 5 & Step 8a: Insert append-only reopen_trigger + external_exposure_receipts
    if not has_table(conn, "reopen_triggers"):
        tree_store.ensure_tree_schema(conn)

    trigger_kind = "experiment_feedback" if empirically_validated else "user_change"
    tagged_summary = feedback.summary if empirically_validated else f"[UNVERIFIED_EXTERNAL_FEEDBACK] {feedback.summary}"
    trigger_ref = f"downstream-fb:{digest([idempotency_key, feedback.handoff_sha256, resolved_target_version_id])[:20]}"
    trigger_payload = {
        "summary": tagged_summary,
        "reason": tagged_summary,
        "handoff_sha256": feedback.handoff_sha256,
        "source_version_id": version["version_id"],
        "resolved_target_version_id": resolved_target_version_id,
        "resolved_target_kind": resolved_target_kind,
        "failure_attribution": canonical_attr,
        "recommended_action": feedback.recommended_action,
        "execution_phase": feedback.execution_phase,
        **({"pilot_decision": feedback.pilot_decision} if is_pilot_phase else {}),
        "dataset_split_id": dataset_split_id,
        "tier": tier,
        "attestation_reason": attest_reason,
        "empirically_validated": empirically_validated,
        "downstream_feedback": feedback.model_dump(mode="json"),
    }
    trigger_actor = "downstream-experiment" if not actor or actor in {"system", "policy"} else actor

    with transaction(conn):
        trg = tree_store.insert_reopen_trigger(
            conn,
            execution_id=tree_exec_id or "workspace",
            round_id=round_id,
            source_version_id=version["version_id"],
            target_version_id=resolved_target_version_id,
            target_kind=resolved_target_kind,
            trigger_kind=trigger_kind,
            trigger_ref=trigger_ref,
            source_sha256=digest(trigger_payload),
            affected_fields=list(feedback.affected_fields),
            failure_attribution=canonical_attr,
            empirically_validated=empirically_validated,
            payload=trigger_payload,
            actor=trigger_actor,
        )
        exposure_fact = exp_science.record_external_exposure(
            conn,
            plan_version_id=version["version_id"],
            branch_id=branch_id,
            lineage_id=lineage_id,
            target_version_id=version["version_id"],
            dataset_split_id=dataset_split_id,
            units=units,
            exposed_result_ids=(
                ([manifest_fact["id"]] if manifest_fact else [])
                or list(feedback.artifacts.keys())
            ),
            empirically_validated=empirically_validated,
            feedback_sha256=fb_digest,
            execution_status=feedback.execution_status,
        )

    # Step 5 strict isolation for Tier B: NEVER auto-mutate or auto-fork regardless of attribution/affected_fields
    if not empirically_validated:
        with transaction(conn):
            receipt = {
                "status": "awaiting_user_confirmation",
                "tier": "B",
                "empirically_validated": False,
                "attestation_reason": attest_reason,
                "trigger_id": trg["trigger_id"],
                "trigger_kind": "user_change",
                "target_version_id": version["version_id"],
                "resolved_target_kind": resolved_target_kind,
                "resolved_target_version_id": resolved_target_version_id,
                "affected_fields": list(feedback.affected_fields),
                "dataset_split_id": dataset_split_id,
                "branch_id": branch_id,
                "lineage_id": lineage_id,
                "reason": tagged_summary,
                "exposure_receipt_id": exposure_fact["id"],
                "wakeup_executed": False,
            }
            return _record_feedback_receipt(conn, idempotency_key, request_hash, receipt)

    # Step 8b: Tier A full TreePipelineEngine wakeup
    forked: dict[str, Any] | None = None
    if auto_wakeup and tree_exec_id and branch and has_table(conn, "execution_state"):
        rt = RuntimeService(conn)
        exec_state = rt.get_execution(tree_exec_id)
        if exec_state and exec_state["status"] not in TERMINAL:
            from ..policy.tree_engine import KIND_TO_STAGE, TreePipelineEngine

            active_ctx = current_context(conn)
            reuse_token = (
                active_ctx.get("owner_token")
                if active_ctx and active_ctx.get("execution_id") == tree_exec_id and active_ctx.get("owner_token")
                else None
            )
            claimed_token = None
            if reuse_token is None:
                claimed_token = rt.claim_owner(f"downstream-wakeup-{idempotency_key[:16]}", ttl_seconds=120)
            owner_token = reuse_token or claimed_token
            ws_dir = Path(db_file).resolve().parent if db_file and str(db_file) != ":memory:" else Path.cwd()
            db_str = str(Path(db_file).resolve()) if db_file and str(db_file) != ":memory:" else ":memory:"
            try:
                snap = {
                    "database": db_str,
                    "execution_id": tree_exec_id,
                    "owner_token": owner_token,
                    "control_revision": exec_state["control_revision"],
                }
                with inherited_execution_context(snap):
                    exec_state = rt.reconcile(tree_exec_id)
                    if exec_state["status"] == "paused":
                        rt.control(
                            tree_exec_id,
                            "resume",
                            expected_control_revision=exec_state["control_revision"],
                            idempotency_key=f"ds-wakeup-resume:{idempotency_key}:{exec_state['control_revision']}",
                            reason="Downstream Tier A attestation wakeup",
                        )
                        exec_state = rt.get_execution(tree_exec_id)
                    if exec_state["status"] in {"waiting", "queued"}:
                        rt._unsuspend_waiting_jobs(tree_exec_id)
                        exec_state = rt.start(tree_exec_id, owner_token)

                    proxy_db = _ConnDatabaseProxy(conn, ws_dir / "research.db")
                    engine = TreePipelineEngine(
                        ws_dir,
                        db=proxy_db,  # type: ignore[arg-type]
                        execution_id=tree_exec_id,
                        round_id=round_id,
                        config=exec_state["config"],
                    )
                    engine._owner_token = owner_token
                    orig_bid, orig_ckid = engine._resolve_origin_branch_and_ckpt(
                        fallback_branch=branch,
                        fallback_ckpt=tree_store.latest_checkpoint(conn, branch["branch_id"], execution_id=tree_exec_id),
                        target_version_id=resolved_target_version_id,
                    )
                    if version["kind"] == "experiment_plan" and resolved_target_version_id != version["version_id"]:
                        exp_tasks.resolve_superseded_design(
                            conn,
                            tree_exec_id,
                            version["version_id"],
                            upstream_trigger_id=trg["trigger_id"],
                            owner_token=owner_token,
                            control_revision=exec_state["control_revision"],
                        )
                    forked = engine.fork_branch(
                        origin_branch_id=orig_bid,
                        origin_checkpoint_id=orig_ckid,
                        origin_version_id=resolved_target_version_id,
                        target_stage=KIND_TO_STAGE[resolved_target_kind],
                        target_kind=resolved_target_kind,
                        fork_reason="experiment_feedback",
                        reopen_trigger_id=trg["trigger_id"],
                        trigger_kind="experiment_feedback",
                        affected_fields=feedback.affected_fields,
                        failure_attribution=canonical_attr,
                        constraint_summary=feedback.summary,
                    )
            finally:
                if claimed_token is not None:
                    rt.release(claimed_token)

    with transaction(conn):
        receipt = {
            "status": "reopen_triggered",
            "tier": "A",
            "execution_phase": feedback.execution_phase,
            **({"pilot_decision": feedback.pilot_decision} if is_pilot_phase else {}),
            "empirically_validated": True,
            "attestation_reason": attest_reason,
            "attestation": attest_meta,
            "trigger_id": trg["trigger_id"],
            "trigger_kind": "experiment_feedback",
            "target_version_id": version["version_id"],
            "resolved_target_kind": resolved_target_kind,
            "resolved_target_version_id": resolved_target_version_id,
            "affected_fields": list(feedback.affected_fields),
            "dataset_split_id": dataset_split_id,
            "branch_id": forked["branch"]["branch_id"] if forked else branch_id,
            "checkpoint_id": forked["checkpoint"]["checkpoint_id"] if forked else None,
            "lineage_id": forked["branch"]["lineage_id"] if forked else lineage_id,
            "manifest_fact_id": manifest_fact["id"] if manifest_fact else None,
            "exposure_receipt_id": exposure_fact["id"],
            "wakeup_executed": bool(forked),
        }
        return _record_feedback_receipt(conn, idempotency_key, request_hash, receipt)


def ingest_feedback_cli(
    workspace: str | Path,
    feedback_file: str | Path,
    *,
    idempotency_key: str,
    actor: str = "downstream-experiment",
    hmac_key: bytes | None = None,
    public_key_pem: bytes | None = None,
    artifact_store_root: Path | str | None = None,
) -> dict[str, Any]:
    ws = Path(workspace).resolve()
    db_path = ws / "research.db"
    if not db_path.is_file():
        raise FrameworkError("workspace_missing", f"Missing research.db in {ws}")
    payload = json.loads(Path(feedback_file).read_text(encoding="utf-8"))
    db = Database(db_path)
    try:
        runtime = RuntimeService(db.conn)
        runtime.initialize()
        round_id = research_rounds.active_id(db.conn)
        cmd = {
            "kind": "research_response",
            "subkind": "downstream_result_feedback",
            "target_version_id": payload.get("target_version_id"),
            "handoff_sha256": payload.get("handoff_sha256"),
        }
        exec_rec = runtime.submit(
            cmd,
            idempotency_key=f"cli:{idempotency_key}",
            source="cli",
            actor=actor,
            budget_microusd=0,
            config={"mode": "local", **({"round_id": round_id} if round_id else {})},
        )
        if exec_rec["status"] in TERMINAL and exec_rec.get("result"):
            return exec_rec["result"]
        with execution_scope(db, kind="research_response", execution_id=exec_rec["execution_id"]):
            res = ingest_downstream_feedback(
                db.conn,
                payload,
                idempotency_key=idempotency_key,
                actor=actor,
                hmac_key=hmac_key,
                public_key_pem=public_key_pem,
                artifact_store_root=artifact_store_root,
            )
            runtime.finish(exec_rec["execution_id"], result=res)
            return res
    finally:
        db.close()
