"""Immutable service cooldown facts derived from captured HTTP 429 responses."""
from __future__ import annotations

from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import re

from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from .blobs import canonical
from .workspace import dump


SQL = """
CREATE TABLE IF NOT EXISTS service_cooldowns(
 operation_id TEXT PRIMARY KEY REFERENCES operations,
 account_id TEXT NOT NULL,
 rate_group TEXT NOT NULL,
 response_ref TEXT NOT NULL,
 observed_at REAL NOT NULL,
 until REAL NOT NULL CHECK(until>=observed_at),
 data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS service_cooldown_deadlines ON service_cooldowns(account_id,until);
"""
RULE_VERSION = "recorded-service-429/v1"
_HTTP_DATE = re.compile(
    r"(?:[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]+, [0-9]{2}-[A-Za-z]{3}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT"
    r"|[A-Za-z]{3} [A-Za-z]{3} {1,2}[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})")


def _number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise FrameworkError("invalid_cooldown", name + " must be a finite nonnegative number")
    return float(value)


def _deadline(headers, observed_at, fallback_seconds):
    values = ([value for key, value in headers.items() if isinstance(key, str) and key.casefold() == "retry-after"]
              if isinstance(headers, dict) else [None])
    default = observed_at + fallback_seconds
    if not values:
        return default, "fallback_missing", None
    if len(values) != 1 or not isinstance(values[0], str):
        return default, "fallback_invalid", None
    value = values[0].strip(" \t")
    try:
        if re.fullmatch(r"[0-9]+", value):
            until = observed_at + int(value)
            if math.isfinite(until):
                return until, "retry_after_seconds", value
        elif _HTTP_DATE.fullmatch(value):
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:  # The obsolete asctime HTTP-date is also GMT.
                parsed = parsed.replace(tzinfo=timezone.utc)
            until = parsed.timestamp()
            if math.isfinite(until):
                return max(observed_at, until), "retry_after_date", value
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return default, "fallback_invalid", value


def inspect_response(response, observed_at, fallback_seconds):
    """Pure header derivation; malformed remote fields never prevent raw capture.

    The caller supplies its first receipt time and already validated local
    fallback policy. Neither response bodies nor scientific content are parsed.
    """
    observed_at = _number(observed_at, "observed_at")
    fallback_seconds = _number(fallback_seconds, "fallback_seconds")
    if fallback_seconds <= 0 or not math.isfinite(observed_at + fallback_seconds):
        raise FrameworkError("invalid_cooldown", "A finite positive fallback is required")
    if not isinstance(response, dict) or not isinstance(response.get("raw_http"), (list, tuple)):
        return None
    observations = []
    for index, http in enumerate(response["raw_http"]):
        if not isinstance(http, dict) or type(http.get("status_code")) is not int or http["status_code"] != 429:
            continue
        until, basis, retry_after = _deadline(http.get("headers", {}), observed_at, fallback_seconds)
        observations.append({"rule_version": RULE_VERSION, "http_index": index, "status_code": 429,
            "observed_at": observed_at, "until": until, "basis": basis,
            "retry_after": retry_after, "fallback_seconds": fallback_seconds})
    if not observations:
        return None
    # One operation may contain redirects. Retain the most conservative 429.
    observation = max(observations, key=lambda item: item["until"])
    try:
        observation["response_sha256"] = hashlib.sha256(canonical(response)).hexdigest()
    except (TypeError, ValueError, OverflowError):
        return None  # An unrepresentable envelope remains the capture layer's error.
    return observation


def record(db, operation_row, response_ref, observation):
    """Use the same transaction that first binds the raw response and frees its slot."""
    if observation is None:
        return None
    if not db.in_transaction:
        raise FrameworkError("invalid_operation", "Cooldown facts require the raw capture transaction")
    row = db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_row["operation_id"],)).fetchone()
    fields = ("run_id", "task_id", "campaign_id", "account_id", "rate_group", "kind")
    if row is None or any(row[key] != operation_row[key] for key in fields) or row["kind"] not in {"search", "fetch"}:
        raise FrameworkError("unauthorized", "Cooldown identity differs from its original literature operation")
    ref = (ScopedBlob.model_validate_json(response_ref) if isinstance(response_ref, str)
           else ScopedBlob.model_validate(response_ref))
    reference = dump(ref)
    if (row["response_ref"] != reference or ref.run_id != row["run_id"]
            or row["phase"] not in {"received", "received_unsettled"}
            or observation.get("response_sha256") != ref.sha256):
        raise FrameworkError("unbound_response", "Cooldown must bind the captured original HTTP response")
    old = db.execute("SELECT account_id,rate_group,response_ref,data FROM service_cooldowns WHERE operation_id=?",
                     (row["operation_id"],)).fetchone()
    if old:
        if tuple(old[:3]) != (row["account_id"], row["rate_group"], reference):
            raise FrameworkError("identity_conflict", "A saved cooldown cannot change its response or service")
        return json.loads(old["data"])  # Replay never recalculates from the current clock.
    observed_at, until = _number(observation.get("observed_at"), "observed_at"), _number(observation.get("until"), "until")
    if until < observed_at or observation.get("rule_version") != RULE_VERSION or observation.get("status_code") != 429:
        raise FrameworkError("invalid_cooldown", "Cooldown observation violates the recorded 429 rule")
    fact = {**observation, "operation_id": row["operation_id"], "account_id": row["account_id"],
            "rate_group": row["rate_group"], "response_ref": reference}
    db.execute("INSERT INTO service_cooldowns VALUES (?,?,?,?,?,?,?)", (row["operation_id"], row["account_id"],
        row["rate_group"], reference, observed_at, until, dump(fact)))
    return fact


def active(db, account_id, now):
    now = _number(now, "now")
    row = db.execute("SELECT data FROM service_cooldowns WHERE account_id=? AND until>? "
                     "ORDER BY until DESC,operation_id LIMIT 1", (account_id, now)).fetchone()
    return json.loads(row[0]) if row else None
