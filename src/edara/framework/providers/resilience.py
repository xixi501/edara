"""Transport resilience, endpoint circuit breaking, and read-only recovery projections."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import inspect
import json
import math
import random
import threading
import time
from typing import Any, Callable, Literal, Sequence

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile, RawModelResponse
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

PROTOCOL = "model-transport-recovery/v1"
AUTHORITY = "execution-model-recovery/v1"
HTTP_RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
NETWORK_ERRORS = frozenset({
    "ReadTimeout", "WriteTimeout", "ReadError", "WriteError",
    "RemoteProtocolError", "ConnectError", "ConnectTimeout",
})
PERMANENT_CODES = frozenset({
    "insufficient_quota", "quota_exceeded", "billing_hard_limit_reached",
    "credit_balance_too_low", "authentication_error", "invalid_api_key",
    "invalid_request_error", "context_length_exceeded", "context_window_exceeded",
    "model_context_window_exceeded",
})
DEFAULT_MODEL = {
    "protocol": PROTOCOL,
    "enabled": True,
    "max_attempts": 3,
    "backoff_seconds": [2.0, 6.0],
    "jitter_fraction": 0.2,
    "http_statuses": [408, 409, 429, 500, 502, 503, 504, 529],
    "retry_closed_unknown": False,
}
DEFAULT_REVIEW = {"enabled": True, "max_rounds": 2}
TRUNCATION_RETRY_NOTICE = (
    "\n[Output Budget Notice: Previous attempt hit max output tokens (finish_reason=length). "
    "Keep prose concise and return one complete, valid JSON object.]"
)
_TRUNCATION_PROSE_KEYS = frozenset({
    "quote", "abstract", "text", "body", "section_text", "rationale",
    "background", "description", "content", "snippet", "paper_context",
    "summary", "context",
})
_TRUNCATION_PROTECTED_KEYS = frozenset({
    "output_schema", "schema", "protocol", "version", "author_contract_version",
    "design_oversight_protocol", "preflight_protocol", "evidence_id", "version_id",
    "paper_id", "section_id", "plan_version_id", "proposal_version_id",
    "mandate_version", "gap_id", "claim_a_id", "claim_b_id", "required_criteria",
    "rq_ids", "target_rq_ids", "independent_unit", "units", "conditions", "seeds",
})


@dataclass(frozen=True)
class RetryBackoffConfig:
    backoff_seconds: tuple[float, ...] = (2.0, 6.0)
    http_retry_statuses: frozenset[int] = HTTP_RETRY_STATUSES
    permanent_codes: frozenset[str] = PERMANENT_CODES


class EndpointCircuitBreaker:
    """Process-wide sliding-window failure tracker keyed by endpoint/profile_id."""

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window_seconds = float(window_seconds)
        self.failure_threshold = int(failure_threshold)
        self.cooldown_seconds = float(cooldown_seconds)
        self.clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}
        self._open_until: dict[str, float] = {}

    def is_open(self, key: str) -> bool:
        now_ts = self.clock()
        with self._lock:
            until = self._open_until.get(key)
            if until is None:
                return False
            if now_ts < until:
                return True
            self._open_until.pop(key, None)
            return False

    def allow(self, key: str) -> bool:
        return not self.is_open(key)

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._open_until.pop(key, None)

    def record_failure(self, key: str) -> bool:
        now_ts = self.clock()
        cutoff = now_ts - self.window_seconds
        with self._lock:
            bucket = self._failures.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            bucket.append(now_ts)
            if len(bucket) >= self.failure_threshold:
                self._open_until[key] = now_ts + self.cooldown_seconds
                return True
            return False

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._failures.clear()
                self._open_until.clear()
            else:
                self._failures.pop(key, None)
                self._open_until.pop(key, None)


DEFAULT_CIRCUIT_BREAKER = EndpointCircuitBreaker()


def _parse_error_codes(body_base64: str) -> set[str]:
    try:
        raw = json.loads(base64.b64decode(body_base64, validate=True))
    except (ValueError, TypeError, UnicodeError):
        return set()
    error = raw.get("error") if isinstance(raw, dict) else None
    if not isinstance(error, dict):
        return set()
    return {str(error.get(k, "")).casefold() for k in ("code", "type") if error.get(k)}


def _is_context_rejection(raw: RawModelResponse) -> bool:
    try:
        from .live import _provider_context_rejection
        body = json.loads(base64.b64decode(raw.body_base64, validate=True))
        return bool(_provider_context_rejection(body))
    except (ValueError, TypeError, UnicodeError):
        return False


def classify_transport_outcome(
    error_or_raw: BaseException | RawModelResponse,
    *,
    config: RetryBackoffConfig | None = None,
) -> Literal["confirmed_not_sent", "retryable_http", "permanent_http", "outcome_unknown", "ok"]:
    cfg = config or RetryBackoffConfig()
    if isinstance(error_or_raw, asyncio.CancelledError):
        return "outcome_unknown"
    if isinstance(error_or_raw, BaseException):
        if isinstance(error_or_raw, FrameworkError):
            if error_or_raw.code == "not_sent":
                return "confirmed_not_sent"
            if error_or_raw.code in {"outcome_unknown", "model_output_truncated"}:
                return "outcome_unknown"
            if error_or_raw.code == "model_context_exceeded":
                return "permanent_http"
        return "outcome_unknown"
    status = getattr(error_or_raw, "status_code", None)
    if not isinstance(status, int):
        return "outcome_unknown"
    codes = _parse_error_codes(error_or_raw.body_base64)
    if codes & cfg.permanent_codes:
        return "permanent_http"
    if status in {400, 401, 403, 404, 422}:
        return "permanent_http"
    if status in cfg.http_retry_statuses:
        return "retryable_http"
    if 200 <= status < 300:
        return "ok"
    return "permanent_http"


async def _call_maybe_async(fn: Callable[..., Any], *args: Any) -> Any:
    result = fn(*args)
    return await result if inspect.isawaitable(result) else result


async def invoke_with_resilience(
    profiles: Sequence[ModelProfile],
    send_fn: Callable[..., Any],
    prepare_fn: Callable[[ModelProfile], Any] | None = None,
    *,
    sleep_fn: Callable[[float], Any] = asyncio.sleep,
    circuit_breaker: EndpointCircuitBreaker | None = None,
    config: RetryBackoffConfig | None = None,
    on_fallback: Callable[[dict[str, Any]], Any] | None = None,
) -> tuple[ModelProfile, RawModelResponse]:
    if not profiles:
        raise FrameworkError("invalid_provider", "At least one ModelProfile is required")
    cfg = config or RetryBackoffConfig()
    breaker = circuit_breaker if circuit_breaker is not None else DEFAULT_CIRCUIT_BREAKER
    delays = tuple(cfg.backoff_seconds)
    last_error: Exception | None = None
    attempted = 0
    wire_mismatch_so: Any = _SENTINEL

    for idx, profile in enumerate(profiles):
        if wire_mismatch_so is not _SENTINEL and profile.structured_output == wire_mismatch_so:
            continue
        key = profile.profile_id or profile.base_url
        if breaker.is_open(key):
            if on_fallback is not None and idx + 1 < len(profiles):
                on_fallback({"from_profile_id": profile.profile_id, "to_profile_id": profiles[idx + 1].profile_id,
                             "reason": "circuit_breaker_open", "fallback_attempt": idx + 1})
            continue
        attempted += 1
        prepared = await _call_maybe_async(prepare_fn, profile) if prepare_fn is not None else None
        fallback_reason: str | None = None
        for attempt_idx in range(len(delays) + 1):
            try:
                if prepare_fn is not None:
                    raw = await _call_maybe_async(send_fn, prepared, profile)
                else:
                    sig = inspect.signature(send_fn)
                    positional = [p for p in sig.parameters.values()
                                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
                    raw = await (_call_maybe_async(send_fn, profile) if len(positional) == 1
                                 else _call_maybe_async(send_fn, None, profile))
            except asyncio.CancelledError as exc:
                if getattr(exc, "complete_raw_response", None) is not None:
                    raise
                breaker.record_failure(key)
                raise FrameworkError(
                    "outcome_unknown",
                    f"Outcome unknown after dispatch ({type(exc).__name__}); zero resend",
                ) from exc
            except Exception as exc:
                if getattr(exc, "complete_raw_response", None) is not None:
                    raise
                if isinstance(exc, FrameworkError) and (
                    exc.code.startswith(("runtime_", "budget_", "operation_", "execution_", "credential_"))
                    or exc.code in {"model_not_ready", "invalid_provider", "capacity_override", "identity_conflict", "stale_snapshot"}
                ):
                    raise
                outcome = classify_transport_outcome(exc, config=cfg)
                breaker.record_failure(key)
                if outcome == "outcome_unknown":
                    if isinstance(exc, FrameworkError) and exc.code == "outcome_unknown":
                        raise
                    raise FrameworkError("outcome_unknown", f"Outcome unknown after dispatch ({type(exc).__name__}); zero resend") from exc
                last_error = exc
                fallback_reason = outcome
                if attempt_idx < len(delays):
                    await sleep_fn(delays[attempt_idx])
                    continue
                break
            outcome = classify_transport_outcome(raw, config=cfg)
            if outcome == "ok":
                breaker.record_success(key)
                return profile, raw
            breaker.record_failure(key)
            if outcome == "outcome_unknown":
                raise FrameworkError("outcome_unknown", "Incomplete or unknown model response; zero resend")
            if outcome == "retryable_http":
                last_error = FrameworkError("provider_http_error", f"Model endpoint returned HTTP {raw.status_code}")
                fallback_reason = outcome
                if attempt_idx < len(delays):
                    await sleep_fn(delays[attempt_idx])
                    continue
                break
            codes = _parse_error_codes(raw.body_base64)
            is_ctx = _is_context_rejection(raw)
            fatal_codes = cfg.permanent_codes - {"invalid_request_error"}
            if raw.status_code == 400 and not is_ctx and not (codes & fatal_codes):
                has_diff = any(p.structured_output != profile.structured_output for p in profiles[idx + 1:])
                if has_diff:
                    wire_mismatch_so = profile.structured_output
                    last_error = FrameworkError("provider_http_error", "HTTP 400 wire capability mismatch")
                    fallback_reason = "wire_capability_mismatch"
                    break
            if is_ctx:
                raise FrameworkError("model_context_exceeded", f"Provider HTTP {raw.status_code} context rejection")
            raise FrameworkError("provider_http_error", f"Model endpoint returned permanent HTTP {raw.status_code}")

        next_candidates = [
            p for p in profiles[idx + 1:]
            if wire_mismatch_so is _SENTINEL or p.structured_output != wire_mismatch_so
        ]
        if on_fallback is not None and next_candidates and fallback_reason:
            on_fallback({
                "from_profile_id": profile.profile_id,
                "to_profile_id": next_candidates[0].profile_id,
                "reason": fallback_reason,
                "fallback_attempt": idx + 1,
            })

    if attempted == 0:
        raise FrameworkError("circuit_breaker_open", "All configured model endpoints are in circuit-breaker cooldown")
    raise last_error or FrameworkError("provider_http_error", "All configured model profiles failed")


_SENTINEL = object()


def compact_truncation_prompt(
    system: str,
    user: str,
    *,
    max_user_chars: int | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Append a concise budget notice to system and shrink oversized prose in user."""
    new_system = system if TRUNCATION_RETRY_NOTICE.strip() in system else (system + TRUNCATION_RETRY_NOTICE)
    original_len = len(user)
    new_user = user

    parsed: Any = None
    is_json_dict = False
    try:
        parsed = json.loads(user)
        is_json_dict = isinstance(parsed, dict)
    except (TypeError, ValueError):
        parsed = None

    if is_json_dict:
        threshold = max(512, int(max_user_chars)) if max_user_chars is not None else 12_000
        if original_len > threshold:
            prose_cap = max(160, min(600, threshold // 4)) if max_user_chars is not None else 600
            generic_cap = max(240, min(800, threshold // 3)) if max_user_chars is not None else 800

            def _trim_str(text: str, cap: int) -> str:
                if len(text) <= cap:
                    return text
                marker = "...[trimmed]..."
                avail = max(40, cap - len(marker))
                head = max(24, int(avail * 0.65))
                tail = max(0, avail - head)
                return text[:head] + marker + (text[-tail:] if tail > 0 else "")

            def _compact_node(node: Any, key_name: str | None = None) -> Any:
                if key_name in _TRUNCATION_PROTECTED_KEYS:
                    return node
                if isinstance(node, dict):
                    return {k: _compact_node(v, k) for k, v in node.items()}
                if isinstance(node, list):
                    return [_compact_node(item, key_name) for item in node]
                if isinstance(node, str):
                    if key_name in _TRUNCATION_PROSE_KEYS:
                        return _trim_str(node, prose_cap)
                    if len(node) > generic_cap:
                        return _trim_str(node, generic_cap)
                return node

            candidate = json.dumps(_compact_node(parsed), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(candidate) < original_len:
                new_user = candidate
    else:
        target = max(256, int(max_user_chars)) if max_user_chars is not None else max(1024, int(original_len * 0.6))
        if original_len > target:
            marker = "\n...[truncated for output budget]...\n"
            avail = max(64, target - len(marker))
            head = int(avail * 0.65)
            tail = avail - head
            new_user = user[:head] + marker + (user[-tail:] if tail > 0 else "")

    return (
        new_system,
        new_user,
        {
            "original_user_chars": original_len,
            "compacted_user_chars": len(new_user),
            "shrunk": len(new_user) < original_len,
        },
    )


def _invoke_with_optional_limit(fn: Callable[..., Any], system: str, user: str, output_limit: int | None) -> Any:
    if output_limit is not None:
        try:
            params = inspect.signature(fn).parameters
            accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            if accepts_kw or "output_limit" in params:
                return fn(system, user, output_limit=output_limit)
        except (TypeError, ValueError):
            pass
    return fn(system, user)


def run_truncation_retry(
    call_fn: Callable[..., Any],
    system: str,
    user: str,
    *,
    profile: ModelProfile | dict | None = None,
    current_limit: int | None = None,
    max_user_chars: int | None = None,
    max_retries: int = 1,
) -> Any:
    """Execute call_fn with at most 1 bounded retry on model_output_truncated."""
    retries = min(max(0, int(max_retries)), 1)
    try:
        return call_fn(system, user)
    except FrameworkError as exc:
        if exc.code != "model_output_truncated" or retries < 1:
            raise
    from .live import upscale_output_limit
    new_system, new_user, _ = compact_truncation_prompt(system, user, max_user_chars=max_user_chars)
    upscaled = upscale_output_limit(profile, current_limit) if profile is not None else None
    return _invoke_with_optional_limit(call_fn, new_system, new_user, upscaled)


async def arun_truncation_retry(
    call_fn: Callable[..., Any],
    system: str,
    user: str,
    *,
    profile: ModelProfile | dict | None = None,
    current_limit: int | None = None,
    max_user_chars: int | None = None,
    max_retries: int = 1,
) -> Any:
    """Async bounded 1-shot retry wrapper on model_output_truncated."""
    retries = min(max(0, int(max_retries)), 1)
    try:
        res = call_fn(system, user)
        return await res if inspect.isawaitable(res) else res
    except FrameworkError as exc:
        if exc.code != "model_output_truncated" or retries < 1:
            raise
    from .live import upscale_output_limit
    new_system, new_user, _ = compact_truncation_prompt(system, user, max_user_chars=max_user_chars)
    upscaled = upscale_output_limit(profile, current_limit) if profile is not None else None
    res = _invoke_with_optional_limit(call_fn, new_system, new_user, upscaled)
    return await res if inspect.isawaitable(res) else res


def validate_policy(policy):
    if not isinstance(policy, dict) or type(policy.get("enabled", False)) is not bool:
        raise FrameworkError("invalid_recovery_policy", "Recovery requires an explicit boolean enabled flag")
    if policy.get("protocol") == PROTOCOL:
        allowed_http = set(DEFAULT_MODEL["http_statuses"])
        if (set(policy) != set(DEFAULT_MODEL) or type(policy["retry_closed_unknown"]) is not bool
                or type(policy["max_attempts"]) is not int or not 1 <= policy["max_attempts"] <= 4
                or not isinstance(policy["http_statuses"], list)
                or any(type(s) is not int or s not in allowed_http for s in policy["http_statuses"])
                or type(policy["jitter_fraction"]) not in (int, float) or not 0 <= policy["jitter_fraction"] <= 0.2):
            raise FrameworkError("invalid_recovery_policy", "Use bounded, versioned pure-model recovery")
    elif policy.get("protocol") is not None:
        raise FrameworkError("invalid_recovery_policy", "Unknown recovery protocol")
    if policy.get("enabled"):
        maximum = 4 if policy.get("protocol") == PROTOCOL else 3
        delays = policy.get("backoff_seconds")
        if (type(policy.get("max_attempts")) is not int or not 1 <= policy["max_attempts"] <= maximum
                or not isinstance(delays, list) or len(delays) != policy["max_attempts"] - 1
                or any(type(d) not in (int, float) or not math.isfinite(d) or not 0 <= d <= 300 for d in delays)):
            raise FrameworkError("invalid_recovery_policy", "Recovery must have finite frozen attempt and delay limits")
    return deepcopy(policy)


def execution_policy(conn, execution_id, config=None):
    if config is None and has_table(conn, "execution_state"):
        source = row(conn, "SELECT config_json FROM execution_state WHERE execution_id=?", (execution_id,))
        config = json.loads(source["config_json"]) if source else {}
    return deepcopy((config or {}).get("recovery_policy") or {})


def operation_policy(conn, operation):
    policy = operation["recovery_policy"]
    if operation["profile"].get("effect_type"):
        return {}
    return validate_policy(policy)


def retry_after(value, clock):
    try:
        seconds = float(value)
        return max(0, seconds) if math.isfinite(seconds) else 0
    except (ValueError, TypeError):
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return max(0, stamp.timestamp() - clock)
        except (ValueError, TypeError, OverflowError):
            return 0


def failure(conn, operation, policy):
    """Classify only protocol/transport facts; outcome_unknown is never retryable."""
    if operation["profile"].get("effect_type") or not operation["attempts"]:
        return None
    attempt = operation["attempts"][-1]
    captured = next((r for r in operation.get("responses", []) if r["attempt_number"] == attempt["number"]), None)
    if captured:
        raw = json.loads(captured["raw_json"])
        status = raw.get("status_code")
        if not isinstance(status, int) or 200 <= status < 300:
            return None
        codes = _parse_error_codes(raw.get("body_base64", ""))
        transient = (
            policy.get("protocol") == PROTOCOL
            and status in policy["http_statuses"]
            and not codes & PERMANENT_CODES
        )
        return {
            "code": "provider_http_error", "http_status": status,
            "message": f"Model service returned HTTP {status}",
            "provider_error_codes": sorted(c for c in codes if c),
            "retryable": transient, "raw_id": captured["raw_id"],
            "retry_after": {k.lower(): v for k, v in raw.get("headers", {}).items()}.get("retry-after"),
        }
    from ..execution.operations import get_transport_receipt
    receipt = get_transport_receipt(conn, operation["operation_id"], attempt["number"], ("not_sent", "outcome_unknown"))
    evidence = (
        receipt.get("evidence") if isinstance(receipt, dict) and "evidence" in receipt
        else json.loads(receipt["evidence_json"]) if receipt and receipt.get("evidence_json")
        else {}
    )
    if attempt["transport_status"] == "not_sent":
        return {"code": "not_sent", "message": evidence.get("message", "Connection failed before HTTP"),
                "retryable": bool(evidence.get("proof"))}
    return {
        "code": "outcome_unknown",
        "message": evidence.get("message", "Original request has an unresolved outcome"),
        "retryable": False,
        "transport_closed": bool((evidence.get("transfer") or {}).get("transport_closed")),
    }


def state(conn, operation, *, clock=None, policy=None):
    clock = time.time() if clock is None else clock
    policy = operation_policy(conn, operation) if policy is None else validate_policy(policy)
    count = len(operation["attempts"])
    maximum = policy.get("max_attempts", 1)
    detail = failure(conn, operation, policy)
    if operation.get("selected_raw_id") or not count:
        status = "response_ready" if operation.get("selected_raw_id") else "ready"
    elif not detail or not detail["retryable"] or not policy.get("enabled"):
        status = "not_retryable"
    elif count >= maximum:
        status = "retry_exhausted"
    else:
        due = operation["attempts"][-1].get("retry_at")
        status = "retry_waiting" if due is not None and clock < due else "retry_ready"
    return {
        "status": status, "operation_id": operation["operation_id"],
        "attempts_used": count, "max_attempts": maximum, "remaining_attempts": max(0, maximum - count),
        "retry_at": operation["attempts"][-1].get("retry_at") if count else None,
        "last_failure": detail,
        "next_attempt_quote_microusd": operation["prepared"]["quote"]["cost_bound_microusd"],
        "held_microusd": sum(a["held_microusd"] for a in operation["attempts"]),
        "cost_microusd": sum(a["cost_microusd"] for a in operation["attempts"]),
    }


transport_state = state


def schedule(conn, operation, *, clock, rng=random.uniform):
    policy = operation_policy(conn, operation)
    value = state(conn, operation, clock=clock, policy=policy)
    if value["status"] not in {"retry_ready", "retry_waiting"} or value["retry_at"] is not None:
        return value
    number = value["attempts_used"]
    jitter = policy.get("jitter_fraction", 0)
    delay = policy["backoff_seconds"][number - 1] * rng(1 - jitter, 1 + jitter)
    due = clock + max(delay, retry_after((value["last_failure"] or {}).get("retry_after"), clock))
    evidence = {"policy": policy, "request_hash": operation["request_hash"], "failure": value["last_failure"], "retry_at": due}
    from ..execution.operations import get_transport_receipt
    with transaction(conn):
        existing = get_transport_receipt(conn, operation["operation_id"], number, ("retry_scheduled",))
        if existing:
            existing_ev = existing.get("evidence") if "evidence" in existing else json.loads(existing["evidence_json"])
            due = existing_ev["retry_at"]
        else:
            stamp = now()
            receipt_id = "tr-" + digest([operation["operation_id"], number, "retry_scheduled"])[:32]
            cmd_key = f"transport-receipt:{operation['operation_id']}:{number}:retry_scheduled"
            payload = {
                "receipt_id": receipt_id,
                "operation_id": operation["operation_id"],
                "attempt_number": number,
                "status": "retry_scheduled",
                "evidence": evidence,
                "evidence_json": canonical(evidence),
                "created_at": stamp,
            }
            if has_table(conn, "execution_commands"):
                conn.execute(
                    "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (cmd_key, operation["request_hash"], "operation_transport_receipt",
                     operation["execution_id"], canonical(payload), stamp),
                )
            elif has_table(conn, "execution_transport_receipts"):
                conn.execute(
                    "INSERT INTO execution_transport_receipts VALUES(?,?,?,?,?,?)",
                    (receipt_id, operation["operation_id"], number, "retry_scheduled", canonical(evidence), stamp),
                )
        conn.execute("UPDATE execution_attempts SET retry_at=? WHERE operation_id=? AND number=?",
                     (due, operation["operation_id"], number))
    return {**value, "retry_at": due, "status": "retry_waiting" if clock < due else "retry_ready"}


def retained_transport(conn, operation):
    """A scoped policy permits progress only when no attempt has an unresolved outcome."""
    policy = operation_policy(conn, operation)
    if not (policy.get("protocol") == PROTOCOL and policy.get("enabled") and operation.get("selected_raw_id")):
        return False
    for attempt in operation["attempts"]:
        if attempt["transport_status"] in {"dispatching", "outcome_unknown"}:
            return False
        if attempt["billing_status"] == "billing_unknown":
            scoped = {**operation, "attempts": [a for a in operation["attempts"] if a["number"] <= attempt["number"]]}
            if not (failure(conn, scoped, policy) or {}).get("retryable"):
                return False
    return True


def attempt_budget(conn, operation):
    from ..execution.service import RuntimeService
    scope_ids = ["topic", "run:" + operation["execution_id"], operation["action_scope_id"]]
    budgets = [RuntimeService(conn).budget(scope) for scope in scope_ids]
    quote = operation["prepared"]["quote"]["cost_bound_microusd"]
    blocked = [b["scope_id"] for b in budgets if b["blocked"] or b["available_microusd"] is None or b["available_microusd"] < quote]
    return {"scopes": budgets, "budget_blockers": blocked, "next_attempt_quote_microusd": quote}


def dispatch_blockers(conn, execution_id):
    from ..execution.operations import OperationService
    if not has_table(conn, "jobs") or not has_table(conn, "execution_operations"):
        return []
    jobs = [r["job_id"] for r in rows(conn, "SELECT job_id FROM jobs WHERE execution_id=?", (execution_id,))]
    problems = OperationService.unresolved_operations(conn, job_ids=jobs)
    recoverable = set()
    for identity in {p["operation_id"] for p in problems}:
        if not row(conn, "SELECT 1 FROM execution_operations WHERE operation_id=?", (identity,)):
            continue
        operation = OperationService(conn).get(identity)
        policy = operation_policy(conn, operation)
        if (operation["execution_id"] != execution_id or policy.get("protocol") != PROTOCOL
                or not policy.get("enabled") or state(conn, operation)["status"] not in {"retry_ready", "retry_waiting"}):
            continue
        uncertain = [a for a in operation["attempts"] if a["transport_status"] in {"dispatching", "outcome_unknown"}
                     or a["billing_status"] == "billing_unknown"]
        if any(not (failure(conn, {**operation, "attempts": [x for x in operation["attempts"] if x["number"] <= a["number"]]}, policy) or {}).get("retryable")
               for a in uncertain):
            continue
        if not attempt_budget(conn, operation)["budget_blockers"]:
            recoverable.add(identity)
    return [p for p in problems if p["operation_id"] not in recoverable]


def transport_view(conn, operation_id):
    operation = row(
        conn,
        "SELECT operation_id,execution_id,action_scope_id,request_hash,recovery_policy_json,"
        "json_extract(profile_json,'$.effect_type') AS effect_type,"
        "json_extract(prepared_json,'$.request_fingerprint') AS fingerprint,"
        "json_extract(prepared_json,'$.quote.cost_bound_microusd') AS quote,"
        "json_extract(request_json,'$.output_contract.role') AS role FROM execution_operations WHERE operation_id=?",
        (operation_id,),
    )
    operation.update(
        profile={"effect_type": operation.pop("effect_type")},
        recovery_policy=json.loads(operation.pop("recovery_policy_json")),
        prepared={"request_fingerprint": operation.pop("fingerprint"), "quote": {"cost_bound_microusd": operation.pop("quote")}},
    )
    operation["attempts"] = rows(conn, "SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY number", (operation_id,))
    from ..execution.operations import get_response_selection
    selected = get_response_selection(conn, operation_id)
    if selected is None:
        selected = row(
            conn,
            "SELECT raw_id FROM execution_raw_responses WHERE operation_id=? "
            "AND (json_extract(raw_json,'$.status_code') BETWEEN 200 AND 299 OR ?) ORDER BY rowid LIMIT 1",
            (operation_id, bool(operation["profile"]["effect_type"])),
        )
    operation["selected_raw_id"] = selected["raw_id"] if selected else None
    operation["responses"] = []
    if operation["attempts"] and not selected:
        raw = row(conn, "SELECT raw_id,attempt_number,raw_json FROM execution_raw_responses WHERE operation_id=? AND attempt_number=?",
                  (operation_id, operation["attempts"][-1]["number"]))
        if raw:
            operation["responses"].append(raw)
    return operation


def execution_status(conn, execution, *, detail=True):
    latest = row(conn, "SELECT operation_id FROM execution_attempts WHERE execution_id=? ORDER BY rowid DESC LIMIT 1",
                 (execution["execution_id"],)) if has_table(conn, "execution_attempts") else None
    operation = transport_view(conn, latest["operation_id"]) if latest else None
    transport = state(conn, operation) if operation else {"held_microusd": 0}
    if transport.get("status") in {"retry_ready", "retry_waiting", "retry_exhausted"}:
        budget = attempt_budget(conn, operation)
        return {**transport, **budget, "status": "budget_exceeded" if budget["budget_blockers"] else transport["status"]}
    if not operation:
        return None
    if operation["role"] == "output_correction":
        return {"status": "correcting_output", "operation_id": operation["operation_id"],
                "held_microusd": transport["held_microusd"], "cost_microusd": transport["cost_microusd"]}
    return None


def preview(conn, execution_id):
    from ..execution.service import RuntimeService
    runtime = RuntimeService(conn)
    execution = runtime.get_execution(execution_id)
    if not execution:
        raise FrameworkError("execution_missing", execution_id)
    budget = runtime.budget()
    return {"protocol": AUTHORITY, "execution_id": execution_id, "budget": budget,
            "applicable": False, "blocking_reasons": [{"code": "resilience_inline", "message": "Handled automatically via providers.resilience"}],
            "real_model_calls": 0}


def apply(conn, execution_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor="user"):
    raise FrameworkError("recovery_preview_conflict", "Manual model recovery adoption is replaced by providers.resilience")
